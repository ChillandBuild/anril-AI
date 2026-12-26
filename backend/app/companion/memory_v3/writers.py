"""Offline writer adapters, strict validator, and task router for Anril Agents (memory_v3).

₹0 external spend:
- All four writer adapters (`gemini`, `qwen_flash`, `qwen_plus`, `deepseek_flash`) run
  ONLY against local fake or recorded responses. Live API calls are hard-blocked.
- Exact `model_id` is configurable per adapter and recorded on every call and attempt.
- Gemini as the reply provider is explicitly tracked in a separate slot and never
  conflated with or overwritten by background writer routing.
- `WriterRouter` performs bounded retries (zero sleep) on retryable failures
  (malformed JSON / validation error, timeout, simulated 429 rate limit) against the
  EXACT SAME configured writer & model — NEVER silently substituting another paid model
  and NEVER dropping input messages on failure.
- Cost tracking marks every offline estimate honestly as `CostSource.SIMULATED_ESTIMATE`
  or `CostSource.ZERO_LOCAL` (never `REPORTED_USAGE`).
"""
from __future__ import annotations

import copy
import json
import math
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from app.companion.memory_v3.contracts import (
    AmbiguityState,
    CostSource,
    MemoryKind,
    MemoryRecord,
    MemoryV3Error,
    Provenance,
    Scope,
    ScopeError,
    Sensitivity,
    UnsupportedFeatureError,
    ProviderUnavailableError,
    ValidationFailureError,
    WriterAdapter,
    WriterOp,
    WriterOpType,
    WriterResult,
    WriterTask,
)
from app.companion.memory_v3.memory_store import ensure_utc, require_scope

SCHEMA_VERSION = "1.0"
ALL_WRITER_TASKS: tuple[WriterTask, ...] = tuple(WriterTask)


# ---------------------------------------------------------------------------
# Errors & Cost Models
# ---------------------------------------------------------------------------


class WriterTimeoutError(MemoryV3Error):
    """Simulated or live timeout during a writer call."""


class WriterRateLimitError(MemoryV3Error):
    """Simulated or live HTTP 429 rate-limit error during a writer call."""

    def __init__(self, message: str = "Simulated 429 rate limit", *, status_code: int = 429) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class ModelCostRates:
    """Optional unverified simulated INR rates per 1M tokens for offline budget modeling."""

    input_inr_per_1m: float = 0.0
    output_inr_per_1m: float = 0.0
    embedding_inr_per_1m: float = 0.0
    rates_verified: bool = False

    def estimate_inr(self, input_tokens: int, output_tokens: int, embedding_tokens: int) -> tuple[float, CostSource]:
        if (
            self.input_inr_per_1m == 0.0
            and self.output_inr_per_1m == 0.0
            and self.embedding_inr_per_1m == 0.0
        ):
            return 0.0, CostSource.ZERO_LOCAL
        cost = (
            (max(0, input_tokens) * self.input_inr_per_1m)
            + (max(0, output_tokens) * self.output_inr_per_1m)
            + (max(0, embedding_tokens) * self.embedding_inr_per_1m)
        ) / 1_000_000.0
        # Offline build NEVER claims mock/unconfirmed rates are verified live usage.
        return round(cost, 8), CostSource.SIMULATED_ESTIMATE


@dataclass
class WriterUsageStats:
    input_tokens: int = 0
    output_tokens: int = 0
    embedding_tokens: int = 0
    model_calls: int = 0
    retries: int = 0
    estimated_inr: float = 0.0
    cost_source: CostSource = CostSource.ZERO_LOCAL

    def add(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        embedding_tokens: int = 0,
        model_calls: int = 0,
        retries: int = 0,
        estimated_inr: float = 0.0,
        cost_source: CostSource = CostSource.ZERO_LOCAL,
    ) -> None:
        self.input_tokens += max(0, int(input_tokens))
        self.output_tokens += max(0, int(output_tokens))
        self.embedding_tokens += max(0, int(embedding_tokens))
        self.model_calls += max(0, int(model_calls))
        self.retries += max(0, int(retries))
        self.estimated_inr = round(self.estimated_inr + float(estimated_inr), 8)
        if cost_source == CostSource.SIMULATED_ESTIMATE:
            self.cost_source = CostSource.SIMULATED_ESTIMATE

    def snapshot(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "embedding_tokens": self.embedding_tokens,
            "model_calls": self.model_calls,
            "retries": self.retries,
            "estimated_inr": self.estimated_inr,
            "cost_source": self.cost_source.value,
        }


