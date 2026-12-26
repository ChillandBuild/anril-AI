"""Operational controls, metrics, cost governance, rollout, and shadow runner for memory_v3.

Offline-safe (₹0 spend, zero network calls, zero live provider calls):
- `MetricsCollector`: aggregates `TraceEvent` streams and queue snapshots without storing
  raw private customer text. Explicitly separates `search_returned_results` from
  `retrieved_correct_evidence`.
- `CostTracker`: tracks spend globally and per `(tenant_id, user_id)` by `CallKind` and
  `CostSource` (`SIMULATED_ESTIMATE`, `REPORTED_USAGE`, `UNRESOLVED_CHARGE`, `ZERO_LOCAL`).
  Computes cost per 1,000 turns and per 1,000 conversations with explicit denominators
  (returning `None` instead of dividing by zero). Enforces hard INR caps via
  `BudgetLimitError` + alert callbacks without ever raising a cap silently.
- `RolloutConfig` / `RolloutController`: ALL flags default OFF (`enabled=False`,
  `default_engine="card"`, `rollout_pct=0`, empty allowlist, `emergency_disabled=False`,
  `shadow_mode=False`, `pause_workers=False`). Deterministic SHA-256 percentage bucketing.
- `ShadowRunner`: executes candidate retrieval/saves in an isolated `shadow` namespace and
  isolated `LocalMemoryStore` + `HybridMemorySearch`, proving zero mutations to the primary
  store (via snapshot hash), zero real sends, zero duplicate primary jobs, and zero
  unbudgeted spend.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Iterable, Sequence

from app.companion.memory_v3.contracts import (
    BudgetLimitError,
    CostSource,
    MemoryRecord,
    MemoryV3Error,
    RetrievalResult,
    Scope,
    StageStatus,
    TraceCollector,
    TraceEvent,
    utcnow,
)
from app.companion.memory_v3.memory_search import HybridMemorySearch
from app.companion.memory_v3.memory_store import (
    LocalMemoryStore,
    ensure_utc,
    require_scope,
)


# ---------------------------------------------------------------------------
# Stage classification sets
# ---------------------------------------------------------------------------

_EXTRACTION_STAGES = frozenset(
    {
        "extraction",
        "extract",
        "memory_extraction",
        "memory_worker_batch",
        "writer",
        "writer_extraction",
    }
)

_RETRIEVAL_STAGES = frozenset(
    {
        "retrieval",
        "search",
        "memory_search",
        "memory_retrieval",
    }
)

_VALIDATION_STAGES = frozenset(
    {
        "validation",
        "validate",
        "reply_validation",
        "writer_validation",
    }
)

_SAFETY_STAGES = frozenset(
    {
        "safety",
        "safety_check",
        "urgent_safety",
    }
)

_PROVIDER_STAGE_PREFIXES = (
    "provider",
    "adapter",
    "embedding",
    "writer",
    "llm",
    "reply_draft",
    "draft",
)

_UNAVAILABLE_CODES = (
    "provider_unavailable",
    "outage",
    "unavailable",
    "timeout",
    "connection_error",
    "rate_limit",
    "circuit_open",
)


def _safe_rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return numerator / denominator


def _percentile(sorted_values: list[float], pct: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return sorted_values[lo]
    weight = rank - lo
    return sorted_values[lo] * (1.0 - weight) + sorted_values[hi] * weight


# ---------------------------------------------------------------------------
# Queue Snapshot
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QueueSnapshot:
    """Redacted point-in-time view of background worker queue state."""

    scope_prefix: str
    depth: int
    queued_count: int
    running_count: int
    failed_count: int
    cancelled_count: int
    oldest_job_age_seconds: float | None
    captured_at: datetime
    oldest_job_id: str | None = None
    interrupted_job_ids: tuple[str, ...] = ()
    cursor_present: bool = False
    tombstone_token: int = 0
    unread_messages: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope_prefix": self.scope_prefix,
            "depth": self.depth,
            "queued_count": self.queued_count,
            "running_count": self.running_count,
            "failed_count": self.failed_count,
            "cancelled_count": self.cancelled_count,
            "oldest_job_age_seconds": (
                round(self.oldest_job_age_seconds, 3)
                if self.oldest_job_age_seconds is not None
                else None
            ),
            "captured_at": self.captured_at.isoformat(),
            "oldest_job_id": self.oldest_job_id,
            "interrupted_job_ids": list(self.interrupted_job_ids),
            "cursor_present": self.cursor_present,
            "tombstone_token": self.tombstone_token,
            "unread_messages": self.unread_messages,
        }


def capture_queue_snapshot(
    store: LocalMemoryStore,
    scope: Scope,
    *,
    now: datetime | None = None,
) -> QueueSnapshot:
    """Capture a read-only, content-free queue snapshot for `scope`."""
    require_scope(scope)
    ts = ensure_utc(now or utcnow())
    prefix = scope.cache_prefix()

    with store._lock:
        state = store._scopes.get(prefix)
        if state is None:
            return QueueSnapshot(
                scope_prefix=prefix,
                depth=0,
                queued_count=0,
                running_count=0,
                failed_count=0,
                cancelled_count=0,
                oldest_job_age_seconds=None,
                captured_at=ts,
            )
        state.scope.assert_matches(scope)

        queued = 0
        running = 0
        failed = 0
        cancelled = 0
        pending_ages: list[tuple[float, str]] = []
        interrupted: list[str] = []

        for job in state.jobs.values():
            if job.status == "queued":
                queued += 1
                age = max(0.0, (ts - ensure_utc(job.created_at)).total_seconds())
                pending_ages.append((age, job.job_id))
            elif job.status == "running":
                running += 1
                age = max(0.0, (ts - ensure_utc(job.created_at)).total_seconds())
                pending_ages.append((age, job.job_id))
                interrupted.append(job.job_id)
            elif job.status == "failed":
                failed += 1
                interrupted.append(job.job_id)
            elif job.status == "cancelled":
                cancelled += 1

        # Include unread inbox count without exposing message content.
        ordered = sorted(state.messages, key=lambda m: m.cursor_key())
        if state.cursor is not None:
            unread = sum(1 for m in ordered if m.cursor_key() > state.cursor)
        else:
            unread = len(ordered)

        oldest_age: float | None = None
        oldest_job_id: str | None = None
        if pending_ages:
            pending_ages.sort(key=lambda item: (-item[0], item[1]))
            oldest_age, oldest_job_id = pending_ages[0]

        interrupted.sort()
        return QueueSnapshot(
            scope_prefix=prefix,
            depth=queued + running,
            queued_count=queued,
            running_count=running,
            failed_count=failed,
            cancelled_count=cancelled,
            oldest_job_age_seconds=oldest_age,
            captured_at=ts,
            oldest_job_id=oldest_job_id,
            interrupted_job_ids=tuple(interrupted),
            cursor_present=state.cursor is not None,
            tombstone_token=state.tombstone_token,
            unread_messages=unread,
        )


# ---------------------------------------------------------------------------
# Metrics Collector
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LatencyStats:
    count: int
    p50_ms: float | None
    p95_ms: float | None
    max_ms: float | None
    slow_request_count: int
    slow_threshold_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "p50_ms": round(self.p50_ms, 3) if self.p50_ms is not None else None,
            "p95_ms": round(self.p95_ms, 3) if self.p95_ms is not None else None,
            "max_ms": round(self.max_ms, 3) if self.max_ms is not None else None,
            "slow_request_count": self.slow_request_count,
            "slow_threshold_ms": self.slow_threshold_ms,
        }


@dataclass(frozen=True)
class MetricsSummary:
    """Redacted aggregated operational metrics."""

    events_ingested: int
    extraction_ok: int
    extraction_failed: int
    extraction_blocked: int
    extraction_skipped: int
    extraction_total: int
    extraction_success_rate: float | None
    extraction_error_rate: float | None
    retrieval_total: int
    search_returned_results: int
    retrieved_correct_evidence: int
    retrieval_misses: int
    retrieval_false_positives: int
    retrieval_unverified_hits: int
    retrieval_hit_rate: float | None
    correct_evidence_rate: float | None
    provider_calls: int
    provider_ok: int
    provider_errors: int
    provider_unavailable: int
    provider_availability_rate: float | None
    provider_error_rate: float | None
    provider_breakdown: dict[str, dict[str, Any]]
    queue_depth: int
    oldest_job_age_seconds: float | None
    interrupted_job_count: int
    queue_snapshots_count: int
    latency: LatencyStats
    retries: int
    truncation_count: int
    validation_failure_count: int
    safety_event_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "events_ingested": self.events_ingested,
            "extraction": {
                "ok": self.extraction_ok,
                "failed": self.extraction_failed,
                "blocked": self.extraction_blocked,
                "skipped": self.extraction_skipped,
                "total": self.extraction_total,
                "success_rate": self.extraction_success_rate,
                "error_rate": self.extraction_error_rate,
            },
            "retrieval": {
                "total": self.retrieval_total,
                "search_returned_results": self.search_returned_results,
                "retrieved_correct_evidence": self.retrieved_correct_evidence,
                "misses": self.retrieval_misses,
                "false_positives": self.retrieval_false_positives,
                "unverified_hits": self.retrieval_unverified_hits,
                "hit_rate": self.retrieval_hit_rate,
                "correct_evidence_rate": self.correct_evidence_rate,
            },
            "provider": {
                "calls": self.provider_calls,
                "ok": self.provider_ok,
                "errors": self.provider_errors,
                "unavailable": self.provider_unavailable,
                "availability_rate": self.provider_availability_rate,
                "error_rate": self.provider_error_rate,
                "by_provider": self.provider_breakdown,
            },
            "queue": {
                "depth": self.queue_depth,
                "oldest_job_age_seconds": (
                    round(self.oldest_job_age_seconds, 3)
                    if self.oldest_job_age_seconds is not None
                    else None
                ),
                "interrupted_job_count": self.interrupted_job_count,
                "snapshots_count": self.queue_snapshots_count,
            },
            "latency": self.latency.to_dict(),
            "retries": self.retries,
            "truncation_count": self.truncation_count,
            "validation_failure_count": self.validation_failure_count,
            "safety_event_count": self.safety_event_count,
        }


class MetricsCollector:
    """Thread-safe aggregator for `TraceEvent` streams and `QueueSnapshot`s.

    Never stores raw message text, memory values, or evidence refs.
    """

    def __init__(self, *, slow_request_threshold_ms: float = 1000.0) -> None:
        if slow_request_threshold_ms < 0:
            raise ValueError("slow_request_threshold_ms must be >= 0")
        self._lock = threading.RLock()
        self.slow_request_threshold_ms = float(slow_request_threshold_ms)

        self._events_ingested = 0
        self._extraction_ok = 0
        self._extraction_failed = 0
        self._extraction_blocked = 0
        self._extraction_skipped = 0

        self._retrieval_total = 0
        self._search_returned_results = 0
        self._retrieved_correct_evidence = 0
        self._retrieval_misses = 0
        self._retrieval_false_positives = 0
        self._retrieval_unverified_hits = 0

        self._provider_stats: dict[str, dict[str, int]] = {}
        self._queue_snapshots: dict[str, QueueSnapshot] = {}

        self._latencies_ms: list[float] = []
        self._slow_request_count = 0

        self._retries = 0
        self._truncation_count = 0
        self._validation_failure_count = 0
        self._safety_event_count = 0

    def _record_latency_locked(self, latency_ms: float) -> None:
        val = max(0.0, float(latency_ms))
        self._latencies_ms.append(val)
        if val > self.slow_request_threshold_ms:
            self._slow_request_count += 1

    def _record_provider_locked(self, provider: str, *, ok: bool, unavailable: bool) -> None:
        bucket = self._provider_stats.setdefault(
            provider,
            {"calls": 0, "ok": 0, "errors": 0, "unavailable": 0},
        )
        bucket["calls"] += 1
        if ok:
            bucket["ok"] += 1
        else:
            bucket["errors"] += 1
            if unavailable:
                bucket["unavailable"] += 1

    def record_retrieval(
        self,
        *,
        returned_count: int,
        returned_evidence_ids: Iterable[str] = (),
        expected_evidence_ids: Iterable[str] = (),
        correct_evidence: bool | None = None,
        latency_ms: float | None = None,
    ) -> None:
        """Record a retrieval observation separating raw hits from correct evidence."""
        returned_ids = {str(x) for x in returned_evidence_ids if x}
        expected_ids = {str(x) for x in expected_evidence_ids if x}
        has_results = returned_count > 0 or bool(returned_ids)

        with self._lock:
            self._retrieval_total += 1
            if latency_ms is not None and latency_ms > 0:
                self._record_latency_locked(latency_ms)

            if not has_results:
                self._retrieval_misses += 1
                return

            self._search_returned_results += 1
            if correct_evidence is True:
                self._retrieved_correct_evidence += 1
            elif correct_evidence is False:
                self._retrieval_false_positives += 1
            elif expected_ids:
                if returned_ids & expected_ids:
                    self._retrieved_correct_evidence += 1
                else:
                    self._retrieval_false_positives += 1
            else:
                self._retrieval_unverified_hits += 1

    def record_provider_event(
        self,
        provider: str,
        *,
        ok: bool,
        unavailable: bool = False,
        latency_ms: float | None = None,
    ) -> None:
        """Directly record a provider health observation."""
        name = provider.strip() if isinstance(provider, str) and provider.strip() else "unknown"
        with self._lock:
            self._record_provider_locked(name, ok=ok, unavailable=unavailable)
            if latency_ms is not None and latency_ms > 0:
                self._record_latency_locked(latency_ms)

    def record_queue_snapshot(self, snapshot: QueueSnapshot) -> None:
        """Store the latest redacted queue snapshot per scope prefix."""
        with self._lock:
            self._queue_snapshots[snapshot.scope_prefix] = snapshot

    def capture_queue_snapshot(
        self,
        store: LocalMemoryStore,
        scope: Scope,
        *,
        now: datetime | None = None,
    ) -> QueueSnapshot:
        """Capture and record a queue snapshot from `LocalMemoryStore`."""
        snap = capture_queue_snapshot(store, scope, now=now)
        self.record_queue_snapshot(snap)
        return snap

    def ingest(self, event: TraceEvent) -> None:
        """Ingest a single `TraceEvent` without retaining raw payload fields."""
        stage = (event.stage or "").strip().lower()
        reason = (event.reason_code or "").strip().lower()
        details = event.details or {}

        with self._lock:
            self._events_ingested += 1
            self._retries += max(0, int(event.retries))

            if event.latency_ms > 0:
                self._record_latency_locked(event.latency_ms)

            # Extraction tracking
            if stage in _EXTRACTION_STAGES:
                if event.status == StageStatus.OK:
                    self._extraction_ok += 1
                elif event.status == StageStatus.FAILED:
                    self._extraction_failed += 1
                elif event.status == StageStatus.BLOCKED:
                    self._extraction_blocked += 1
                elif event.status == StageStatus.SKIPPED:
                    self._extraction_skipped += 1
                elif event.status == StageStatus.MISSING:
                    self._extraction_failed += 1

            # Retrieval tracking: NEVER equate returned results with correct evidence.
            if stage in _RETRIEVAL_STAGES:
                raw_returned_ids = (
                    details.get("candidate_ids")
                    or details.get("returned_evidence_ids")
                    or details.get("retrieved_ids")
                    or ()
                )
                returned_ids = {str(x) for x in raw_returned_ids if x}
                raw_expected_ids = details.get("expected_evidence_ids") or ()
                expected_ids = {str(x) for x in raw_expected_ids if x}

                if "returned_count" in details:
                    returned_count = max(0, int(details["returned_count"]))
                elif "had_hits" in details:
                    returned_count = max(len(returned_ids), 1 if details["had_hits"] else 0)
                elif returned_ids:
                    returned_count = len(returned_ids)
                elif event.status == StageStatus.OK:
                    returned_count = 1
                else:
                    returned_count = 0

                explicit_correct = details.get("correct_evidence")
                if not isinstance(explicit_correct, bool):
                    explicit_correct = None

                has_results = returned_count > 0 or bool(returned_ids)
                self._retrieval_total += 1
                if not has_results:
                    self._retrieval_misses += 1
                else:
                    self._search_returned_results += 1
                    if explicit_correct is True:
                        self._retrieved_correct_evidence += 1
                    elif explicit_correct is False:
                        self._retrieval_false_positives += 1
                    elif expected_ids:
                        if returned_ids & expected_ids:
                            self._retrieved_correct_evidence += 1
                        else:
                            self._retrieval_false_positives += 1
                    else:
                        self._retrieval_unverified_hits += 1

            # Provider health tracking
            provider_name = details.get("provider")
            is_provider_stage = (
                bool(provider_name)
                or stage.startswith(_PROVIDER_STAGE_PREFIXES)
                or any(code in reason for code in _UNAVAILABLE_CODES)
                or reason == "provider_error"
            )
            if is_provider_stage and event.status != StageStatus.SKIPPED:
                name = (
                    str(provider_name).strip()
                    if isinstance(provider_name, str) and provider_name.strip()
                    else stage or "unknown"
                )
                is_unavailable = (
                    bool(details.get("provider_unavailable"))
                    or any(code in reason for code in _UNAVAILABLE_CODES)
                )
                is_error = event.status in (StageStatus.FAILED, StageStatus.MISSING) or is_unavailable
                self._record_provider_locked(name, ok=not is_error, unavailable=is_unavailable)

            # Truncation tracking
            completion_status = str(details.get("completion_status", "")).lower()
            if (
                details.get("truncated") is True
                or details.get("truncated_for_budget") is True
                or completion_status == "truncated"
                or "truncat" in reason
            ):
                self._truncation_count += 1

            # Validation failure tracking
            if (
                (stage in _VALIDATION_STAGES and event.status in (StageStatus.FAILED, StageStatus.BLOCKED, StageStatus.MISSING))
                or details.get("validation_failed") is True
                or "validation" in reason
            ):
                self._validation_failure_count += 1

            # Safety event tracking
            sensitivity = str(details.get("sensitivity", "")).lower()
            if (
                stage in _SAFETY_STAGES
                or details.get("safety_event") is True
                or sensitivity == "restricted_safety"
                or "safety" in reason
            ):
                self._safety_event_count += 1

    def ingest_many(self, events: Iterable[TraceEvent]) -> None:
        for ev in events:
            self.ingest(ev)

    def summary(self) -> MetricsSummary:
        with self._lock:
            extraction_total = (
                self._extraction_ok
                + self._extraction_failed
                + self._extraction_blocked
            )
            provider_calls = sum(b["calls"] for b in self._provider_stats.values())
            provider_ok = sum(b["ok"] for b in self._provider_stats.values())
            provider_errors = sum(b["errors"] for b in self._provider_stats.values())
            provider_unavailable = sum(b["unavailable"] for b in self._provider_stats.values())
            provider_breakdown = {
                name: {
                    **stats,
                    "availability_rate": _safe_rate(stats["ok"], stats["calls"]),
                    "error_rate": _safe_rate(stats["errors"], stats["calls"]),
                }
                for name, stats in sorted(self._provider_stats.items())
            }

            snaps = list(self._queue_snapshots.values())
            queue_depth = sum(s.depth for s in snaps)
            ages = [s.oldest_job_age_seconds for s in snaps if s.oldest_job_age_seconds is not None]
            oldest_age = max(ages) if ages else None
            interrupted_count = sum(len(s.interrupted_job_ids) for s in snaps)

            sorted_lat = sorted(self._latencies_ms)
            latency = LatencyStats(
                count=len(sorted_lat),
                p50_ms=_percentile(sorted_lat, 50.0),
                p95_ms=_percentile(sorted_lat, 95.0),
                max_ms=(sorted_lat[-1] if sorted_lat else None),
                slow_request_count=self._slow_request_count,
                slow_threshold_ms=self.slow_request_threshold_ms,
            )

            return MetricsSummary(
                events_ingested=self._events_ingested,
                extraction_ok=self._extraction_ok,
                extraction_failed=self._extraction_failed,
                extraction_blocked=self._extraction_blocked,
                extraction_skipped=self._extraction_skipped,
                extraction_total=extraction_total,
                extraction_success_rate=_safe_rate(self._extraction_ok, extraction_total),
                extraction_error_rate=_safe_rate(self._extraction_failed, extraction_total),
                retrieval_total=self._retrieval_total,
                search_returned_results=self._search_returned_results,
                retrieved_correct_evidence=self._retrieved_correct_evidence,
                retrieval_misses=self._retrieval_misses,
                retrieval_false_positives=self._retrieval_false_positives,
                retrieval_unverified_hits=self._retrieval_unverified_hits,
                retrieval_hit_rate=_safe_rate(self._search_returned_results, self._retrieval_total),
                correct_evidence_rate=_safe_rate(self._retrieved_correct_evidence, self._retrieval_total),
                provider_calls=provider_calls,
                provider_ok=provider_ok,
                provider_errors=provider_errors,
                provider_unavailable=provider_unavailable,
                provider_availability_rate=_safe_rate(provider_ok, provider_calls),
                provider_error_rate=_safe_rate(provider_errors, provider_calls),
                provider_breakdown=provider_breakdown,
                queue_depth=queue_depth,
                oldest_job_age_seconds=oldest_age,
                interrupted_job_count=interrupted_count,
                queue_snapshots_count=len(snaps),
                latency=latency,
                retries=self._retries,
                truncation_count=self._truncation_count,
                validation_failure_count=self._validation_failure_count,
                safety_event_count=self._safety_event_count,
            )


# ---------------------------------------------------------------------------
# Cost Controls
# ---------------------------------------------------------------------------


class CallKind(str, Enum):
    WRITER = "writer"
    REPLY = "reply"
    EMBEDDING = "embedding"
    RETRY = "retry"
    GRADING = "grading"


@dataclass(frozen=True)
class CostEntry:
    """Content-free cost ledger entry."""

    tenant_id: str
    user_id: str
    call_kind: CallKind
    cost_inr: float
    cost_source: CostSource
    input_tokens: int = 0
    output_tokens: int = 0
    embedding_tokens: int = 0
    conversation_id: str | None = None
    turn_id: str | None = None
    timestamp: datetime = field(default_factory=utcnow)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "call_kind": self.call_kind.value,
            "cost_inr": round(self.cost_inr, 8),
            "cost_source": self.cost_source.value,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "embedding_tokens": self.embedding_tokens,
            **({"conversation_id": self.conversation_id} if self.conversation_id else {}),
            **({"turn_id": self.turn_id} if self.turn_id else {}),
            "timestamp": self.timestamp.isoformat(),
            **({"note": self.note} if self.note else {}),
        }


@dataclass(frozen=True)
class CostAlert:
    level: str  # "warning" | "limit_exceeded"
    scope_key: str  # "global" or "<tenant_id>:<user_id>"
    current_inr: float
    limit_inr: float
    ratio: float
    cost_source: CostSource
    message: str
    timestamp: datetime = field(default_factory=utcnow)

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "scope_key": self.scope_key,
            "current_inr": round(self.current_inr, 8),
            "limit_inr": round(self.limit_inr, 8),
            "ratio": round(self.ratio, 6),
            "cost_source": self.cost_source.value,
            "message": self.message,
            "timestamp": self.timestamp.isoformat(),
        }


@dataclass(frozen=True)
class CostReport:
    """Explicit cost report keeping sources distinct and exposing denominators."""

    scope_key: str
    total_inr: float
    by_source_inr: dict[str, float]
    by_call_kind_inr: dict[str, float]
    user_turns_denominator: int
    conversations_denominator: int
    cost_per_1000_turns_inr: float | None
    cost_per_1000_conversations_inr: float | None
    by_source_per_1000_turns_inr: dict[str, float | None]
    by_source_per_1000_conversations_inr: dict[str, float | None]
    entries_count: int
    unresolved_count: int
    input_tokens: int
    output_tokens: int
    embedding_tokens: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope_key": self.scope_key,
            "total_inr": round(self.total_inr, 8),
            "by_source_inr": {k: round(v, 8) for k, v in self.by_source_inr.items()},
            "by_call_kind_inr": {k: round(v, 8) for k, v in self.by_call_kind_inr.items()},
            "user_turns_denominator": self.user_turns_denominator,
            "conversations_denominator": self.conversations_denominator,
            "cost_per_1000_turns_inr": (
                round(self.cost_per_1000_turns_inr, 8)
                if self.cost_per_1000_turns_inr is not None
                else None
            ),
            "cost_per_1000_conversations_inr": (
                round(self.cost_per_1000_conversations_inr, 8)
                if self.cost_per_1000_conversations_inr is not None
                else None
            ),
            "by_source_per_1000_turns_inr": {
                k: (round(v, 8) if v is not None else None)
                for k, v in self.by_source_per_1000_turns_inr.items()
            },
            "by_source_per_1000_conversations_inr": {
                k: (round(v, 8) if v is not None else None)
                for k, v in self.by_source_per_1000_conversations_inr.items()
            },
            "entries_count": self.entries_count,
            "unresolved_count": self.unresolved_count,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "embedding_tokens": self.embedding_tokens,
        }


def _cost_per_1000(amount_inr: float, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return (amount_inr / denominator) * 1000.0


class CostTracker:
    """Thread-safe INR cost tracker with hard limits and explicit denominators."""

    def __init__(
        self,
        *,
        global_limit_inr: float | None = None,
        per_user_limit_inr: float | None = None,
        warning_threshold_ratio: float = 0.8,
        on_alert: Callable[[CostAlert], None] | None = None,
    ) -> None:
        if global_limit_inr is not None and global_limit_inr < 0:
            raise ValueError("global_limit_inr must be >= 0")
        if per_user_limit_inr is not None and per_user_limit_inr < 0:
            raise ValueError("per_user_limit_inr must be >= 0")
        if not (0.0 < warning_threshold_ratio <= 1.0):
            raise ValueError("warning_threshold_ratio must be in (0.0, 1.0]")

        self._lock = threading.RLock()
        self.global_limit_inr = global_limit_inr
        self.per_user_limit_inr = per_user_limit_inr
        self.warning_threshold_ratio = warning_threshold_ratio
        self._on_alert = on_alert

        self._entries: list[CostEntry] = []
        self._alerts: list[CostAlert] = []
        self._warned_keys: set[str] = set()

        # Explicit denominator tracking: keyed by (tenant_id, user_id)
        self._turn_counts: dict[tuple[str, str], int] = {}
        self._seen_turn_ids: dict[tuple[str, str], set[str]] = {}
        self._seen_conversations: dict[tuple[str, str], set[str]] = {}
        self._anonymous_conversations: dict[tuple[str, str], int] = {}

    @property
    def alerts(self) -> tuple[CostAlert, ...]:
        with self._lock:
            return tuple(self._alerts)

    @property
    def entries(self) -> tuple[CostEntry, ...]:
        with self._lock:
            return tuple(self._entries)

    def _emit_alert(self, alert: CostAlert) -> None:
        self._alerts.append(alert)
        cb = self._on_alert
        if cb is not None:
            cb(alert)

    def _scope_totals_locked(self, tenant_id: str | None, user_id: str | None) -> float:
        if tenant_id is None or user_id is None:
            return sum(e.cost_inr for e in self._entries)
        return sum(e.cost_inr for e in self._entries if e.tenant_id == tenant_id and e.user_id == user_id)

    def _check_limits_locked(
        self,
        tenant_id: str,
        user_id: str,
        additional_inr: float,
        cost_source: CostSource,
        ts: datetime,
        *,
        raise_on_breach: bool,
        record_warnings: bool,
    ) -> list[CostAlert]:
        pending_alerts: list[CostAlert] = []
        breach_error: BudgetLimitError | None = None
        user_key = f"{tenant_id}:{user_id}"

        checks: list[tuple[str, float, float | None]] = [
            ("global", self._scope_totals_locked(None, None), self.global_limit_inr),
            (user_key, self._scope_totals_locked(tenant_id, user_id), self.per_user_limit_inr),
        ]

        for label, current, limit in checks:
            if limit is None:
                continue
            projected = current + additional_inr
            ratio = (projected / limit) if limit > 0 else (float("inf") if projected > 0 else 0.0)
            if projected > limit:
                alert = CostAlert(
                    level="limit_exceeded",
                    scope_key=label,
                    current_inr=projected,
                    limit_inr=limit,
                    ratio=ratio,
                    cost_source=cost_source,
                    message=f"Budget limit exceeded for {label}: {projected:.4f} INR > {limit:.4f} INR",
                    timestamp=ts,
                )
                pending_alerts.append(alert)
                if breach_error is None:
                    breach_error = BudgetLimitError(alert.message)
            elif record_warnings and limit > 0 and ratio >= self.warning_threshold_ratio:
                if label not in self._warned_keys:
                    self._warned_keys.add(label)
                    pending_alerts.append(
                        CostAlert(
                            level="warning",
                            scope_key=label,
                            current_inr=projected,
                            limit_inr=limit,
                            ratio=ratio,
                            cost_source=cost_source,
                            message=(
                                f"Budget warning for {label}: {projected:.4f} INR "
                                f"({ratio * 100:.1f}% of {limit:.4f} INR limit)"
                            ),
                            timestamp=ts,
                        )
                    )

        if raise_on_breach and breach_error is not None:
            for alert in pending_alerts:
                self._emit_alert(alert)
            raise breach_error
        return pending_alerts

    def check_budget(
        self,
        tenant_id: str,
        user_id: str,
        *,
        additional_inr: float = 0.0,
        cost_source: CostSource = CostSource.SIMULATED_ESTIMATE,
        now: datetime | None = None,
    ) -> None:
        """Pre-flight budget check; raises `BudgetLimitError` if cap would be exceeded."""
        if additional_inr < 0:
            raise ValueError("additional_inr must be >= 0")
        ts = ensure_utc(now or utcnow())
        with self._lock:
            self._check_limits_locked(
                tenant_id,
                user_id,
                additional_inr,
                cost_source,
                ts,
                raise_on_breach=True,
                record_warnings=False,
            )

    def record_turn(
        self,
        tenant_id: str,
        user_id: str,
        *,
        conversation_id: str | None = None,
        turn_id: str | None = None,
    ) -> None:
        """Explicitly increment turn / conversation denominators for `(tenant_id, user_id)`."""
        key = (tenant_id, user_id)
        with self._lock:
            if turn_id is not None:
                seen_turns = self._seen_turn_ids.setdefault(key, set())
                if turn_id not in seen_turns:
                    seen_turns.add(turn_id)
                    self._turn_counts[key] = self._turn_counts.get(key, 0) + 1
            else:
                self._turn_counts[key] = self._turn_counts.get(key, 0) + 1

            if conversation_id is not None:
                self._seen_conversations.setdefault(key, set()).add(conversation_id)
            else:
                self._anonymous_conversations[key] = self._anonymous_conversations.get(key, 0) + 1

    def record_cost(
        self,
        tenant_id: str,
        user_id: str,
        call_kind: CallKind,
        cost_inr: float,
        *,
        cost_source: CostSource,
        input_tokens: int = 0,
        output_tokens: int = 0,
        embedding_tokens: int = 0,
        conversation_id: str | None = None,
        turn_id: str | None = None,
        timestamp: datetime | None = None,
        note: str = "",
        allow_over_limit_for_unresolved: bool = False,
    ) -> CostEntry:
        """Record a single cost entry while enforcing configured hard INR caps."""
        if not tenant_id or not user_id:
            raise ValueError("tenant_id and user_id must be non-empty")
        if not isinstance(call_kind, CallKind):
            raise TypeError(f"Expected CallKind, got {type(call_kind).__name__}")
        if not isinstance(cost_source, CostSource):
            raise TypeError(f"Expected CostSource, got {type(cost_source).__name__}")
        amount = float(cost_inr)
        if amount < 0:
            raise ValueError("cost_inr must be >= 0")

        ts = ensure_utc(timestamp or utcnow())
        should_raise = not (allow_over_limit_for_unresolved and cost_source == CostSource.UNRESOLVED_CHARGE)

        with self._lock:
            pending_alerts = self._check_limits_locked(
                tenant_id,
                user_id,
                amount,
                cost_source,
                ts,
                raise_on_breach=should_raise,
                record_warnings=True,
            )
            entry = CostEntry(
                tenant_id=tenant_id,
                user_id=user_id,
                call_kind=call_kind,
                cost_inr=amount,
                cost_source=cost_source,
                input_tokens=max(0, int(input_tokens)),
                output_tokens=max(0, int(output_tokens)),
                embedding_tokens=max(0, int(embedding_tokens)),
                conversation_id=conversation_id,
                turn_id=turn_id,
                timestamp=ts,
                note=note,
            )
            self._entries.append(entry)

            key = (tenant_id, user_id)
            if turn_id is not None:
                seen_turns = self._seen_turn_ids.setdefault(key, set())
                if turn_id not in seen_turns:
                    seen_turns.add(turn_id)
                    self._turn_counts[key] = self._turn_counts.get(key, 0) + 1
            if conversation_id is not None:
                self._seen_conversations.setdefault(key, set()).add(conversation_id)

            for alert in pending_alerts:
                self._emit_alert(alert)
            return entry

    def record_from_trace(
        self,
        event: TraceEvent,
        *,
        call_kind: CallKind,
        turn_id: str | None = None,
        conversation_id: str | None = None,
        allow_over_limit_for_unresolved: bool = False,
    ) -> CostEntry:
        return self.record_cost(
            event.scope.tenant_id,
            event.scope.user_id,
            call_kind,
            event.cost_inr,
            cost_source=event.cost_source,
            input_tokens=event.input_tokens,
            output_tokens=event.output_tokens,
            embedding_tokens=event.embedding_tokens,
            conversation_id=conversation_id or event.scope.conversation_id,
            turn_id=turn_id,
            timestamp=event.timestamp,
            note=f"stage:{event.stage}",
            allow_over_limit_for_unresolved=allow_over_limit_for_unresolved,
        )

    def unresolved_charges(
        self,
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
    ) -> tuple[CostEntry, ...]:
        with self._lock:
            return tuple(
                e
                for e in self._entries
                if e.cost_source == CostSource.UNRESOLVED_CHARGE
                and (tenant_id is None or e.tenant_id == tenant_id)
                and (user_id is None or e.user_id == user_id)
            )

    def report(
        self,
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
    ) -> CostReport:
        if (tenant_id is None) != (user_id is None):
            raise ValueError("Provide both tenant_id and user_id, or neither for global report")

        with self._lock:
            if tenant_id is None:
                scope_key = "global"
                filtered = list(self._entries)
                turns = sum(self._turn_counts.values())
                conversations = (
                    sum(len(s) for s in self._seen_conversations.values())
                    + sum(self._anonymous_conversations.values())
                )
            else:
                assert user_id is not None
                key = (tenant_id, user_id)
                scope_key = f"{tenant_id}:{user_id}"
                filtered = [e for e in self._entries if e.tenant_id == tenant_id and e.user_id == user_id]
                turns = self._turn_counts.get(key, 0)
                conversations = (
                    len(self._seen_conversations.get(key, set()))
                    + self._anonymous_conversations.get(key, 0)
                )

        by_source: dict[str, float] = {src.value: 0.0 for src in CostSource}
        by_kind: dict[str, float] = {kind.value: 0.0 for kind in CallKind}
        total_inr = 0.0
        unresolved_count = 0
        input_tokens = 0
        output_tokens = 0
        embedding_tokens = 0

        for entry in filtered:
            total_inr += entry.cost_inr
            by_source[entry.cost_source.value] += entry.cost_inr
            by_kind[entry.call_kind.value] += entry.cost_inr
            if entry.cost_source == CostSource.UNRESOLVED_CHARGE:
                unresolved_count += 1
            input_tokens += entry.input_tokens
            output_tokens += entry.output_tokens
            embedding_tokens += entry.embedding_tokens

        by_source_per_1k_turns = {k: _cost_per_1000(v, turns) for k, v in by_source.items()}
        by_source_per_1k_convs = {k: _cost_per_1000(v, conversations) for k, v in by_source.items()}

        return CostReport(
            scope_key=scope_key,
            total_inr=total_inr,
            by_source_inr=by_source,
            by_call_kind_inr=by_kind,
            user_turns_denominator=turns,
            conversations_denominator=conversations,
            cost_per_1000_turns_inr=_cost_per_1000(total_inr, turns),
            cost_per_1000_conversations_inr=_cost_per_1000(total_inr, conversations),
            by_source_per_1000_turns_inr=by_source_per_1k_turns,
            by_source_per_1000_conversations_inr=by_source_per_1k_convs,
            entries_count=len(filtered),
            unresolved_count=unresolved_count,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            embedding_tokens=embedding_tokens,
        )


# ---------------------------------------------------------------------------
# Rollout Controls (ALL flags default OFF)
# ---------------------------------------------------------------------------


def rollout_bucket(tenant_id: str, user_id: str) -> int:
    """Deterministic SHA-256 bucket in `0..99` for `(tenant_id, user_id)`."""
    payload = json.dumps([tenant_id, user_id], separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(payload).digest()
    return int.from_bytes(digest[:8], "big") % 100


@dataclass(frozen=True)
class RolloutConfig:
    """Safe default-off rollout configuration for memory_v3."""

    enabled: bool = False
    default_engine: str = "card"
    per_client_engine: dict[str, str] = field(default_factory=dict)
    allowlist_tenants: frozenset[str] = field(default_factory=frozenset)
    rollout_pct: int = 0
    emergency_disabled: bool = False
    shadow_mode: bool = False
    pause_workers: bool = False
    allowlist_engine: str = "v3"
    rollout_engine: str = "v3"

    def __post_init__(self) -> None:
        if not (0 <= self.rollout_pct <= 100):
            raise ValueError(f"rollout_pct must be between 0 and 100, got {self.rollout_pct}")
        object.__setattr__(self, "per_client_engine", dict(self.per_client_engine))
        object.__setattr__(self, "allowlist_tenants", frozenset(self.allowlist_tenants))


class RolloutController:
    """Thread-safe controller enforcing deterministic rollout precedence and safe rollback."""

    def __init__(self, config: RolloutConfig | None = None) -> None:
        self._lock = threading.RLock()
        self._config = config or RolloutConfig()
        self._audit_log: list[dict[str, Any]] = []

    @property
    def config(self) -> RolloutConfig:
        with self._lock:
            return self._config

    @property
    def audit_log(self) -> tuple[dict[str, Any], ...]:
        with self._lock:
            return tuple(dict(item) for item in self._audit_log)

    def select_engine(self, scope: Scope) -> str:
        """Select engine strictly following precedence:

        emergency_disabled -> "card"
          > not enabled -> "card"
          > allowlist_tenants
          > per_client_engine
          > rollout_pct (deterministic SHA-256)
          > default_engine
        """
        require_scope(scope)
        with self._lock:
            cfg = self._config
        if cfg.emergency_disabled:
            return "card"
        if not cfg.enabled:
            return "card"
        if scope.tenant_id in cfg.allowlist_tenants:
            return cfg.allowlist_engine
        if scope.tenant_id in cfg.per_client_engine:
            return cfg.per_client_engine[scope.tenant_id]
        if cfg.rollout_pct > 0 and rollout_bucket(scope.tenant_id, scope.user_id) < cfg.rollout_pct:
            return cfg.rollout_engine
        return cfg.default_engine

    def workers_paused(self) -> bool:
        with self._lock:
            return self._config.pause_workers or self._config.emergency_disabled

    def pause_worker_execution(
        self,
        reason: str,
        *,
        actor: str = "operator",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = ensure_utc(now or utcnow())
        with self._lock:
            self._config = replace(self._config, pause_workers=True)
            event = {
                "timestamp": ts.isoformat(),
                "action": "pause_workers",
                "actor": actor,
                "reason": reason,
                "emergency_disabled": self._config.emergency_disabled,
                "pause_workers": True,
            }
            self._audit_log.append(event)
            return dict(event)

    def resume_worker_execution(
        self,
        reason: str,
        *,
        actor: str = "operator",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = ensure_utc(now or utcnow())
        with self._lock:
            if self._config.emergency_disabled:
                raise MemoryV3Error(
                    "Cannot resume workers while emergency_disabled=True; clear emergency rollback explicitly first"
                )
            self._config = replace(self._config, pause_workers=False)
            event = {
                "timestamp": ts.isoformat(),
                "action": "resume_workers",
                "actor": actor,
                "reason": reason,
                "emergency_disabled": False,
                "pause_workers": False,
            }
            self._audit_log.append(event)
            return dict(event)

    def rollback_to_legacy(
        self,
        reason: str,
        *,
        actor: str = "operator",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Emergency kill-switch: flips `emergency_disabled=True` + `pause_workers=True`."""
        ts = ensure_utc(now or utcnow())
        with self._lock:
            self._config = replace(
                self._config,
                emergency_disabled=True,
                pause_workers=True,
            )
            event = {
                "timestamp": ts.isoformat(),
                "action": "rollback_to_legacy",
                "actor": actor,
                "reason": reason,
                "engine_forced": "card",
                "emergency_disabled": True,
                "pause_workers": True,
            }
            self._audit_log.append(event)
            return dict(event)

    def update_config(
        self,
        new_config: RolloutConfig,
        *,
        reason: str,
        actor: str = "operator",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = ensure_utc(now or utcnow())
        with self._lock:
            self._config = new_config
            event = {
                "timestamp": ts.isoformat(),
                "action": "update_config",
                "actor": actor,
                "reason": reason,
                "enabled": new_config.enabled,
                "default_engine": new_config.default_engine,
                "rollout_pct": new_config.rollout_pct,
                "emergency_disabled": new_config.emergency_disabled,
                "shadow_mode": new_config.shadow_mode,
                "pause_workers": new_config.pause_workers,
                "allowlist_count": len(new_config.allowlist_tenants),
                "per_client_count": len(new_config.per_client_engine),
            }
            self._audit_log.append(event)
            return dict(event)


# ---------------------------------------------------------------------------
# Store Snapshot Hash & Isolated Shadow Runner
# ---------------------------------------------------------------------------


def snapshot_store_state(store: LocalMemoryStore) -> str:
    """Compute a deterministic SHA-256 hash of all state in `store` without returning raw text."""
    hasher = hashlib.sha256()
    with store._lock:
        for prefix in sorted(store._scopes.keys()):
            state = store._scopes[prefix]
            payload = {
                "scope_prefix": prefix,
                "scope": state.scope.to_safe_dict(),
                "tombstone_token": state.tombstone_token,
                "deleted_ids": sorted(state.deleted_ids),
                "tombstones": [
                    {
                        "record_id": t.record_id,
                        "tombstone_token": t.tombstone_token,
                        "deleted_at": t.deleted_at.isoformat(),
                        "reason": t.reason,
                    }
                    for t in state.tombstones
                ],
                "cursor": state.cursor.to_tuple() if state.cursor else None,
                "next_seq": state.next_seq,
                "records": [
                    {
                        "id": rec.id,
                        "kind": rec.kind.value,
                        "status": rec.status.value,
                        "version": rec.version,
                        "value_sha256": hashlib.sha256(rec.value.encode("utf-8")).hexdigest(),
                        "subject": rec.subject,
                        "entity_id": rec.entity_id,
                        "slot": rec.slot,
                        "supersedes": rec.supersedes,
                        "superseded_by": rec.superseded_by,
                        "tombstone_token": rec.tombstone_token,
                        "ambiguity": rec.ambiguity.value,
                        "sensitivity": rec.sensitivity.value,
                        "metadata": rec.metadata,
                    }
                    for rec in sorted(state.records.values(), key=lambda r: r.id)
                ],
                "messages": [
                    {
                        "message_id": m.message_id,
                        "seq": m.seq,
                        "created_at": m.created_at.isoformat(),
                        "content_sha256": hashlib.sha256(m.content.encode("utf-8")).hexdigest(),
                    }
                    for m in sorted(state.messages, key=lambda m: m.cursor_key())
                ],
                "jobs": [
                    {
                        "job_id": j.job_id,
                        "task": j.task,
                        "status": j.status,
                        "retries": j.retries,
                        "tombstone_token": j.tombstone_token,
                        "batch_signature": j.batch_signature,
                        "target_record_ids": list(j.target_record_ids),
                    }
                    for j in sorted(state.jobs.values(), key=lambda j: j.job_id)
                ],
                "active_batch_locks": dict(sorted(state.active_batch_locks.items())),
            }
            hasher.update(json.dumps(payload, sort_keys=True, default=str).encode("utf-8"))
    return hasher.hexdigest()


def _count_all_jobs(store: LocalMemoryStore) -> int:
    with store._lock:
        return sum(len(s.jobs) for s in store._scopes.values())


@dataclass(frozen=True)
class ShadowRunResult:
    shadow_scope: Scope
    primary_snapshot_before: str
    primary_snapshot_after: str
    primary_unchanged: bool
    real_sends: int
    primary_queue_jobs_added: int
    shadow_records_created: int
    retrieval_result: RetrievalResult | None
    provider_output: dict[str, Any] | None
    cost_inr: float
    cost_source: CostSource
    trace_events: tuple[TraceEvent, ...]
    skipped: bool = False
    skip_reason: str | None = None


class ShadowRunner:
    """Runs isolated candidate evaluations inside `scope.with_namespace('shadow')`.

    Enforces:
    - Zero mutations to `primary_store` (verified by SHA-256 snapshot hash)
    - Zero real sends (`real_sends == 0`)
    - Zero duplicate jobs in `primary_store` queue
    - Zero unbudgeted spend (pre-flight check via `CostTracker` when attached)
    """

    def __init__(
        self,
        primary_store: LocalMemoryStore,
        *,
        shadow_store: LocalMemoryStore | None = None,
        shadow_search: HybridMemorySearch | None = None,
        fake_provider: Callable[..., Any] | None = None,
        cost_tracker: CostTracker | None = None,
        rollout: RolloutController | None = None,
        namespace: str = "shadow",
    ) -> None:
        if not isinstance(namespace, str) or not namespace.strip():
            raise ValueError("shadow namespace must be a non-empty string")
        if shadow_store is primary_store:
            raise ValueError("shadow_store must be completely isolated from primary_store")
        self.primary_store = primary_store
        self.shadow_store = shadow_store if shadow_store is not None else LocalMemoryStore()
        if shadow_search is not None:
            if shadow_search.store is primary_store:
                raise ValueError("shadow_search must NOT be attached to primary_store")
            self.shadow_search = shadow_search
        else:
            self.shadow_search = HybridMemorySearch(self.shadow_store)
        self.fake_provider = fake_provider
        self.cost_tracker = cost_tracker
        self.rollout = rollout
        self.namespace = namespace.strip()

    def _invoke_fake_provider(
        self,
        shadow_scope: Scope,
        query: str,
        retrieval: RetrievalResult,
    ) -> dict[str, Any] | None:
        if self.fake_provider is None:
            return None
        sig = inspect.signature(self.fake_provider)
        params = list(sig.parameters.values())
        if len(params) == 1:
            raw = self.fake_provider(retrieval)
        elif len(params) == 2:
            raw = self.fake_provider(query, retrieval)
        else:
            raw = self.fake_provider(shadow_scope, query, retrieval)
        if inspect.isawaitable(raw):
            raise MemoryV3Error("ShadowRunner fake_provider must be synchronous offline callable")
        if isinstance(raw, dict):
            return dict(raw)
        return {"result": raw}

    def run(
        self,
        scope: Scope,
        *,
        query: str,
        records_to_save: Sequence[MemoryRecord] = (),
        now: datetime | None = None,
        token_budget: int = 800,
        budget_estimate_inr: float = 0.0,
        trace: TraceCollector | None = None,
    ) -> ShadowRunResult:
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        if scope.namespace == self.namespace:
            raise ValueError(
                f"Shadow namespace {self.namespace!r} must differ from primary namespace {scope.namespace!r}"
            )
        shadow_scope = scope.with_namespace(self.namespace)

        primary_before = snapshot_store_state(self.primary_store)
        jobs_before = _count_all_jobs(self.primary_store)
        local_trace = TraceCollector(
            request_id=(trace.request_id if trace is not None else f"shadow:{shadow_scope.cache_prefix()}"),
            scope=shadow_scope,
        )

        # Respect rollout kill-switch & shadow flag when a controller is wired in.
        if self.rollout is not None:
            if self.rollout.config.emergency_disabled:
                local_trace.record("shadow_run", StageStatus.SKIPPED, reason_code="emergency_disabled")
                primary_after = snapshot_store_state(self.primary_store)
                return ShadowRunResult(
                    shadow_scope=shadow_scope,
                    primary_snapshot_before=primary_before,
                    primary_snapshot_after=primary_after,
                    primary_unchanged=(primary_before == primary_after),
                    real_sends=0,
                    primary_queue_jobs_added=_count_all_jobs(self.primary_store) - jobs_before,
                    shadow_records_created=0,
                    retrieval_result=None,
                    provider_output=None,
                    cost_inr=0.0,
                    cost_source=CostSource.ZERO_LOCAL,
                    trace_events=tuple(local_trace.events),
                    skipped=True,
                    skip_reason="emergency_disabled",
                )
            if not self.rollout.config.shadow_mode:
                local_trace.record("shadow_run", StageStatus.SKIPPED, reason_code="shadow_mode_disabled")
                primary_after = snapshot_store_state(self.primary_store)
                return ShadowRunResult(
                    shadow_scope=shadow_scope,
                    primary_snapshot_before=primary_before,
                    primary_snapshot_after=primary_after,
                    primary_unchanged=(primary_before == primary_after),
                    real_sends=0,
                    primary_queue_jobs_added=_count_all_jobs(self.primary_store) - jobs_before,
                    shadow_records_created=0,
                    retrieval_result=None,
                    provider_output=None,
                    cost_inr=0.0,
                    cost_source=CostSource.ZERO_LOCAL,
                    trace_events=tuple(local_trace.events),
                    skipped=True,
                    skip_reason="shadow_mode_disabled",
                )

        # Enforce budget BEFORE any shadow work begins (zero unbudgeted spend).
        cost_source = CostSource.SIMULATED_ESTIMATE if budget_estimate_inr > 0 else CostSource.ZERO_LOCAL
        if self.cost_tracker is not None:
            self.cost_tracker.check_budget(
                scope.tenant_id,
                scope.user_id,
                additional_inr=budget_estimate_inr,
                cost_source=cost_source,
                now=ts,
            )

        # Save candidate records ONLY into the isolated shadow store & namespace.
        created = 0
        for rec in records_to_save:
            scope.assert_matches(rec.scope)
            shadow_rec = replace(
                rec,
                scope=shadow_scope,
                metadata=dict(rec.metadata),
            )
            self.shadow_store.save_record(shadow_scope, shadow_rec, now=ts)
            created += 1

        local_trace.record(
            "shadow_save",
            StageStatus.OK,
            details={"shadow_records_created": created},
        )

        # Run retrieval strictly inside the shadow namespace.
        retrieval = self.shadow_search.search(
            shadow_scope,
            query,
            now=ts,
            token_budget=token_budget,
        )
        local_trace.record(
            "retrieval",
            StageStatus.OK if retrieval.had_hits else StageStatus.MISSING,
            details={
                "returned_count": len(retrieval.candidates),
                "had_hits": retrieval.had_hits,
                "candidate_ids": [c.record.id for c in retrieval.candidates],
                "shadow": True,
            },
        )

        # Call local fake provider only; real_sends is strictly 0.
        provider_output = self._invoke_fake_provider(shadow_scope, query, retrieval)
        if provider_output is not None:
            local_trace.record(
                "shadow_provider",
                StageStatus.OK,
                cost_inr=budget_estimate_inr,
                cost_source=cost_source,
                details={"provider": "fake_local_shadow", "real_sends": 0},
            )

        if self.cost_tracker is not None and budget_estimate_inr > 0:
            self.cost_tracker.record_cost(
                scope.tenant_id,
                scope.user_id,
                CallKind.REPLY,
                budget_estimate_inr,
                cost_source=cost_source,
                timestamp=ts,
                note="shadow_run",
            )

        primary_after = snapshot_store_state(self.primary_store)
        jobs_added = _count_all_jobs(self.primary_store) - jobs_before
        primary_unchanged = primary_before == primary_after
        if not primary_unchanged:
            raise MemoryV3Error("Shadow run unexpectedly mutated primary_store!")
        if jobs_added != 0:
            raise MemoryV3Error(f"Shadow run unexpectedly added {jobs_added} job(s) to primary_store!")

        return ShadowRunResult(
            shadow_scope=shadow_scope,
            primary_snapshot_before=primary_before,
            primary_snapshot_after=primary_after,
            primary_unchanged=primary_unchanged,
            real_sends=0,
            primary_queue_jobs_added=jobs_added,
            shadow_records_created=created,
            retrieval_result=retrieval,
            provider_output=provider_output,
            cost_inr=budget_estimate_inr,
            cost_source=cost_source,
            trace_events=tuple(local_trace.events),
        )
