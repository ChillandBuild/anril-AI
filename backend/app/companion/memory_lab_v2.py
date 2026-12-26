"""Release B Memory Lab v2: metadata-only diagnostics, blind batch reviews, and billing dedup.

Implements Phase 6 & Decisions 06, 09, 11, 17, 18:
- Strictly metadata-only records; never stores plaintext API keys or raw conversational text
  in failure reasons, fallback reasons, routes, funding sources, or blind review payloads.
- Explicit source labelling: playground, connected_api, saved_eval, demo, staging_replay.
  Distinct sources are never silently merged into one score or cost total.
- Nine canonical diagnostic stages with independent verdicts:
  pass, fail, not_recorded, not_evaluated, inconclusive.
  Native engine stage names are always preserved.
  A completed operation NEVER implies final_answer == "pass".
- Exact-once cost/billing reference attribution grouped by billing_operation_id.
  Internal reference attribution ONLY — NOT customer billing or invoices (Release C).
- Postgres (local SQLite in tests) blind batch review store (default :memory:) with ZERO per-chat evaluator calls,
  masked blind_id views, reviewer ownership & immutable record version checks, late and
  revoked review support, and deletion/retention cleanup tied to (tenant_id, trace_id) or
  end_user_hash.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from .memory_lab import CODES as V1_CODES

VERSION = "memory-lab-2"
ATTRIBUTION_KIND = "internal_reference_only"

DiagnosticSource = Literal["playground", "connected_api", "saved_eval", "demo", "staging_replay"]
DiagnosticEngine = Literal["mem0_oss", "ninai", "card", "card_v2"]
StageVerdictValue = Literal["pass", "fail", "not_recorded", "not_evaluated", "inconclusive"]
LedgerStatus = Literal[
    "settled",
    "reserved",
    "unresolved",
    "released_unbilled",
    "blocked",
    "not_recorded",
]
DiagnosticStageName = Literal[
    "write_eligibility",
    "extraction",
    "validation",
    "storage",
    "retrieval",
    "prompt_inclusion",
    "interpretation",
    "final_answer",
    "language",
]
ReviewStatus = Literal["active", "late", "revoked"]
FailureCategory = Literal[
    "conversation_understanding",
    "memory_writing",
    "validation",
    "storage",
    "retrieval",
    "context_assembly",
    "reply_generation",
    "provider_transport",
    "spending_protection",
]
QueueStatus = Literal[
    "inline",
    "queued",
    "deferred",
    "dropped",
    "completed",
    "failed",
    "not_recorded",
]

FAILURE_CATEGORIES: tuple[FailureCategory, ...] = (
    "conversation_understanding",
    "memory_writing",
    "validation",
    "storage",
    "retrieval",
    "context_assembly",
    "reply_generation",
    "provider_transport",
    "spending_protection",
)
QUEUE_STATUSES: tuple[QueueStatus, ...] = (
    "inline",
    "queued",
    "deferred",
    "dropped",
    "completed",
    "failed",
    "not_recorded",
)

_SPENDING_REASON_CODES: frozenset[str] = frozenset(
    {"budget_blocked", "spend_blocked", "spend_refused", "ledger_unresolved"}
)
_TRANSPORT_REASON_CODES: frozenset[str] = frozenset(
    {
        "provider_unavailable",
        "provider_error",
        "route_unavailable",
        "credential_unavailable",
        "embedding_unavailable",
        "rate_limited",
        "timeout",
        "writer_rate_limited",
        "model_mismatch",
        "wrong_model_returned",
        "fallback_used",
        "output_truncated",
        "truncated_output",
    }
)
_CONTEXT_REASON_CODES: frozenset[str] = frozenset(
    {"prompt_omitted_memory", "context_assembly_failed", "no_context"}
)
_UNDERSTANDING_REASON_CODES: frozenset[str] = frozenset(
    {
        "eligibility_blocked",
        "eligibility_skipped",
        "deletion_request",
        "empty",
        "filler",
        "symbols_only",
        "unsafe_or_oversized",
    }
)
_STAGE_TO_FAILURE_CATEGORY: dict[DiagnosticStageName, FailureCategory] = {
    "write_eligibility": "conversation_understanding",
    "extraction": "memory_writing",
    "validation": "validation",
    "storage": "storage",
    "retrieval": "retrieval",
    "prompt_inclusion": "context_assembly",
    "interpretation": "reply_generation",
    "final_answer": "reply_generation",
    "language": "reply_generation",
}
_METADATA_ALLOWED_KEYS: frozenset[str] = frozenset(
    {
        "requested_engine",
        "preset_id",
        "writer_mode",
        "extraction_timing",
        "memory_outcomes",
        "retrieved_evidence_count",
        "retrieved_evidence_ids",
        "fallback_attempts",
        "queue_status",
        "reserved_cost_usd_reference",
        "credential_owner",
    }
)
_MEMORY_OUTCOME_KEYS: tuple[str, ...] = ("add", "update", "delete", "noop")

DIAGNOSTIC_SOURCES: tuple[DiagnosticSource, ...] = (
    "playground",
    "connected_api",
    "saved_eval",
    "demo",
    "staging_replay",
)
DIAGNOSTIC_ENGINES: tuple[DiagnosticEngine, ...] = ("mem0_oss", "ninai", "card", "card_v2")
STAGE_VERDICT_VALUES: tuple[StageVerdictValue, ...] = (
    "pass",
    "fail",
    "not_recorded",
    "not_evaluated",
    "inconclusive",
)
LEDGER_STATUSES: tuple[LedgerStatus, ...] = (
    "settled",
    "reserved",
    "unresolved",
    "released_unbilled",
    "blocked",
    "not_recorded",
)
DIAGNOSTIC_STAGES: tuple[DiagnosticStageName, ...] = (
    "write_eligibility",
    "extraction",
    "validation",
    "storage",
    "retrieval",
    "prompt_inclusion",
    "interpretation",
    "final_answer",
    "language",
)

# Priority order when deduplicating repeated records sharing a billing_operation_id.
_LEDGER_STATUS_PRIORITY: dict[str, int] = {
    "settled": 5,
    "blocked": 4,
    "released_unbilled": 4,
    "unresolved": 3,
    "reserved": 2,
    "not_recorded": 1,
}

# Fixed reason codes only — never raw conversational text, exceptions, or secrets.
RELEASE_B_REASON_CODES: frozenset[str] = frozenset(
    {
        "wrong_answer",
        "missing_memory",
        "rejected_proposal",
        "stale_retrieval",
        "provider_unavailable",
        "model_mismatch",
        "wrong_language",
        "prompt_omitted_memory",
        "misinterpreted_memory",
        "eligibility_blocked",
        "extraction_empty",
        "validation_rejected",
        "conflict_stale",
        "storage_unavailable",
        "retrieval_empty",
        "retrieval_stale",
        "budget_blocked",
        "spend_blocked",
        "ledger_unresolved",
        "fallback_used",
        "route_unavailable",
        "credential_unavailable",
        "embedding_unavailable",
        "rate_limited",
        "timeout",
        "output_truncated",
        "secret_redacted",
        "blind_review_revoked",
        "late_review",
        "not_recorded",
        "inconclusive_evidence",
        "manual_override",
        "provider_error",
    }
)
FAILURE_REASON_CODES: frozenset[str] = V1_CODES | RELEASE_B_REASON_CODES

ALLOWED_ROUTE_IDS: frozenset[str] = frozenset(
    {
        "openrouter",
        "openrouter_standard",
        "google_byok",
        "anthropic_byok",
        "direct_google",
        "direct_anthropic",
        "redacted",
        "not_recorded",
    }
)
ALLOWED_FUNDING_SOURCES: frozenset[str] = frozenset(
    {
        "anril_managed",
        "customer_byok",
        "redacted",
        "not_recorded",
    }
)

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")
_OP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_NATIVE_STAGE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CONFIG_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_REDACTED_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")

# Patterns that must never appear in metadata-only fields.
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}", re.IGNORECASE),
    re.compile(r"\bAIza[0-9A-Za-z_-]{10,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{10,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    re.compile(r"\bBearer\s+\S+", re.IGNORECASE),
    re.compile(r"\bvault://", re.IGNORECASE),
    re.compile(r"https?://\S+", re.IGNORECASE),
    re.compile(r"(api[_-]?key|secret|token|password|authorization)\s*[:=]", re.IGNORECASE),
)

_STAGE_LABELS: dict[DiagnosticStageName, str] = {
    "write_eligibility": "Write eligibility",
    "extraction": "Extraction",
    "validation": "Validation",
    "storage": "Storage",
    "retrieval": "Retrieval",
    "prompt_inclusion": "Prompt inclusion",
    "interpretation": "Interpretation",
    "final_answer": "Final answer",
    "language": "Language",
}


class MemoryLabV2Error(ValueError):
    """Base error for Release B Memory Lab v2 operations."""


class ReviewPermissionError(PermissionError):
    """Raised when a reviewer is not authorised for a tenant or batch."""


class ReviewOwnershipError(PermissionError):
    """Raised when a reviewer attempts to modify or revoke another reviewer's review."""


class ReviewVersionError(MemoryLabV2Error):
    """Raised when a review targets a mismatched immutable record version or digest."""