# ---------------------------------------------------------------------------
# Strict Payload Validator
# ---------------------------------------------------------------------------


def _parse_scope_dict(raw_scope: Any, trusted: Scope, context: str) -> None:
    if not isinstance(raw_scope, dict):
        raise ValidationFailureError(f"{context}: scope must be an object, got {type(raw_scope).__name__}")
    required_fields = ("tenant_id", "user_id", "profile_id", "agent_id", "namespace")
    for key in required_fields:
        val = raw_scope.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValidationFailureError(f"{context}: scope field {key!r} missing or empty")
    try:
        parsed = Scope(
            tenant_id=raw_scope["tenant_id"],
            user_id=raw_scope["user_id"],
            profile_id=raw_scope["profile_id"],
            agent_id=raw_scope["agent_id"],
            conversation_id=raw_scope.get("conversation_id"),
            namespace=raw_scope["namespace"],
        )
        trusted.assert_matches(parsed)
    except ScopeError as exc:
        raise ValidationFailureError(f"{context}: conflicting scope: {exc}") from exc
    if (
        trusted.conversation_id is not None
        and parsed.conversation_id is not None
        and trusted.conversation_id != parsed.conversation_id
    ):
        raise ValidationFailureError(
            f"{context}: conflicting conversation_id {parsed.conversation_id!r} != {trusted.conversation_id!r}"
        )


def _parse_enum(enum_cls: type, raw: Any, field_name: str, idx: int) -> Any:
    if isinstance(raw, enum_cls):
        return raw
    if not isinstance(raw, str):
        raise ValidationFailureError(f"op[{idx}].{field_name} must be a string, got {type(raw).__name__}")
    try:
        return enum_cls(raw)
    except ValueError as exc:
        allowed = [e.value for e in enum_cls]
        raise ValidationFailureError(
            f"op[{idx}].{field_name} invalid value {raw!r}; allowed={allowed}"
        ) from exc


def _parse_optional_dt(raw: Any, field_name: str, idx: int) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return ensure_utc(raw)
    if not isinstance(raw, str) or not raw.strip():
        raise ValidationFailureError(f"op[{idx}].{field_name} must be an ISO-8601 string or null")
    try:
        return ensure_utc(datetime.fromisoformat(raw.replace("Z", "+00:00")))
    except ValueError as exc:
        raise ValidationFailureError(f"op[{idx}].{field_name} invalid ISO-8601 datetime: {raw!r}") from exc


def _parse_optional_str(raw: Any, field_name: str, idx: int) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ValidationFailureError(f"op[{idx}].{field_name} must be a non-empty string or null")
    return raw.strip()


