"""Release B conversation runtime and memory lifecycle integration facade.

Connects the real companion conversation flow (`engine.py`, `memory_sweep.py`,
`memory_refresh.py`) to:
- `AgentConfigStore` (`EffectiveConfig` resolution, per-agent isolation & budget checks)
- `EngineRouter` + `MemoryPauseTracker` (single active engine, emergency off, pause/resume)
- `SharingStore` (directional intra-tenant consent with source & target opt-in + revocation)
- `ForgettingService` / `ForgettingStore` (anti-resurrection before retrieval & queued writer dispatch)
- `route_small_talk` (OFF by default, zero classifier calls)
- `time_context` (`observation_at` + timezone-anchored relative dates + latest-version reranking)
- `UnifiedGateway` (all reply & async writer dispatches, no silent fallback to Card V1 or Gemini)
- `memory_lab` (optional metadata-only diagnostic events; never crashes chat or leaks raw text/secrets)

Legacy deployments (where no runtime is installed or an agent has `mode == "legacy_pinned"`)
remain 100% untouched.
"""

from __future__ import annotations

import asyncio

import hashlib
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace as _dc_replace
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Container, Literal

from app.companion import request_diagnostics
from app.companion import config_catalog as catalog
from app.companion import memory_lab, playground
from app.companion.agent_config import Actor, AgentConfig, AgentConfigStore, ClientPolicy, EffectiveConfig
from app.companion.gateway.interface import GatewayRequest, GatewayResponse, UnifiedGateway
from app.companion.lifecycle.forgetting import (
    ActionKind,
    ForgetResult,
    ForgettingService,
    ForgettingStore,
    hash_content,
    hash_ref,
)
from app.companion.lifecycle.runtime_router import (
    DispatchDecision,
    EngineRouter,
    EntryPoint,
    MemoryPauseTracker,
    PairBuffer,
    PendingExchange,
    SmallTalkDecision,
    emergency_memory_off_enabled,
)
from app.companion.lifecycle.sharing import SharingStore
from app.companion.lifecycle.time_context import (
    TemporalRecord,
    build_reply_clock_for_message,
    classify_temporal_kind,
    resolve_relative_time,
)

logger = logging.getLogger(__name__)