class ReviewNotFoundError(LookupError):
    """Raised when a blind review item or batch does not exist within tenant scope."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_iso_utc(value: str | None) -> str:
    if value is None:
        return _utc_now_iso()
    if not isinstance(value, str) or not value.strip():
        raise MemoryLabV2Error("Invalid ISO-8601 timestamp")
    raw = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise MemoryLabV2Error("Invalid ISO-8601 timestamp") from exc
    if dt.tzinfo is None:
        raise MemoryLabV2Error("Timestamp must include timezone offset")
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso_utc(value: str) -> datetime:
    normalized = _normalize_iso_utc(value)
    return datetime.fromisoformat(normalized)


def contains_secret_like_text(value: str) -> bool:
    """Return True if text appears to contain a plaintext API key, bearer token, or URI."""
    return any(pattern.search(value) for pattern in _SECRET_PATTERNS)


def _is_non_negative_int(value: Any) -> bool:
    return type(value) is int and value >= 0


def _is_non_negative_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    return value >= 0 and value == value and value != float("inf")


def redact_route_id(value: str | None) -> str:
    """Return a safe, redacted route identifier. Never returns secrets or credential refs."""
    if value is None or not str(value).strip():
        return "not_recorded"
    raw = str(value).strip()
    if contains_secret_like_text(raw):
        return "redacted"
    lowered = raw.lower()
    if lowered in ALLOWED_ROUTE_IDS:
        return lowered
    # Strip any trailing secret/id suffixes after ':' or '/' or '='
    if any(ch in raw for ch in (":", "/", "=", "?", "&", " ", "\n", "\r")):
        return "redacted"
    if _REDACTED_TOKEN_RE.fullmatch(lowered) and len(lowered) <= 32:
        return f"route:{lowered}"
    return "redacted"


def redact_funding_source(value: str | None) -> str:
    """Return a safe, redacted funding source token. Never exposes raw keys or account IDs."""
    if value is None or not str(value).strip():
        return "not_recorded"
    raw = str(value).strip()
    if contains_secret_like_text(raw):
        return "redacted"
    lowered = raw.lower()
    if lowered in ALLOWED_FUNDING_SOURCES:
        return lowered
    if "byok" in lowered:
        return "customer_byok"
    if "anril" in lowered or "managed" in lowered:
        return "anril_managed"
    return "redacted"


def _validate_reason_code(code: str | None, field_name: str = "reason_code") -> str | None:
    if code is None:
        return None
    if not isinstance(code, str) or contains_secret_like_text(code):
        raise MemoryLabV2Error(f"Unsafe or invalid {field_name}")
    if code not in FAILURE_REASON_CODES:
        raise MemoryLabV2Error(
            f"Unsupported {field_name}: only fixed metadata-only reason codes are allowed"
        )
    return code


def _validate_model_id(model: str | None, field_name: str) -> str | None:
    if model is None:
        return None
    if not isinstance(model, str) or contains_secret_like_text(model) or not _MODEL_RE.fullmatch(model):
        raise MemoryLabV2Error(f"Invalid {field_name}")
    return model


def _validate_id(value: str | None, field_name: str, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise MemoryLabV2Error(f"Missing required {field_name}")
        return None
    if not isinstance(value, str) or not value or contains_secret_like_text(value) or not _ID_RE.fullmatch(value):
        raise MemoryLabV2Error(f"Invalid {field_name}")
    return value


def _validate_native_stage(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or contains_secret_like_text(value) or not _NATIVE_STAGE_RE.fullmatch(value):
        raise MemoryLabV2Error("Invalid native_stage identifier")
    return value


def _validate_billing_operation_id(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or contains_secret_like_text(value) or not _OP_ID_RE.fullmatch(value):
        raise MemoryLabV2Error("Invalid billing_operation_id")
    return value


def _validate_engine(engine: str) -> DiagnosticEngine:
    if not isinstance(engine, str):
        raise MemoryLabV2Error("Invalid engine")
    # Diagnostic records are history: retired engines stay readable here, they are never selectable.
    if engine not in DIAGNOSTIC_ENGINES:
        raise MemoryLabV2Error(f"Unsupported engine {engine!r}")
    return engine  # type: ignore[return-value]


@dataclass(frozen=True)
class TokenUsage:
    input: int | None = None
    output: int | None = None
    cached: int | None = None

    def __post_init__(self) -> None:
        for name in ("input", "output", "cached"):
            val = getattr(self, name)
            if val is not None and not _is_non_negative_int(val):
                raise MemoryLabV2Error(f"Token count '{name}' must be a non-negative integer or None")

    def to_dict(self) -> dict[str, int | None]:
        return {"input": self.input, "output": self.output, "cached": self.cached}


@dataclass(frozen=True)
class StageVerdict:
    verdict: StageVerdictValue = "not_recorded"
    native_stage: str | None = None
    reason_code: str | None = None
    memory_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.verdict not in STAGE_VERDICT_VALUES:
            raise MemoryLabV2Error(f"Unsupported stage verdict: {self.verdict!r}")
        _validate_native_stage(self.native_stage)
        _validate_reason_code(self.reason_code)
        for mid in self.memory_ids:
            _validate_id(mid, "memory_id", required=True)

    def to_dict(self, *, blind: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "verdict": self.verdict,
            "reason_code": self.reason_code,
        }
        if not blind:
            payload["native_stage"] = self.native_stage
            payload["memory_ids"] = list(self.memory_ids)
        return payload


@dataclass(frozen=True)
class NativeStageEvent:
    stage: str
    verdict: StageVerdictValue
    latency_ms: int | float | None = None
    reason_code: str | None = None

    def __post_init__(self) -> None:
        _validate_native_stage(self.stage)
        if self.verdict not in STAGE_VERDICT_VALUES:
            raise MemoryLabV2Error(f"Unsupported native stage verdict: {self.verdict!r}")
        if self.latency_ms is not None and not _is_non_negative_number(self.latency_ms):
            raise MemoryLabV2Error("latency_ms must be non-negative or None")
        _validate_reason_code(self.reason_code)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "verdict": self.verdict,
            "latency_ms": self.latency_ms,
            "reason_code": self.reason_code,
        }


def _default_stage_verdicts() -> dict[DiagnosticStageName, StageVerdict]:
    return {stage: StageVerdict(verdict="not_recorded") for stage in DIAGNOSTIC_STAGES}


@dataclass(frozen=True)
class DiagnosticRecord:
    """Immutable, metadata-only Release B diagnostic record for a single turn."""

    contract_version: str
    tenant_id: str
    trace_id: str
    turn_id: str
    source: DiagnosticSource
    engine: DiagnosticEngine
    configuration_version: str | None
    record_version: int
    requested_model: str | None
    actual_model: str | None
    route_id: str
    funding_source: str
    timings_ms: dict[str, int | float | None]
    token_usage: TokenUsage
    fallback_reason: str | None
    ledger_status: LedgerStatus
    billing_operation_id: str | None
    operation_completed: bool
    stage_verdicts: dict[DiagnosticStageName, StageVerdict]
    native_stages: tuple[NativeStageEvent, ...]
    cost_usd_reference: float | None
    end_user_hash: str | None
    agent_id: str | None
    conversation_id: str | None
    message_id: str | None
    created_at: str
    attribution_kind: str = ATTRIBUTION_KIND

    def digest(self) -> str:
        """Stable SHA-256 digest of the immutable diagnostic record."""
        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_version": self.contract_version,
            "tenant_id": self.tenant_id,
            "trace_id": self.trace_id,
            "turn_id": self.turn_id,
            "source": self.source,
            "engine": self.engine,
            "configuration_version": self.configuration_version,
            "record_version": self.record_version,
            "requested_model": self.requested_model,
            "actual_model": self.actual_model,
            "route_id": self.route_id,
            "funding_source": self.funding_source,
            "timings_ms": dict(self.timings_ms),
            "token_usage": self.token_usage.to_dict(),
            "fallback_reason": self.fallback_reason,
            "ledger_status": self.ledger_status,
            "billing_operation_id": self.billing_operation_id,
            "operation_completed": self.operation_completed,
            "stage_verdicts": {k: self.stage_verdicts[k].to_dict(blind=False) for k in DIAGNOSTIC_STAGES},
            "native_stages": [s.to_dict() for s in self.native_stages],
            "cost_usd_reference": self.cost_usd_reference,
            "end_user_hash": self.end_user_hash,
            "agent_id": self.agent_id,
            "conversation_id": self.conversation_id,
            "message_id": self.message_id,
            "created_at": self.created_at,
            "attribution_kind": self.attribution_kind,
        }

    def to_blind_dict(self, *, blind_id: str, batch_id: str) -> dict[str, Any]:
        """Masked view for blind review: hides engine, model, route, funding, trace, and native stage names."""
        return {
            "contract_version": self.contract_version,
            "tenant_id": self.tenant_id,
            "batch_id": batch_id,
            "blind_id": blind_id,
            "source": self.source,
            "record_version": self.record_version,
            "record_digest": self.digest(),
            "stage_verdicts": {k: self.stage_verdicts[k].to_dict(blind=True) for k in DIAGNOSTIC_STAGES},
            "created_at": self.created_at,
        }


def build_diagnostic_record(
    *,
    tenant_id: str,
    trace_id: str,
    source: DiagnosticSource,
    engine: DiagnosticEngine,
    turn_id: str | None = None,
    configuration_version: str | None = None,
    record_version: int = 1,
    requested_model: str | None = None,
    actual_model: str | None = None,
    route_id: str | None = None,
    funding_source: str | None = None,
    timings_ms: Mapping[str, int | float | None] | None = None,
    token_usage: TokenUsage | Mapping[str, int | None] | None = None,
    fallback_reason: str | None = None,
    ledger_status: LedgerStatus = "not_recorded",
    billing_operation_id: str | None = None,
    operation_completed: bool = False,
    stage_verdicts: Mapping[str, StageVerdict | Mapping[str, Any] | StageVerdictValue] | None = None,
    native_stages: Sequence[NativeStageEvent | Mapping[str, Any]] | None = None,
    cost_usd_reference: float | None = None,
    end_user_hash: str | None = None,
    agent_id: str | None = None,
    conversation_id: str | None = None,
    message_id: str | None = None,
    created_at: str | None = None,
) -> DiagnosticRecord:
    """Build a validated, metadata-only Release B diagnostic record.

    Invariant: `operation_completed=True` and `ledger_status="settled"` NEVER set
    `final_answer` to `"pass"`. Unspecified `final_answer` defaults to `"not_evaluated"`.
    """
    tenant = _validate_id(tenant_id, "tenant_id", required=True)
    trace = _validate_id(trace_id, "trace_id", required=True)
    turn = _validate_id(turn_id or f"{trace}-t1", "turn_id", required=True)
    assert tenant is not None and trace is not None and turn is not None

    if source not in DIAGNOSTIC_SOURCES:
        raise MemoryLabV2Error(f"Unsupported diagnostic source: {source!r}")
    validated_engine = _validate_engine(engine)

    if configuration_version is not None:
        if (
            not isinstance(configuration_version, str)
            or contains_secret_like_text(configuration_version)
            or not _CONFIG_VERSION_RE.fullmatch(configuration_version)
        ):
            raise MemoryLabV2Error("Invalid configuration_version")

    if type(record_version) is not int or record_version < 1:
        raise MemoryLabV2Error("record_version must be an integer >= 1")

    req_model = _validate_model_id(requested_model, "requested_model")
    act_model = _validate_model_id(actual_model, "actual_model")
    safe_route = redact_route_id(route_id)
    safe_funding = redact_funding_source(funding_source)

    if ledger_status not in LEDGER_STATUSES:
        raise MemoryLabV2Error(f"Unsupported ledger_status: {ledger_status!r}")
    op_id = _validate_billing_operation_id(billing_operation_id)
    fb_reason = _validate_reason_code(fallback_reason, "fallback_reason")

    if type(operation_completed) is not bool:
        raise MemoryLabV2Error("operation_completed must be a boolean")

    if cost_usd_reference is not None and not _is_non_negative_number(cost_usd_reference):
        raise MemoryLabV2Error("cost_usd_reference must be a non-negative number or None")
    cost_ref = float(cost_usd_reference) if cost_usd_reference is not None else None

    clean_timings: dict[str, int | float | None] = {}
    if timings_ms is not None:
        for key, value in timings_ms.items():
            if not isinstance(key, str) or contains_secret_like_text(key) or not _NATIVE_STAGE_RE.fullmatch(key):
                raise MemoryLabV2Error(f"Invalid timing key: {key!r}")
            if value is not None and not _is_non_negative_number(value):
                raise MemoryLabV2Error(f"Timing '{key}' must be non-negative or None")
            clean_timings[key] = value

    if token_usage is None:
        usage = TokenUsage()
    elif isinstance(token_usage, TokenUsage):
        usage = token_usage
    elif isinstance(token_usage, Mapping):
        allowed_token_keys = {"input", "output", "cached"}
        if set(token_usage.keys()) - allowed_token_keys:
            raise MemoryLabV2Error("Unexpected token_usage keys")
        usage = TokenUsage(
            input=token_usage.get("input"),
            output=token_usage.get("output"),
            cached=token_usage.get("cached"),
        )
    else:
        raise MemoryLabV2Error("Invalid token_usage")

    verdicts = _default_stage_verdicts()
    # Unspecified final_answer is explicitly not_evaluated, never inferred from completion.
    verdicts["final_answer"] = StageVerdict(verdict="not_evaluated")
    if stage_verdicts is not None:
        for stage_name, raw_verdict in stage_verdicts.items():
            if stage_name not in DIAGNOSTIC_STAGES:
                raise MemoryLabV2Error(f"Unsupported canonical stage: {stage_name!r}")
            typed_stage: DiagnosticStageName = stage_name  # type: ignore[assignment]
            if isinstance(raw_verdict, StageVerdict):
                verdicts[typed_stage] = raw_verdict
            elif isinstance(raw_verdict, str):
                verdicts[typed_stage] = StageVerdict(verdict=raw_verdict)  # type: ignore[arg-type]
            elif isinstance(raw_verdict, Mapping):
                allowed_verdict_keys = {"verdict", "native_stage", "reason_code", "memory_ids"}
                if set(raw_verdict.keys()) - allowed_verdict_keys:
                    raise MemoryLabV2Error(f"Unexpected keys in stage verdict for {stage_name}")
                raw_mids = raw_verdict.get("memory_ids") or ()
                if not isinstance(raw_mids, (list, tuple)):
                    raise MemoryLabV2Error("memory_ids must be a sequence")
                verdicts[typed_stage] = StageVerdict(
                    verdict=raw_verdict.get("verdict", "not_recorded"),
                    native_stage=raw_verdict.get("native_stage"),
                    reason_code=raw_verdict.get("reason_code"),
                    memory_ids=tuple(raw_mids),
                )
            else:
                raise MemoryLabV2Error(f"Invalid stage verdict for {stage_name}")

    native_events: list[NativeStageEvent] = []
    if native_stages is not None:
        for entry in native_stages:
            if isinstance(entry, NativeStageEvent):
                native_events.append(entry)
            elif isinstance(entry, Mapping):
                allowed_native_keys = {"stage", "verdict", "latency_ms", "reason_code"}
                if set(entry.keys()) - allowed_native_keys:
                    raise MemoryLabV2Error("Unexpected keys in native_stages entry")
                native_events.append(
                    NativeStageEvent(
                        stage=entry["stage"],
                        verdict=entry["verdict"],
                        latency_ms=entry.get("latency_ms"),
                        reason_code=entry.get("reason_code"),
                    )
                )
            else:
                raise MemoryLabV2Error("Invalid native_stages entry")

    return DiagnosticRecord(
        contract_version=VERSION,
        tenant_id=tenant,
        trace_id=trace,
        turn_id=turn,
        source=source,
        engine=validated_engine,
        configuration_version=configuration_version,
        record_version=record_version,
        requested_model=req_model,
        actual_model=act_model,
        route_id=safe_route,
        funding_source=safe_funding,
        timings_ms=clean_timings,
        token_usage=usage,
        fallback_reason=fb_reason,
        ledger_status=ledger_status,
        billing_operation_id=op_id,
        operation_completed=operation_completed,
        stage_verdicts=verdicts,
        native_stages=tuple(native_events),
        cost_usd_reference=cost_ref,
        end_user_hash=_validate_id(end_user_hash, "end_user_hash"),
        agent_id=_validate_id(agent_id, "agent_id"),
        conversation_id=_validate_id(conversation_id, "conversation_id"),
        message_id=_validate_id(message_id, "message_id"),
        created_at=_normalize_iso_utc(created_at),
    )


@dataclass(frozen=True)
class DiagnosticSummary:
    """Deterministic causal summary pinpointing the earliest proven failing stage."""

    tenant_id: str
    trace_id: str
    turn_id: str
    source: DiagnosticSource
    engine: DiagnosticEngine
    operation_completed: bool
    answer_verdict: StageVerdictValue
    earliest_failing_stage: DiagnosticStageName | None
    earliest_native_stage: str | None
    reason_code: str | None
    downstream_failing_stages: tuple[DiagnosticStageName, ...]
    unseen_before_stages: tuple[DiagnosticStageName, ...]
    confidence: Literal["confirmed", "suspected", "insufficient_evidence", "none"]
    completed_op_with_wrong_answer: bool
    model_substituted: bool
    fallback_reason: str | None
    failure_pattern: str
    explanation: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "trace_id": self.trace_id,
            "turn_id": self.turn_id,
            "source": self.source,
            "engine": self.engine,
            "operation_completed": self.operation_completed,
            "answer_verdict": self.answer_verdict,
            "earliest_failing_stage": self.earliest_failing_stage,
            "earliest_native_stage": self.earliest_native_stage,
            "reason_code": self.reason_code,
            "downstream_failing_stages": list(self.downstream_failing_stages),
            "unseen_before_stages": list(self.unseen_before_stages),
            "confidence": self.confidence,
            "completed_op_with_wrong_answer": self.completed_op_with_wrong_answer,
            "model_substituted": self.model_substituted,
            "fallback_reason": self.fallback_reason,
            "failure_pattern": self.failure_pattern,
            "explanation": self.explanation,
        }


def _classify_failure_pattern(
    record: DiagnosticRecord,
    earliest_stage: DiagnosticStageName | None,
    reason_code: str | None,
) -> str:
    if reason_code == "provider_unavailable" or record.fallback_reason == "provider_unavailable":
        if earliest_stage is not None or record.ledger_status in ("blocked", "unresolved", "released_unbilled"):
            return "provider_unavailable"
    if earliest_stage is None:
        if any(record.stage_verdicts[s].verdict == "inconclusive" for s in DIAGNOSTIC_STAGES):
            return "inconclusive"
        if record.ledger_status == "unresolved":
            return "unresolved_outcome"
        return "no_failure_recorded"
    if reason_code == "stale_retrieval" or reason_code == "retrieval_stale":
        return "stale_retrieval"
    if reason_code == "rejected_proposal" or reason_code == "validation_rejected":
        return "rejected_proposal"
    if reason_code == "missing_memory" or reason_code == "retrieval_empty":
        return "missing_memory"
    if earliest_stage == "write_eligibility":
        return "eligibility_blocked"
    if earliest_stage == "extraction":
        return "missing_memory"
    if earliest_stage == "validation":
        return "rejected_proposal"
    if earliest_stage == "storage":
        return "storage_unavailable"
    if earliest_stage == "retrieval":
        return "missing_memory"
    if earliest_stage == "prompt_inclusion":
        return "prompt_omitted_memory"
    if earliest_stage == "interpretation":
        return "interpretation_error"
    if earliest_stage == "final_answer":
        return "wrong_answer_after_completed_op" if record.operation_completed else "wrong_answer"
    if earliest_stage == "language":
        return "language_mismatch"
    return "unresolved_outcome"


def summarize_diagnostics(record: DiagnosticRecord) -> DiagnosticSummary:
    """Pinpoint the earliest proven failing stage from metadata-only stage verdicts."""
    answer_verdict = record.stage_verdicts["final_answer"].verdict
    model_substituted = bool(
        record.requested_model and record.actual_model and record.requested_model != record.actual_model
    )

    fail_index: int | None = None
    for idx, stage in enumerate(DIAGNOSTIC_STAGES):
        if record.stage_verdicts[stage].verdict == "fail":
            fail_index = idx
            break

    if fail_index is None:
        pattern = _classify_failure_pattern(record, None, record.fallback_reason)
        if pattern == "inconclusive":
            explanation = "No stage is proven failed, but one or more stages are inconclusive."
            confidence: Literal["confirmed", "suspected", "insufficient_evidence", "none"] = "insufficient_evidence"
        elif pattern == "provider_unavailable":
            explanation = "Provider was unavailable; no stage passed with a confirmed answer."
            confidence = "suspected"
        elif pattern == "unresolved_outcome":
            explanation = "Ledger outcome is unresolved; no stage failure is confirmed."
            confidence = "insufficient_evidence"
        elif answer_verdict == "not_evaluated" and record.operation_completed:
            explanation = (
                "Operation completed, but final_answer is not evaluated. "
                "Completion never implies answer correctness."
            )
            confidence = "none"
        else:
            explanation = "No failing stage recorded."
            confidence = "none"
        return DiagnosticSummary(
            tenant_id=record.tenant_id,
            trace_id=record.trace_id,
            turn_id=record.turn_id,
            source=record.source,
            engine=record.engine,
            operation_completed=record.operation_completed,
            answer_verdict=answer_verdict,
            earliest_failing_stage=None,
            earliest_native_stage=None,
            reason_code=record.fallback_reason,
            downstream_failing_stages=(),
            unseen_before_stages=(),
            confidence=confidence,
            completed_op_with_wrong_answer=False,
            model_substituted=model_substituted,
            fallback_reason=record.fallback_reason,
            failure_pattern=pattern,
            explanation=explanation,
        )

    earliest = DIAGNOSTIC_STAGES[fail_index]
    verdict = record.stage_verdicts[earliest]
    unseen_before = tuple(
        s
        for s in DIAGNOSTIC_STAGES[:fail_index]
        if record.stage_verdicts[s].verdict in ("not_recorded", "not_evaluated", "inconclusive")
    )
    downstream = tuple(
        s
        for s in DIAGNOSTIC_STAGES[fail_index + 1 :]
        if record.stage_verdicts[s].verdict == "fail"
    )
    confidence = "confirmed" if not unseen_before else "suspected"
    reason = verdict.reason_code or record.fallback_reason
    pattern = _classify_failure_pattern(record, earliest, reason)
    completed_wrong = record.operation_completed and answer_verdict == "fail"

    stage_label = _STAGE_LABELS[earliest]
    native_suffix = f" (native stage: {verdict.native_stage})" if verdict.native_stage else ""
    reason_suffix = f" Reason: {reason}." if reason else ""
    if completed_wrong and earliest == "final_answer":
        explanation = (
            f"Operation completed, but {stage_label}{native_suffix} failed.{reason_suffix}"
        )
    else:
        explanation = f"Earliest proven failure is {stage_label}{native_suffix}.{reason_suffix}"
    if unseen_before:
        missing_names = ", ".join(_STAGE_LABELS[s] for s in unseen_before)
        explanation += f" Earlier stages not fully verified: {missing_names}."

    return DiagnosticSummary(
        tenant_id=record.tenant_id,
        trace_id=record.trace_id,
        turn_id=record.turn_id,
        source=record.source,
        engine=record.engine,
        operation_completed=record.operation_completed,
        answer_verdict=answer_verdict,
        earliest_failing_stage=earliest,
        earliest_native_stage=verdict.native_stage,
        reason_code=reason,
        downstream_failing_stages=downstream,
        unseen_before_stages=unseen_before,
        confidence=confidence,
        completed_op_with_wrong_answer=completed_wrong,
        model_substituted=model_substituted,
        fallback_reason=record.fallback_reason,
        failure_pattern=pattern,
        explanation=explanation,
    )


def derive_failure_category(record: DiagnosticRecord) -> FailureCategory | None:
    """Map a diagnostic record into one of the 9 canonical failure categories, or None if no failure."""
    summary = summarize_diagnostics(record)
    reason = summary.reason_code
    earliest = summary.earliest_failing_stage

    if reason in _SPENDING_REASON_CODES or record.ledger_status == "blocked":
        return "spending_protection"
    if reason in _TRANSPORT_REASON_CODES:
        return "provider_transport"
    if earliest is not None:
        return _STAGE_TO_FAILURE_CATEGORY[earliest]
    if reason in _CONTEXT_REASON_CODES:
        return "context_assembly"
    if reason in _UNDERSTANDING_REASON_CODES:
        return "conversation_understanding"
    return None


def validate_diagnostic_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate optional envelope metadata. Strictly metadata-only: rejects secrets and raw text."""
    if metadata is None:
        return {}
    if not isinstance(metadata, Mapping):
        raise MemoryLabV2Error("metadata must be a mapping")
    extra_keys = set(metadata.keys()) - _METADATA_ALLOWED_KEYS
    if extra_keys:
        raise MemoryLabV2Error(f"Unsupported diagnostic metadata keys: {sorted(extra_keys)}")

    clean: dict[str, Any] = {}
    if "requested_engine" in metadata and metadata["requested_engine"] is not None:
        clean["requested_engine"] = _validate_engine(str(metadata["requested_engine"]))
    for key in ("preset_id", "writer_mode", "extraction_timing"):
        if key in metadata and metadata[key] is not None:
            raw = metadata[key]
            if not isinstance(raw, str) or contains_secret_like_text(raw) or not _REDACTED_TOKEN_RE.fullmatch(raw):
                raise MemoryLabV2Error(f"Invalid metadata field {key}")
            clean[key] = raw
    if "memory_outcomes" in metadata and metadata["memory_outcomes"] is not None:
        outcomes = metadata["memory_outcomes"]
        if not isinstance(outcomes, Mapping):
            raise MemoryLabV2Error("memory_outcomes must be a mapping")
        if set(outcomes.keys()) - set(_MEMORY_OUTCOME_KEYS):
            raise MemoryLabV2Error("Unsupported memory_outcomes key")
        normalized: dict[str, int] = {}
        for k in _MEMORY_OUTCOME_KEYS:
            val = outcomes.get(k, 0)
            if not _is_non_negative_int(val):
                raise MemoryLabV2Error(f"memory_outcomes.{k} must be a non-negative integer")
            normalized[k] = val
        clean["memory_outcomes"] = normalized
    if "retrieved_evidence_count" in metadata and metadata["retrieved_evidence_count"] is not None:
        cnt = metadata["retrieved_evidence_count"]
        if not _is_non_negative_int(cnt):
            raise MemoryLabV2Error("retrieved_evidence_count must be a non-negative integer")
        clean["retrieved_evidence_count"] = cnt
    if "retrieved_evidence_ids" in metadata and metadata["retrieved_evidence_ids"] is not None:
        ids = metadata["retrieved_evidence_ids"]
        if not isinstance(ids, (list, tuple)) or len(ids) > 20:
            raise MemoryLabV2Error("retrieved_evidence_ids must be a sequence of up to 20 IDs")
        clean["retrieved_evidence_ids"] = [
            _validate_id(mid, "retrieved_evidence_id", required=True) for mid in ids
        ]
    if "fallback_attempts" in metadata and metadata["fallback_attempts"] is not None:
        attempts = metadata["fallback_attempts"]
        if not _is_non_negative_int(attempts):
            raise MemoryLabV2Error("fallback_attempts must be a non-negative integer")
        clean["fallback_attempts"] = attempts
    if "queue_status" in metadata and metadata["queue_status"] is not None:
        qstatus = metadata["queue_status"]
        if not isinstance(qstatus, str) or qstatus not in QUEUE_STATUSES:
            raise MemoryLabV2Error("Invalid queue_status")
        clean["queue_status"] = qstatus
    if "reserved_cost_usd_reference" in metadata and metadata["reserved_cost_usd_reference"] is not None:
        rcost = metadata["reserved_cost_usd_reference"]
        if not _is_non_negative_number(rcost):
            raise MemoryLabV2Error("reserved_cost_usd_reference must be a non-negative number")
        clean["reserved_cost_usd_reference"] = float(rcost)
    if "credential_owner" in metadata and metadata["credential_owner"] is not None:
        clean["credential_owner"] = redact_funding_source(str(metadata["credential_owner"]))
    return clean