def validate_writer_payload(
    raw_json_or_str: str | dict[str, Any],
    *,
    scope: Scope,
    writer_name: str,
    model_id: str,
    task: WriterTask,
    valid_message_ids: set[str] | frozenset[str] | None = None,
    expected_schema_version: str = SCHEMA_VERSION,
) -> tuple[WriterOp, ...]:
    """Strictly validate writer output JSON, schema, scope, and evidence IDs.

    Raises `ValidationFailureError` on malformed JSON, missing fields, unknown enums,
    missing/unverified `source_message_id`, conflicting scope, or premature
    `CLARIFICATION_ASKED` status.
    """
    require_scope(scope)
    if isinstance(raw_json_or_str, str):
        stripped = raw_json_or_str.strip()
        if not stripped:
            raise ValidationFailureError("Writer payload is empty string")
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValidationFailureError(f"Malformed JSON from writer {writer_name}/{model_id}: {exc}") from exc
    elif isinstance(raw_json_or_str, dict):
        payload = raw_json_or_str
    else:
        raise ValidationFailureError(
            f"Writer payload must be JSON str or dict, got {type(raw_json_or_str).__name__}"
        )

    if not isinstance(payload, dict):
        raise ValidationFailureError("Writer payload root must be a JSON object")

    schema_version = payload.get("schema_version")
    if not isinstance(schema_version, str) or schema_version != expected_schema_version:
        raise ValidationFailureError(
            f"Invalid or missing schema_version: expected {expected_schema_version!r}, got {schema_version!r}"
        )

    if "scope" in payload and payload["scope"] is not None:
        _parse_scope_dict(payload["scope"], scope, "payload")

    if "task" in payload and payload["task"] is not None:
        if payload["task"] != task.value:
            raise ValidationFailureError(
                f"Writer payload task mismatch: expected {task.value!r}, got {payload['task']!r}"
            )

    if "ops" not in payload or not isinstance(payload["ops"], list):
        raise ValidationFailureError("Writer payload must include an 'ops' list")

    validated_msg_ids = {str(m).strip() for m in valid_message_ids} if valid_message_ids is not None else None
    ops: list[WriterOp] = []

    for idx, item in enumerate(payload["ops"]):
        if not isinstance(item, dict):
            raise ValidationFailureError(f"op[{idx}] must be an object, got {type(item).__name__}")
        if "scope" in item and item["scope"] is not None:
            _parse_scope_dict(item["scope"], scope, f"op[{idx}]")

        for req_key in (
            "op",
            "kind",
            "value",
            "source_message_id",
            "original_language",
            "provenance",
            "sensitivity",
            "ambiguity",
        ):
            if req_key not in item:
                raise ValidationFailureError(f"op[{idx}] missing required field {req_key!r}")

        op_type: WriterOpType = _parse_enum(WriterOpType, item["op"], "op", idx)
        kind: MemoryKind = _parse_enum(MemoryKind, item["kind"], "kind", idx)
        provenance: Provenance = _parse_enum(Provenance, item["provenance"], "provenance", idx)
        sensitivity: Sensitivity = _parse_enum(Sensitivity, item["sensitivity"], "sensitivity", idx)
        ambiguity: AmbiguityState = _parse_enum(AmbiguityState, item["ambiguity"], "ambiguity", idx)

        if ambiguity == AmbiguityState.CLARIFICATION_ASKED:
            raise ValidationFailureError(
                f"op[{idx}].ambiguity cannot be 'clarification_asked' (delivery ack required)"
            )

        value = item["value"]
        if not isinstance(value, str):
            raise ValidationFailureError(f"op[{idx}].value must be a string")
        if op_type not in (WriterOpType.NOOP, WriterOpType.DELETE, WriterOpType.EXPIRE) and not value.strip():
            raise ValidationFailureError(f"op[{idx}].value must be non-empty for op {op_type.value!r}")

        src_id = item["source_message_id"]
        if not isinstance(src_id, str) or not src_id.strip():
            raise ValidationFailureError(f"op[{idx}].source_message_id must be a non-empty string")
        src_id = src_id.strip()
        if validated_msg_ids is not None and src_id not in validated_msg_ids:
            raise ValidationFailureError(
                f"op[{idx}].source_message_id {src_id!r} not found in valid batch message IDs"
            )

        orig_lang = item["original_language"]
        if not isinstance(orig_lang, str) or not orig_lang.strip():
            raise ValidationFailureError(f"op[{idx}].original_language must be a non-empty string")

        raw_imp = item.get("importance", 0.5)
        if isinstance(raw_imp, bool) or not isinstance(raw_imp, (int, float)):
            raise ValidationFailureError(f"op[{idx}].importance must be a number in [0.0, 1.0]")
        imp = float(raw_imp)
        if not math.isfinite(imp) or imp < 0.0 or imp > 1.0:
            raise ValidationFailureError(f"op[{idx}].importance out of range [0.0, 1.0]: {imp!r}")

        reason = item.get("reason", "")
        if not isinstance(reason, str):
            raise ValidationFailureError(f"op[{idx}].reason must be a string")

        ops.append(
            WriterOp(
                op=op_type,
                kind=kind,
                value=value,
                source_message_id=src_id,
                original_language=orig_lang.strip(),
                subject=_parse_optional_str(item.get("subject"), "subject", idx),
                entity_id=_parse_optional_str(item.get("entity_id"), "entity_id", idx),
                relationship=_parse_optional_str(item.get("relationship"), "relationship", idx),
                slot=_parse_optional_str(item.get("slot"), "slot", idx),
                target_record_id=_parse_optional_str(item.get("target_record_id"), "target_record_id", idx),
                effective_at=_parse_optional_dt(item.get("effective_at"), "effective_at", idx),
                expires_at=_parse_optional_dt(item.get("expires_at"), "expires_at", idx),
                ambiguity=ambiguity,
                provenance=provenance,
                sensitivity=sensitivity,
                importance=imp,
                evidence_ref=_parse_optional_str(item.get("evidence_ref"), "evidence_ref", idx),
                reason=reason,
            )
        )

    return tuple(ops)


