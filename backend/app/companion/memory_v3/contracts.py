"""Shared contracts for the offline Anril Agents memory reliability build.

Settled before parallel workstream execution so Replies (A), Memory (B), Adapters (C),
Clients (D), Operations (E), and Evaluation (F) integrate through stable typed boundaries.

Invariants:
- Scope is derived from trusted application context and validated on EVERY read, write,
  cache key, job, trace, and delete. Missing or conflicting scope raises `ScopeError`.
- Unknown ownership is represented explicitly (`AmbiguityState.UNKNOWN` / `subject=None`),
  never guessed into confirmed memory.
- Deleted/expired items are never returned by search, caches, or stale workers.
- Trace events keep raw private content out of ordinary logs and distinguish skipped,
  missing, blocked, failed, and successful stages.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class MemoryV3Error(Exception):
    """Base error for memory_v3 operations."""


class ScopeError(MemoryV3Error):
    """Raised when scope identifiers are missing, empty, or conflicting."""


class ProviderUnavailableError(MemoryV3Error):
    """Raised when an adapter or optional SDK is unavailable or disabled."""


class UnsupportedFeatureError(MemoryV3Error):
    """Raised when an adapter does not support a requested feature."""


class BudgetLimitError(MemoryV3Error):
    """Raised when a simulated or live cost limit would be exceeded."""


class ValidationFailureError(MemoryV3Error):
    """Raised when writer structured output fails schema or scope validation."""


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class MemoryKind(str, Enum):
    FACT = "fact"
    RELATIONSHIP = "relationship"
    PREFERENCE = "preference"
    COMMUNICATION_RULE = "communication_rule"
    EVENT = "event"
    FUTURE_PLAN = "future_plan"
    SUMMARY = "summary"
    SAFETY_STATE = "safety_state"
    APP_DATA = "app_data"
    PREDICTION = "prediction"
    BIRTH_DATA = "birth_data"


class MemoryStatus(str, Enum):
    ACTIVE = "active"
    TENTATIVE = "tentative"          # unconfirmed / ambiguous ownership
    SUPERSEDED = "superseded"        # replaced by a correction/update
    CONFLICTED = "conflicted"        # unresolved contradiction with another active record
    EXPIRED = "expired"
    DELETED = "deleted"


class Provenance(str, Enum):
    USER_STATEMENT = "user_statement"
    APP_DATA = "app_data"
    AI_PREDICTION = "ai_prediction"
    DERIVED_SUMMARY = "derived_summary"
    SYSTEM_POLICY = "system_policy"


class Sensitivity(str, Enum):
    NORMAL = "normal"
    PERSONAL = "personal"
    RESTRICTED_SAFETY = "restricted_safety"
    PROTECTED_BIRTH = "protected_birth"


class AmbiguityState(str, Enum):
    CONFIRMED = "confirmed"
    UNKNOWN = "unknown"              # owner or meaning not yet established
    CLARIFICATION_PENDING = "clarification_pending"
    CLARIFICATION_ASKED = "clarification_asked"  # only set AFTER delivery ack


class WriterTask(str, Enum):
    EXTRACTION = "extraction"
    CONSOLIDATION = "consolidation"
    CORRECTION = "correction"
    EVALUATION = "evaluation"


class WriterOpType(str, Enum):
    ADD = "add"
    UPDATE = "update"                # correction of an existing record (supersedes old)
    CONFLICT = "conflict"            # contradiction: keep both conflicted, request clarification
    NEW_EVENT = "new_event"          # distinct dated event (never overwrite older event)
    EXPIRE = "expire"
    DELETE = "delete"
    NOOP = "noop"


class StageStatus(str, Enum):
    OK = "ok"
    SKIPPED = "skipped"
    MISSING = "missing"
    BLOCKED = "blocked"
    FAILED = "failed"


class CostSource(str, Enum):
    SIMULATED_ESTIMATE = "simulated_estimate"
    REPORTED_USAGE = "reported_usage"
    UNRESOLVED_CHARGE = "unresolved_charge"
    ZERO_LOCAL = "zero_local"


class ReplyStatus(str, Enum):
    COMPLETE = "complete"
    TRUNCATED = "truncated"
    BLOCKED = "blocked"
    EMPTY = "empty"
    ERROR = "error"


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------


def _require_non_empty(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ScopeError(f"Scope field {name!r} must be a non-empty string, got {value!r}")
    return value.strip()


@dataclass(frozen=True)
class Scope:
    """Trusted application scope required on every read, write, cache key, job, trace, and delete."""

    tenant_id: str          # business / client tenant
    user_id: str            # end user inside tenant
    profile_id: str         # profile (supports multiple family profiles under one user)
    agent_id: str           # agent / character ID
    conversation_id: str | None = None
    namespace: str = "default"  # isolates engine/shadow candidates (e.g., card, v3, shadow)

    def __post_init__(self) -> None:
        object.__setattr__(self, "tenant_id", _require_non_empty("tenant_id", self.tenant_id))
        object.__setattr__(self, "user_id", _require_non_empty("user_id", self.user_id))
        object.__setattr__(self, "profile_id", _require_non_empty("profile_id", self.profile_id))
        object.__setattr__(self, "agent_id", _require_non_empty("agent_id", self.agent_id))
        if self.conversation_id is not None:
            object.__setattr__(self, "conversation_id", _require_non_empty("conversation_id", self.conversation_id))
        object.__setattr__(self, "namespace", _require_non_empty("namespace", self.namespace))

    def cache_prefix(self) -> str:
        raw = json.dumps(
            [self.namespace, self.tenant_id, self.user_id, self.profile_id, self.agent_id],
            separators=(",", ":"),
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def matches(self, other: "Scope", *, require_agent: bool = True, require_namespace: bool = True) -> bool:
        if (
            self.tenant_id != other.tenant_id
            or self.user_id != other.user_id
            or self.profile_id != other.profile_id
        ):
            return False
        if require_agent and self.agent_id != other.agent_id:
            return False
        if require_namespace and self.namespace != other.namespace:
            return False
        return True

    def assert_matches(self, other: "Scope", *, require_agent: bool = True, require_namespace: bool = True) -> None:
        if not self.matches(other, require_agent=require_agent, require_namespace=require_namespace):
            raise ScopeError(
                f"Scope conflict: expected ({self.namespace}/{self.tenant_id}/{self.user_id}/"
                f"{self.profile_id}/{self.agent_id}) vs ({other.namespace}/{other.tenant_id}/"
                f"{other.user_id}/{other.profile_id}/{other.agent_id})"
            )

    def with_namespace(self, namespace: str) -> "Scope":
        return Scope(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            profile_id=self.profile_id,
            agent_id=self.agent_id,
            conversation_id=self.conversation_id,
            namespace=namespace,
        )

    def to_safe_dict(self) -> dict[str, str]:
        return {
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "profile_id": self.profile_id,
            "agent_id": self.agent_id,
            "namespace": self.namespace,
            **({"conversation_id": self.conversation_id} if self.conversation_id else {}),
        }


# ---------------------------------------------------------------------------
# Memory Record
# ---------------------------------------------------------------------------


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class MemoryRecord:
    """Canonical versioned memory record shared across storage, retrieval, adapters, and inspector."""

    scope: Scope
    kind: MemoryKind
    value: str
    source_message_id: str
    original_language: str
    observed_at: datetime
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    entity_id: str | None = None          # stable identity key to prevent same-name collisions
    subject: str | None = None            # e.g., "self", "daughter:e2", or None when UNKNOWN
    relationship: str | None = None       # e.g., "self", "daughter", "mother", "friend"
    slot: str | None = None               # canonical slot for single-value facts (e.g., "home_city")
    evidence_ref: str | None = None       # restricted source reference (never raw dump in ordinary logs)
    effective_at: datetime | None = None
    expires_at: datetime | None = None
    status: MemoryStatus = MemoryStatus.ACTIVE
    ambiguity: AmbiguityState = AmbiguityState.CONFIRMED
    provenance: Provenance = Provenance.USER_STATEMENT
    sensitivity: Sensitivity = Sensitivity.NORMAL
    importance: float = 0.5               # 0.0..1.0
    version: int = 1
    superseded_by: str | None = None
    supersedes: str | None = None
    tombstone_token: int = 0              # incremented on delete to fence stale workers
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.effective_at is None:
            self.effective_at = self.observed_at
        if self.subject is None and self.ambiguity == AmbiguityState.CONFIRMED and self.kind not in (
            MemoryKind.SUMMARY,
            MemoryKind.COMMUNICATION_RULE,
            MemoryKind.APP_DATA,
            MemoryKind.PREDICTION,
            MemoryKind.SAFETY_STATE,
        ):
            self.ambiguity = AmbiguityState.UNKNOWN

    def is_expired(self, now: datetime) -> bool:
        return self.expires_at is not None and now >= self.expires_at

    def is_retrievable(self, now: datetime, *, include_tentative: bool = False) -> bool:
        if self.status in (MemoryStatus.DELETED, MemoryStatus.EXPIRED, MemoryStatus.SUPERSEDED):
            return False
        if self.is_expired(now):
            return False
        if self.status == MemoryStatus.TENTATIVE and not include_tentative:
            return False
        return True


# ---------------------------------------------------------------------------
# Retrieval, Forget, Capabilities
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetrievalCandidate:
    record: MemoryRecord
    score: float
    reason: str
    source_message_id: str
    method: str  # "keyword" | "vector" | "hybrid" | "urgent_safety" | "recent_unsaved"


@dataclass(frozen=True)
class RetrievalResult:
    candidates: tuple[RetrievalCandidate, ...]
    context_text: str
    token_estimate: int
    total_available: int
    truncated_for_budget: bool
    had_hits: bool
    empty_reason: str | None = None


@dataclass(frozen=True)
class ForgetResult:
    deleted_ids: tuple[str, ...]
    purged_vectors: int
    purged_summaries: int
    purged_cache_keys: int
    cancelled_jobs: int
    tombstone_token: int


@dataclass(frozen=True)
class EngineCapabilities:
    name: str
    supports_hybrid_search: bool = False
    supports_corrections: bool = False
    supports_conflict_tracking: bool = False
    supports_entity_ids: bool = False
    supports_expiry: bool = False
    supports_explain: bool = True
    supports_hard_delete: bool = True
    implementation_status: str = "implemented"  # implemented | stub | unavailable
    verification_status: str = "mocked_contract"  # mocked_contract | local_integration | unverified_live


# ---------------------------------------------------------------------------
# Writer Schema
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WriterOp:
    op: WriterOpType
    kind: MemoryKind
    value: str
    source_message_id: str
    original_language: str
    subject: str | None = None
    entity_id: str | None = None
    relationship: str | None = None
    slot: str | None = None
    target_record_id: str | None = None
    effective_at: datetime | None = None
    expires_at: datetime | None = None
    ambiguity: AmbiguityState = AmbiguityState.CONFIRMED
    provenance: Provenance = Provenance.USER_STATEMENT
    sensitivity: Sensitivity = Sensitivity.NORMAL
    importance: float = 0.5
    evidence_ref: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class WriterResult:
    schema_version: str
    writer_name: str
    model_id: str
    task: WriterTask
    ops: tuple[WriterOp, ...]
    input_tokens: int = 0
    output_tokens: int = 0
    embedding_tokens: int = 0
    estimated_inr: float = 0.0
    cost_source: CostSource = CostSource.ZERO_LOCAL
    latency_ms: float = 0.0
    retries: int = 0
    raw_error: str | None = None


# ---------------------------------------------------------------------------
# Reply Schema
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReplyAttempt:
    attempt_no: int
    draft_text: str
    completion_status: ReplyStatus
    stop_reason: str | None
    issues: tuple[str, ...]
    repaired: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_inr: float = 0.0
    latency_ms: float = 0.0


@dataclass(frozen=True)
class ReplyDecision:
    idempotency_key: str
    status: ReplyStatus
    final_text: str                  # approved public response ONLY
    used_fallback: bool
    repaired: bool
    blocked_reasons: tuple[str, ...]
    first_failure: str | None
    attempts: tuple[ReplyAttempt, ...]
    language_used: str
    needs_clarification: bool = False
    clarification_question: str | None = None
    safety_checked: bool = False


@dataclass(frozen=True)
class ReplyOutcome:
    request_id: str
    scope: Scope
    decision: ReplyDecision
    delivered: bool                  # True ONLY after actual delivery ack
    delivered_at: datetime | None = None
    delivery_error: str | None = None


# ---------------------------------------------------------------------------
# Trace Schema (no raw private content in ordinary logs)
# ---------------------------------------------------------------------------


@dataclass
class TraceEvent:
    request_id: str
    stage: str
    status: StageStatus
    scope: Scope
    timestamp: datetime = field(default_factory=utcnow)
    job_id: str | None = None
    latency_ms: float = 0.0
    retries: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    embedding_tokens: int = 0
    cost_inr: float = 0.0
    cost_source: CostSource = CostSource.ZERO_LOCAL
    reason_code: str | None = None
    details: dict[str, Any] = field(default_factory=dict)  # redacted / non-raw metadata only

    def to_log_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "stage": self.stage,
            "status": self.status.value,
            "scope": self.scope.to_safe_dict(),
            "timestamp": self.timestamp.isoformat(),
            **({"job_id": self.job_id} if self.job_id else {}),
            "latency_ms": round(self.latency_ms, 3),
            "retries": self.retries,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "embedding_tokens": self.embedding_tokens,
            "cost_inr": round(self.cost_inr, 8),
            "cost_source": self.cost_source.value,
            **({"reason_code": self.reason_code} if self.reason_code else {}),
            "details": self.details,
        }


class TraceCollector:
    """In-memory per-request collector linking reply stages and background jobs."""

    def __init__(self, request_id: str, scope: Scope) -> None:
        self.request_id = request_id
        self.scope = scope
        self.events: list[TraceEvent] = []

    def record(
        self,
        stage: str,
        status: StageStatus,
        *,
        scope: Scope | None = None,
        job_id: str | None = None,
        latency_ms: float = 0.0,
        retries: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
        embedding_tokens: int = 0,
        cost_inr: float = 0.0,
        cost_source: CostSource = CostSource.ZERO_LOCAL,
        reason_code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> TraceEvent:
        ev_scope = scope or self.scope
        self.scope.assert_matches(ev_scope)
        ev = TraceEvent(
            request_id=self.request_id,
            stage=stage,
            status=status,
            scope=ev_scope,
            job_id=job_id,
            latency_ms=latency_ms,
            retries=retries,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            embedding_tokens=embedding_tokens,
            cost_inr=cost_inr,
            cost_source=cost_source,
            reason_code=reason_code,
            details=dict(details or {}),
        )
        self.events.append(ev)
        return ev

    def total_cost_inr(self) -> float:
        return sum(e.cost_inr for e in self.events)


# ---------------------------------------------------------------------------
# Provider & Writer Protocols
# ---------------------------------------------------------------------------


@runtime_checkable
class EngineAdapter(Protocol):
    capabilities: EngineCapabilities

    async def save(self, scope: Scope, record: MemoryRecord, *, now: datetime | None = None) -> MemoryRecord: ...

    async def retrieve(
        self,
        scope: Scope,
        query: str,
        *,
        now: datetime | None = None,
        token_budget: int = 800,
        recent_unsaved: list[dict[str, Any]] | None = None,
        include_tentative: bool = False,
    ) -> RetrievalResult: ...

    async def update(
        self,
        scope: Scope,
        record_id: str,
        *,
        new_value: str | None = None,
        status: MemoryStatus | None = None,
        ambiguity: AmbiguityState | None = None,
        now: datetime | None = None,
    ) -> MemoryRecord: ...

    async def forget(
        self,
        scope: Scope,
        *,
        record_id: str | None = None,
        all_for_scope: bool = False,
        now: datetime | None = None,
    ) -> ForgetResult: ...

    async def explain(self, scope: Scope, record_id: str) -> dict[str, Any]: ...


@runtime_checkable
class WriterAdapter(Protocol):
    writer_name: str
    model_id: str

    async def run(
        self,
        scope: Scope,
        task: WriterTask,
        messages: list[dict[str, Any]],
        *,
        existing_records: list[MemoryRecord] | None = None,
        now: datetime | None = None,
    ) -> WriterResult: ...