def _select_authoritative_record(existing: DiagnosticRecord, candidate: DiagnosticRecord) -> DiagnosticRecord:
    existing_rank = _LEDGER_STATUS_PRIORITY[existing.ledger_status]
    candidate_rank = _LEDGER_STATUS_PRIORITY[candidate.ledger_status]
    if candidate_rank != existing_rank:
        return candidate if candidate_rank > existing_rank else existing
    if candidate.created_at != existing.created_at:
        return candidate if candidate.created_at > existing.created_at else existing
    if candidate.record_version != existing.record_version:
        return candidate if candidate.record_version > existing.record_version else existing
    return existing


def dedupe_billing_operations(
    records: Sequence[DiagnosticRecord],
) -> tuple[list[DiagnosticRecord], int, list[str]]:
    """Group records by billing_operation_id so each operation is counted exactly once.

    Records with `billing_operation_id=None` are returned unchanged (never merged with each other).
    Returns `(deduped_records, replayed_duplicates_removed, conflict_operation_ids)`.
    """
    by_op: dict[tuple[str, str], DiagnosticRecord] = {}
    costs_by_op: dict[tuple[str, str], set[float]] = defaultdict(set)
    unattributed: list[DiagnosticRecord] = []
    duplicates_removed = 0

    for record in records:
        if record.billing_operation_id is None:
            unattributed.append(record)
            continue
        key = (record.tenant_id, record.billing_operation_id)
        if record.cost_usd_reference is not None:
            costs_by_op[key].add(round(record.cost_usd_reference, 12))
        if key in by_op:
            duplicates_removed += 1
            by_op[key] = _select_authoritative_record(by_op[key], record)
        else:
            by_op[key] = record

    conflicts = sorted(
        op_id
        for (_, op_id), seen_costs in costs_by_op.items()
        if len(seen_costs) > 1
    )
    return list(by_op.values()) + unattributed, duplicates_removed, conflicts