# ---------------------------------------------------------------------------
# Offline Fake / Recorded Response Spec
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RecordedWriterResponse:
    """Scripted offline response with optional token usage and simulated latency."""

    payload: str | dict[str, Any]
    input_tokens: int = 0
    output_tokens: int = 0
    embedding_tokens: int = 0
    latency_ms: float = 0.0


ResponseFn = Callable[
    [Scope, WriterTask, list[dict[str, Any]], list[MemoryRecord] | None],
    RecordedWriterResponse | str | dict[str, Any],
]


class _BaseOfflineWriterAdapter:
    """Shared offline writer harness guaranteeing zero network calls and strict validation."""

    writer_name: str
    default_model_id: str

    def __init__(
        self,
        *,
        model_id: str | None = None,
        responses: list[RecordedWriterResponse | str | dict[str, Any] | Exception] | None = None,
        response_fn: ResponseFn | None = None,
        allowed_tasks: set[WriterTask] | frozenset[WriterTask] | None = None,
        cost_rates: ModelCostRates | None = None,
        live_mode: bool = False,
    ) -> None:
        if live_mode:
            raise ProviderUnavailableError(
                f"Live calls for writer {self.writer_name!r} are disabled in offline build (₹0 spend)."
            )
        if model_id is not None and (not isinstance(model_id, str) or not model_id.strip()):
            raise ValueError("model_id must be a non-empty string")
        self.model_id: str = (model_id or self.default_model_id).strip()
        self._responses: list[RecordedWriterResponse | str | dict[str, Any] | Exception] = list(
            responses or []
        )
        self._response_fn: ResponseFn | None = response_fn
        self.allowed_tasks: frozenset[WriterTask] = (
            frozenset(allowed_tasks) if allowed_tasks is not None else frozenset(ALL_WRITER_TASKS)
        )
        self.cost_rates: ModelCostRates = cost_rates or ModelCostRates()
        self.usage = WriterUsageStats()
        self.call_log: list[dict[str, Any]] = []
        self._lock = threading.RLock()

    def queue_response(self, response: RecordedWriterResponse | str | dict[str, Any] | Exception) -> None:
        with self._lock:
            self._responses.append(response)

    def _next_raw(
        self,
        scope: Scope,
        task: WriterTask,
        messages: list[dict[str, Any]],
        existing_records: list[MemoryRecord] | None,
    ) -> RecordedWriterResponse:
        with self._lock:
            if self._responses:
                item = self._responses.pop(0)
                if isinstance(item, Exception):
                    raise item
                if isinstance(item, RecordedWriterResponse):
                    return item
                return RecordedWriterResponse(payload=item)
        if self._response_fn is not None:
            out = self._response_fn(scope, task, messages, existing_records)
            if isinstance(out, Exception):
                raise out
            if isinstance(out, RecordedWriterResponse):
                return out
            return RecordedWriterResponse(payload=out)
        # Default empty valid schema response (never invents fake memories!).
        return RecordedWriterResponse(
            payload={
                "schema_version": SCHEMA_VERSION,
                "scope": scope.to_safe_dict(),
                "task": task.value,
                "ops": [],
            },
            input_tokens=0,
            output_tokens=0,
            embedding_tokens=0,
            latency_ms=0.0,
        )

    async def run(
        self,
        scope: Scope,
        task: WriterTask,
        messages: list[dict[str, Any]],
        *,
        existing_records: list[MemoryRecord] | None = None,
        now: datetime | None = None,
    ) -> WriterResult:
        require_scope(scope)
        if not isinstance(task, WriterTask):
            raise UnsupportedFeatureError(f"Unsupported task type: {task!r}")
        if task not in self.allowed_tasks:
            raise UnsupportedFeatureError(
                f"Writer {self.writer_name!r} ({self.model_id}) does not support task {task.value!r}"
            )

        valid_msg_ids: set[str] | None = None
        if messages:
            extracted_ids = {
                str(m["message_id"]).strip()
                for m in messages
                if isinstance(m, dict) and isinstance(m.get("message_id"), str) and m["message_id"].strip()
            }
            if extracted_ids:
                valid_msg_ids = extracted_ids

        # Record call start metadata WITHOUT raw private message content.
        try:
            raw_resp = self._next_raw(scope, task, messages, existing_records)
        except Exception as exc:
            est_inr, cost_source = self.cost_rates.estimate_inr(0, 0, 0)
            with self._lock:
                self.usage.add(model_calls=1, estimated_inr=est_inr, cost_source=cost_source)
                self.call_log.append(
                    {
                        "writer_name": self.writer_name,
                        "model_id": self.model_id,
                        "task": task.value,
                        "scope": scope.to_safe_dict(),
                        "status": "error",
                        "error_type": type(exc).__name__,
                        "message_count": len(messages),
                    }
                )
            raise

        est_inr, cost_source = self.cost_rates.estimate_inr(
            raw_resp.input_tokens,
            raw_resp.output_tokens,
            raw_resp.embedding_tokens,
        )
        with self._lock:
            self.usage.add(
                input_tokens=raw_resp.input_tokens,
                output_tokens=raw_resp.output_tokens,
                embedding_tokens=raw_resp.embedding_tokens,
                model_calls=1,
                estimated_inr=est_inr,
                cost_source=cost_source,
            )

        try:
            ops = validate_writer_payload(
                raw_resp.payload,
                scope=scope,
                writer_name=self.writer_name,
                model_id=self.model_id,
                task=task,
                valid_message_ids=valid_msg_ids,
            )
        except ValidationFailureError:
            with self._lock:
                self.call_log.append(
                    {
                        "writer_name": self.writer_name,
                        "model_id": self.model_id,
                        "task": task.value,
                        "scope": scope.to_safe_dict(),
                        "status": "validation_failed",
                        "message_count": len(messages),
                        "input_tokens": raw_resp.input_tokens,
                        "output_tokens": raw_resp.output_tokens,
                    }
                )
            raise

        with self._lock:
            self.call_log.append(
                {
                    "writer_name": self.writer_name,
                    "model_id": self.model_id,
                    "task": task.value,
                    "scope": scope.to_safe_dict(),
                    "status": "ok",
                    "ops_count": len(ops),
                    "message_count": len(messages),
                    "input_tokens": raw_resp.input_tokens,
                    "output_tokens": raw_resp.output_tokens,
                    "embedding_tokens": raw_resp.embedding_tokens,
                    "estimated_inr": est_inr,
                    "cost_source": cost_source.value,
                }
            )

        return WriterResult(
            schema_version=SCHEMA_VERSION,
            writer_name=self.writer_name,
            model_id=self.model_id,
            task=task,
            ops=ops,
            input_tokens=raw_resp.input_tokens,
            output_tokens=raw_resp.output_tokens,
            embedding_tokens=raw_resp.embedding_tokens,
            estimated_inr=est_inr,
            cost_source=cost_source,
            latency_ms=raw_resp.latency_ms,
            retries=0,
        )


