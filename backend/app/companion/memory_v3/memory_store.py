"""Isolated local versioned memory store for Anril Agents (memory_v3).

Thread-safe in-memory implementation of the `memory_v3` storage invariants:
- Strict `Scope` validation on every read, write, cursor, job, rebuild, and delete.
- All `MemoryKind` types and `Provenance` separation preserved.
- `Sensitivity.RESTRICTED_SAFETY` TTL expiry and similarity-independent urgent retrieval.
- Identity collision prevention via `entity_id` (never merges solely by display name).
- Ambiguous ownership stays `TENTATIVE`/`UNKNOWN` until explicitly confirmed.
- Delivery-gated clarification: `CLARIFICATION_ASKED` set ONLY when `delivered=True`.
- Tombstone fencing: `forget()` scrubs deleted text, purges summaries/indexes/caches/jobs,
  increments `tombstone_token`, and blocks stale workers even across `rebuild_indexes()`.
- Durable-style inbox cursor ordered stably by `(created_at, seq, message_id)`.

Offline only: zero network access, zero live DB calls, zero external spend.
"""
from __future__ import annotations

import copy
import threading
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from app.companion.memory_v3.contracts import (
    AmbiguityState,
    ForgetResult,
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    MemoryV3Error,
    Provenance,
    Scope,
    ScopeError,
    Sensitivity,
    ValidationFailureError,
    WriterOp,
    WriterOpType,
    utcnow,
)

# Kinds that may legitimately exist without a personal `subject`.
SUBJECT_OPTIONAL_KINDS = frozenset(
    {
        MemoryKind.SUMMARY,
        MemoryKind.COMMUNICATION_RULE,
        MemoryKind.APP_DATA,
        MemoryKind.PREDICTION,
        MemoryKind.SAFETY_STATE,
    }
)

# Kinds representing dated occurrences / plans that must never overwrite earlier entries.
EVENT_LIKE_KINDS = frozenset({MemoryKind.EVENT, MemoryKind.FUTURE_PLAN})

DEFAULT_SAFETY_TTL = timedelta(hours=24)


class StaleTombstoneError(MemoryV3Error):
    """Raised when a stale worker or op tries to commit behind a tombstone token."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def ensure_utc(dt: datetime) -> datetime:
    """Normalize datetime to timezone-aware UTC for stable comparisons."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def require_scope(scope: Scope) -> Scope:
    """Validate that a caller supplied a real `Scope` instance."""
    if not isinstance(scope, Scope):
        raise ScopeError(f"Expected Scope instance, got {type(scope).__name__}")
    return scope


def _scope_key(scope: Scope) -> str:
    require_scope(scope)
    return scope.cache_prefix()


def _copy_record(record: MemoryRecord) -> MemoryRecord:
    return replace(record, metadata=copy.deepcopy(record.metadata))


def _norm_text(value: str) -> str:
    return " ".join(value.casefold().split())


def _is_ambiguous_ownership(kind: MemoryKind, subject: str | None, ambiguity: AmbiguityState) -> bool:
    if ambiguity in (
        AmbiguityState.UNKNOWN,
        AmbiguityState.CLARIFICATION_PENDING,
        AmbiguityState.CLARIFICATION_ASKED,
    ):
        return True
    if subject is None and kind not in SUBJECT_OPTIONAL_KINDS:
        return True
    return False


# ---------------------------------------------------------------------------
# Inbox / Cursor / Tombstone / Job Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True)
class CursorKey:
    """Stable composite cursor key for equal-timestamp ordering."""

    created_at: datetime
    seq: int
    message_id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", ensure_utc(self.created_at))

    def to_tuple(self) -> tuple[str, int, str]:
        return (self.created_at.isoformat(), self.seq, self.message_id)

    @classmethod
    def from_tuple(cls, raw: tuple[str, int, str]) -> "CursorKey":
        return cls(
            created_at=datetime.fromisoformat(raw[0]),
            seq=int(raw[1]),
            message_id=str(raw[2]),
        )


@dataclass(frozen=True)
class InboxMessage:
    """Ordered message waiting for background memory extraction."""

    message_id: str
    scope: Scope
    role: str
    content: str
    created_at: datetime
    seq: int
    language: str = "en"
    conversation_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def cursor_key(self) -> CursorKey:
        return CursorKey(created_at=self.created_at, seq=self.seq, message_id=self.message_id)

    def to_writer_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "role": self.role,
            "content": self.content,
            "created_at": self.created_at.isoformat(),
            "seq": self.seq,
            "language": self.language,
            **({"conversation_id": self.conversation_id} if self.conversation_id else {}),
            **({"metadata": copy.deepcopy(self.metadata)} if self.metadata else {}),
        }


@dataclass(frozen=True)
class TombstoneEntry:
    """Content-free tombstone entry used to fence stale workers and explain deletes."""

    record_id: str | None  # None means full-scope wipe
    scope_prefix: str
    tombstone_token: int
    deleted_at: datetime
    reason: str
    source_message_id: str | None = None


@dataclass
class QueuedJob:
    """Tracked background worker job inside a scope."""

    job_id: str
    scope: Scope
    task: str
    status: str  # "queued" | "running" | "completed" | "cancelled" | "failed"
    tombstone_token: int
    batch_signature: str | None = None
    target_record_ids: tuple[str, ...] = ()
    retries: int = 0
    last_error: str | None = None
    backoff_seconds: float = 0.0
    created_at: datetime = field(default_factory=utcnow)
    updated_at: datetime = field(default_factory=utcnow)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class IndexSyncReport:
    purged_vectors: int = 0
    purged_keyword_docs: int = 0
    purged_cache_keys: int = 0