def _aggregate_bucket(records: Sequence[DiagnosticRecord]) -> dict[str, Any]:
    deduped, dupes_removed, conflicts = dedupe_billing_operations(records)
    by_status: dict[str, int] = {status: 0 for status in LEDGER_STATUSES}
    tokens = {"input": 0, "output": 0, "cached": 0}
    total_ref_usd = 0.0
    unpriced_ops = 0
    unattributed_count = 0

    for record in deduped:
        by_status[record.ledger_status] += 1
        if record.billing_operation_id is None:
            unattributed_count += 1
        tokens["input"] += record.token_usage.input or 0
        tokens["output"] += record.token_usage.output or 0
        tokens["cached"] += record.token_usage.cached or 0
        if record.ledger_status in ("released_unbilled", "blocked"):
            continue
        if record.cost_usd_reference is None:
            unpriced_ops += 1
        else:
            total_ref_usd += record.cost_usd_reference

    return {
        "attribution_kind": ATTRIBUTION_KIND,
        "customer_invoice": False,
        "raw_record_count": len(records),
        "unique_operation_count": len(deduped),
        "replayed_duplicates_removed": dupes_removed,
        "unattributed_count": unattributed_count,
        "unpriced_operation_count": unpriced_ops,
        "conflict_operation_ids": conflicts,
        "total_reference_cost_usd": round(total_ref_usd, 12),
        "by_ledger_status": by_status,
        "tokens": tokens,
    }