# ---------------------------------------------------------------------------
# Four Separate Writer Adapter Implementations
# ---------------------------------------------------------------------------


class GeminiWriterAdapter(_BaseOfflineWriterAdapter):
    """Offline writer adapter for Gemini (kept strictly separate from reply provider slot)."""

    writer_name = "gemini"
    default_model_id = "gemini-2.5-flash-offline-unverified"


class QwenFlashWriterAdapter(_BaseOfflineWriterAdapter):
    """Offline writer adapter for Qwen Flash (unverified live API)."""

    writer_name = "qwen_flash"
    default_model_id = "qwen-flash-offline-unverified"


class QwenPlusWriterAdapter(_BaseOfflineWriterAdapter):
    """Offline writer adapter for Qwen Plus (unverified live API)."""

    writer_name = "qwen_plus"
    default_model_id = "qwen-plus-offline-unverified"


class DeepSeekFlashWriterAdapter(_BaseOfflineWriterAdapter):
    """Offline writer adapter for DeepSeek Flash (unverified live API)."""

    writer_name = "deepseek_flash"
    default_model_id = "deepseek-flash-offline-unverified"


# ---------------------------------------------------------------------------
# Per-Task Writer Router (NO silent model substitution, NO data drop)
# ---------------------------------------------------------------------------