_SECRET_SCRUB_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{6,}|AIza[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
_ALLOWED_DIAG_KEYS = frozenset({
    "tenantId",
    "agentId",
    "conversationId",
    "engine",
    "stage",
    "outcome",
    "configurationVersion",
    "policyVersion",
    "modelId",
    "routeId",
    "fundingSource",
    "timingMode",
    "writerRole",
    "writerMode",
    "latencyMs",
    "code",
    "turnSeq",
    "classifierModelCalls",
    "useSmallTalk",
    "flushImmediately",
    "flushIntent",
    "blockedCount",
    "keptCount",
    "at",
})


class ReleaseBDispatchBlockedError(RuntimeError):
    """Raised when a Release B agent cannot dispatch (never falls back to Card V1 or Gemini)."""

    def __init__(
        self,
        message: str,
        *,
        tenant_id: str,
        agent_id: str,
        engine: str,
        reasons: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.tenant_id = tenant_id
        self.agent_id = agent_id
        self.engine = engine
        self.reasons = tuple(reasons)


@dataclass(frozen=True)
class SharedSubscription:
    """Directional intra-tenant subscription checked on every retrieval."""

    source_agent_id: str
    data_category: str
    purpose: str
    consent_scope: str
    profile_id: str = "default"


@dataclass(frozen=True)
class QueuedWriterJob:
    """Delayed async writer job checked against pause & anti-resurrection gates before dispatch."""

    job_id: str
    tenant_id: str
    agent_id: str
    end_user_id: str
    conversation_id: str | None
    engine: str
    writer_mode: Literal["single", "specialised"]
    writer_role: str
    model_id: str
    exchanges: tuple[PendingExchange, ...]
    observation_at: datetime
    timezone_name: str
    created_at: datetime
    flush_reason: str
    config_version: int
    idempotency_key: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class WriterJobOutcome:
    job_id: str
    status: Literal["dispatched", "skipped", "blocked"]
    model_id: str
    writer_role: str
    reason: str | None = None
    stored_count: int = 0
    blocked_resurrection_count: int = 0
    response: GatewayResponse | None = None


@dataclass(frozen=True)
class ExchangeDispatchResult:
    status: Literal["dispatched", "buffered", "skipped", "blocked"]
    engine: str
    timing_mode: str
    flush_immediately: bool
    flush_intent: str | None
    queued_jobs: tuple[QueuedWriterJob, ...] = ()
    outcomes: tuple[WriterJobOutcome, ...] = ()
    reason: str | None = None


def _ensure_aware(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _writer_config_block_reasons(
    effective: EffectiveConfig,
    *,
    model_id: str | None = None,
) -> tuple[str, ...]:
    """Return block reasons when settings or a queued job's writer model cannot dispatch."""
    retired = [r for r in effective.unavailable_reasons if r.startswith("writer_model_retired:")]
    checked_model = model_id if model_id is not None else (
        effective.writer_model_id if effective.writer_mode == "single" else None
    )
    if checked_model and not retired:
        entry = catalog.find_model(checked_model)
        if entry is None or not entry.can_write:
            retired.append(f"writer_model_retired:{checked_model}")
    if retired:
        return tuple(retired)
    if effective.mode == "configuration_required":
        return effective.unavailable_reasons or ("configuration_required",)
    return ()


def _route_to_provider_name(route_id: str | None) -> str:
    if route_id == "direct_google":
        return "google"
    if route_id == "direct_anthropic":
        return "anthropic"
    return "openrouter"


def _scrub_safe_metadata(record: dict[str, Any]) -> dict[str, Any]:
    """Allowlist metadata-only keys and scrub any accidental secret pattern."""
    clean: dict[str, Any] = {}
    for k, v in record.items():
        if k not in _ALLOWED_DIAG_KEYS:
            continue
        if isinstance(v, str):
            clean[k] = _SECRET_SCRUB_RE.sub("[REDACTED]", v)[:200]
        elif isinstance(v, (int, float, bool)) or v is None:
            clean[k] = v
    return clean


def _extract_reply_text_and_calls(result: Any) -> tuple[str | None, list[dict]]:
    """Assistant text and tool calls from an AdapterResult (transports already normalize providers)."""
    output = getattr(result, "output", None)
    calls = list(output) if getattr(result, "role", None) == "tools" and isinstance(output, list) else []
    text = getattr(result, "text", None)
    if not isinstance(text, str):
        text = output if isinstance(output, str) else None
    return text, calls


def _extract_writer_records(result: Any) -> list[dict[str, Any]]:
    """Candidate memory records from a writer AdapterResult (parsed JSON, or a JSON string)."""
    val: Any = getattr(result, "output", None)
    if isinstance(val, str):
        try:
            val = json.loads(val)
        except ValueError:
            return []
    if isinstance(val, dict):
        val = next((val[k] for k in ("memories", "records", "facts") if isinstance(val.get(k), list)), [])
    if not isinstance(val, list):
        return []
    return [r for r in val if isinstance(r, dict) and isinstance(r.get("text"), str) and r["text"].strip()]


class InMemoryEngineStore:
    """Thread-safe namespaced memory store implementing `StorageAdapter` for Release B.

    Strict isolation key: `(tenant_id, agent_id, end_user_id, engine)`.
    Holds Mem0 OSS Native items.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: dict[tuple[str, str, str, str], list[TemporalRecord]] = {}
        self._mem_meta: dict[tuple[str, str, str, str], dict[str, dict[str, Any]]] = {}

    def _ns(self, tenant_id: str, agent_id: str, end_user_id: str, engine: str) -> tuple[str, str, str, str]:
        return (tenant_id, agent_id, end_user_id, engine)

    def put_record(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        end_user_id: str,
        engine: str,
        record: TemporalRecord,
        category: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TemporalRecord:
        ns = self._ns(tenant_id, agent_id, end_user_id, engine)
        with self._lock:
            existing = self._records.get(ns, [])
            # Mem0 OSS Native: store plainly, no added schema or versioning fields
            next_list = [*existing, record]
            stored = record
            self._records[ns] = next_list
            meta_map = self._mem_meta.setdefault(ns, {})
            meta: dict[str, Any] = dict(metadata or {})
            meta_map[stored.fact_id] = meta
            return stored

    def list_records(
        self,
        tenant_id: str,
        agent_id: str,
        end_user_id: str,
        engine: str | None = None,
    ) -> list[TemporalRecord]:
        with self._lock:
            out: list[TemporalRecord] = []
            for (tid, aid, uid, eng), recs in self._records.items():
                if tid == tenant_id and aid == agent_id and uid == end_user_id:
                    if engine is None or eng == engine:
                        out.extend(recs)
            return out

    def get_metadata(
        self,
        tenant_id: str,
        agent_id: str,
        end_user_id: str,
        engine: str,
        fact_id: str,
    ) -> dict[str, Any]:
        ns = self._ns(tenant_id, agent_id, end_user_id, engine)
        with self._lock:
            return dict(self._mem_meta.get(ns, {}).get(fact_id) or {})

    def resolve_by_id(
        self,
        tenant_id: str,
        end_user_id: str,
        source_agent_id: str,
        source_memory_id: str,
    ) -> str | None:
        with self._lock:
            for (tid, aid, uid, _eng), recs in self._records.items():
                if tid != tenant_id or aid != source_agent_id or uid != end_user_id:
                    continue
                for rec in recs:
                    if rec.fact_id == source_memory_id and rec.status == "active":
                        return rec.text
        return None

    # --- StorageAdapter protocol for ForgettingService ---

    def delete_target(
        self,
        tenant_id: str,
        end_user_id: str,
        action_kind: ActionKind,
        *,
        target_id: str | None,
        content_hash: str | None,
        cutoff_at: str,
        replacement_text: str | None,
    ) -> bool:
        cutoff = _ensure_aware(datetime.fromisoformat(cutoff_at))
        t_hash = hash_ref(target_id) if target_id else None
        with self._lock:
            for ns, recs in list(self._records.items()):
                tid, _aid, uid, _eng = ns
                if tid != tenant_id or uid != end_user_id:
                    continue
                kept: list[TemporalRecord] = []
                meta_map = self._mem_meta.get(ns, {})
                for rec in recs:
                    drop = False
                    if action_kind in ("erase_all", "delete_chat_history"):
                        if _ensure_aware(rec.observation_at) <= cutoff:
                            drop = True
                    else:
                        if target_id and rec.fact_id == target_id:
                            drop = True
                        elif t_hash and hash_ref(rec.fact_id) == t_hash:
                            drop = True
                        elif content_hash and hash_content(rec.text) == content_hash:
                            drop = True
                    if drop:
                        meta_map.pop(rec.fact_id, None)
                    else:
                        kept.append(rec)
                self._records[ns] = kept
                if action_kind == "correct" and replacement_text and len(kept) < len(recs):
                    now = datetime.now(timezone.utc)
                    new_rec = TemporalRecord(
                        fact_id=f"mem_{uuid.uuid4().hex[:10]}",
                        text=replacement_text,
                        observation_at=now,
                        timezone="UTC",
                        is_correction=True,
                    )
                    self._records[ns].append(new_rec)
        return True

    def verify_absent(
        self,
        tenant_id: str,
        end_user_id: str,
        action_kind: ActionKind,
        *,
        target_id: str | None,
        content_hash: str | None,
        cutoff_at: str,
    ) -> bool:
        cutoff = _ensure_aware(datetime.fromisoformat(cutoff_at))
        t_hash = hash_ref(target_id) if target_id else None
        with self._lock:
            for (tid, _aid, uid, _eng), recs in self._records.items():
                if tid != tenant_id or uid != end_user_id:
                    continue
                for rec in recs:
                    if action_kind in ("erase_all", "delete_chat_history"):
                        if _ensure_aware(rec.observation_at) <= cutoff:
                            return False
                    else:
                        if target_id and rec.fact_id == target_id:
                            return False
                        if t_hash and hash_ref(rec.fact_id) == t_hash:
                            return False
                        if content_hash and hash_content(rec.text) == content_hash:
                            return False
        return True


class ReleaseBTurnSession:
    """Per-turn adapter attached as `companion['_release_b']` in `engine.py`."""

    searches: bool = False
    strict_lookup: bool = False

    def __init__(
        self,
        runtime: ReleaseBRuntime,
        *,
        tenant_id: str,
        companion: dict,
        conversation: dict,
        end_user_id: str,
        message: str,
        effective: EffectiveConfig,
        decision: DispatchDecision,
        observation_at: datetime,
        timezone_name: str,
    ) -> None:
        self.runtime = runtime
        self.tenant_id = tenant_id
        self.companion = companion
        self.agent_id = companion["id"]
        self.conversation = conversation
        self.conversation_id = conversation["id"]
        self.end_user_id = end_user_id
        self.message = message
        self.effective = effective
        self.decision = decision
        self.observation_at = _ensure_aware(observation_at)
        self.timezone_name = timezone_name
        self.reply_clock = build_reply_clock_for_message(self.observation_at, self.timezone_name)
        self._call_counter = 0
        self._turn_id = uuid.uuid4().hex[:12]
        self.model_used: str | None = None   # the model that answered the last call, for the live trace

    async def context_for(
        self,
        tenant_id: str,
        companion_id: str,
        end_user_id: str,
        message: str,
        *,
        companion: dict | None = None,
        person: dict | None = None,
        rewrite=None,
    ) -> str:
        # Retrieval may embed the message over HTTP (a blocking client): off the event loop, so one slow
        # provider never stalls every other chat and webhook. to_thread keeps the Memory Lab context.
        return await asyncio.to_thread(
            self.runtime.retrieve_context,
            tenant_id=tenant_id,
            companion=companion or self.companion,
            end_user_id=end_user_id,
            message=message,
            effective=self.effective,
            decision=self.decision,
            observation_at=self.observation_at,
            conversation_id=self.conversation_id,
        )

    async def chat(self, prompt: list[dict], tools: list[dict] | None = None, *,
                   max_tokens: int | None = None, temperature: float | None = None):
        self._call_counter += 1
        idem = f"rb-reply:{self.tenant_id}:{self.agent_id}:{self.conversation_id}:{self._turn_id}:{self._call_counter}"
        response = await asyncio.to_thread(   # blocking HTTP: keep it off the event loop
            self.runtime.dispatch_reply,
            tenant_id=self.tenant_id,
            companion=self.companion,
            end_user_id=self.end_user_id,
            message=self.message,
            prompt=prompt,
            effective=self.effective,
            decision=self.decision,
            idempotency_key=idem,
            conversation_id=self.conversation_id,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        self.model_used = response.result.model_id
        playground.answered_by(self.model_used)
        text, calls = _extract_reply_text_and_calls(response.result)
        if tools is not None:
            return text, calls
        return text

    async def record_saved_turn(
        self,
        user_row: dict | None,
        assistant_row: dict | None,
        *,
        user_message: str,
        assistant_message: str,
    ) -> ExchangeDispatchResult:
        from .memory_privacy import scrub_exchange_for_memory_writer

        clean_user, clean_assistant, _ = scrub_exchange_for_memory_writer(
            user_message,
            assistant_message,
        )
        dispatch = await asyncio.to_thread(
            self.runtime.record_and_schedule_exchange,
            tenant_id=self.tenant_id,
            companion=self.companion,
            end_user_id=self.end_user_id,
            user_message=clean_user,
            assistant_message=clean_assistant,
            observation_at=self.observation_at,
            timezone_name=self.timezone_name,
            conversation_id=self.conversation_id,
            effective=self.effective,
            # The saved user message's own id: a retried save of the same turn is the same exchange.
            exchange_id=str(user_row["id"]) if user_row and user_row.get("id") else None,
        )
        request_diagnostics.memory_write(dispatch.status)
        if dispatch.status == "blocked" or any(job.status == "blocked" for job in dispatch.outcomes):
            request_diagnostics.failed("memory_write")
        return dispatch


def _note_supplied(memories: list[tuple]) -> None:
    """Tell a Playground request which memories reached the prompt, as (id, text, date, score[, categories])."""
    if playground.current() is None:
        return
    playground.used_memories(len(memories))
    rows = []
    for item in memories:
        record_id, text, when, score = item[:4]
        categories = item[4] if len(item) > 4 else ()
        row: dict = {"id": record_id, "text": text}
        if when:
            row["date"] = when.isoformat() if isinstance(when, datetime) else str(when)
        if score is not None:
            row["score"] = score
        if categories:
            row["categories"] = list(categories)
        rows.append(row)
    playground.supplied(rows)


NOT_KEPT_WHEN_SAID = ("emergency_off", "memory_disabled", "message_in_off_period")


class ReleaseBRuntime:
    """Central Release B runtime orchestrator (offline-capable, injectable gateway & stores)."""

    def __init__(
        self,
        *,
        config_store: AgentConfigStore,
        gateway: UnifiedGateway,
        pause_tracker: MemoryPauseTracker | None = None,
        sharing_store: SharingStore | None = None,
        forgetting_store: ForgettingStore | None = None,
        memory_store: InMemoryEngineStore | None = None,
        lab_sink: Callable[[dict[str, Any]], None] | None = None,
        budget_checker: Callable[[str, str], bool] | None = None,
        spend_checker: Callable[[str], tuple[str, ...]] | None = None,
        estimated_reply_pico: int = 10_000_000_000,
        estimated_writer_pico: int = 5_000_000_000,
        auto_dispatch_writers: bool = True,
        memory_service=None,
    ) -> None:
        self.config_store = config_store
        self.gateway = gateway
        self.pause_tracker = pause_tracker or MemoryPauseTracker()
        self.router = EngineRouter(self.pause_tracker)
        self.sharing_store = sharing_store or SharingStore()
        self.forgetting_store = forgetting_store or ForgettingStore()
        self.forgetting_service = ForgettingService(self.forgetting_store)
        self.memory_store = memory_store or InMemoryEngineStore()
        self.lab_sink = lab_sink
        self.budget_checker = budget_checker
        # tenant -> reasons it may not spend now (halted, charges held); () = may spend. Checked on every turn,
        # before the knowledge search, rewrite or chips run, so a stopped client spends nothing at all.
        # Defaults to the gateway's own ledger, so no runtime that can spend is built without this check.
        self.spend_checker = spend_checker or getattr(getattr(gateway, "_ledger", None), "spend_block", None)
        self.estimated_reply_pico = int(estimated_reply_pico)
        self.estimated_writer_pico = int(estimated_writer_pico)
        self.auto_dispatch_writers = bool(auto_dispatch_writers)
        # Production: the real engines behind release_b_engines.service.MemoryService. Without it, only the
        # test-only record store below exists, and release_b_bootstrap refuses to start that in production.
        self.memory_service = memory_service

        self._lock = threading.RLock()
        self._buffers: dict[tuple[str, str, str], PairBuffer] = {}
        self._turn_seq: dict[tuple[str, str, str], int] = {}
        self._subscriptions: dict[tuple[str, str], list[SharedSubscription]] = {}
        self._queued_jobs: list[QueuedWriterJob] = []

    # --- Diagnostics (safe metadata-only, NEVER crashes chat) ---

    def _emit_diag(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        engine: str,
        stage: str,
        outcome: str,
        conversation_id: str | None = None,
        config_version: int | None = None,
        policy_version: int | None = None,
        model_id: str | None = None,
        route_id: str | None = None,
        funding_source: str | None = None,
        timing_mode: str | None = None,
        writer_role: str | None = None,
        writer_mode: str | None = None,
        latency_ms: int | None = None,
        code: str | None = None,
        turn_seq: int | None = None,
        classifier_model_calls: int = 0,
        use_small_talk: bool | None = None,
        flush_immediately: bool | None = None,
        flush_intent: str | None = None,
        blocked_count: int | None = None,
        kept_count: int | None = None,
    ) -> None:
        try:
            record = _scrub_safe_metadata({
                "tenantId": tenant_id,
                "agentId": agent_id,
                "conversationId": conversation_id,
                "engine": engine,
                "stage": stage,
                "outcome": outcome,
                "configurationVersion": config_version,
                "policyVersion": policy_version,
                "modelId": model_id,
                "routeId": route_id,
                "fundingSource": funding_source,
                "timingMode": timing_mode,
                "writerRole": writer_role,
                "writerMode": writer_mode,
                "latencyMs": latency_ms,
                "code": code,
                "turnSeq": turn_seq,
                "classifierModelCalls": classifier_model_calls,
                "useSmallTalk": use_small_talk,
                "flushImmediately": flush_immediately,
                "flushIntent": flush_intent,
                "blockedCount": blocked_count,
                "keptCount": kept_count,
                "at": datetime.now(timezone.utc).isoformat(),
            })
            if self.lab_sink is not None:
                self.lab_sink(record)
            if engine == "mem0_oss" and memory_lab.configured(tenant_id):
                scope = SimpleNamespace(tenant_id=tenant_id, agent_id=agent_id, conversation_id=conversation_id)
                memory_lab.emit(
                    scope,
                    engine,
                    stage,
                    outcome,
                    configuration=(f"v{config_version}" if config_version is not None else None),
                    code=code,
                    model=model_id,
                    latency=latency_ms,
                )
        except Exception as exc:
            logger.debug("release_b diagnostic emission suppressed (%s)", type(exc).__name__)

    def _record_lab_v2(self, effective: EffectiveConfig, *, conversation_id: str | None, requested_model: str,
                       latency_ms: int, response: GatewayResponse | None) -> None:
        """One metadata-only Memory Lab v2 record per reply call, for turns the lab already tracks."""
        try:
            origin = memory_lab.origin_for(effective.tenant_id)
            if not origin:
                return
            from .memory_lab_v2 import build_diagnostic_record
            result = response.result if response else None
            usage = result.usage.sanitized_usage if result else {}
            tokens = {name: usage.get(key) if type(usage.get(key)) is int else None
                      for name, key in (("input", "prompt_tokens"), ("output", "completion_tokens"))}
            memory_lab.record_release_b_diagnostic(build_diagnostic_record(
                tenant_id=effective.tenant_id,
                trace_id=origin[2],
                turn_id=f"{origin[2]}-{uuid.uuid4().hex[:8]}",
                source=origin[1],
                engine=effective.engine,
                agent_id=effective.agent_id,
                conversation_id=conversation_id,
                configuration_version=f"v{effective.config_version}",
                requested_model=requested_model,
                actual_model=result.model_id if result else None,
                route_id=result.route_id if result else None,
                funding_source=response.funding_source if response else None,
                timings_ms={"reply": latency_ms},
                token_usage=tokens,
                fallback_reason="model_fallback" if response and len(response.attempted_models) > 1 else None,
                ledger_status="settled" if response else "not_recorded",
                cost_usd_reference=result.usage.total_cost_pico / 1e12 if result else None,
                operation_completed=response is not None,
            ))
        except Exception as exc:
            logger.debug("release_b lab record suppressed (%s)", type(exc).__name__)

    # --- Resolution & ownership guards ---

    def owns_agent(self, tenant_id: str, companion: dict | None) -> bool:
        """True iff this agent has a Release B config (any non-legacy engine, so a retired one is still owned
        and refused at dispatch instead of falling back to the legacy card engine)."""
        if not tenant_id or not companion or not companion.get("id"):
            return False
        cfg = self.config_store.get_agent_config_internal(tenant_id, str(companion["id"]))
        return cfg is not None and cfg.engine not in catalog.LEGACY_ENGINES

    def resolve_effective(
        self,
        tenant_id: str,
        companion: dict | None,
        *,
        end_user_id: str | None = None,
        budget_ok: bool | None = None,
    ) -> EffectiveConfig | None:
        if not tenant_id or not companion or not companion.get("id"):
            return None
        agent_id = str(companion["id"])
        cfg = self.config_store.get_agent_config_internal(tenant_id, agent_id)
        if cfg is None:
            return None
        b_ok = (
            budget_ok
            if budget_ok is not None
            else (self.budget_checker(tenant_id, agent_id) if self.budget_checker else True)
        )
        eff = self.config_store.resolve_effective(
            tenant_id,
            agent_id,
            legacy_companion=companion,
            budget_ok=b_ok,
        )
        if eff.mode == "legacy_pinned":
            return None
        blocked = self.spending_block(tenant_id)
        if blocked:
            eff = _dc_replace(eff, dispatch_allowed=False,
                                      unavailable_reasons=tuple(eff.unavailable_reasons) + blocked)
        return eff

    def spending_block(self, tenant_id: str) -> tuple[str, ...]:
        """() when this client may spend; otherwise why not. A checker that fails counts as a block."""
        if self.spend_checker is None:
            return ()
        try:
            return tuple(self.spend_checker(tenant_id))
        except Exception as exc:
            logger.warning("release_b: spending check failed for %s (%s); refusing", tenant_id, type(exc).__name__)
            return ("spending_check_failed",)

    def _require_policy_and_agent(self, tenant_id: str, agent_id: str, engine: str) -> tuple[ClientPolicy, AgentConfig]:
        policy = self.config_store.get_policy_internal(tenant_id)
        agent = self.config_store.get_agent_config_internal(tenant_id, agent_id)
        if policy is None or agent is None:
            raise ReleaseBDispatchBlockedError(
                "Release B policy or agent configuration missing",
                tenant_id=tenant_id,
                agent_id=agent_id,
                engine=engine,
                reasons=("configuration_missing",),
            )
        return policy, agent

    def ensure_dispatch_allowed(self, effective: EffectiveConfig) -> None:
        """Fail-closed gate: refuse dispatch when blocked/configuration_required/missing-cred/budget-stopped."""
        if not effective.dispatch_allowed or effective.mode == "configuration_required":
            reasons = effective.unavailable_reasons or (effective.mode,)
            self._emit_diag(
                tenant_id=effective.tenant_id,
                agent_id=effective.agent_id,
                engine=effective.engine,
                stage="reply_validation",
                outcome="failed",
                config_version=effective.config_version,
                policy_version=effective.policy_version,
                code="reply_failed",
            )
            raise ReleaseBDispatchBlockedError(
                f"Release B dispatch refused for agent={effective.agent_id!r}: {', '.join(reasons)}",
                tenant_id=effective.tenant_id,
                agent_id=effective.agent_id,
                engine=effective.engine,
                reasons=reasons,
            )

    # --- Memory pause / resume helpers ---

    def set_memory_enabled(
        self,
        tenant_id: str,
        agent_id: str,
        actor: Actor,
        enabled: bool,
        *,
        at: datetime | None = None,
        expected_version: int | None = None,
    ) -> AgentConfig:
        ts = _ensure_aware(at)
        current = self.config_store.get_agent_config_internal(tenant_id, agent_id)
        if current is None:
            raise ValueError(f"Agent config not found for {tenant_id}/{agent_id}")
        ver = expected_version if expected_version is not None else current.config_version
        updated = self.config_store.update_agent_config(
            tenant_id,
            agent_id,
            {"memory_enabled": bool(enabled)},
            actor,
            expected_version=ver,
        )
        if not enabled:
            self.pause_tracker.record_pause(tenant_id, agent_id, ts, reason="memory_disabled")
        else:
            self.pause_tracker.record_resume(tenant_id, agent_id, ts)
        return updated

    # --- Sharing subscriptions ---

    def register_shared_subscription(
        self,
        tenant_id: str,
        target_agent_id: str,
        subscription: SharedSubscription,
    ) -> None:
        with self._lock:
            self._subscriptions.setdefault((tenant_id, target_agent_id), []).append(subscription)

    # --- Turn session creation ---

    def create_turn_session(
        self,
        *,
        tenant_id: str,
        companion: dict,
        conversation: dict,
        end_user_id: str,
        message: str,
        observation_at: datetime | None = None,
        timezone_name: str = "UTC",
        effective: EffectiveConfig | None = None,
    ) -> ReleaseBTurnSession:
        eff = effective or self.resolve_effective(tenant_id, companion, end_user_id=end_user_id)
        if eff is None:
            raise ReleaseBDispatchBlockedError(
                "No Release B configuration found for agent",
                tenant_id=tenant_id,
                agent_id=str(companion.get("id") or ""),
                engine="unknown",
                reasons=("configuration_missing",),
            )
        self.ensure_dispatch_allowed(eff)
        obs = _ensure_aware(observation_at)
        decision = self.router.route(
            eff,
            entry_point="reply",
            message_text=message,
            message_at=obs,
        )
        if decision.small_talk_decision is not None:
            self._emit_diag(
                tenant_id=tenant_id,
                agent_id=eff.agent_id,
                conversation_id=conversation.get("id"),
                engine=eff.engine,
                stage="reply_context",
                outcome="passed",
                config_version=eff.config_version,
                policy_version=eff.policy_version,
                model_id=decision.selected_reply_model_id,
                classifier_model_calls=decision.classifier_model_calls,
                use_small_talk=decision.small_talk_decision.use_small_talk,
            )
        return ReleaseBTurnSession(
            self,
            tenant_id=tenant_id,
            companion=companion,
            conversation=conversation,
            end_user_id=end_user_id,
            message=message,
            effective=eff,
            decision=decision,
            observation_at=obs,
            timezone_name=timezone_name or "UTC",
        )

    # --- Retrieval (with pause, emergency off, forgetting, sharing & temporal reranking) ---

    def retrieve_context(
        self,
        *,
        tenant_id: str,
        companion: dict,
        end_user_id: str,
        message: str,
        effective: EffectiveConfig | None = None,
        decision: DispatchDecision | None = None,
        observation_at: datetime | None = None,
        conversation_id: str | None = None,
        limit: int = 8,
    ) -> str:
        eff = effective or self.resolve_effective(tenant_id, companion, end_user_id=end_user_id)
        if eff is None:
            return ""
        obs = _ensure_aware(observation_at)
        dec = decision or self.router.route(
            eff,
            entry_point="reply",
            message_text=message,
            message_at=obs,
        )
        stage = "native_search"
        if not dec.run_long_term_retrieval:
            self._emit_diag(
                tenant_id=tenant_id,
                agent_id=eff.agent_id,
                conversation_id=conversation_id,
                engine=eff.engine,
                stage=stage,
                outcome="skipped",
                config_version=eff.config_version,
                code="eligibility_skipped",
                kept_count=0,
            )
            request_diagnostics.retrieved(prepared=0)
            _note_supplied([])
            return ""

        if self.memory_service is not None:
            from .release_b_engines.contract import Owner
            turn_key = hashlib.sha256(f"{conversation_id}|{obs.isoformat()}|{message}".encode()).hexdigest()[:24]
            got = self.memory_service.retrieve(
                eff, Owner(tenant_id, eff.agent_id, end_user_id, conversation_id), message,
                now=obs, turn_key=turn_key, limit=limit)
            request_diagnostics.retrieved(prepared=len(got.items))
            _note_supplied([(i.record_id, i.text, i.created_at, i.score, i.categories) for i in got.items])
            return got.context_text

        all_records = self.memory_store.list_records(tenant_id, eff.agent_id, end_user_id, eff.engine)
        # Anti-resurrection filter BEFORE reranking/prompt assembly
        filtered_dicts = self.forgetting_store.filter_items(
            tenant_id,
            end_user_id,
            [
                {"id": r.fact_id, "text": r.text, "timestamp": r.observation_at, "record": r}
                for r in all_records
            ],
            source="cache",
        )
        allowed_records: list[TemporalRecord] = [d["record"] for d in filtered_dicts]
        blocked_count = len(all_records) - len(allowed_records)

        selected = allowed_records[-limit:]

        lines = [f"- {rec.text}" for rec in selected]
        supplied = [(rec.fact_id, rec.text, rec.observation_at, None) for rec in selected]

        # Directional intra-tenant shared references (BOTH source & target sharing_enabled required!)
        with self._lock:
            subs = list(self._subscriptions.get((tenant_id, eff.agent_id), ()))
        for sub in subs:
            source_cfg = self.resolve_effective(
                tenant_id,
                {"id": sub.source_agent_id},
                end_user_id=end_user_id,
            )
            if source_cfg is None:
                continue
            shared = self.sharing_store.resolve_shared_references(
                tenant_id=tenant_id,
                end_user_id=end_user_id,
                profile_id=sub.profile_id,
                source_agent_id=sub.source_agent_id,
                target_agent_id=eff.agent_id,
                data_category=sub.data_category,
                purpose=sub.purpose,
                consent_scope=sub.consent_scope,
                resolver=self.memory_store.resolve_by_id,
                is_blocked=lambda tid, uid, mid, txt: self.forgetting_store.is_blocked(
                    tid, uid, source="shared_copy", text=txt, target_id=mid
                ).blocked,
                target_config=eff,
                source_config=source_cfg,
                now=obs,
            )
            for item in shared:
                lines.append(f"- [shared:{item.source_agent_id}] {item.content}")
                supplied.append((None, item.content, None, None))

        self._emit_diag(
            tenant_id=tenant_id,
            agent_id=eff.agent_id,
            conversation_id=conversation_id,
            engine=eff.engine,
            stage=stage,
            outcome="passed" if lines else "skipped",
            config_version=eff.config_version,
            code=(None if lines else "no_memory"),
            blocked_count=blocked_count,
            kept_count=len(lines),
        )
        request_diagnostics.retrieved(len(all_records), prepared=len(supplied))
        _note_supplied(supplied)
        return "\n".join(lines)

    # --- Reply dispatch through UnifiedGateway ---

    def dispatch_reply(
        self,
        *,
        tenant_id: str,
        companion: dict,
        end_user_id: str,
        message: str,
        prompt: list[dict],
        effective: EffectiveConfig,
        decision: DispatchDecision,
        idempotency_key: str,
        conversation_id: str | None = None,
        tools: list[dict] | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> GatewayResponse:
        self.ensure_dispatch_allowed(effective)
        policy, agent = self._require_policy_and_agent(tenant_id, effective.agent_id, effective.engine)
        if agent.config_version != effective.config_version and agent.engine == effective.engine:
            # Settings saved while this reply was running: it finishes on the models it started with.
            # The client's policy above is still today's, so a model since blocked is still refused.
            agent = _dc_replace(
                agent, reply_model_id=effective.reply_model_id,
                reply_fallback_chain=effective.reply_fallback_chain,
                small_talk_enabled=effective.small_talk_enabled,
                small_talk_model_id=effective.small_talk_model_id)

        use_small_talk = bool(
            decision.small_talk_decision is not None and decision.small_talk_decision.use_small_talk
        )
        role: Literal["reply", "tools", "small_talk"] = (
            "tools" if tools else ("small_talk" if use_small_talk else "reply")
        )
        selected_model = decision.selected_reply_model_id or effective.reply_model_id
        if not selected_model:
            raise ReleaseBDispatchBlockedError(
                "No reply model configured",
                tenant_id=tenant_id,
                agent_id=effective.agent_id,
                engine=effective.engine,
                reasons=("reply_model_missing",),
            )

        payload: dict[str, Any] = {
            "messages": prompt,
            "language": effective.language,
            "engine": effective.engine,
            "max_tokens": max_tokens or REPLY_MAX_OUTPUT_TOKENS,
        }
        # Legacy replies only ever used Google models; others may refuse a sampling setting.
        if temperature is not None and selected_model.startswith("google/"):
            payload["temperature"] = temperature
        if tools:
            payload["tools"] = tools
        from app.companion.release_b_engines.contract import ProviderCallBlocked
        from app.companion.release_b_engines.provider_calls import _messages_bytes, reservation_bound_pico
        try:   # the worst this reply can cost, from the catalogue price; unknown price = not sent
            bound = reservation_bound_pico(selected_model, role="reply", input_text=_messages_bytes(prompt)
                                           + json.dumps(tools or [], ensure_ascii=False),
                                           max_output_tokens=payload["max_tokens"])
        except ProviderCallBlocked as exc:
            raise ReleaseBDispatchBlockedError(
                f"Reply refused before sending: {exc.code}", tenant_id=tenant_id, agent_id=effective.agent_id,
                engine=effective.engine, reasons=(exc.code,)) from exc

        req = GatewayRequest(
            tenant_id=tenant_id,
            agent_id=effective.agent_id,
            role=role,
            model_id=selected_model,
            payload=payload,
            estimated_pico=bound,
            idempotency_key=idempotency_key,
            expected_engine=effective.engine,
            required_language=effective.language,
        )
        started = time.monotonic()
        try:
            response = self.gateway.dispatch(req, policy=policy, agent=agent)
        except Exception:
            latency_ms = int((time.monotonic() - started) * 1000)
            self._emit_diag(
                tenant_id=tenant_id,
                agent_id=effective.agent_id,
                conversation_id=conversation_id,
                engine=effective.engine,
                stage="reply_generation",
                outcome="failed",
                config_version=effective.config_version,
                policy_version=effective.policy_version,
                model_id=selected_model,
                latency_ms=latency_ms,
                code="reply_failed",
                classifier_model_calls=decision.classifier_model_calls,
                use_small_talk=use_small_talk,
            )
            self._record_lab_v2(effective, conversation_id=conversation_id, requested_model=selected_model,
                                latency_ms=latency_ms, response=None)
            raise

        latency_ms = int((time.monotonic() - started) * 1000)
        self._record_lab_v2(effective, conversation_id=conversation_id, requested_model=selected_model,
                            latency_ms=latency_ms, response=response)
        self._emit_diag(
            tenant_id=tenant_id,
            agent_id=effective.agent_id,
            conversation_id=conversation_id,
            engine=effective.engine,
            stage="reply_generation",
            outcome="passed",
            config_version=effective.config_version,
            policy_version=effective.policy_version,
            model_id=response.result.model_id,
            route_id=response.result.route_id,
            funding_source=response.funding_source,
            latency_ms=latency_ms,
            classifier_model_calls=decision.classifier_model_calls,
            use_small_talk=use_small_talk,
        )
        return response

    # --- Post-save exchange buffering, timing & writer job creation ---

    def _build_writer_jobs(
        self,
        *,
        effective: EffectiveConfig,
        end_user_id: str,
        conversation_id: str | None,
        exchanges: tuple[PendingExchange, ...],
        flush_reason: str,
    ) -> list[QueuedWriterJob]:
        if not exchanges:
            return []
        latest = exchanges[-1]
        now = datetime.now(timezone.utc)
        jobs: list[QueuedWriterJob] = []

        if effective.engine != "mem0_oss":
            raise ReleaseBDispatchBlockedError(
                f"Unsupported memory engine {effective.engine!r}: no memory writer job was built",
                tenant_id=effective.tenant_id,
                agent_id=effective.agent_id,
                engine=effective.engine,
                reasons=(f"engine_unsupported:{effective.engine}",),
            )
        block_reasons = _writer_config_block_reasons(effective)
        if block_reasons:
            raise ReleaseBDispatchBlockedError(
                f"Release B writer refused for agent={effective.agent_id!r}: {', '.join(block_reasons)}",
                tenant_id=effective.tenant_id,
                agent_id=effective.agent_id,
                engine=effective.engine,
                reasons=block_reasons,
            )
        # Mem0 OSS Native: single writer
        model_id = effective.writer_model_id
        if not model_id:
            return []
        payload = {
            "engine": "mem0_oss",
            "schema": "mem0_native",
            "messages": [
                {
                    "turn_seq": ex.turn_seq,
                    "user": ex.user_message,
                    "assistant": ex.assistant_message,
                    "observation_at": ex.observation_at.isoformat(),
                    "timezone": ex.timezone,
                }
                for ex in exchanges
            ],
            "language": effective.language,
        }
        job_id = f"wj_{uuid.uuid4().hex[:12]}"
        jobs.append(
            QueuedWriterJob(
                job_id=job_id,
                tenant_id=effective.tenant_id,
                agent_id=effective.agent_id,
                end_user_id=end_user_id,
                conversation_id=conversation_id,
                engine="mem0_oss",
                writer_mode="single",
                writer_role="native_single",
                model_id=model_id,
                exchanges=exchanges,
                observation_at=latest.observation_at,
                timezone_name=latest.timezone,
                created_at=now,
                flush_reason=flush_reason,
                config_version=effective.config_version,
                idempotency_key=f"rb-writer:{effective.tenant_id}:{effective.agent_id}:mem0:{job_id}",
                payload=payload,
            )
        )
        return jobs

    def _get_or_create_buffer(self, effective: EffectiveConfig, end_user_id: str) -> PairBuffer:
        key = (effective.tenant_id, effective.agent_id, end_user_id)
        raw_timing = effective.extraction_timing or {}
        mode = raw_timing.get("mode") or "per_exchange"
        if mode not in ("per_exchange", "batch"):
            mode = "per_exchange"
        with self._lock:
            buf = self._buffers.get(key)
            if buf is None or buf.timing_mode != mode:
                buf = PairBuffer(
                    timing_mode=mode,
                    batch_size=raw_timing.get("batch_size"),
                    inactivity_seconds=raw_timing.get("inactivity_seconds"),
                    max_delay_seconds=raw_timing.get("max_delay_seconds"),
                )
                self._buffers[key] = buf
            else:
                buf.batch_size = raw_timing.get("batch_size")
                buf.inactivity_seconds = raw_timing.get("inactivity_seconds")
                buf.max_delay_seconds = raw_timing.get("max_delay_seconds")
            return buf

    def record_and_schedule_exchange(
        self,
        *,
        tenant_id: str,
        companion: dict,
        end_user_id: str,
        user_message: str,
        assistant_message: str,
        observation_at: datetime | None = None,
        timezone_name: str = "UTC",
        conversation_id: str | None = None,
        effective: EffectiveConfig | None = None,
        entry_point: EntryPoint = "reply",
        dispatch_now: bool | None = None,
        exchange_id: str | None = None,
    ) -> ExchangeDispatchResult:
        obs = _ensure_aware(observation_at)
        eff = effective or self.resolve_effective(tenant_id, companion, end_user_id=end_user_id)
        if eff is None:
            return ExchangeDispatchResult(
                status="skipped",
                engine="legacy",
                timing_mode="legacy",
                flush_immediately=False,
                flush_intent=None,
                reason="not_release_b",
            )

        dec = self.router.route(
            eff,
            entry_point=entry_point,
            message_text=user_message,
            message_at=obs,
        )
        if not dec.run_extraction:
            if (dec.skip_reason in NOT_KEPT_WHEN_SAID and self.memory_service is not None and exchange_id
                    and getattr(self.memory_service, "jobs", None) is not None):
                # Memory may not be kept for this turn (memory off, an off period): no engine
                # may learn it later either, Card V1 after a rollback included. A spending stop is not one.
                from .release_b_engines.jobs import turn_id
                self.memory_service.jobs.set_turns(tenant_id, eff.agent_id, end_user_id, [turn_id(exchange_id)],
                                                   "not_allowed")
            stage = "native_extraction"
            self._emit_diag(
                tenant_id=tenant_id,
                agent_id=eff.agent_id,
                conversation_id=conversation_id,
                engine=eff.engine,
                stage=stage,
                outcome="skipped",
                config_version=eff.config_version,
                timing_mode=dec.timing_mode,
                code="eligibility_skipped",
            )
            return ExchangeDispatchResult(
                status="skipped",
                engine=eff.engine,
                timing_mode=dec.timing_mode,
                flush_immediately=False,
                flush_intent=None,
                reason=dec.skip_reason,
            )

        from .memory_privacy import safe_log_summary, scrub_exchange_for_memory_writer

        user_message, assistant_message, redacted_kinds = scrub_exchange_for_memory_writer(
            user_message,
            assistant_message,
        )
        if redacted_kinds:
            logger.info("release_b: memory writer exchange %s", safe_log_summary(redacted_kinds))

        if self.memory_service is not None:
            from .release_b_engines.contract import Exchange, Owner
            from zoneinfo import ZoneInfo
            ex_id = exchange_id or hashlib.sha256(
                f"{conversation_id}|{obs.isoformat()}|{user_message}".encode()).hexdigest()[:24]
            status = self.memory_service.record(
                eff, Owner(tenant_id, eff.agent_id, end_user_id, conversation_id),
                Exchange(ex_id, user_message, assistant_message, obs, timezone_name or "UTC",
                         obs.astimezone(ZoneInfo(timezone_name or "UTC")).date().isoformat()),
                flush_now=dec.flush_immediately)
            return ExchangeDispatchResult(
                status="buffered" if status in ("queued", "duplicate") else "skipped",
                engine=eff.engine, timing_mode=dec.timing_mode, flush_immediately=dec.flush_immediately,
                flush_intent=dec.flush_intent, reason=None if status in ("queued", "duplicate") else status)

        key = (tenant_id, eff.agent_id, end_user_id)
        with self._lock:
            seq = self._turn_seq.get(key, 0) + 1
            self._turn_seq[key] = seq
        ex = PendingExchange(
            turn_seq=seq,
            user_message=user_message,
            assistant_message=assistant_message,
            observation_at=obs,
            timezone=timezone_name or "UTC",
        )
        buf = self._get_or_create_buffer(eff, end_user_id)
        with self._lock:
            buf.add(ex)
            should_flush, flush_reason = buf.should_flush(
                now=obs,
                latest_user_message=user_message,
                engine=eff.engine,
            )
            if dec.flush_immediately:
                should_flush = True
                flush_reason = f"explicit_intent:{dec.flush_intent}" if dec.flush_intent else "explicit_flush"
            if not should_flush:
                return ExchangeDispatchResult(
                    status="buffered",
                    engine=eff.engine,
                    timing_mode=dec.timing_mode,
                    flush_immediately=False,
                    flush_intent=dec.flush_intent,
                )
            batch = buf.flush()

        jobs = self._build_writer_jobs(
            effective=eff,
            end_user_id=end_user_id,
            conversation_id=conversation_id,
            exchanges=batch,
            flush_reason=flush_reason or "scheduled",
        )
        with self._lock:
            self._queued_jobs.extend(jobs)

        should_run = self.auto_dispatch_writers if dispatch_now is None else dispatch_now
        if not should_run:
            return ExchangeDispatchResult(
                status="buffered",
                engine=eff.engine,
                timing_mode=dec.timing_mode,
                flush_immediately=dec.flush_immediately,
                flush_intent=dec.flush_intent,
                queued_jobs=tuple(jobs),
            )

        outcomes = tuple(self.execute_writer_job(job) for job in jobs)
        with self._lock:
            done_ids = {j.job_id for j in jobs}
            self._queued_jobs = [j for j in self._queued_jobs if j.job_id not in done_ids]

        return ExchangeDispatchResult(
            status="dispatched",
            engine=eff.engine,
            timing_mode=dec.timing_mode,
            flush_immediately=dec.flush_immediately,
            flush_intent=dec.flush_intent,
            queued_jobs=tuple(jobs),
            outcomes=outcomes,
        )

    def flush_pending(
        self,
        tenant_id: str,
        agent_id: str,
        end_user_id: str,
        *,
        now: datetime | None = None,
        force: bool = True,
        dispatch_now: bool = True,
    ) -> list[WriterJobOutcome]:
        eff = self.resolve_effective(tenant_id, {"id": agent_id}, end_user_id=end_user_id)
        if (eff is None or not eff.memory_enabled or emergency_memory_off_enabled()
                or _writer_config_block_reasons(eff)):
            return []
        key = (tenant_id, agent_id, end_user_id)
        with self._lock:
            buf = self._buffers.get(key)
            if buf is None or not buf.pending():
                return []
            if not force:
                ok, reason = buf.should_flush(now=_ensure_aware(now), engine=eff.engine)
                if not ok:
                    return []
            else:
                reason = "manual_flush"
            batch = buf.flush()
        jobs = self._build_writer_jobs(
            effective=eff,
            end_user_id=end_user_id,
            conversation_id=None,
            exchanges=batch,
            flush_reason=reason or "flush",
        )
        with self._lock:
            self._queued_jobs.extend(jobs)
        if not dispatch_now:
            return []
        outcomes = [self.execute_writer_job(j) for j in jobs]
        with self._lock:
            done_ids = {j.job_id for j in jobs}
            self._queued_jobs = [j for j in self._queued_jobs if j.job_id not in done_ids]
        return outcomes

    def enqueue_delayed_writer_job(self, job: QueuedWriterJob) -> None:
        with self._lock:
            self._queued_jobs.append(job)

    def pending_writer_jobs(self) -> list[QueuedWriterJob]:
        with self._lock:
            return list(self._queued_jobs)

    def run_queued_writer_jobs(self) -> list[WriterJobOutcome]:
        with self._lock:
            jobs = list(self._queued_jobs)
            self._queued_jobs.clear()
        return [self.execute_writer_job(j) for j in jobs]

    def execute_writer_job(self, job: QueuedWriterJob) -> WriterJobOutcome:
        """Execute ONE writer job with pause & anti-resurrection gates enforced pre- and post-dispatch."""
        stage = "native_extraction"
        # Gate 1: emergency kill switch
        if emergency_memory_off_enabled():
            self._emit_diag(
                tenant_id=job.tenant_id,
                agent_id=job.agent_id,
                conversation_id=job.conversation_id,
                engine=job.engine,
                stage=stage,
                outcome="skipped",
                config_version=job.config_version,
                model_id=job.model_id,
                writer_role=job.writer_role,
                code="eligibility_skipped",
            )
            return WriterJobOutcome(job.job_id, "skipped", job.model_id, job.writer_role, reason="emergency_off")

        # Gate 2: current config & memory_enabled (never write while paused)
        eff = self.resolve_effective(job.tenant_id, {"id": job.agent_id}, end_user_id=job.end_user_id)
        if eff is None or not eff.memory_enabled:
            return WriterJobOutcome(job.job_id, "skipped", job.model_id, job.writer_role, reason="memory_disabled")

        # Gate 2b: retired writer or configuration_required (never dispatch to gateway)
        block_reasons = _writer_config_block_reasons(eff, model_id=job.model_id)
        if block_reasons:
            reason = block_reasons[0]
            self._emit_diag(
                tenant_id=job.tenant_id,
                agent_id=job.agent_id,
                conversation_id=job.conversation_id,
                engine=job.engine,
                stage=stage,
                outcome="blocked",
                config_version=eff.config_version,
                policy_version=eff.policy_version,
                model_id=job.model_id,
                writer_role=job.writer_role,
                code=reason,
            )
            return WriterJobOutcome(job.job_id, "blocked", job.model_id, job.writer_role, reason=reason)

        # Gate 3: off-period check (never retroactively ingest paused chats!)
        if any(
            self.pause_tracker.is_in_off_period(job.tenant_id, job.agent_id, ex.observation_at)
            for ex in job.exchanges
        ):
            return WriterJobOutcome(job.job_id, "skipped", job.model_id, job.writer_role, reason="message_in_off_period")

        # Gate 4: pre-dispatch anti-resurrection check on queued source exchanges
        live_exchanges: list[PendingExchange] = []
        blocked_pre = 0
        for ex in job.exchanges:
            decision = self.forgetting_store.is_blocked(
                job.tenant_id,
                job.end_user_id,
                source="queued_job",
                text=ex.user_message,
                item_timestamp=ex.observation_at,
            )
            if decision.blocked:
                blocked_pre += 1
            else:
                live_exchanges.append(ex)
        if not live_exchanges:
            self._emit_diag(
                tenant_id=job.tenant_id,
                agent_id=job.agent_id,
                conversation_id=job.conversation_id,
                engine=job.engine,
                stage=stage,
                outcome="skipped",
                config_version=eff.config_version,
                model_id=job.model_id,
                writer_role=job.writer_role,
                blocked_count=blocked_pre,
                code="deletion_request",
            )
            return WriterJobOutcome(
                job.job_id,
                "blocked",
                job.model_id,
                job.writer_role,
                reason="blocked_by_deletion_marker",
                blocked_resurrection_count=blocked_pre,
            )

        policy, agent = self._require_policy_and_agent(job.tenant_id, job.agent_id, job.engine)
        req = GatewayRequest(
            tenant_id=job.tenant_id,
            agent_id=job.agent_id,
            role="writer",
            model_id=job.model_id,
            payload={**job.payload, "max_tokens": 2048},
            estimated_pico=self.estimated_writer_pico,
            idempotency_key=job.idempotency_key,
            expected_engine=job.engine,
            required_language=eff.language,
        )
        started = time.monotonic()
        try:
            response = self.gateway.dispatch(req, policy=policy, agent=agent)
        except Exception:
            latency_ms = int((time.monotonic() - started) * 1000)
            self._emit_diag(
                tenant_id=job.tenant_id,
                agent_id=job.agent_id,
                conversation_id=job.conversation_id,
                engine=job.engine,
                stage=stage,
                outcome="failed",
                config_version=eff.config_version,
                model_id=job.model_id,
                writer_role=job.writer_role,
                latency_ms=latency_ms,
                code="writer_failed",
            )
            raise

        # Gate 5: post-dispatch anti-resurrection check on every extracted record BEFORE storing
        candidates = _extract_writer_records(response.result)
        stored_count = 0
        blocked_post = blocked_pre
        for cand in candidates:
            cand_text = cand["text"]
            cand_id = cand.get("id")
            cand_ts = _ensure_aware(
                datetime.fromisoformat(cand["observation_at"])
                if isinstance(cand.get("observation_at"), str)
                else job.observation_at
            )
            block = self.forgetting_store.is_blocked(
                job.tenant_id,
                job.end_user_id,
                source="queued_job",
                text=cand_text,
                target_id=str(cand_id) if cand_id else None,
                item_timestamp=cand_ts,
            )
            if block.blocked:
                blocked_post += 1
                continue

            resolved = resolve_relative_time(cand_text, cand_ts, job.timezone_name)
            t_kind = classify_temporal_kind(
                cand_text,
                effective_date=resolved.effective_date,
                anchor_date=resolved.observation_at.date(),
            )
            rec = TemporalRecord(
                fact_id=str(cand_id or f"mem_{uuid.uuid4().hex[:10]}"),
                text=cand_text,
                observation_at=cand_ts,
                timezone=job.timezone_name,
                temporal_kind=t_kind,
                certainty=resolved.certainty,
                effective_at=resolved.effective_at,
                effective_date=resolved.effective_date,
                effective_end_date=resolved.effective_end_date,
                entity_key=cand.get("entity_key"),
                is_correction=bool(cand.get("is_correction", False)),
                relative_phrase=resolved.relative_phrase,
            )
            self.memory_store.put_record(
                tenant_id=job.tenant_id,
                agent_id=job.agent_id,
                end_user_id=job.end_user_id,
                engine=job.engine,
                record=rec,
                category=None,
            )
            stored_count += 1

        latency_ms = int((time.monotonic() - started) * 1000)
        self._emit_diag(
            tenant_id=job.tenant_id,
            agent_id=job.agent_id,
            conversation_id=job.conversation_id,
            engine=job.engine,
            stage=stage,
            outcome="passed" if stored_count > 0 else "skipped",
            config_version=eff.config_version,
            model_id=response.result.model_id,
            route_id=response.result.route_id,
            funding_source=response.funding_source,
            writer_role=job.writer_role,
            writer_mode=job.writer_mode,
            latency_ms=latency_ms,
            blocked_count=blocked_post,
            kept_count=stored_count,
            code=(None if stored_count > 0 else "no_memory_changed"),
        )
        return WriterJobOutcome(
            job_id=job.job_id,
            status="dispatched",
            model_id=response.result.model_id,
            writer_role=job.writer_role,
            stored_count=stored_count,
            blocked_resurrection_count=blocked_post,
            response=response,
        )

    # --- Forgetting (always active even when memory_enabled=False or budget=0) ---

    def forget(
        self,
        *,
        tenant_id: str,
        end_user_id: str,
        actor_id: str,
        action_kind: ActionKind,
        target_text: str | None = None,
        target_id: str | None = None,
        candidates: list[dict[str, str]] | None = None,
        replacement_text: str | None = None,
        confirmation_token: str | None = None,
        now: datetime | None = None,
    ) -> ForgetResult:
        result = self.forgetting_service.execute(
            tenant_id=tenant_id,
            end_user_id=end_user_id,
            actor_id=actor_id,
            action_kind=action_kind,
            adapter=self.memory_store,
            target_text=target_text,
            target_id=target_id,
            candidates=candidates,
            replacement_text=replacement_text,
            confirmation_token=confirmation_token,
            now=now,
        )
        if result.status == "verified" and target_id:
            self.sharing_store.remove_references_for_memory(tenant_id, end_user_id, target_id)
        return result


# --- Process-wide lazy runtime accessor (None by default => legacy untouched) ---

REPLY_MAX_OUTPUT_TOKENS = 1024   # only when the caller names none; the engine sends the character's own cap

_RUNTIME_LOCK = threading.RLock()
_ACTIVE_RUNTIME: ReleaseBRuntime | None = None


_PILOT: Container[str] | None = None   # None = no tenant restriction (tests); production checks live policy


class ReleaseBUnavailableError(RuntimeError):
    """This agent has Release B settings, but Release B cannot run it here. It never falls back to legacy."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def get_runtime() -> ReleaseBRuntime | None:
    """Return the configured ReleaseBRuntime, or None when Release B is not active."""
    with _RUNTIME_LOCK:
        return _ACTIVE_RUNTIME


def install_runtime(runtime: ReleaseBRuntime | None, *, pilot: Container[str] | None = None) -> None:
    """Start-up wiring (release_b_bootstrap.start) and tests."""
    global _ACTIVE_RUNTIME, _PILOT
    with _RUNTIME_LOCK:
        _ACTIVE_RUNTIME, _PILOT = runtime, (pilot if runtime is not None else None)


def set_runtime_for_tests(runtime: ReleaseBRuntime | None) -> None:
    """Install or clear the active ReleaseBRuntime with no tenant restriction."""
    install_runtime(runtime)


def _saved_config_exists(tenant_id: str, companion: dict | None) -> bool:
    """Whether this agent has Release B settings, even when the runtime is off."""
    if not tenant_id or not companion or not companion.get("id"):
        return False
    import os
    try:
        from app.routes import release_b_config
        store = release_b_config.get_config_store()
    except Exception as exc:
        from app.companion import release_b_bootstrap
        if release_b_bootstrap.storage_expected():
            # Settings were configured but can't be read: this agent may be a Release B agent, so it must
            # not quietly reply as a legacy one.
            raise ReleaseBUnavailableError(f"Release B settings unreadable ({type(exc).__name__})",
                                           reason="settings_unavailable") from None
        # Never set up here: no agent can have been given settings through it.
        return False
    cfg = store.get_agent_config_internal(tenant_id, str(companion["id"]))
    return cfg is not None and cfg.engine not in catalog.LEGACY_ENGINES


def get_active_effective(
    tenant_id: str,
    companion: dict | None,
    *,
    end_user_id: str | None = None,
) -> EffectiveConfig | None:
    """EffectiveConfig for a Release B agent; None for a legacy agent.

    Raises ReleaseBUnavailableError when the agent has Release B settings but cannot run on Release B here
    (runtime off, or its client not in the approved pilot): it must never reply through a legacy engine.
    """
    rt = get_runtime()
    if rt is None:
        if _saved_config_exists(tenant_id, companion):
            raise ReleaseBUnavailableError("Release B is not running", reason="runtime_unavailable")
        return None
    if not rt.owns_agent(tenant_id, companion):
        return None
    with _RUNTIME_LOCK:
        pilot = _PILOT
    try:
        allowed = pilot is None or tenant_id in pilot
    except Exception as exc:
        raise ReleaseBUnavailableError("Client runtime policy unavailable", reason="settings_unavailable") from exc
    if not allowed:
        raise ReleaseBUnavailableError("This client is not approved for Release B yet", reason="not_in_pilot")
    return rt.resolve_effective(tenant_id, companion, end_user_id=end_user_id)


def owns_agent(tenant_id: str, companion: dict | None) -> bool:
    """True iff Release B owns this agent (see ReleaseBRuntime.owns_agent); legacy sweep/save must skip it.

    True even while the runtime is off: a Release B agent's memory is never written by a legacy engine.
    """
    rt = get_runtime()
    if rt is None:
        return _saved_config_exists(tenant_id, companion)
    return rt.owns_agent(tenant_id, companion)