def aggregate_reference_cost(
    records: Sequence[DiagnosticRecord],
    *,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Aggregate internal reference cost with exact-once billing_operation_id deduplication.

    Never produces customer invoices or markups (Release C). Keeps distinct sources strictly
    separate inside `by_source` so demo/eval numbers never mix into connected_api traffic.
    """
    scoped = [r for r in records if tenant_id is None or r.tenant_id == tenant_id]
    overall = _aggregate_bucket(scoped)
    by_source: dict[str, dict[str, Any]] = {}
    grouped: dict[DiagnosticSource, list[DiagnosticRecord]] = defaultdict(list)
    for record in scoped:
        grouped[record.source].append(record)
    for source in DIAGNOSTIC_SOURCES:
        if grouped[source]:
            by_source[source] = _aggregate_bucket(grouped[source])
    return {
        **overall,
        "by_source": by_source,
    }


class _LabPostgres:
    """Bind nested review and diagnostic operations to the same tenant transaction."""

    def __init__(self, target):
        from .release_b_pg import open_db
        self.db = open_db(target)
        self.active = threading.local()

    @contextmanager
    def scope(self, tenant):
        if getattr(self.active, "tx", None) is not None:
            if tenant != self.active.tenant:
                raise MemoryLabV2Error("Mismatched diagnostic tenant")
            yield
            return
        with self.db.tx(tenant=tenant, lock=f"memory-lab:{tenant}") as tx:
            self.active.tx, self.active.tenant = tx, tenant
            try:
                yield
            finally:
                self.active.tx = None

    def execute(self, statement, params=()):
        return self.active.tx.execute(statement, params)

    def commit(self):
        pass  # The outermost scope owns commit and rollback.

    def rollback(self):
        pass  # Exceptions propagate through scope().

    def close(self):
        pass  # Application shutdown owns the shared pool.


def _lab_scope(store, tenant):
    if isinstance(store._conn, _LabPostgres):
        return store._conn.scope(tenant)
    return store._lock


def _marker(tenant, kind, value):
    return hashlib.sha256(json.dumps([tenant, kind, str(value)]).encode()).hexdigest()


def _remember_erased(conn, tenant, kind, value):
    """Leave a marker (a hash, never the id itself) so a late or replayed write cannot bring this back.
    The caller holds the tenant's lock, so no write can slip in between the deletion and the marker."""
    conn.execute("INSERT INTO lab_erased_scopes (tenant_id,scope_hash) VALUES (?,?) ON CONFLICT DO NOTHING",
                 (tenant, _marker(tenant, kind, value)))


def _reject_erased(conn, record):
    markers = [_marker(record.tenant_id, kind, value) for kind, value in (
        ("tenant", ""), ("agent_id", record.agent_id), ("conversation_id", record.conversation_id),
        ("trace_id", record.trace_id), ("end_user_hash", record.end_user_hash))
        if kind == "tenant" or value is not None]
    if conn.execute(
        f"SELECT 1 FROM lab_erased_scopes WHERE tenant_id=? AND scope_hash IN ({','.join('?' * len(markers))})",
        (record.tenant_id, *markers)).fetchone():
        raise MemoryLabV2Error("Diagnostic scope was erased")


class BlindBatchReviewStore:
    """SQLite-backed blind batch review store (default `:memory:`).

    - ZERO per-chat evaluator calls (pure local metadata storage).
    - Hides engine, model, route, funding source, trace, and native stage names behind `blind_id`.
    - Validates reviewer authorisation, reviewer ownership, and immutable record version/digest.
    - Supports late reviews (visibly tagged `status="late"`) and revoked reviews (`status="revoked"`).
    - Supports deletion by `(tenant_id, trace_id)` or `(tenant_id, end_user_hash)` and retention cleanup.
    """

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        _conn: sqlite3.Connection | None = None,
        _lock: threading.RLock | None = None,
    ) -> None:
        self._lock = _lock if _lock is not None else threading.RLock()
        from .release_b_pg import PgTarget, require_local_allowed
        self._owns_conn = _conn is None
        if isinstance(_conn, _LabPostgres) or isinstance(db_path, PgTarget):
            self._conn = _conn if _conn is not None else _LabPostgres(db_path)
            return
        require_local_allowed("Local blind reviews")
        self._conn = _conn if _conn is not None else sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._init_schema()

    def close(self) -> None:
        if not self._owns_conn:
            return
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS blind_batches (
                tenant_id TEXT NOT NULL,
                batch_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                deadline_at TEXT,
                assigned_reviewers_json TEXT NOT NULL,
                PRIMARY KEY (tenant_id, batch_id)
            );

            CREATE TABLE IF NOT EXISTS blind_items (
                tenant_id TEXT NOT NULL,
                batch_id TEXT NOT NULL,
                blind_id TEXT NOT NULL,
                trace_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                end_user_hash TEXT,
                source TEXT NOT NULL,
                engine TEXT NOT NULL,
                configuration_version TEXT,
                requested_model TEXT,
                actual_model TEXT,
                record_version INTEGER NOT NULL,
                record_digest TEXT NOT NULL,
                masked_payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, blind_id),
                FOREIGN KEY (tenant_id, batch_id) REFERENCES blind_batches(tenant_id, batch_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS lab_erased_scopes (
                tenant_id TEXT NOT NULL, scope_hash TEXT NOT NULL, PRIMARY KEY(tenant_id,scope_hash)
            );
            CREATE TABLE IF NOT EXISTS lab_blind_scopes (
                tenant_id TEXT NOT NULL, blind_id TEXT NOT NULL, scope_hash TEXT NOT NULL,
                PRIMARY KEY(tenant_id,scope_hash,blind_id),
                FOREIGN KEY (tenant_id,blind_id) REFERENCES blind_items(tenant_id,blind_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_blind_items_trace
                ON blind_items (tenant_id, trace_id);
            CREATE INDEX IF NOT EXISTS idx_blind_items_user
                ON blind_items (tenant_id, end_user_hash);
            CREATE INDEX IF NOT EXISTS idx_blind_items_created
                ON blind_items (created_at);

            CREATE TABLE IF NOT EXISTS blind_reviews (
                tenant_id TEXT NOT NULL,
                batch_id TEXT NOT NULL,
                blind_id TEXT NOT NULL,
                reviewer_id TEXT NOT NULL,
                record_version INTEGER NOT NULL,
                record_digest TEXT NOT NULL,
                final_answer_verdict TEXT NOT NULL,
                stage_verdicts_json TEXT NOT NULL,
                reason_code TEXT,
                status TEXT NOT NULL,
                revision INTEGER NOT NULL,
                submitted_at TEXT NOT NULL,
                revoked_at TEXT,
                revoke_reason_code TEXT,
                PRIMARY KEY (tenant_id, blind_id, reviewer_id),
                FOREIGN KEY (tenant_id, blind_id) REFERENCES blind_items(tenant_id, blind_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS blind_review_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                batch_id TEXT NOT NULL,
                blind_id TEXT NOT NULL,
                reviewer_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                status TEXT NOT NULL,
                record_version INTEGER NOT NULL,
                record_digest TEXT NOT NULL,
                reason_code TEXT,
                at TEXT NOT NULL,
                FOREIGN KEY (tenant_id, blind_id) REFERENCES blind_items(tenant_id, blind_id) ON DELETE CASCADE
            );
            """
        )
        self._conn.commit()

    def _generate_blind_id(self) -> str:
        # Opaque random token — reveals nothing about engine, model, route, or trace.
        return f"bld_{secrets.token_hex(12)}"

    def _check_reviewer_authorized(self, tenant_id: str, batch_id: str, reviewer_id: str) -> sqlite3.Row:
        _validate_id(reviewer_id, "reviewer_id", required=True)
        row = self._conn.execute(
            "SELECT * FROM blind_batches WHERE tenant_id = ? AND batch_id = ?",
            (tenant_id, batch_id),
        ).fetchone()
        if row is None:
            raise ReviewNotFoundError("Blind batch not found")
        assigned = json.loads(row["assigned_reviewers_json"])
        if reviewer_id not in assigned:
            raise ReviewPermissionError("Reviewer is not authorised for this batch")
        return row

    def create_batch(
        self,
        tenant_id: str,
        batch_id: str,
        records: Sequence[DiagnosticRecord],
        *,
        assigned_reviewers: Sequence[str],
        deadline_at: str | None = None,
        created_at: str | None = None,
    ) -> list[str]:
        """Register a batch of diagnostic records under opaque blind IDs."""
        tenant = _validate_id(tenant_id, "tenant_id", required=True)
        bid = _validate_id(batch_id, "batch_id", required=True)
        assert tenant is not None and bid is not None
        reviewers = sorted(set(_validate_id(r, "reviewer_id", required=True) for r in assigned_reviewers))  # type: ignore[misc]
        if not reviewers:
            raise MemoryLabV2Error("assigned_reviewers must contain at least one reviewer")
        created_iso = _normalize_iso_utc(created_at)
        deadline_iso = _normalize_iso_utc(deadline_at) if deadline_at is not None else None

        for record in records:
            if record.tenant_id != tenant:
                raise ReviewPermissionError("Cross-tenant record rejected in blind batch")

        blind_ids: list[str] = []
        with _lab_scope(self, tenant_id):
            try:
                self._conn.execute(
                    """
                    INSERT INTO blind_batches (tenant_id, batch_id, created_at, deadline_at, assigned_reviewers_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (tenant, bid, created_iso, deadline_iso, json.dumps(reviewers)),
                )
                for record in records:
                    _reject_erased(self._conn, record)
                    blind_id = self._generate_blind_id()
                    masked = record.to_blind_dict(blind_id=blind_id, batch_id=bid)
                    self._conn.execute(
                        """
                        INSERT INTO blind_items (
                            tenant_id, batch_id, blind_id, trace_id, turn_id, end_user_hash,
                            source, engine, configuration_version, requested_model, actual_model,
                            record_version, record_digest, masked_payload_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            tenant,
                            bid,
                            blind_id,
                            record.trace_id,
                            record.turn_id,
                            record.end_user_hash,
                            record.source,
                            record.engine,
                            record.configuration_version,
                            record.requested_model,
                            record.actual_model,
                            record.record_version,
                            record.digest(),
                            json.dumps(masked, sort_keys=True, separators=(",", ":")),
                            record.created_at,
                        ),
                    )
                    for kind, value in (("tenant", ""), ("agent_id", record.agent_id),
                                        ("conversation_id", record.conversation_id)):
                        self._conn.execute(
                            "INSERT INTO lab_blind_scopes (tenant_id,blind_id,scope_hash) VALUES (?,?,?)",
                            (tenant, blind_id, _marker(tenant, kind, value)))
                    blind_ids.append(blind_id)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return blind_ids

    def get_blind_item(self, tenant_id: str, blind_id: str, *, reviewer_id: str) -> dict[str, Any]:
        """Return ONLY the masked blind view to an authorised reviewer."""
        with _lab_scope(self, tenant_id):
            row = self._conn.execute(
                "SELECT batch_id, masked_payload_json FROM blind_items WHERE tenant_id = ? AND blind_id = ?",
                (tenant_id, blind_id),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Blind item not found")
            self._check_reviewer_authorized(tenant_id, row["batch_id"], reviewer_id)
            return json.loads(row["masked_payload_json"])

    def list_blind_batch(self, tenant_id: str, batch_id: str, *, reviewer_id: str) -> list[dict[str, Any]]:
        """List all masked blind items in a batch for an authorised reviewer."""
        with _lab_scope(self, tenant_id):
            self._check_reviewer_authorized(tenant_id, batch_id, reviewer_id)
            rows = self._conn.execute(
                """
                SELECT masked_payload_json FROM blind_items
                WHERE tenant_id = ? AND batch_id = ?
                ORDER BY blind_id
                """,
                (tenant_id, batch_id),
            ).fetchall()
            return [json.loads(r["masked_payload_json"]) for r in rows]

    def submit_review(
        self,
        tenant_id: str,
        blind_id: str,
        *,
        reviewer_id: str,
        record_version: int,
        record_digest: str,
        final_answer_verdict: StageVerdictValue,
        stage_verdicts: Mapping[str, StageVerdictValue] | None = None,
        reason_code: str | None = None,
        is_late: bool = False,
        submitted_at: str | None = None,
    ) -> dict[str, Any]:
        """Submit or update a reviewer's own blind verdict, enforcing version and ownership checks."""
        if final_answer_verdict not in ("pass", "fail", "inconclusive", "not_evaluated"):
            raise MemoryLabV2Error(f"Unsupported final_answer_verdict: {final_answer_verdict!r}")
        safe_reason = _validate_reason_code(reason_code, "reason_code")
        clean_stages: dict[str, StageVerdictValue] = {}
        if stage_verdicts is not None:
            for stage_name, val in stage_verdicts.items():
                if stage_name not in DIAGNOSTIC_STAGES:
                    raise MemoryLabV2Error(f"Unsupported canonical stage: {stage_name!r}")
                if val not in STAGE_VERDICT_VALUES:
                    raise MemoryLabV2Error(f"Unsupported stage verdict: {val!r}")
                clean_stages[stage_name] = val
        submitted_iso = _normalize_iso_utc(submitted_at)

        with _lab_scope(self, tenant_id):
            item = self._conn.execute(
                """
                SELECT batch_id, record_version, record_digest FROM blind_items
                WHERE tenant_id = ? AND blind_id = ?
                """,
                (tenant_id, blind_id),
            ).fetchone()
            if item is None:
                raise ReviewNotFoundError("Blind item not found")
            batch = self._check_reviewer_authorized(tenant_id, item["batch_id"], reviewer_id)

            # Enforce immutable record version and digest binding.
            if record_version != item["record_version"] or not hmac.compare_digest(
                str(record_digest), str(item["record_digest"])
            ):
                raise ReviewVersionError(
                    "Review does not match the immutable record_version/record_digest"
                )

            deadline_at = batch["deadline_at"]
            late = bool(is_late) or (
                deadline_at is not None and _parse_iso_utc(submitted_iso) > _parse_iso_utc(deadline_at)
            )
            status: ReviewStatus = "late" if late else "active"

            existing = self._conn.execute(
                """
                SELECT reviewer_id, revision FROM blind_reviews
                WHERE tenant_id = ? AND blind_id = ? AND reviewer_id = ?
                """,
                (tenant_id, blind_id, reviewer_id),
            ).fetchone()
            revision = 1 if existing is None else int(existing["revision"]) + 1
            event_type = "submitted" if existing is None else "revised"

            try:
                self._conn.execute(
                    """
                    INSERT INTO blind_reviews (
                        tenant_id, batch_id, blind_id, reviewer_id, record_version, record_digest,
                        final_answer_verdict, stage_verdicts_json, reason_code, status, revision,
                        submitted_at, revoked_at, revoke_reason_code
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
                    ON CONFLICT (tenant_id, blind_id, reviewer_id) DO UPDATE SET
                        final_answer_verdict = excluded.final_answer_verdict,
                        stage_verdicts_json = excluded.stage_verdicts_json,
                        reason_code = excluded.reason_code,
                        status = excluded.status,
                        revision = excluded.revision,
                        submitted_at = excluded.submitted_at,
                        revoked_at = NULL,
                        revoke_reason_code = NULL
                    """,
                    (
                        tenant_id,
                        item["batch_id"],
                        blind_id,
                        reviewer_id,
                        record_version,
                        record_digest,
                        final_answer_verdict,
                        json.dumps(clean_stages, sort_keys=True),
                        safe_reason,
                        status,
                        revision,
                        submitted_iso,
                    ),
                )
                self._conn.execute(
                    """
                    INSERT INTO blind_review_events (
                        tenant_id, batch_id, blind_id, reviewer_id, event_type, status,
                        record_version, record_digest, reason_code, at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        item["batch_id"],
                        blind_id,
                        reviewer_id,
                        event_type,
                        status,
                        record_version,
                        record_digest,
                        safe_reason,
                        submitted_iso,
                    ),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        return {
            "tenant_id": tenant_id,
            "batch_id": item["batch_id"],
            "blind_id": blind_id,
            "reviewer_id": reviewer_id,
            "record_version": record_version,
            "record_digest": record_digest,
            "final_answer_verdict": final_answer_verdict,
            "stage_verdicts": clean_stages,
            "reason_code": safe_reason,
            "status": status,
            "revision": revision,
            "submitted_at": submitted_iso,
        }

    def revoke_review(
        self,
        tenant_id: str,
        blind_id: str,
        *,
        reviewer_id: str,
        target_reviewer_id: str | None = None,
        reason_code: str = "blind_review_revoked",
        revoked_at: str | None = None,
    ) -> dict[str, Any]:
        """Revoke a review. Reviewers may only revoke their own reviews."""
        owner = target_reviewer_id if target_reviewer_id is not None else reviewer_id
        _validate_id(reviewer_id, "reviewer_id", required=True)
        _validate_id(owner, "target_reviewer_id", required=True)
        safe_reason = _validate_reason_code(reason_code, "reason_code") or "blind_review_revoked"
        revoked_iso = _normalize_iso_utc(revoked_at)

        with _lab_scope(self, tenant_id):
            row = self._conn.execute(
                """
                SELECT * FROM blind_reviews
                WHERE tenant_id = ? AND blind_id = ? AND reviewer_id = ?
                """,
                (tenant_id, blind_id, owner),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Review not found")
            self._check_reviewer_authorized(tenant_id, row["batch_id"], reviewer_id)
            if reviewer_id != row["reviewer_id"]:
                raise ReviewOwnershipError("Reviewers can only revoke their own reviews")

            new_revision = int(row["revision"]) + 1
            try:
                self._conn.execute(
                    """
                    UPDATE blind_reviews
                    SET status = 'revoked', revision = ?, revoked_at = ?, revoke_reason_code = ?
                    WHERE tenant_id = ? AND blind_id = ? AND reviewer_id = ?
                    """,
                    (new_revision, revoked_iso, safe_reason, tenant_id, blind_id, owner),
                )
                self._conn.execute(
                    """
                    INSERT INTO blind_review_events (
                        tenant_id, batch_id, blind_id, reviewer_id, event_type, status,
                        record_version, record_digest, reason_code, at
                    ) VALUES (?, ?, ?, ?, 'revoked', 'revoked', ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        row["batch_id"],
                        blind_id,
                        owner,
                        row["record_version"],
                        row["record_digest"],
                        safe_reason,
                        revoked_iso,
                    ),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        return {
            "tenant_id": tenant_id,
            "batch_id": row["batch_id"],
            "blind_id": blind_id,
            "reviewer_id": owner,
            "status": "revoked",
            "revision": new_revision,
            "revoked_at": revoked_iso,
            "revoke_reason_code": safe_reason,
        }

    def get_unblinded_report(
        self,
        tenant_id: str,
        batch_id: str,
        *,
        include_late: bool = False,
        include_revoked: bool = False,
    ) -> dict[str, Any]:
        """Unblinded aggregate report grouped strictly by source and engine."""
        with _lab_scope(self, tenant_id):
            batch = self._conn.execute(
                "SELECT * FROM blind_batches WHERE tenant_id = ? AND batch_id = ?",
                (tenant_id, batch_id),
            ).fetchone()
            if batch is None:
                raise ReviewNotFoundError("Blind batch not found")
            items = self._conn.execute(
                "SELECT * FROM blind_items WHERE tenant_id = ? AND batch_id = ? ORDER BY blind_id",
                (tenant_id, batch_id),
            ).fetchall()
            reviews = self._conn.execute(
                "SELECT * FROM blind_reviews WHERE tenant_id = ? AND batch_id = ? ORDER BY submitted_at",
                (tenant_id, batch_id),
            ).fetchall()

        reviews_by_blind: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for rv in reviews:
            reviews_by_blind[rv["blind_id"]].append(rv)

        by_source_engine: dict[str, dict[str, dict[str, int]]] = {}
        late_count = 0
        revoked_count = 0
        included_reviews = 0
        unreviewed_items = 0

        for item in items:
            source = item["source"]
            engine = item["engine"]
            counts = (
                by_source_engine.setdefault(source, {})
                .setdefault(engine, {"pass": 0, "fail": 0, "inconclusive": 0, "not_evaluated": 0})
            )
            item_reviews = reviews_by_blind.get(item["blind_id"], [])
            if not item_reviews:
                unreviewed_items += 1
                continue
            counted_any = False
            for rv in item_reviews:
                status = rv["status"]
                if status == "revoked":
                    revoked_count += 1
                    if not include_revoked:
                        continue
                elif status == "late":
                    late_count += 1
                    if not include_late:
                        continue
                counts[rv["final_answer_verdict"]] += 1
                included_reviews += 1
                counted_any = True
            if not counted_any:
                unreviewed_items += 1

        return {
            "tenant_id": tenant_id,
            "batch_id": batch_id,
            "item_count": len(items),
            "unreviewed_item_count": unreviewed_items,
            "included_review_count": included_reviews,
            "late_review_count": late_count,
            "revoked_review_count": revoked_count,
            "include_late": include_late,
            "include_revoked": include_revoked,
            "by_source_engine": by_source_engine,
        }

    def list_review_events(self, tenant_id: str, blind_id: str) -> list[dict[str, Any]]:
        """Audit trail of submit/revise/revoke events for a blind item."""
        with _lab_scope(self, tenant_id):
            rows = self._conn.execute(
                """
                SELECT event_type, status, reviewer_id, record_version, record_digest, reason_code, at
                FROM blind_review_events
                WHERE tenant_id = ? AND blind_id = ?
                ORDER BY id
                """,
                (tenant_id, blind_id),
            ).fetchall()
            return [dict(r) for r in rows]

    def _delete_by_blind_ids(self, tenant_id: str, blind_ids: list[str]) -> dict[str, int]:
        if not blind_ids:
            return {"items": 0, "reviews": 0, "events": 0}
        placeholders = ",".join("?" for _ in blind_ids)
        params = [tenant_id, *blind_ids]
        events_deleted = self._conn.execute(
            f"DELETE FROM blind_review_events WHERE tenant_id = ? AND blind_id IN ({placeholders})",
            params,
        ).rowcount
        reviews_deleted = self._conn.execute(
            f"DELETE FROM blind_reviews WHERE tenant_id = ? AND blind_id IN ({placeholders})",
            params,
        ).rowcount
        items_deleted = self._conn.execute(
            f"DELETE FROM blind_items WHERE tenant_id = ? AND blind_id IN ({placeholders})",
            params,
        ).rowcount
        return {"items": items_deleted, "reviews": reviews_deleted, "events": events_deleted}

    def delete_by_trace(self, tenant_id: str, trace_id: str) -> dict[str, int]:
        """Delete all blind review items, reviews, and events tied to (tenant_id, trace_id)."""
        tenant = _validate_id(tenant_id, "tenant_id", required=True)
        trace = _validate_id(trace_id, "trace_id", required=True)
        assert tenant is not None and trace is not None
        with _lab_scope(self, tenant_id):
            _remember_erased(self._conn, tenant, "trace_id", trace)
            rows = self._conn.execute(
                "SELECT blind_id FROM blind_items WHERE tenant_id = ? AND trace_id = ?",
                (tenant, trace),
            ).fetchall()
            result = self._delete_by_blind_ids(tenant, [r["blind_id"] for r in rows])
            self._conn.commit()
            return result

    def delete_by_end_user_hash(self, tenant_id: str, end_user_hash: str) -> dict[str, int]:
        """Delete all blind review items, reviews, and events tied to (tenant_id, end_user_hash)."""
        tenant = _validate_id(tenant_id, "tenant_id", required=True)
        user_hash = _validate_id(end_user_hash, "end_user_hash", required=True)
        assert tenant is not None and user_hash is not None
        with _lab_scope(self, tenant_id):
            _remember_erased(self._conn, tenant, "end_user_hash", user_hash)
            rows = self._conn.execute(
                "SELECT blind_id FROM blind_items WHERE tenant_id = ? AND end_user_hash = ?",
                (tenant, user_hash),
            ).fetchall()
            result = self._delete_by_blind_ids(tenant, [r["blind_id"] for r in rows])
            self._conn.commit()
            return result

    def cleanup_expired(
        self,
        *,
        tenant_id: str | None = None,
        older_than_iso: str | None = None,
        retention_days: int | None = None,
        now: str | None = None,
    ) -> dict[str, int]:
        """Delete expired blind review items and their reviews/events based on retention cutoff."""
        if (older_than_iso is None) == (retention_days is None):
            raise MemoryLabV2Error("Provide exactly one of older_than_iso or retention_days")
        if retention_days is not None:
            if type(retention_days) is not int or retention_days < 0:
                raise MemoryLabV2Error("retention_days must be a non-negative integer")
            anchor = _parse_iso_utc(now) if now is not None else datetime.now(timezone.utc)
            cutoff = anchor - timedelta(days=retention_days)
        else:
            cutoff = _parse_iso_utc(older_than_iso or "")

        with _lab_scope(self, tenant_id):
            if tenant_id is not None:
                _validate_id(tenant_id, "tenant_id", required=True)
                rows = self._conn.execute(
                    "SELECT tenant_id, blind_id, created_at FROM blind_items WHERE tenant_id = ?",
                    (tenant_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT tenant_id, blind_id, created_at FROM blind_items"
                ).fetchall()

            expired_by_tenant: dict[str, list[str]] = defaultdict(list)
            for row in rows:
                if _parse_iso_utc(row["created_at"]) < cutoff:
                    expired_by_tenant[row["tenant_id"]].append(row["blind_id"])

            totals = {"items": 0, "reviews": 0, "events": 0}
            for tid, bids in expired_by_tenant.items():
                deleted = self._delete_by_blind_ids(tid, bids)
                for key in totals:
                    totals[key] += deleted[key]
            self._conn.commit()
            return totals


def _parse_stored_record(raw: Mapping[str, Any]) -> DiagnosticRecord:
    """Rehydrate a stored JSON dict back into an immutable DiagnosticRecord."""
    return build_diagnostic_record(
        tenant_id=raw["tenant_id"],
        trace_id=raw["trace_id"],
        turn_id=raw["turn_id"],
        source=raw["source"],
        engine=raw["engine"],
        configuration_version=raw.get("configuration_version"),
        record_version=raw["record_version"],
        requested_model=raw.get("requested_model"),
        actual_model=raw.get("actual_model"),
        route_id=raw.get("route_id"),
        funding_source=raw.get("funding_source"),
        timings_ms=raw.get("timings_ms"),
        token_usage=raw.get("token_usage"),
        fallback_reason=raw.get("fallback_reason"),
        ledger_status=raw.get("ledger_status", "not_recorded"),
        billing_operation_id=raw.get("billing_operation_id"),
        operation_completed=bool(raw.get("operation_completed", False)),
        stage_verdicts=raw.get("stage_verdicts"),
        native_stages=raw.get("native_stages"),
        cost_usd_reference=raw.get("cost_usd_reference"),
        end_user_hash=raw.get("end_user_hash"),
        agent_id=raw.get("agent_id"),
        conversation_id=raw.get("conversation_id"),
        message_id=raw.get("message_id"),
        created_at=raw.get("created_at"),
    )


def _summarize_diagnostics_bucket(records: Sequence[DiagnosticRecord]) -> dict[str, Any]:
    bucket = _aggregate_bucket(records)
    failure_breakdown: dict[str, int] = {cat: 0 for cat in FAILURE_CATEGORIES}
    verdict_counts: dict[str, int] = {v: 0 for v in STAGE_VERDICT_VALUES}
    confirmed_cost = 0.0
    reserved_or_uncertain_cost = 0.0

    deduped, _, _ = dedupe_billing_operations(records)
    for rec in records:
        verdict_counts[rec.stage_verdicts["final_answer"].verdict] += 1
        cat = derive_failure_category(rec)
        if cat is not None:
            failure_breakdown[cat] += 1
    for rec in deduped:
        if rec.cost_usd_reference is None or rec.ledger_status in ("released_unbilled", "blocked"):
            continue
        if rec.ledger_status == "settled":
            confirmed_cost += rec.cost_usd_reference
        else:
            reserved_or_uncertain_cost += rec.cost_usd_reference

    bucket["failure_breakdown"] = failure_breakdown
    bucket["verdict_counts"] = verdict_counts
    bucket["confirmed_cost_usd_reference"] = round(confirmed_cost, 12)
    bucket["reserved_or_uncertain_cost_usd_reference"] = round(reserved_or_uncertain_cost, 12)
    return bucket


class ReleaseBDiagnosticStore:
    """Thread-safe, metadata-only diagnostic store for Release B diagnostics & blind reviews.

    Default `db_path=":memory:"` so tests and unconfigured processes never touch disk or Postgres.
    Keeps `playground`, `connected_api`, `saved_eval`, `demo`, and `staging_replay` strictly separated.
    Internal reference cost attribution ONLY (`customer_invoice=False`, NOT Release C billing).
    """

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        from .release_b_pg import PgTarget, require_local_allowed
        if isinstance(db_path, PgTarget):
            self._conn = _LabPostgres(db_path)
            self.review_store = BlindBatchReviewStore(_conn=self._conn, _lock=self._lock)
            return
        require_local_allowed("Local Memory Lab")
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._init_schema()
            self.review_store = BlindBatchReviewStore(_conn=self._conn, _lock=self._lock)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS lab_erased_scopes (
                tenant_id TEXT NOT NULL, scope_hash TEXT NOT NULL, PRIMARY KEY(tenant_id,scope_hash)
            );
            CREATE TABLE IF NOT EXISTS diagnostic_records (
                tenant_id TEXT NOT NULL,
                trace_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                record_version INTEGER NOT NULL,
                source TEXT NOT NULL,
                engine TEXT NOT NULL,
                configuration_version TEXT,
                end_user_hash TEXT,
                agent_id TEXT,
                conversation_id TEXT,
                message_id TEXT,
                billing_operation_id TEXT,
                ledger_status TEXT NOT NULL,
                operation_completed INTEGER NOT NULL,
                failure_category TEXT,
                record_digest TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, trace_id, turn_id, record_version)
            );

            CREATE INDEX IF NOT EXISTS idx_diag_tenant_source_time
                ON diagnostic_records (tenant_id, source, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_diag_tenant_engine_time
                ON diagnostic_records (tenant_id, engine, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_diag_tenant_trace
                ON diagnostic_records (tenant_id, trace_id);
            CREATE INDEX IF NOT EXISTS idx_diag_tenant_user
                ON diagnostic_records (tenant_id, end_user_hash);
            CREATE INDEX IF NOT EXISTS idx_diag_tenant_billing_op
                ON diagnostic_records (tenant_id, billing_operation_id);
            """
        )
        self._conn.commit()

    def erase_scope(self, tenant, *, conversations=None, agent=None, tenant_wide=False):
        """Serialize suppression and erasure with all writes for this tenant."""
        if tenant_wide:
            kind, values = "tenant", [""]
        elif agent:
            kind, values = "agent_id", [agent]
        else:
            kind, values = "conversation_id", conversations or ()
        with _lab_scope(self, tenant):
            for value in values:
                _remember_erased(self._conn, tenant, kind, value)
                where = "" if tenant_wide else f" AND {kind}=?"
                rows = self._conn.execute(
                    "SELECT DISTINCT trace_id FROM diagnostic_records WHERE tenant_id=?" + where,
                    (tenant,) if tenant_wide else (tenant, value)).fetchall()
                rows += self._conn.execute(
                    "SELECT DISTINCT b.trace_id FROM blind_items b JOIN lab_blind_scopes s "
                    "ON b.tenant_id=s.tenant_id AND b.blind_id=s.blind_id "
                    "WHERE b.tenant_id=? AND s.scope_hash=?",
                    (tenant, _marker(tenant, kind, value))).fetchall()
                # A review copy saved before scopes were recorded names no agent or conversation. If no
                # diagnostic record says whose it is either, it cannot be shown to be someone else's: erase it too.
                rows += self._conn.execute(
                    "SELECT DISTINCT b.trace_id FROM blind_items b WHERE b.tenant_id=? "
                    "AND NOT EXISTS (SELECT 1 FROM lab_blind_scopes s WHERE s.tenant_id=b.tenant_id AND s.blind_id=b.blind_id) "
                    "AND NOT EXISTS (SELECT 1 FROM diagnostic_records d WHERE d.tenant_id=b.tenant_id AND d.trace_id=b.trace_id)",
                    (tenant,)).fetchall()
                for row in rows:
                    self.delete_trace(tenant_id=tenant, trace_id=row["trace_id"])
            if tenant_wide:
                self._conn.execute("DELETE FROM blind_batches WHERE tenant_id=?", (tenant,))
            self._conn.commit()

    def record_turn_diagnostic(
        self,
        record: DiagnosticRecord,
        *,
        metadata: Mapping[str, Any] | None = None,
        create_blind_batch_id: str | None = None,
        assigned_reviewers: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Persist a validated, metadata-only DiagnosticRecord (idempotent on exact digest)."""
        if not isinstance(record, DiagnosticRecord):
            raise MemoryLabV2Error("record must be a DiagnosticRecord")
        payload_dict = record.to_dict()
        payload_json = json.dumps(payload_dict, sort_keys=True, separators=(",", ":"))
        if contains_secret_like_text(payload_json):
            raise MemoryLabV2Error("Secret-like content rejected in diagnostic record")
        clean_meta = validate_diagnostic_metadata(metadata)
        metadata_json = json.dumps(clean_meta, sort_keys=True, separators=(",", ":"))
        if contains_secret_like_text(metadata_json):
            raise MemoryLabV2Error("Secret-like content rejected in diagnostic metadata")

        digest = record.digest()
        failure_category = derive_failure_category(record)
        summary = summarize_diagnostics(record)

        with _lab_scope(self, record.tenant_id):
            _reject_erased(self._conn, record)
            existing = self._conn.execute(
                """
                SELECT record_digest FROM diagnostic_records
                WHERE tenant_id = ? AND trace_id = ? AND turn_id = ? AND record_version = ?
                """,
                (record.tenant_id, record.trace_id, record.turn_id, record.record_version),
            ).fetchone()
            if existing is not None:
                if not hmac.compare_digest(str(existing["record_digest"]), digest):
                    raise ReviewVersionError(
                        "Diagnostic record version already exists with a different immutable digest"
                    )
            else:
                self._conn.execute(
                    """
                    INSERT INTO diagnostic_records (
                        tenant_id, trace_id, turn_id, record_version, source, engine,
                        configuration_version, end_user_hash, agent_id, conversation_id,
                        message_id, billing_operation_id, ledger_status, operation_completed,
                        failure_category, record_digest, payload_json, metadata_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.tenant_id,
                        record.trace_id,
                        record.turn_id,
                        record.record_version,
                        record.source,
                        record.engine,
                        record.configuration_version,
                        record.end_user_hash,
                        record.agent_id,
                        record.conversation_id,
                        record.message_id,
                        record.billing_operation_id,
                        record.ledger_status,
                        1 if record.operation_completed else 0,
                        failure_category,
                        digest,
                        payload_json,
                        metadata_json,
                        record.created_at,
                    ),
                )
                self._conn.commit()

        blind_ids: list[str] = []
        if create_blind_batch_id and assigned_reviewers:
            blind_ids = self.create_blind_batch(
                record.tenant_id,
                create_blind_batch_id,
                [record],
                assigned_reviewers=assigned_reviewers,
            )

        return {
            "record": payload_dict,
            "summary": summary.to_dict(),
            "failure_category": failure_category,
            "metadata": clean_meta,
            "record_digest": digest,
            "blind_ids": blind_ids,
        }

    def list_records(
        self,
        *,
        tenant_id: str,
        source: str | None = None,
        engine: str | None = None,
        limit: int | None = None,
    ) -> list[DiagnosticRecord]:
        tenant = _validate_id(tenant_id, "tenant_id", required=True)
        assert tenant is not None
        clauses = ["tenant_id = ?"]
        params: list[Any] = [tenant]
        if source is not None:
            if source not in DIAGNOSTIC_SOURCES:
                raise MemoryLabV2Error(f"Unsupported diagnostic source: {source!r}")
            clauses.append("source = ?")
            params.append(source)
        if engine is not None:
            clauses.append("engine = ?")
            params.append(_validate_engine(engine))
        sql = (
            "SELECT payload_json FROM diagnostic_records WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC, trace_id DESC, turn_id DESC, record_version DESC"
        )
        if limit is not None:
            if type(limit) is not int or limit < 1 or limit > 500:
                raise MemoryLabV2Error("limit must be an integer between 1 and 500")
            sql += " LIMIT ?"
            params.append(limit)
        with _lab_scope(self, tenant_id):
            rows = self._conn.execute(sql, params).fetchall()
        return [_parse_stored_record(json.loads(r["payload_json"])) for r in rows]

    def list_diagnostics(
        self,
        *,
        tenant_id: str,
        source: str | None = None,
        engine: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        tenant = _validate_id(tenant_id, "tenant_id", required=True)
        assert tenant is not None
        if type(limit) is not int or limit < 1 or limit > 500:
            raise MemoryLabV2Error("limit must be an integer between 1 and 500")
        clauses = ["tenant_id = ?"]
        params: list[Any] = [tenant]
        if source is not None:
            if source not in DIAGNOSTIC_SOURCES:
                raise MemoryLabV2Error(f"Unsupported diagnostic source: {source!r}")
            clauses.append("source = ?")
            params.append(source)
        if engine is not None:
            clauses.append("engine = ?")
            params.append(_validate_engine(engine))
        sql = (
            "SELECT payload_json, metadata_json, record_digest, failure_category FROM diagnostic_records WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC, trace_id DESC, turn_id DESC, record_version DESC LIMIT ?"
        )
        params.append(limit)
        with _lab_scope(self, tenant_id):
            rows = self._conn.execute(sql, params).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            raw = json.loads(row["payload_json"])
            rec = _parse_stored_record(raw)
            summary = summarize_diagnostics(rec)
            items.append(
                {
                    "record": raw,
                    "summary": summary.to_dict(),
                    "failure_category": row["failure_category"] or derive_failure_category(rec),
                    "metadata": json.loads(row["metadata_json"]),
                    "record_digest": row["record_digest"],
                }
            )
        return items

    def summarize(self, *, tenant_id: str, source: str | None = None) -> dict[str, Any]:
        """Billing-deduped internal reference cost summary + 9-category failure breakdown."""
        records = self.list_records(tenant_id=tenant_id, source=source)
        overall = _summarize_diagnostics_bucket(records)
        grouped: dict[DiagnosticSource, list[DiagnosticRecord]] = defaultdict(list)
        for rec in records:
            grouped[rec.source].append(rec)
        by_source: dict[str, dict[str, Any]] = {}
        sources_present: list[str] = []
        for src in DIAGNOSTIC_SOURCES:
            if grouped[src]:
                sources_present.append(src)
                by_source[src] = _summarize_diagnostics_bucket(grouped[src])
        return {
            "contract_version": VERSION,
            "tenant_id": tenant_id,
            "source_filter": source,
            **overall,
            "sources_present": sources_present,
            "has_simulated_data": any(src in ("demo", "staging_replay") for src in sources_present),
            "by_source": by_source,
        }

    def create_blind_batch(
        self,
        tenant_id: str,
        batch_id: str,
        records: Sequence[DiagnosticRecord],
        *,
        assigned_reviewers: Sequence[str],
        deadline_at: str | None = None,
        created_at: str | None = None,
    ) -> list[str]:
        return self.review_store.create_batch(
            tenant_id,
            batch_id,
            records,
            assigned_reviewers=assigned_reviewers,
            deadline_at=deadline_at,
            created_at=created_at,
        )

    def list_blind_items(
        self,
        *,
        tenant_id: str,
        reviewer_id: str,
        batch_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List masked blind review items visible to an authorised reviewer."""
        tenant = _validate_id(tenant_id, "tenant_id", required=True)
        reviewer = _validate_id(reviewer_id, "reviewer_id", required=True)
        assert tenant is not None and reviewer is not None
        if batch_id is not None:
            return self.review_store.list_blind_batch(tenant, batch_id, reviewer_id=reviewer)
        with _lab_scope(self, tenant_id):
            batches = self._conn.execute(
                "SELECT batch_id, assigned_reviewers_json FROM blind_batches WHERE tenant_id = ? ORDER BY created_at DESC",
                (tenant,),
            ).fetchall()
            allowed_batches = [
                b["batch_id"]
                for b in batches
                if reviewer in json.loads(b["assigned_reviewers_json"])
            ]
            if not allowed_batches:
                return []
            placeholders = ",".join("?" for _ in allowed_batches)
            rows = self._conn.execute(
                f"""
                SELECT masked_payload_json FROM blind_items
                WHERE tenant_id = ? AND batch_id IN ({placeholders})
                ORDER BY created_at DESC, blind_id
                """,
                [tenant, *allowed_batches],
            ).fetchall()
            return [json.loads(r["masked_payload_json"]) for r in rows]

    def submit_review(
        self,
        tenant_id: str,
        blind_id: str,
        *,
        reviewer_id: str,
        record_version: int,
        record_digest: str,
        final_answer_verdict: StageVerdictValue,
        stage_verdicts: Mapping[str, StageVerdictValue] | None = None,
        reason_code: str | None = None,
        is_late: bool = False,
        submitted_at: str | None = None,
    ) -> dict[str, Any]:
        return self.review_store.submit_review(
            tenant_id,
            blind_id,
            reviewer_id=reviewer_id,
            record_version=record_version,
            record_digest=record_digest,
            final_answer_verdict=final_answer_verdict,
            stage_verdicts=stage_verdicts,
            reason_code=reason_code,
            is_late=is_late,
            submitted_at=submitted_at,
        )

    def revoke_review(
        self,
        tenant_id: str,
        blind_id: str,
        *,
        reviewer_id: str,
        target_reviewer_id: str | None = None,
        reason_code: str = "blind_review_revoked",
        revoked_at: str | None = None,
    ) -> dict[str, Any]:
        return self.review_store.revoke_review(
            tenant_id,
            blind_id,
            reviewer_id=reviewer_id,
            target_reviewer_id=target_reviewer_id,
            reason_code=reason_code,
            revoked_at=revoked_at,
        )

    def delete_trace(self, *, tenant_id: str, trace_id: str) -> dict[str, int]:
        """Propagate deletion across diagnostic records, blind items, reviews, and review events."""
        tenant = _validate_id(tenant_id, "tenant_id", required=True)
        trace = _validate_id(trace_id, "trace_id", required=True)
        assert tenant is not None and trace is not None
        with _lab_scope(self, tenant_id):
            diag_deleted = self._conn.execute(
                "DELETE FROM diagnostic_records WHERE tenant_id = ? AND trace_id = ?",
                (tenant, trace),
            ).rowcount
            blind_counts = self.review_store.delete_by_trace(tenant, trace)
            self._conn.commit()
        return {
            "diagnostics": diag_deleted,
            "blind_items": blind_counts["items"],
            "blind_reviews": blind_counts["reviews"],
            "blind_events": blind_counts["events"],
        }

    def delete_by_end_user_hash(self, *, tenant_id: str, end_user_hash: str) -> dict[str, int]:
        """Propagate deletion by end_user_hash across diagnostics and blind reviews."""
        tenant = _validate_id(tenant_id, "tenant_id", required=True)
        user_hash = _validate_id(end_user_hash, "end_user_hash", required=True)
        assert tenant is not None and user_hash is not None
        with _lab_scope(self, tenant_id):
            diag_deleted = self._conn.execute(
                "DELETE FROM diagnostic_records WHERE tenant_id = ? AND end_user_hash = ?",
                (tenant, user_hash),
            ).rowcount
            blind_counts = self.review_store.delete_by_end_user_hash(tenant, user_hash)
            self._conn.commit()
        return {
            "diagnostics": diag_deleted,
            "blind_items": blind_counts["items"],
            "blind_reviews": blind_counts["reviews"],
            "blind_events": blind_counts["events"],
        }