_RETRYABLE_ERRORS = (ValidationFailureError, WriterTimeoutError, WriterRateLimitError)


class WriterRouter:
    """Routes each `WriterTask` to its explicitly configured writer adapter.

    Guarantees:
    - Exact writer & model_id per task (configurable).
    - Reply provider (Gemini) is tracked in a separate immutable reference slot.
    - Bounded zero-sleep retries on retryable errors (`ValidationFailureError`,
      `WriterTimeoutError`, `WriterRateLimitError`) against the SAME writer only.
    - Non-retryable errors (`UnsupportedFeatureError`, `ProviderUnavailableError`,
      `ScopeError`) fail immediately with ZERO retries and ZERO model substitution.
    - Input `messages` are never mutated or dropped on failure; failed batch metadata
      (message IDs only, no raw private content) is retained for safe replay.
    """

    def __init__(
        self,
        routes: dict[WriterTask, WriterAdapter],
        *,
        reply_provider_name: str = "gemini",
        reply_provider_model_id: str = "gemini-reply-separate",
        max_retries: int = 2,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        self.routes: dict[WriterTask, WriterAdapter] = dict(routes)
        self.reply_provider_name: str = reply_provider_name
        self.reply_provider_model_id: str = reply_provider_model_id
        self.max_retries: int = max_retries
        self.usage_by_writer: dict[str, WriterUsageStats] = {}
        self.usage_by_task: dict[str, WriterUsageStats] = {}
        self.attempt_log: list[dict[str, Any]] = []
        self.failed_batches: list[dict[str, Any]] = []
        self._lock = threading.RLock()

    def set_route(self, task: WriterTask, adapter: WriterAdapter) -> None:
        with self._lock:
            self.routes[task] = adapter

    def reply_provider_info(self) -> dict[str, Any]:
        return {
            "provider_name": self.reply_provider_name,
            "model_id": self.reply_provider_model_id,
            "separate_from_writer_routes": True,
        }

    def total_usage(self) -> dict[str, Any]:
        total = WriterUsageStats()
        with self._lock:
            for stats in self.usage_by_writer.values():
                total.add(
                    input_tokens=stats.input_tokens,
                    output_tokens=stats.output_tokens,
                    embedding_tokens=stats.embedding_tokens,
                    model_calls=stats.model_calls,
                    retries=stats.retries,
                    estimated_inr=stats.estimated_inr,
                    cost_source=stats.cost_source,
                )
        return total.snapshot()

    def _record_usage_locked(
        self,
        writer_name: str,
        task: WriterTask,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        embedding_tokens: int = 0,
        model_calls: int = 0,
        retries: int = 0,
        estimated_inr: float = 0.0,
        cost_source: CostSource = CostSource.ZERO_LOCAL,
    ) -> None:
        w_stats = self.usage_by_writer.setdefault(writer_name, WriterUsageStats())
        w_stats.add(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            embedding_tokens=embedding_tokens,
            model_calls=model_calls,
            retries=retries,
            estimated_inr=estimated_inr,
            cost_source=cost_source,
        )
        t_stats = self.usage_by_task.setdefault(task.value, WriterUsageStats())
        t_stats.add(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            embedding_tokens=embedding_tokens,
            model_calls=model_calls,
            retries=retries,
            estimated_inr=estimated_inr,
            cost_source=cost_source,
        )

    async def run(
        self,
        scope: Scope,
        task: WriterTask,
        messages: list[dict[str, Any]],
        *,
        existing_records: list[MemoryRecord] | None = None,
        now: datetime | None = None,
        raise_on_failure: bool = False,
    ) -> WriterResult:
        require_scope(scope)
        with self._lock:
            adapter = self.routes.get(task)
        if adapter is None:
            err = ProviderUnavailableError(f"No writer route configured for task {task.value!r}")
            if raise_on_failure:
                raise err
            return WriterResult(
                schema_version=SCHEMA_VERSION,
                writer_name="unconfigured",
                model_id="none",
                task=task,
                ops=(),
                raw_error=f"{type(err).__name__}: {err}",
            )

        # Preserve caller's messages list without mutation or drop.
        safe_messages = copy.deepcopy(messages)
        msg_ids = [
            str(m.get("message_id"))
            for m in safe_messages
            if isinstance(m, dict) and m.get("message_id")
        ]

        retries_used = 0
        last_exc: Exception | None = None
        max_attempts = 1 + self.max_retries

        for attempt_idx in range(max_attempts):
            try:
                res = await adapter.run(
                    scope,
                    task,
                    copy.deepcopy(safe_messages),
                    existing_records=existing_records,
                    now=now,
                )
                if res.raw_error:
                    raise ValidationFailureError(res.raw_error)

                with self._lock:
                    self._record_usage_locked(
                        adapter.writer_name,
                        task,
                        input_tokens=res.input_tokens,
                        output_tokens=res.output_tokens,
                        embedding_tokens=res.embedding_tokens,
                        model_calls=1,
                        retries=0,
                        estimated_inr=res.estimated_inr,
                        cost_source=res.cost_source,
                    )
                    self.attempt_log.append(
                        {
                            "task": task.value,
                            "writer_name": adapter.writer_name,
                            "model_id": adapter.model_id,
                            "attempt": attempt_idx + 1,
                            "status": "ok",
                            "ops_count": len(res.ops),
                        }
                    )

                return WriterResult(
                    schema_version=res.schema_version,
                    writer_name=res.writer_name,
                    model_id=res.model_id,
                    task=res.task,
                    ops=res.ops,
                    input_tokens=res.input_tokens,
                    output_tokens=res.output_tokens,
                    embedding_tokens=res.embedding_tokens,
                    estimated_inr=res.estimated_inr,
                    cost_source=res.cost_source,
                    latency_ms=res.latency_ms,
                    retries=retries_used,
                )

            except _RETRYABLE_ERRORS as exc:
                last_exc = exc
                is_last = attempt_idx >= self.max_retries
                with self._lock:
                    self._record_usage_locked(
                        adapter.writer_name,
                        task,
                        model_calls=1,
                        retries=(0 if is_last else 1),
                    )
                    self.attempt_log.append(
                        {
                            "task": task.value,
                            "writer_name": adapter.writer_name,
                            "model_id": adapter.model_id,
                            "attempt": attempt_idx + 1,
                            "status": "retry" if not is_last else "failed",
                            "error_type": type(exc).__name__,
                        }
                    )
                if not is_last:
                    retries_used += 1
                    continue
                break

            except Exception as exc:
                # Non-retryable error (e.g., UnsupportedFeatureError, ProviderUnavailableError, ScopeError)
                # FAIL LOUD with ZERO silent substitution to another paid model.
                last_exc = exc
                with self._lock:
                    self._record_usage_locked(adapter.writer_name, task, model_calls=1)
                    self.attempt_log.append(
                        {
                            "task": task.value,
                            "writer_name": adapter.writer_name,
                            "model_id": adapter.model_id,
                            "attempt": attempt_idx + 1,
                            "status": "failed_non_retryable",
                            "error_type": type(exc).__name__,
                        }
                    )
                break

        assert last_exc is not None
        with self._lock:
            self.failed_batches.append(
                {
                    "task": task.value,
                    "scope": scope.to_safe_dict(),
                    "writer_name": adapter.writer_name,
                    "model_id": adapter.model_id,
                    "message_ids": msg_ids,
                    "message_count": len(safe_messages),
                    "retries": retries_used,
                    "error_type": type(last_exc).__name__,
                }
            )
        if raise_on_failure:
            raise last_exc
        return WriterResult(
            schema_version=SCHEMA_VERSION,
            writer_name=adapter.writer_name,
            model_id=adapter.model_id,
            task=task,
            ops=(),
            retries=retries_used,
            raw_error=f"{type(last_exc).__name__}: {last_exc}",
        )


# ---------------------------------------------------------------------------
# Compatibility Matrix
# ---------------------------------------------------------------------------


WRITER_COMPATIBILITY_MATRIX: dict[str, dict[str, Any]] = {
    "gemini": {
        "implementation_status": "implemented_offline",
        "verification_status": "mocked_contract",
        "live_api_verification": "unverified_live",
        "pricing_status": "unverified_live",
        "quality_benchmark_status": "not_evaluated_offline_mock_only",
        "default_model_id": GeminiWriterAdapter.default_model_id,
        "supported_tasks": [t.value for t in ALL_WRITER_TASKS],
        "reply_provider_separation": "separate_slot_enforced",
        "live_unverified_items": [
            "Live Gemini structured JSON adherence on real Tamil/Tanglish chats",
            "Verified current INR per-token pricing and quota limits",
            "Real timeout/429 retry behavior under production load",
        ],
    },
    "qwen_flash": {
        "implementation_status": "implemented_offline",
        "verification_status": "mocked_contract",
        "live_api_verification": "unverified_live",
        "pricing_status": "unverified_live",
        "quality_benchmark_status": "not_evaluated_offline_mock_only",
        "default_model_id": QwenFlashWriterAdapter.default_model_id,
        "supported_tasks": [t.value for t in ALL_WRITER_TASKS],
        "reply_provider_separation": "distinct_from_gemini_reply_provider",
        "live_unverified_items": [
            "Exact live DashScope/Alibaba endpoint & model ID availability",
            "Structured JSON mode and Tamil/Tanglish extraction accuracy",
            "Verified INR pricing, latency, and rate-limit headers",
        ],
    },
    "qwen_plus": {
        "implementation_status": "implemented_offline",
        "verification_status": "mocked_contract",
        "live_api_verification": "unverified_live",
        "pricing_status": "unverified_live",
        "quality_benchmark_status": "not_evaluated_offline_mock_only",
        "default_model_id": QwenPlusWriterAdapter.default_model_id,
        "supported_tasks": [t.value for t in ALL_WRITER_TASKS],
        "reply_provider_separation": "distinct_from_gemini_reply_provider",
        "live_unverified_items": [
            "Exact live DashScope/Alibaba endpoint & model ID availability",
            "Structured JSON mode and consolidation/correction quality",
            "Verified INR pricing, latency, and rate-limit headers",
        ],
    },
    "deepseek_flash": {
        "implementation_status": "implemented_offline",
        "verification_status": "mocked_contract",
        "live_api_verification": "unverified_live",
        "pricing_status": "unverified_live",
        "quality_benchmark_status": "not_evaluated_offline_mock_only",
        "default_model_id": DeepSeekFlashWriterAdapter.default_model_id,
        "supported_tasks": [t.value for t in ALL_WRITER_TASKS],
        "reply_provider_separation": "distinct_from_gemini_reply_provider",
        "live_unverified_items": [
            "Exact live DeepSeek model ID availability and regional access",
            "Structured JSON mode and Tamil/Tanglish accuracy",
            "Verified INR pricing, latency, and 429 behavior",
        ],
    },
}