class StoreIndexHook(Protocol):
    """Observer hook allowing search indexes and caches to stay fenced and in sync."""

    def on_upsert(self, scope: Scope, record: MemoryRecord, tombstone_token: int) -> None: ...

    def on_remove(self, scope: Scope, record_ids: tuple[str, ...], tombstone_token: int) -> IndexSyncReport: ...

    def on_forget(
        self,
        scope: Scope,
        record_ids: tuple[str, ...],
        *,
        all_for_scope: bool,
        tombstone_token: int,
    ) -> IndexSyncReport: ...

    def on_rebuild(
        self,
        scope: Scope,
        eligible_records: list[MemoryRecord],
        tombstone_token: int,
    ) -> IndexSyncReport: ...


@dataclass
class _ScopeState:
    scope: Scope
    records: dict[str, MemoryRecord] = field(default_factory=dict)
    tombstone_token: int = 0
    tombstones: list[TombstoneEntry] = field(default_factory=list)
    deleted_ids: set[str] = field(default_factory=set)
    messages: list[InboxMessage] = field(default_factory=list)
    next_seq: int = 1
    cursor: CursorKey | None = None
    jobs: dict[str, QueuedJob] = field(default_factory=dict)
    active_batch_locks: dict[str, str] = field(default_factory=dict)  # batch_signature -> job_id


# ---------------------------------------------------------------------------
# LocalMemoryStore
# ---------------------------------------------------------------------------


class LocalMemoryStore:
    """Thread-safe local memory store implementing `memory_v3` contracts."""

    def __init__(self, *, default_safety_ttl: timedelta = DEFAULT_SAFETY_TTL) -> None:
        self._lock = threading.RLock()
        self._scopes: dict[str, _ScopeState] = {}
        self._record_scope: dict[str, str] = {}
        self._job_scope: dict[str, str] = {}
        self._index_hooks: list[StoreIndexHook] = []
        self.default_safety_ttl = default_safety_ttl

    # -- hook registration --

    def register_index_hook(self, hook: StoreIndexHook) -> None:
        with self._lock:
            if hook not in self._index_hooks:
                self._index_hooks.append(hook)

    def _hooks_snapshot(self) -> list[StoreIndexHook]:
        with self._lock:
            return list(self._index_hooks)

    # -- scope helpers --

    def _get_or_create_state(self, scope: Scope) -> _ScopeState:
        key = _scope_key(scope)
        state = self._scopes.get(key)
        if state is None:
            state = _ScopeState(scope=scope)
            self._scopes[key] = state
        else:
            state.scope.assert_matches(scope)
        return state

    def _assert_record_scope(self, scope: Scope, record_id: str) -> str:
        key = _scope_key(scope)
        owner = self._record_scope.get(record_id)
        if owner is not None and owner != key:
            raise ScopeError(f"Record {record_id!r} does not belong to requested scope")
        return key

    def _assert_job_scope(self, scope: Scope, job_id: str) -> str:
        key = _scope_key(scope)
        owner = self._job_scope.get(job_id)
        if owner is not None and owner != key:
            raise ScopeError(f"Job {job_id!r} does not belong to requested scope")
        return key

    def _check_tombstone_token(self, state: _ScopeState, expected_token: int | None) -> None:
        if expected_token is not None and expected_token < state.tombstone_token:
            raise StaleTombstoneError(
                f"Stale tombstone_token {expected_token} < current {state.tombstone_token}"
            )

    def get_tombstone_token(self, scope: Scope) -> int:
        with self._lock:
            state = self._get_or_create_state(scope)
            return state.tombstone_token

    # -- direct record operations --

    def save_record(
        self,
        scope: Scope,
        record: MemoryRecord,
        *,
        now: datetime | None = None,
        expected_tombstone_token: int | None = None,
    ) -> MemoryRecord:
        """Persist a `MemoryRecord` directly with full scope and tombstone checks."""
        require_scope(scope)
        scope.assert_matches(record.scope)
        if not isinstance(record.source_message_id, str) or not record.source_message_id.strip():
            raise ValidationFailureError("source_message_id must be a non-empty string")
        ts = ensure_utc(now or utcnow())

        with self._lock:
            state = self._get_or_create_state(scope)
            self._check_tombstone_token(state, expected_tombstone_token)
            key = self._assert_record_scope(scope, record.id)

            if record.id in state.deleted_ids:
                raise StaleTombstoneError(f"Cannot save tombstoned record {record.id!r}")

            stored = _copy_record(record)
            stored.observed_at = ensure_utc(stored.observed_at)
            stored.effective_at = ensure_utc(stored.effective_at or stored.observed_at)
            if stored.expires_at is not None:
                stored.expires_at = ensure_utc(stored.expires_at)

            # Enforce safety TTL when omitted
            if (
                stored.sensitivity == Sensitivity.RESTRICTED_SAFETY
                or stored.kind == MemoryKind.SAFETY_STATE
            ) and stored.expires_at is None:
                stored.expires_at = ts + self.default_safety_ttl

            # Enforce delivery-gated clarification invariant
            if stored.ambiguity == AmbiguityState.CLARIFICATION_ASKED and not stored.metadata.get(
                "clarification_delivered_at"
            ):
                stored.ambiguity = AmbiguityState.CLARIFICATION_PENDING

            # Enforce ambiguous ownership invariant
            if _is_ambiguous_ownership(stored.kind, stored.subject, stored.ambiguity):
                if stored.status == MemoryStatus.ACTIVE:
                    stored.status = MemoryStatus.TENTATIVE
                if stored.subject is None and stored.kind not in SUBJECT_OPTIONAL_KINDS:
                    if stored.ambiguity == AmbiguityState.CONFIRMED:
                        stored.ambiguity = AmbiguityState.UNKNOWN

            stored.tombstone_token = state.tombstone_token
            state.records[stored.id] = stored
            self._record_scope[stored.id] = key
            token = state.tombstone_token
            result = _copy_record(stored)

        hooks = self._hooks_snapshot()
        if result.status in (MemoryStatus.DELETED, MemoryStatus.EXPIRED, MemoryStatus.SUPERSEDED):
            for hook in hooks:
                hook.on_remove(scope, (result.id,), token)
        else:
            for hook in hooks:
                hook.on_upsert(scope, result, token)
        return result

    # -- writer ops application --

    def _find_matching_record(
        self,
        state: _ScopeState,
        op: WriterOp,
        *,
        include_tentative: bool = True,
        allow_conflict: bool = True,
    ) -> MemoryRecord | None:
        if op.target_record_id is not None:
            rec = state.records.get(op.target_record_id)
            if rec is None:
                raise ValidationFailureError(f"Target record {op.target_record_id!r} not found in scope")
            return rec

        if op.slot is None:
            return None

        allowed_statuses = {MemoryStatus.ACTIVE}
        if include_tentative:
            allowed_statuses.add(MemoryStatus.TENTATIVE)
        if allow_conflict:
            allowed_statuses.add(MemoryStatus.CONFLICTED)

        candidates: list[MemoryRecord] = []
        for rec in state.records.values():
            if rec.status not in allowed_statuses:
                continue
            if rec.kind != op.kind or rec.slot != op.slot:
                continue
            # STRICT identity collision prevention: never merge across distinct entity_ids!
            if op.entity_id is not None or rec.entity_id is not None:
                if rec.entity_id != op.entity_id:
                    continue
            elif rec.subject != op.subject:
                continue
            candidates.append(rec)

        if not candidates:
            return None
        candidates.sort(key=lambda r: (r.observed_at, r.version, r.id), reverse=True)
        return candidates[0]

    def _find_exact_duplicate(self, state: _ScopeState, op: WriterOp, effective_at: datetime) -> MemoryRecord | None:
        norm_val = _norm_text(op.value)
        for rec in state.records.values():
            if rec.status in (MemoryStatus.DELETED, MemoryStatus.EXPIRED, MemoryStatus.SUPERSEDED):
                continue
            if rec.kind != op.kind:
                continue
            # Never deduplicate across distinct entities even if value/subject text matches
            if rec.entity_id != op.entity_id:
                continue
            if rec.subject != op.subject:
                continue
            if rec.slot != op.slot:
                continue
            if rec.provenance != op.provenance:
                continue
            if _norm_text(rec.value) != norm_val:
                continue
            if op.kind in EVENT_LIKE_KINDS:
                if rec.effective_at != effective_at and rec.source_message_id != op.source_message_id:
                    continue
            return rec
        return None

    def _build_record_from_op(
        self,
        scope: Scope,
        op: WriterOp,
        ts: datetime,
        tombstone_token: int,
        *,
        status: MemoryStatus = MemoryStatus.ACTIVE,
        version: int = 1,
        supersedes: str | None = None,
        fallback_entity_id: str | None = None,
        fallback_subject: str | None = None,
        fallback_relationship: str | None = None,
        fallback_slot: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> MemoryRecord:
        subject = op.subject if op.subject is not None else fallback_subject
        entity_id = op.entity_id if op.entity_id is not None else fallback_entity_id
        relationship = op.relationship if op.relationship is not None else fallback_relationship
        slot = op.slot if op.slot is not None else fallback_slot

        # Never allow writer ops to directly mark CLARIFICATION_ASKED without delivery ack
        ambiguity = op.ambiguity
        if ambiguity == AmbiguityState.CLARIFICATION_ASKED:
            ambiguity = AmbiguityState.CLARIFICATION_PENDING

        if subject is None and op.kind not in SUBJECT_OPTIONAL_KINDS and ambiguity == AmbiguityState.CONFIRMED:
            ambiguity = AmbiguityState.UNKNOWN

        final_status = status
        if final_status == MemoryStatus.ACTIVE and _is_ambiguous_ownership(op.kind, subject, ambiguity):
            final_status = MemoryStatus.TENTATIVE

        effective_at = ensure_utc(op.effective_at or ts)
        expires_at = ensure_utc(op.expires_at) if op.expires_at is not None else None
        if (op.sensitivity == Sensitivity.RESTRICTED_SAFETY or op.kind == MemoryKind.SAFETY_STATE) and expires_at is None:
            expires_at = ts + self.default_safety_ttl

        metadata: dict[str, Any] = {}
        if op.reason:
            metadata["reason"] = op.reason
        if extra_metadata:
            metadata.update(copy.deepcopy(extra_metadata))

        return MemoryRecord(
            scope=scope,
            kind=op.kind,
            value=op.value,
            source_message_id=op.source_message_id.strip(),
            original_language=op.original_language or "en",
            observed_at=ts,
            entity_id=entity_id,
            subject=subject,
            relationship=relationship,
            slot=slot,
            evidence_ref=op.evidence_ref,
            effective_at=effective_at,
            expires_at=expires_at,
            status=final_status,
            ambiguity=ambiguity,
            provenance=op.provenance,
            sensitivity=op.sensitivity,
            importance=max(0.0, min(1.0, float(op.importance))),
            version=version,
            supersedes=supersedes,
            tombstone_token=tombstone_token,
            metadata=metadata,
        )

    def apply_writer_ops(
        self,
        scope: Scope,
        ops: list[WriterOp] | tuple[WriterOp, ...],
        *,
        now: datetime | None = None,
        expected_tombstone_token: int | None = None,
    ) -> list[MemoryRecord]:
        """Atomically validate and apply structured `WriterOp`s inside `scope`."""
        require_scope(scope)
        ts = ensure_utc(now or utcnow())

        # Pre-validate all ops before mutating state (atomic batch behavior).
        for idx, op in enumerate(ops):
            if not isinstance(op, WriterOp):
                raise ValidationFailureError(f"Op #{idx} is not a WriterOp")
            if op.op == WriterOpType.NOOP:
                continue
            if not isinstance(op.source_message_id, str) or not op.source_message_id.strip():
                raise ValidationFailureError(f"Op #{idx} ({op.op.value}) missing non-empty source_message_id")
            if not isinstance(op.kind, MemoryKind):
                raise ValidationFailureError(f"Op #{idx} invalid kind: {op.kind!r}")
            if not isinstance(op.op, WriterOpType):
                raise ValidationFailureError(f"Op #{idx} invalid op: {op.op!r}")
            if op.target_record_id is not None:
                self._assert_record_scope(scope, op.target_record_id)

        upserts: list[MemoryRecord] = []
        removals: list[str] = []
        delete_requests: list[tuple[str, str]] = []
        applied: list[MemoryRecord] = []

        with self._lock:
            state = self._get_or_create_state(scope)
            self._check_tombstone_token(state, expected_tombstone_token)
            key = _scope_key(scope)

            for op in ops:
                if op.op == WriterOpType.NOOP:
                    continue

                effective_at = ensure_utc(op.effective_at or ts)

                if op.op == WriterOpType.ADD:
                    dup = self._find_exact_duplicate(state, op, effective_at)
                    if dup is not None:
                        applied.append(_copy_record(dup))
                        continue
                    rec = self._build_record_from_op(scope, op, ts, state.tombstone_token)
                    state.records[rec.id] = rec
                    self._record_scope[rec.id] = key
                    rec_copy = _copy_record(rec)
                    upserts.append(rec_copy)
                    applied.append(rec_copy)

                elif op.op == WriterOpType.NEW_EVENT:
                    # Dated events NEVER overwrite or supersede prior events.
                    dup = self._find_exact_duplicate(state, op, effective_at)
                    if dup is not None:
                        applied.append(_copy_record(dup))
                        continue
                    rec = self._build_record_from_op(scope, op, ts, state.tombstone_token)
                    state.records[rec.id] = rec
                    self._record_scope[rec.id] = key
                    rec_copy = _copy_record(rec)
                    upserts.append(rec_copy)
                    applied.append(rec_copy)

                elif op.op == WriterOpType.UPDATE:
                    target = self._find_matching_record(state, op)
                    if target is not None:
                        if target.id in state.deleted_ids or target.status == MemoryStatus.DELETED:
                            raise StaleTombstoneError(
                                f"Cannot update tombstoned record {target.id!r}"
                            )
                        rec = self._build_record_from_op(
                            scope,
                            op,
                            ts,
                            state.tombstone_token,
                            status=MemoryStatus.ACTIVE,
                            version=target.version + 1,
                            supersedes=target.id,
                            fallback_entity_id=target.entity_id,
                            fallback_subject=target.subject,
                            fallback_relationship=target.relationship,
                            fallback_slot=target.slot,
                        )
                        target.status = MemoryStatus.SUPERSEDED
                        target.superseded_by = rec.id
                        state.records[rec.id] = rec
                        self._record_scope[rec.id] = key
                        removals.append(target.id)
                        rec_copy = _copy_record(rec)
                        upserts.append(rec_copy)
                        applied.append(rec_copy)
                    else:
                        rec = self._build_record_from_op(scope, op, ts, state.tombstone_token)
                        state.records[rec.id] = rec
                        self._record_scope[rec.id] = key
                        rec_copy = _copy_record(rec)
                        upserts.append(rec_copy)
                        applied.append(rec_copy)

                elif op.op == WriterOpType.CONFLICT:
                    target = self._find_matching_record(state, op)
                    if target is not None:
                        if target.id in state.deleted_ids or target.status == MemoryStatus.DELETED:
                            raise StaleTombstoneError(
                                f"Cannot conflict against tombstoned record {target.id!r}"
                            )
                        rec = self._build_record_from_op(
                            scope,
                            op,
                            ts,
                            state.tombstone_token,
                            status=MemoryStatus.CONFLICTED,
                            version=target.version + 1,
                            fallback_entity_id=target.entity_id,
                            fallback_subject=target.subject,
                            fallback_relationship=target.relationship,
                            fallback_slot=target.slot,
                            extra_metadata={"conflicts_with": [target.id]},
                        )
                        rec.ambiguity = (
                            AmbiguityState.UNKNOWN
                            if rec.subject is None and rec.kind not in SUBJECT_OPTIONAL_KINDS
                            else AmbiguityState.CLARIFICATION_PENDING
                        )
                        target.status = MemoryStatus.CONFLICTED
                        if target.ambiguity == AmbiguityState.CONFIRMED:
                            target.ambiguity = AmbiguityState.CLARIFICATION_PENDING
                        existing_conflicts = list(target.metadata.get("conflicts_with", []))
                        if rec.id not in existing_conflicts:
                            existing_conflicts.append(rec.id)
                        target.metadata["conflicts_with"] = existing_conflicts

                        state.records[rec.id] = rec
                        self._record_scope[rec.id] = key
                        target_copy = _copy_record(target)
                        rec_copy = _copy_record(rec)
                        upserts.append(target_copy)
                        upserts.append(rec_copy)
                        applied.append(rec_copy)
                    else:
                        rec = self._build_record_from_op(
                            scope,
                            op,
                            ts,
                            state.tombstone_token,
                            status=MemoryStatus.CONFLICTED,
                        )
                        if rec.ambiguity == AmbiguityState.CONFIRMED:
                            rec.ambiguity = AmbiguityState.CLARIFICATION_PENDING
                        state.records[rec.id] = rec
                        self._record_scope[rec.id] = key
                        rec_copy = _copy_record(rec)
                        upserts.append(rec_copy)
                        applied.append(rec_copy)

                elif op.op == WriterOpType.EXPIRE:
                    target = self._find_matching_record(state, op)
                    if target is not None and target.status != MemoryStatus.DELETED:
                        target.status = MemoryStatus.EXPIRED
                        target.expires_at = effective_at if op.expires_at is None else ensure_utc(op.expires_at)
                        removals.append(target.id)
                        applied.append(_copy_record(target))

                elif op.op == WriterOpType.DELETE:
                    target = self._find_matching_record(state, op)
                    if target is not None:
                        delete_requests.append((target.id, op.reason or "writer_delete"))

            token = state.tombstone_token

        hooks = self._hooks_snapshot()
        if removals:
            unique_removals = tuple(dict.fromkeys(removals))
            for hook in hooks:
                hook.on_remove(scope, unique_removals, token)
        for rec in upserts:
            # Skip upserting records that got superseded later in the same batch
            if rec.id in removals:
                continue
            for hook in hooks:
                hook.on_upsert(scope, rec, token)

        for del_id, reason in delete_requests:
            self.forget(scope, record_id=del_id, now=ts, reason=reason)

        return applied

    # -- clarification & confirmation --

    def mark_clarification_delivered(
        self,
        scope: Scope,
        record_id: str,
        *,
        delivered: bool,
        now: datetime | None = None,
    ) -> MemoryRecord:
        """Set `AmbiguityState.CLARIFICATION_ASKED` ONLY after `delivered is True`."""
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        with self._lock:
            state = self._get_or_create_state(scope)
            self._assert_record_scope(scope, record_id)
            rec = state.records.get(record_id)
            if rec is None:
                raise KeyError(f"Record {record_id!r} not found in scope")
            if rec.status == MemoryStatus.DELETED or rec.id in state.deleted_ids:
                raise StaleTombstoneError(f"Cannot modify deleted record {record_id!r}")

            if delivered is True:
                rec.ambiguity = AmbiguityState.CLARIFICATION_ASKED
                rec.metadata["clarification_delivered_at"] = ts.isoformat()
            else:
                # Explicitly never advance to CLARIFICATION_ASKED without delivery ack
                if rec.ambiguity == AmbiguityState.CLARIFICATION_ASKED:
                    rec.ambiguity = AmbiguityState.CLARIFICATION_PENDING
                elif rec.ambiguity == AmbiguityState.CONFIRMED:
                    rec.ambiguity = AmbiguityState.CLARIFICATION_PENDING
                rec.metadata["clarification_last_delivery_failed_at"] = ts.isoformat()
            token = state.tombstone_token
            result = _copy_record(rec)

        for hook in self._hooks_snapshot():
            hook.on_upsert(scope, result, token)
        return result

    def confirm_record(
        self,
        scope: Scope,
        record_id: str,
        *,
        subject: str | None = None,
        entity_id: str | None = None,
        relationship: str | None = None,
        now: datetime | None = None,
    ) -> MemoryRecord:
        """Confirm a tentative/ambiguous record once ownership is verified."""
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        with self._lock:
            state = self._get_or_create_state(scope)
            self._assert_record_scope(scope, record_id)
            rec = state.records.get(record_id)
            if rec is None:
                raise KeyError(f"Record {record_id!r} not found in scope")
            if rec.status in (MemoryStatus.DELETED, MemoryStatus.EXPIRED, MemoryStatus.SUPERSEDED):
                raise ValidationFailureError(f"Cannot confirm record in status {rec.status.value}")

            if subject is not None:
                rec.subject = subject
            if entity_id is not None:
                rec.entity_id = entity_id
            if relationship is not None:
                rec.relationship = relationship
            if rec.subject is None and rec.kind not in SUBJECT_OPTIONAL_KINDS:
                raise ValidationFailureError("Cannot confirm personal record without a subject")

            rec.status = MemoryStatus.ACTIVE
            rec.ambiguity = AmbiguityState.CONFIRMED
            rec.metadata["confirmed_at"] = ts.isoformat()
            token = state.tombstone_token
            result = _copy_record(rec)

        for hook in self._hooks_snapshot():
            hook.on_upsert(scope, result, token)
        return result

    # -- expiry & urgent safety --

    def expire_due(self, scope: Scope, now: datetime | None = None) -> list[str]:
        """Mark records whose `expires_at <= now` as `EXPIRED` and purge from indexes."""
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        expired_ids: list[str] = []
        with self._lock:
            state = self._get_or_create_state(scope)
            for rec in state.records.values():
                if rec.status in (MemoryStatus.DELETED, MemoryStatus.EXPIRED, MemoryStatus.SUPERSEDED):
                    continue
                if rec.is_expired(ts):
                    rec.status = MemoryStatus.EXPIRED
                    expired_ids.append(rec.id)
            token = state.tombstone_token

        if expired_ids:
            ids_tuple = tuple(expired_ids)
            for hook in self._hooks_snapshot():
                hook.on_remove(scope, ids_tuple, token)
        return expired_ids

    def get_urgent_safety_context(
        self,
        scope: Scope,
        now: datetime | None = None,
    ) -> tuple[MemoryRecord, ...]:
        """Return active, unexpired safety records completely independent of similarity search."""
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        self.expire_due(scope, ts)

        with self._lock:
            state = self._get_or_create_state(scope)
            results: list[MemoryRecord] = []
            for rec in state.records.values():
                if rec.id in state.deleted_ids:
                    continue
                if rec.kind != MemoryKind.SAFETY_STATE and rec.sensitivity != Sensitivity.RESTRICTED_SAFETY:
                    continue
                if not rec.is_retrievable(ts, include_tentative=False):
                    continue
                results.append(_copy_record(rec))

        results.sort(key=lambda r: (r.importance, r.observed_at, r.id), reverse=True)
        return tuple(results)

    # -- forgetting & tombstone fencing --

    def _scrub_record(self, rec: MemoryRecord, new_token: int, ts: datetime, reason: str) -> None:
        """Remove raw private content while preserving version-chain shell for `explain()`."""
        rec.value = ""
        rec.evidence_ref = None
        rec.status = MemoryStatus.DELETED
        rec.tombstone_token = new_token
        preserved_conflicts = list(rec.metadata.get("conflicts_with", []))
        rec.metadata = {
            "deleted_at": ts.isoformat(),
            "delete_reason": reason,
            "redacted": True,
            **({"conflicts_with": preserved_conflicts} if preserved_conflicts else {}),
        }

    def forget(
        self,
        scope: Scope,
        *,
        record_id: str | None = None,
        all_for_scope: bool = False,
        now: datetime | None = None,
        reason: str = "user_forget",
    ) -> ForgetResult:
        """Forget a record (plus derived summaries) or wipe an entire scope with tombstone fencing."""
        require_scope(scope)
        if not all_for_scope and not record_id:
            raise ValidationFailureError("Specify either record_id or all_for_scope=True")
        ts = ensure_utc(now or utcnow())

        with self._lock:
            state = self._get_or_create_state(scope)
            if record_id is not None:
                self._assert_record_scope(scope, record_id)

            new_token = state.tombstone_token + 1
            state.tombstone_token = new_token

            deleted_ids: list[str] = []
            purged_summaries = 0
            target_source_msg_ids: set[str] = set()

            if all_for_scope:
                for rec in state.records.values():
                    if rec.id not in state.deleted_ids:
                        if rec.kind == MemoryKind.SUMMARY:
                            purged_summaries += 1
                        deleted_ids.append(rec.id)
                    state.deleted_ids.add(rec.id)
                    self._scrub_record(rec, new_token, ts, reason)
                state.tombstones.append(
                    TombstoneEntry(
                        record_id=None,
                        scope_prefix=_scope_key(scope),
                        tombstone_token=new_token,
                        deleted_at=ts,
                        reason=reason,
                    )
                )
            else:
                assert record_id is not None
                target = state.records.get(record_id)
                if target is not None:
                    if target.source_message_id:
                        target_source_msg_ids.add(target.source_message_id)
                    if target.kind == MemoryKind.SUMMARY:
                        purged_summaries += 1
                    self._scrub_record(target, new_token, ts, reason)
                deleted_ids.append(record_id)
                state.deleted_ids.add(record_id)
                state.tombstones.append(
                    TombstoneEntry(
                        record_id=record_id,
                        scope_prefix=_scope_key(scope),
                        tombstone_token=new_token,
                        deleted_at=ts,
                        reason=reason,
                        source_message_id=(target.source_message_id if target else None),
                    )
                )

                # Propagate deletion to summaries derived from the deleted record/message
                deleted_set = set(deleted_ids)
                for rec in state.records.values():
                    if rec.id in state.deleted_ids or rec.kind != MemoryKind.SUMMARY:
                        continue
                    derived_ids = set(rec.metadata.get("derived_from_ids", ()))
                    summary_sources = set(rec.metadata.get("source_message_ids", ()))
                    if (
                        (derived_ids & deleted_set)
                        or (summary_sources & target_source_msg_ids)
                        or (rec.source_message_id in target_source_msg_ids)
                    ):
                        self._scrub_record(rec, new_token, ts, f"derived_from_deleted:{record_id}")
                        state.deleted_ids.add(rec.id)
                        deleted_ids.append(rec.id)
                        purged_summaries += 1
                        state.tombstones.append(
                            TombstoneEntry(
                                record_id=rec.id,
                                scope_prefix=_scope_key(scope),
                                tombstone_token=new_token,
                                deleted_at=ts,
                                reason="derived_summary_purge",
                                source_message_id=rec.source_message_id,
                            )
                        )

            # Cancel queued/stale jobs so they cannot resurrect forgotten data
            cancelled_jobs = 0
            deleted_set = set(deleted_ids)
            for job in state.jobs.values():
                if job.status in ("queued", "running") and (
                    all_for_scope
                    or job.tombstone_token < new_token
                    or bool(set(job.target_record_ids) & deleted_set)
                ):
                    job.status = "cancelled"
                    job.updated_at = ts
                    job.last_error = f"cancelled_by_tombstone:{new_token}"
                    if job.batch_signature and state.active_batch_locks.get(job.batch_signature) == job.job_id:
                        state.active_batch_locks.pop(job.batch_signature, None)
                    cancelled_jobs += 1

            ids_tuple = tuple(dict.fromkeys(deleted_ids))

        purged_vectors = 0
        purged_cache_keys = 0
        for hook in self._hooks_snapshot():
            report = hook.on_forget(
                scope,
                ids_tuple,
                all_for_scope=all_for_scope,
                tombstone_token=new_token,
            )
            if report is not None:
                purged_vectors += report.purged_vectors
                purged_cache_keys += report.purged_cache_keys

        return ForgetResult(
            deleted_ids=ids_tuple,
            purged_vectors=purged_vectors,
            purged_summaries=purged_summaries,
            purged_cache_keys=purged_cache_keys,
            cancelled_jobs=cancelled_jobs,
            tombstone_token=new_token,
        )

    # -- explain & inspection --

    def explain(self, scope: Scope, record_id: str) -> dict[str, Any]:
        """Return version chain, provenance, status, and tombstone metadata WITHOUT deleted text."""
        require_scope(scope)
        with self._lock:
            state = self._get_or_create_state(scope)
            self._assert_record_scope(scope, record_id)
            rec = state.records.get(record_id)
            tombstone = next(
                (t for t in reversed(state.tombstones) if t.record_id == record_id or t.record_id is None),
                None,
            )
            if rec is None:
                return {
                    "record_id": record_id,
                    "scope": scope.to_safe_dict(),
                    "found": False,
                    "is_tombstoned": tombstone is not None,
                    "tombstone": (
                        {
                            "tombstone_token": tombstone.tombstone_token,
                            "deleted_at": tombstone.deleted_at.isoformat(),
                            "reason": tombstone.reason,
                        }
                        if tombstone
                        else None
                    ),
                    "version_chain": [],
                }

            # Walk backward to root, then forward to newest descendant
            seen: set[str] = set()
            root = rec
            while root.supersedes and root.supersedes in state.records and root.supersedes not in seen:
                seen.add(root.id)
                root = state.records[root.supersedes]

            chain: list[dict[str, Any]] = []
            seen.clear()
            cur: MemoryRecord | None = root
            while cur is not None and cur.id not in seen:
                seen.add(cur.id)
                cur_deleted = cur.status == MemoryStatus.DELETED or cur.id in state.deleted_ids
                chain.append(
                    {
                        "id": cur.id,
                        "version": cur.version,
                        "status": cur.status.value,
                        "ambiguity": cur.ambiguity.value,
                        "provenance": cur.provenance.value,
                        "sensitivity": cur.sensitivity.value,
                        "source_message_id": cur.source_message_id,
                        "observed_at": cur.observed_at.isoformat(),
                        "supersedes": cur.supersedes,
                        "superseded_by": cur.superseded_by,
                        "tombstone_token": cur.tombstone_token,
                        "is_tombstoned": cur_deleted,
                        "redacted": cur_deleted,
                    }
                )
                cur = state.records.get(cur.superseded_by) if cur.superseded_by else None

            is_deleted = rec.status == MemoryStatus.DELETED or rec.id in state.deleted_ids
            return {
                "record_id": rec.id,
                "scope": scope.to_safe_dict(),
                "found": True,
                "kind": rec.kind.value,
                "value": None if is_deleted else rec.value,
                "redacted": is_deleted,
                "status": rec.status.value,
                "ambiguity": rec.ambiguity.value,
                "provenance": rec.provenance.value,
                "sensitivity": rec.sensitivity.value,
                "source_message_id": rec.source_message_id,
                "original_language": rec.original_language,
                "entity_id": rec.entity_id,
                "subject": rec.subject,
                "relationship": rec.relationship,
                "slot": rec.slot,
                "version": rec.version,
                "observed_at": rec.observed_at.isoformat(),
                "effective_at": (rec.effective_at.isoformat() if rec.effective_at else None),
                "expires_at": (rec.expires_at.isoformat() if rec.expires_at else None),
                "tombstone_token": rec.tombstone_token,
                "is_tombstoned": is_deleted,
                "tombstone": (
                    {
                        "tombstone_token": tombstone.tombstone_token,
                        "deleted_at": tombstone.deleted_at.isoformat(),
                        "reason": tombstone.reason,
                    }
                    if is_deleted and tombstone
                    else None
                ),
                "conflicts_with": list(rec.metadata.get("conflicts_with", [])),
                "version_chain": chain,
            }

    # -- queries & index rebuild --

    def get_record(self, scope: Scope, record_id: str) -> MemoryRecord | None:
        require_scope(scope)
        with self._lock:
            state = self._get_or_create_state(scope)
            self._assert_record_scope(scope, record_id)
            rec = state.records.get(record_id)
            return _copy_record(rec) if rec is not None else None

    def list_records(
        self,
        scope: Scope,
        *,
        now: datetime | None = None,
        include_deleted: bool = False,
        include_expired: bool = False,
        include_superseded: bool = False,
        include_tentative: bool = False,
        kinds: set[MemoryKind] | None = None,
        subject: str | None = None,
        entity_id: str | None = None,
    ) -> list[MemoryRecord]:
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        with self._lock:
            state = self._get_or_create_state(scope)
            out: list[MemoryRecord] = []
            for rec in state.records.values():
                if rec.status == MemoryStatus.DELETED or rec.id in state.deleted_ids:
                    if not include_deleted:
                        continue
                if rec.status == MemoryStatus.EXPIRED or rec.is_expired(ts):
                    if not include_expired:
                        continue
                if rec.status == MemoryStatus.SUPERSEDED and not include_superseded:
                    continue
                if rec.status == MemoryStatus.TENTATIVE and not include_tentative:
                    continue
                if kinds is not None and rec.kind not in kinds:
                    continue
                if subject is not None and rec.subject != subject:
                    continue
                if entity_id is not None and rec.entity_id != entity_id:
                    continue
                out.append(_copy_record(rec))
        out.sort(key=lambda r: (r.observed_at, r.version, r.id))
        return out

    def rebuild_indexes(self, scope: Scope, *, now: datetime | None = None) -> dict[str, int]:
        """Rebuild registered search indexes strictly excluding tombstoned/expired/superseded records."""
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        skipped_expired = len(self.expire_due(scope, ts))

        with self._lock:
            state = self._get_or_create_state(scope)
            eligible: list[MemoryRecord] = []
            skipped_tombstoned = 0
            for rec in state.records.values():
                if rec.id in state.deleted_ids or rec.status == MemoryStatus.DELETED:
                    skipped_tombstoned += 1
                    continue
                if rec.status in (MemoryStatus.EXPIRED, MemoryStatus.SUPERSEDED) or rec.is_expired(ts):
                    continue
                eligible.append(_copy_record(rec))
            token = state.tombstone_token

        for hook in self._hooks_snapshot():
            hook.on_rebuild(scope, eligible, token)

        return {
            "indexed": len(eligible),
            "skipped_tombstoned": skipped_tombstoned,
            "skipped_expired": skipped_expired,
            "tombstone_token": token,
        }

    # -- message inbox & cursor --

    def append_message(
        self,
        scope: Scope,
        content: str,
        *,
        role: str = "user",
        message_id: str | None = None,
        created_at: datetime | None = None,
        language: str = "en",
        conversation_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> InboxMessage:
        require_scope(scope)
        ts = ensure_utc(created_at or utcnow())
        msg_id = message_id or str(uuid.uuid4())
        with self._lock:
            state = self._get_or_create_state(scope)
            seq = state.next_seq
            state.next_seq += 1
            msg = InboxMessage(
                message_id=msg_id,
                scope=scope,
                role=role,
                content=content,
                created_at=ts,
                seq=seq,
                language=language,
                conversation_id=conversation_id or scope.conversation_id,
                metadata=copy.deepcopy(metadata or {}),
            )
            state.messages.append(msg)
            return msg

    def read_unread_batch(self, scope: Scope, batch_size: int = 40) -> list[InboxMessage]:
        """Return oldest unread messages ordered stably by `(created_at, seq, message_id)`."""
        require_scope(scope)
        if batch_size < 1:
            raise ValidationFailureError("batch_size must be >= 1")
        with self._lock:
            state = self._get_or_create_state(scope)
            ordered = sorted(state.messages, key=lambda m: m.cursor_key())
            if state.cursor is not None:
                ordered = [m for m in ordered if m.cursor_key() > state.cursor]
            return ordered[:batch_size]

    def get_cursor(self, scope: Scope) -> CursorKey | None:
        require_scope(scope)
        with self._lock:
            state = self._get_or_create_state(scope)
            return state.cursor

    def advance_cursor(
        self,
        scope: Scope,
        last_key: CursorKey | InboxMessage,
        *,
        expected_tombstone_token: int | None = None,
    ) -> CursorKey:
        """Advance cursor ONLY forward after a successful commit."""
        require_scope(scope)
        key_obj = last_key.cursor_key() if isinstance(last_key, InboxMessage) else last_key
        if not isinstance(key_obj, CursorKey):
            raise ValidationFailureError(f"Expected CursorKey or InboxMessage, got {type(last_key).__name__}")
        with self._lock:
            state = self._get_or_create_state(scope)
            self._check_tombstone_token(state, expected_tombstone_token)
            if state.cursor is not None and key_obj < state.cursor:
                raise ValidationFailureError("Cannot move cursor backwards")
            state.cursor = key_obj
            return state.cursor

    # -- jobs & concurrent idempotency locks --

    def enqueue_job(
        self,
        scope: Scope,
        job_id: str,
        task: str,
        *,
        target_record_ids: tuple[str, ...] = (),
        batch_signature: str | None = None,
        metadata: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> QueuedJob:
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        with self._lock:
            state = self._get_or_create_state(scope)
            key = self._assert_job_scope(scope, job_id)
            job = QueuedJob(
                job_id=job_id,
                scope=scope,
                task=task,
                status="queued",
                tombstone_token=state.tombstone_token,
                batch_signature=batch_signature,
                target_record_ids=tuple(target_record_ids),
                created_at=ts,
                updated_at=ts,
                metadata=copy.deepcopy(metadata or {}),
            )
            state.jobs[job_id] = job
            self._job_scope[job_id] = key
            return copy.deepcopy(job)

    def get_job(self, scope: Scope, job_id: str) -> QueuedJob | None:
        require_scope(scope)
        with self._lock:
            state = self._get_or_create_state(scope)
            self._assert_job_scope(scope, job_id)
            job = state.jobs.get(job_id)
            return copy.deepcopy(job) if job is not None else None

    def try_claim_job(
        self,
        scope: Scope,
        job_id: str,
        *,
        task: str,
        batch_signature: str | None,
        tombstone_token: int,
        now: datetime | None = None,
    ) -> QueuedJob | None:
        """Atomically claim a job lock; returns `None` if duplicate/in-flight/completed."""
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        with self._lock:
            state = self._get_or_create_state(scope)
            key = self._assert_job_scope(scope, job_id)

            existing = state.jobs.get(job_id)
            if existing is not None:
                if existing.status in ("running", "completed"):
                    return None
                if existing.status == "cancelled" and existing.tombstone_token < state.tombstone_token:
                    return None

            if batch_signature is not None and batch_signature in state.active_batch_locks:
                return None

            job = existing or QueuedJob(
                job_id=job_id,
                scope=scope,
                task=task,
                status="queued",
                tombstone_token=tombstone_token,
                batch_signature=batch_signature,
                created_at=ts,
            )
            job.status = "running"
            job.tombstone_token = tombstone_token
            job.batch_signature = batch_signature
            job.updated_at = ts
            state.jobs[job_id] = job
            self._job_scope[job_id] = key
            if batch_signature is not None:
                state.active_batch_locks[batch_signature] = job_id
            return copy.deepcopy(job)

    def finish_job(
        self,
        scope: Scope,
        job_id: str,
        *,
        status: str,
        error: str | None = None,
        retries: int | None = None,
        backoff_seconds: float | None = None,
        now: datetime | None = None,
    ) -> QueuedJob | None:
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        with self._lock:
            state = self._get_or_create_state(scope)
            self._assert_job_scope(scope, job_id)
            job = state.jobs.get(job_id)
            if job is None:
                return None
            # Do not overwrite a tombstone cancellation with "completed"
            if job.status == "cancelled" and status == "completed":
                status = "cancelled"
            job.status = status
            job.updated_at = ts
            if error is not None:
                job.last_error = error
            if retries is not None:
                job.retries = retries
            if backoff_seconds is not None:
                job.backoff_seconds = backoff_seconds
            if job.batch_signature and state.active_batch_locks.get(job.batch_signature) == job.job_id:
                state.active_batch_locks.pop(job.batch_signature, None)
            return copy.deepcopy(job)
