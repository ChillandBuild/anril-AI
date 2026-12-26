"""Isolated engine adapters for Anril Agents (memory_v3 offline build).

Provides three `EngineAdapter` implementations behind the exact `contracts.EngineAdapter`
protocol, each owning strictly isolated data, indexes, queues, caches, and config:

1. `CardEngineAdapter` — legacy `app.companion.memory_card` concept, local fake-backed.
2. `ImprovedAnrilAdapter` — real local integration over Wave 1's `LocalMemoryStore`,
   `HybridMemorySearch`, and `MemoryWorker`.
3. `Mem0OfflineAdapter` — stub interface backed by local mock storage; ZERO `import mem0`,
   ZERO network calls, ZERO OpenAI embedding defaults, ZERO auto-telemetry.

All live external paths are disabled (₹0 spend). Flag-off resolution always returns
legacy `CardEngineAdapter` without mutating registry state.
"""
from __future__ import annotations

import copy
import importlib.util
import threading
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Callable

from app.companion.memory_v3.contracts import (
    AmbiguityState,
    EngineAdapter,
    EngineCapabilities,
    ForgetResult,
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    ProviderUnavailableError,
    RetrievalCandidate,
    RetrievalResult,
    Scope,
    ScopeError,
    Sensitivity,
    UnsupportedFeatureError,
    ValidationFailureError,
    WriterAdapter,
    WriterOp,
    WriterOpType,
    WriterResult,
    WriterTask,
    utcnow,
)
from app.companion.memory_v3.memory_search import HybridMemorySearch
from app.companion.memory_v3.memory_store import LocalMemoryStore, ensure_utc, require_scope
from app.companion.memory_v3.memory_worker import MemoryWorker, WorkerBatchResult


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_FEATURE_ATTR_MAP: dict[str, str] = {
    "hybrid_search": "supports_hybrid_search",
    "corrections": "supports_corrections",
    "conflict_tracking": "supports_conflict_tracking",
    "entity_ids": "supports_entity_ids",
    "expiry": "supports_expiry",
    "explain": "supports_explain",
    "hard_delete": "supports_hard_delete",
}


def _copy_record(record: MemoryRecord) -> MemoryRecord:
    return replace(record, metadata=copy.deepcopy(record.metadata))


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def _simple_tokens(text: str) -> set[str]:
    norm = _norm(text)
    tokens: set[str] = set()
    buf: list[str] = []
    for ch in norm:
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "M", "N"):
            buf.append(ch)
        else:
            if buf:
                tokens.add("".join(buf))
                buf.clear()
    if buf:
        tokens.add("".join(buf))
    return tokens


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def unsupported_features(capabilities: EngineCapabilities) -> tuple[str, ...]:
    """Return canonical names of features honestly marked unsupported by `capabilities`."""
    return tuple(
        feature for feature, attr in _FEATURE_ATTR_MAP.items() if not getattr(capabilities, attr)
    )


def assert_feature_supported(capabilities: EngineCapabilities, feature: str) -> None:
    """Raise `UnsupportedFeatureError` when `feature` is not supported by the adapter."""
    attr = _FEATURE_ATTR_MAP.get(feature)
    if attr is None:
        raise ValueError(f"Unknown capability feature {feature!r}")
    if not getattr(capabilities, attr):
        raise UnsupportedFeatureError(
            f"Adapter {capabilities.name!r} does not support feature {feature!r}"
        )


def _format_unsaved_block(recent_unsaved: list[dict[str, Any]] | None) -> str:
    if not recent_unsaved:
        return ""
    lines: list[str] = []
    for turn in recent_unsaved:
        role = str(turn.get("role", "user"))
        content = str(turn.get("content", "")).strip()
        msg_id = turn.get("message_id")
        if content:
            suffix = f" [msg:{msg_id}]" if msg_id else ""
            lines.append(f"- {role}{suffix}: {content}")
    return "[Recent unsaved turns]\n" + "\n".join(lines) if lines else ""


def _scrub_record(rec: MemoryRecord, token: int, ts: datetime, reason: str) -> None:
    rec.value = ""
    rec.evidence_ref = None
    rec.status = MemoryStatus.DELETED
    rec.tombstone_token = token
    rec.metadata = {
        "deleted_at": ts.isoformat(),
        "delete_reason": reason,
        "redacted": True,
    }


def _default_noop_offline_writer() -> WriterAdapter:
    """Minimal zero-network writer used only when `ImprovedAnrilAdapter` is created without one."""

    class _NoopOfflineWriter:
        writer_name = "noop_offline"
        model_id = "noop-local"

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
            return WriterResult(
                schema_version="1.0",
                writer_name=self.writer_name,
                model_id=self.model_id,
                task=task,
                ops=(),
            )

    return _NoopOfflineWriter()


# ---------------------------------------------------------------------------
# Isolated fake-bucket base (shared by Card, Mem0Offline)
# ---------------------------------------------------------------------------


@dataclass
class _FakeBucket:
    scope: Scope
    records: dict[str, MemoryRecord] = field(default_factory=dict)
    deleted_ids: set[str] = field(default_factory=set)
    tombstone_token: int = 0
    tombstones: list[dict[str, Any]] = field(default_factory=list)
    entities: dict[str, dict[str, Any]] = field(default_factory=dict)
    clashes: list[dict[str, Any]] = field(default_factory=list)
    cache: dict[str, RetrievalResult] = field(default_factory=dict)
    queue: list[dict[str, Any]] = field(default_factory=list)


class _IsolatedFakeEngineBase:
    """Strictly isolated in-memory engine backing mocked-contract and stub adapters.

    Every instance allocates its own `_buckets`, `_record_scope`, `_config`, and lock so
    zero state is ever shared across adapters even under identical `Scope` values.
    """

    capabilities: EngineCapabilities

    def __init__(self, *, config: dict[str, Any] | None = None) -> None:
        self.config: dict[str, Any] = copy.deepcopy(config or {})
        self._lock = threading.RLock()
        self._buckets: dict[str, _FakeBucket] = {}
        self._record_scope: dict[str, str] = {}

    def assert_supported(self, feature: str) -> None:
        assert_feature_supported(self.capabilities, feature)

    def unsupported_features(self) -> tuple[str, ...]:
        return unsupported_features(self.capabilities)

    def _bucket_locked(self, scope: Scope) -> tuple[str, _FakeBucket]:
        require_scope(scope)
        key = scope.cache_prefix()
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _FakeBucket(scope=scope)
            self._buckets[key] = bucket
        else:
            bucket.scope.assert_matches(scope)
        return key, bucket

    def _assert_record_owner_locked(self, key: str, record_id: str) -> None:
        owner = self._record_scope.get(record_id)
        if owner is not None and owner != key:
            raise ScopeError(f"Record {record_id!r} belongs to a different scope")

    def _prepare_save(self, scope: Scope, record: MemoryRecord, ts: datetime) -> MemoryRecord:
        require_scope(scope)
        scope.assert_matches(record.scope)
        if not isinstance(record.source_message_id, str) or not record.source_message_id.strip():
            raise ValidationFailureError("source_message_id must be a non-empty string")
        stored = _copy_record(record)
        stored.observed_at = ensure_utc(stored.observed_at)
        stored.effective_at = ensure_utc(stored.effective_at or stored.observed_at)
        if stored.expires_at is not None:
            stored.expires_at = ensure_utc(stored.expires_at)
        return stored

    def _score_record(self, query: str, record: MemoryRecord) -> tuple[float, str] | None:
        q_norm = _norm(query).strip()
        if not q_norm:
            return None
        q_tokens = _simple_tokens(q_norm)
        hay_parts = [record.value]
        if record.subject:
            hay_parts.append(record.subject)
        if record.relationship:
            hay_parts.append(record.relationship)
        if record.slot:
            hay_parts.append(record.slot.replace("_", " "))
        hay = _norm(" ".join(hay_parts))
        h_tokens = _simple_tokens(hay)

        overlap = q_tokens & h_tokens
        substr = len(q_norm) >= 3 and q_norm in hay
        if not overlap and not substr:
            return None
        ratio = (len(overlap) / len(q_tokens)) if q_tokens else 0.0
        score = min(1.0, 0.75 * ratio + (0.25 if substr else 0.0))
        parts: list[str] = []
        if overlap:
            parts.append(f"kw:{','.join(sorted(overlap)[:4])}")
        if substr:
            parts.append("substring")
        if record.status == MemoryStatus.CONFLICTED:
            parts.append("conflicted")
        if record.status == MemoryStatus.TENTATIVE:
            parts.append("tentative")
        return round(score, 6), "; ".join(parts)

    def _format_line(self, cand: RetrievalCandidate) -> str:
        r = cand.record
        day = (r.effective_at or r.observed_at).strftime("%Y-%m-%d")
        return f"- [{day}] ({r.kind.value}, status={r.status.value}, src={r.source_message_id}) {r.value}"

    def _extra_explain_fields(self, bucket: _FakeBucket, rec: MemoryRecord) -> dict[str, Any]:
        return {}

    async def save(self, scope: Scope, record: MemoryRecord, *, now: datetime | None = None) -> MemoryRecord:
        ts = ensure_utc(now or utcnow())
        stored = self._prepare_save(scope, record, ts)
        with self._lock:
            key, bucket = self._bucket_locked(scope)
            self._assert_record_owner_locked(key, stored.id)
            if stored.id in bucket.deleted_ids:
                raise ValidationFailureError(f"Cannot save tombstoned record {stored.id!r}")
            stored.tombstone_token = bucket.tombstone_token
            bucket.records[stored.id] = stored
            self._record_scope[stored.id] = key
            bucket.cache.clear()
            return _copy_record(stored)

    async def retrieve(
        self,
        scope: Scope,
        query: str,
        *,
        now: datetime | None = None,
        token_budget: int = 800,
        recent_unsaved: list[dict[str, Any]] | None = None,
        include_tentative: bool = False,
    ) -> RetrievalResult:
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        unsaved_block = _format_unsaved_block(recent_unsaved)
        unsaved_tokens = _estimate_tokens(unsaved_block)

        with self._lock:
            _, bucket = self._bucket_locked(scope)
            candidates: list[RetrievalCandidate] = []
            active_count = 0
            for rec in bucket.records.values():
                if rec.id in bucket.deleted_ids or rec.status == MemoryStatus.DELETED:
                    continue
                if rec.status == MemoryStatus.SUPERSEDED:
                    continue
                if rec.status == MemoryStatus.EXPIRED:
                    continue
                if self.capabilities.supports_expiry and rec.is_expired(ts):
                    continue
                if rec.status == MemoryStatus.TENTATIVE and not include_tentative:
                    continue
                if rec.sensitivity == Sensitivity.RESTRICTED_SAFETY or rec.kind == MemoryKind.SAFETY_STATE:
                    continue
                active_count += 1
                scored = self._score_record(query, rec)
                if scored is None:
                    continue
                score, reason = scored
                candidates.append(
                    RetrievalCandidate(
                        record=_copy_record(rec),
                        score=score,
                        reason=reason,
                        source_message_id=rec.source_message_id,
                        method="keyword",
                    )
                )

        candidates.sort(key=lambda c: (c.score, c.record.observed_at, c.record.id), reverse=True)
        total_available = len(candidates)
        memory_budget = max(0, token_budget - unsaved_tokens)
        header_cost = _estimate_tokens("[Memory context]\n") if candidates else 0
        used_tokens = header_cost
        selected: list[RetrievalCandidate] = []
        truncated = False
        for cand in candidates:
            cost = _estimate_tokens(self._format_line(cand) + "\n")
            if selected and used_tokens + cost > memory_budget:
                truncated = True
                continue
            if not selected and memory_budget > 0 and (header_cost + cost > memory_budget):
                truncated = True
                continue
            if memory_budget == 0 and unsaved_block:
                truncated = True
                continue
            selected.append(cand)
            used_tokens += cost

        selected.sort(key=lambda c: (c.record.effective_at or c.record.observed_at, c.record.id))
        sections: list[str] = []
        if selected:
            sections.append("[Memory context]\n" + "\n".join(self._format_line(c) for c in selected))
        if unsaved_block:
            sections.append(unsaved_block)
        context_text = "\n\n".join(sections)

        empty_reason: str | None = None
        if not selected:
            if active_count == 0:
                empty_reason = "no_records"
            elif total_available == 0:
                empty_reason = "no_matching_candidates"
            else:
                empty_reason = "budget_exhausted"

        return RetrievalResult(
            candidates=tuple(selected),
            context_text=context_text,
            token_estimate=_estimate_tokens(context_text),
            total_available=total_available,
            truncated_for_budget=truncated,
            had_hits=bool(selected),
            empty_reason=empty_reason,
        )

    async def update(
        self,
        scope: Scope,
        record_id: str,
        *,
        new_value: str | None = None,
        status: MemoryStatus | None = None,
        ambiguity: AmbiguityState | None = None,
        now: datetime | None = None,
    ) -> MemoryRecord:
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        with self._lock:
            key, bucket = self._bucket_locked(scope)
            self._assert_record_owner_locked(key, record_id)
            rec = bucket.records.get(record_id)
            if rec is None:
                raise KeyError(f"Record {record_id!r} not found in scope")
            if rec.id in bucket.deleted_ids or rec.status == MemoryStatus.DELETED:
                raise ValidationFailureError(f"Cannot update deleted record {record_id!r}")
            if new_value is not None:
                rec.value = new_value
                rec.observed_at = ts
            if status is not None:
                rec.status = status
            if ambiguity is not None:
                rec.ambiguity = ambiguity
            bucket.cache.clear()
            return _copy_record(rec)

    async def forget(
        self,
        scope: Scope,
        *,
        record_id: str | None = None,
        all_for_scope: bool = False,
        now: datetime | None = None,
    ) -> ForgetResult:
        require_scope(scope)
        if not all_for_scope and not record_id:
            raise ValidationFailureError("Specify either record_id or all_for_scope=True")
        ts = ensure_utc(now or utcnow())
        with self._lock:
            key, bucket = self._bucket_locked(scope)
            if record_id is not None:
                self._assert_record_owner_locked(key, record_id)
            new_token = bucket.tombstone_token + 1
            bucket.tombstone_token = new_token
            deleted_ids: list[str] = []
            purged_summaries = 0
            if all_for_scope:
                for rec in bucket.records.values():
                    if rec.id not in bucket.deleted_ids:
                        if rec.kind == MemoryKind.SUMMARY:
                            purged_summaries += 1
                        deleted_ids.append(rec.id)
                    bucket.deleted_ids.add(rec.id)
                    _scrub_record(rec, new_token, ts, "all_for_scope")
                bucket.entities.clear()
                bucket.clashes.clear()
                bucket.tombstones.append(
                    {"record_id": None, "tombstone_token": new_token, "deleted_at": ts.isoformat()}
                )
            else:
                assert record_id is not None
                rec = bucket.records.get(record_id)
                if rec is not None:
                    if rec.kind == MemoryKind.SUMMARY:
                        purged_summaries += 1
                    _scrub_record(rec, new_token, ts, "user_forget")
                deleted_ids.append(record_id)
                bucket.deleted_ids.add(record_id)
                bucket.tombstones.append(
                    {"record_id": record_id, "tombstone_token": new_token, "deleted_at": ts.isoformat()}
                )
            purged_cache = len(bucket.cache)
            bucket.cache.clear()
            cancelled = len(bucket.queue)
            bucket.queue.clear()
            return ForgetResult(
                deleted_ids=tuple(deleted_ids),
                purged_vectors=0,
                purged_summaries=purged_summaries,
                purged_cache_keys=purged_cache,
                cancelled_jobs=cancelled,
                tombstone_token=new_token,
            )

    async def explain(self, scope: Scope, record_id: str) -> dict[str, Any]:
        require_scope(scope)
        with self._lock:
            key, bucket = self._bucket_locked(scope)
            self._assert_record_owner_locked(key, record_id)
            rec = bucket.records.get(record_id)
            tombstone = next(
                (t for t in reversed(bucket.tombstones) if t["record_id"] in (record_id, None)),
                None,
            )
            if rec is None:
                return {
                    "record_id": record_id,
                    "adapter": self.capabilities.name,
                    "verification_status": self.capabilities.verification_status,
                    "implementation_status": self.capabilities.implementation_status,
                    "scope": scope.to_safe_dict(),
                    "found": False,
                    "is_tombstoned": tombstone is not None,
                    "tombstone": tombstone,
                    "unsupported_features": list(self.unsupported_features()),
                }
            is_deleted = rec.id in bucket.deleted_ids or rec.status == MemoryStatus.DELETED
            payload = {
                "record_id": rec.id,
                "adapter": self.capabilities.name,
                "verification_status": self.capabilities.verification_status,
                "implementation_status": self.capabilities.implementation_status,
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
                "version": rec.version,
                "tombstone_token": rec.tombstone_token,
                "is_tombstoned": is_deleted,
                "tombstone": tombstone if is_deleted else None,
                "unsupported_features": list(self.unsupported_features()),
            }
            payload.update(self._extra_explain_fields(bucket, rec))
            return payload


# ---------------------------------------------------------------------------
# 1. CardEngineAdapter (legacy card concept, isolated local fake)
# ---------------------------------------------------------------------------


class CardEngineAdapter(_IsolatedFakeEngineBase):
    """Offline fake-backed adapter modeling legacy `app.companion.memory_card.MemoryCard`."""

    def __init__(self, *, config: dict[str, Any] | None = None) -> None:
        super().__init__(config=config)
        self.capabilities = EngineCapabilities(
            name="card",
            supports_hybrid_search=False,
            supports_corrections=False,
            supports_conflict_tracking=False,
            supports_entity_ids=False,
            supports_expiry=False,
            supports_explain=True,
            supports_hard_delete=True,
            implementation_status="implemented",
            verification_status="mocked_contract",
        )

    def _prepare_save(self, scope: Scope, record: MemoryRecord, ts: datetime) -> MemoryRecord:
        stored = super()._prepare_save(scope, record, ts)
        # Legacy card rows do not track entity IDs or expiry semantics.
        stored.entity_id = None
        return stored


# ---------------------------------------------------------------------------
# 3. ImprovedAnrilAdapter (real local integration with Wave 1 modules)
# ---------------------------------------------------------------------------


class ImprovedAnrilAdapter:
    """Real local integration adapter wrapping Wave 1 store, hybrid search, and worker."""

    def __init__(
        self,
        *,
        store: LocalMemoryStore | None = None,
        search: HybridMemorySearch | None = None,
        writer: WriterAdapter | None = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        self.config: dict[str, Any] = copy.deepcopy(config or {})
        self.capabilities = EngineCapabilities(
            name="improved_anril",
            supports_hybrid_search=True,
            supports_corrections=True,
            supports_conflict_tracking=True,
            supports_entity_ids=True,
            supports_expiry=True,
            supports_explain=True,
            supports_hard_delete=True,
            implementation_status="implemented",
            verification_status="local_integration",
        )
        # Always allocate isolated instances when not explicitly injected.
        self.store: LocalMemoryStore = store or LocalMemoryStore()
        self.search: HybridMemorySearch = search or HybridMemorySearch(self.store)
        self.worker: MemoryWorker = MemoryWorker(
            self.store,
            writer or _default_noop_offline_writer(),
            batch_size=int(self.config.get("batch_size", 40)),
        )

    def assert_supported(self, feature: str) -> None:
        assert_feature_supported(self.capabilities, feature)

    def unsupported_features(self) -> tuple[str, ...]:
        return unsupported_features(self.capabilities)

    async def save(self, scope: Scope, record: MemoryRecord, *, now: datetime | None = None) -> MemoryRecord:
        return self.store.save_record(scope, record, now=now)

    async def retrieve(
        self,
        scope: Scope,
        query: str,
        *,
        now: datetime | None = None,
        token_budget: int = 800,
        recent_unsaved: list[dict[str, Any]] | None = None,
        include_tentative: bool = False,
    ) -> RetrievalResult:
        return self.search.search(
            scope,
            query,
            now=now,
            token_budget=token_budget,
            recent_unsaved=recent_unsaved,
            include_tentative=include_tentative,
        )

    async def update(
        self,
        scope: Scope,
        record_id: str,
        *,
        new_value: str | None = None,
        status: MemoryStatus | None = None,
        ambiguity: AmbiguityState | None = None,
        now: datetime | None = None,
    ) -> MemoryRecord:
        require_scope(scope)
        existing = self.store.get_record(scope, record_id)
        if existing is None:
            raise KeyError(f"Record {record_id!r} not found in scope")
        if existing.status == MemoryStatus.DELETED:
            raise ValidationFailureError(f"Cannot update deleted record {record_id!r}")

        if new_value is not None:
            op = WriterOp(
                op=WriterOpType.UPDATE,
                kind=existing.kind,
                value=new_value,
                source_message_id=existing.source_message_id,
                original_language=existing.original_language,
                subject=existing.subject,
                entity_id=existing.entity_id,
                relationship=existing.relationship,
                slot=existing.slot,
                target_record_id=record_id,
                effective_at=ensure_utc(now or utcnow()),
                expires_at=existing.expires_at,
                ambiguity=ambiguity or existing.ambiguity,
                provenance=existing.provenance,
                sensitivity=existing.sensitivity,
                importance=existing.importance,
                evidence_ref=existing.evidence_ref,
                reason="adapter_update",
            )
            applied = self.store.apply_writer_ops(scope, [op], now=now)
            updated = applied[0]
            if status is not None and updated.status != status:
                updated.status = status
                updated = self.store.save_record(scope, updated, now=now)
            return updated

        mutated = _copy_record(existing)
        if status is not None:
            mutated.status = status
        if ambiguity is not None:
            mutated.ambiguity = ambiguity
        return self.store.save_record(scope, mutated, now=now)

    async def forget(
        self,
        scope: Scope,
        *,
        record_id: str | None = None,
        all_for_scope: bool = False,
        now: datetime | None = None,
    ) -> ForgetResult:
        return self.store.forget(scope, record_id=record_id, all_for_scope=all_for_scope, now=now)

    async def explain(self, scope: Scope, record_id: str) -> dict[str, Any]:
        detail = self.store.explain(scope, record_id)
        detail["adapter"] = self.capabilities.name
        detail["implementation_status"] = self.capabilities.implementation_status
        detail["verification_status"] = self.capabilities.verification_status
        detail["unsupported_features"] = list(self.unsupported_features())
        return detail

    async def run_worker_once(
        self,
        scope: Scope,
        *,
        now: datetime | None = None,
    ) -> WorkerBatchResult:
        return await self.worker.run_once(scope, now=now)


# ---------------------------------------------------------------------------
# 4. Mem0OfflineAdapter (stub interface, zero SDK/network/OpenAI defaults)
# ---------------------------------------------------------------------------


def check_mem0_sdk_installed() -> bool:
    """Read-only check via `find_spec` — never imports `mem0` or triggers telemetry/network."""
    return importlib.util.find_spec("mem0") is not None


class Mem0OfflineAdapter(_IsolatedFakeEngineBase):
    """Offline stub adapter modeling the open-source Mem0 interface.

    - NEVER imports `mem0`
    - NEVER sets OpenAI embedding defaults
    - NEVER sends telemetry or makes network calls
    - Honestly reports `implementation_status="stub"` and `verification_status="unverified_live"`
    """

    DISABLED_DEFAULTS = ("openai_embeddings", "auto_telemetry", "network_calls", "qdrant_remote")

    def __init__(self, *, config: dict[str, Any] | None = None) -> None:
        cfg = copy.deepcopy(config or {})
        cfg.setdefault("offline_mode", True)
        cfg.setdefault("telemetry_enabled", False)
        cfg.setdefault("embedding_provider", "disabled_offline")
        if cfg.get("live_mode"):
            raise ProviderUnavailableError(
                "Mem0 live mode is disabled in offline build (₹0 spend, unverified_live)."
            )
        super().__init__(config=cfg)
        self.sdk_installed: bool = check_mem0_sdk_installed()
        self.capabilities = EngineCapabilities(
            name="mem0",
            supports_hybrid_search=False,
            supports_corrections=False,
            supports_conflict_tracking=False,
            supports_entity_ids=False,
            supports_expiry=False,
            supports_explain=True,
            supports_hard_delete=True,
            implementation_status="stub",
            verification_status="unverified_live",
        )

    def require_live_client(self) -> None:
        """Always fail loudly offline instead of auto-downloading or using default OpenAI keys."""
        if not self.sdk_installed:
            raise ProviderUnavailableError(
                "Optional SDK 'mem0' is not installed; live Mem0 client unavailable offline."
            )
        raise ProviderUnavailableError(
            "Mem0 live client is disabled in offline mode (verification_status='unverified_live')."
        )

    def _extra_explain_fields(self, bucket: _FakeBucket, rec: MemoryRecord) -> dict[str, Any]:
        return {
            "sdk_installed": self.sdk_installed,
            "offline_stub": True,
            "disabled_defaults": list(self.DISABLED_DEFAULTS),
        }


# ---------------------------------------------------------------------------
# Compatibility Matrix
# ---------------------------------------------------------------------------


ENGINE_COMPATIBILITY_MATRIX: dict[str, dict[str, Any]] = {
    "card": {
        "implementation_status": "implemented",
        "verification_status": "mocked_contract",
        "backend_kind": "isolated_local_fake",
        "quality_benchmark_status": "not_evaluated_offline_mock_only",
        "capabilities": {
            "supports_hybrid_search": False,
            "supports_corrections": False,
            "supports_conflict_tracking": False,
            "supports_entity_ids": False,
            "supports_expiry": False,
            "supports_explain": True,
            "supports_hard_delete": True,
        },
        "live_unverified_items": [
            "Supabase companion_memory_facts persistence and RLS behavior",
            "Live LLM extraction prompt quality against real chats",
            "Production 2,000-char card truncation behavior with Tamil text",
        ],
    },
    "improved_anril": {
        "implementation_status": "implemented",
        "verification_status": "local_integration",
        "backend_kind": "wave1_local_store_hybrid_search_worker",
        "quality_benchmark_status": "not_evaluated_offline_mock_only",
        "capabilities": {
            "supports_hybrid_search": True,
            "supports_corrections": True,
            "supports_conflict_tracking": True,
            "supports_entity_ids": True,
            "supports_expiry": True,
            "supports_explain": True,
            "supports_hard_delete": True,
        },
        "live_unverified_items": [
            "Postgres/pgvector migration and durable inbox locking",
            "Real multilingual embedding model recall vs LocalFakeEmbedder",
            "Live writer model extraction accuracy and latency",
        ],
    },
    "mem0": {
        "implementation_status": "stub",
        "verification_status": "unverified_live",
        "backend_kind": "isolated_local_stub",
        "optional_sdk": "mem0",
        "sdk_installed": check_mem0_sdk_installed(),
        "disabled_defaults": list(Mem0OfflineAdapter.DISABLED_DEFAULTS),
        "quality_benchmark_status": "not_evaluated_offline_mock_only",
        "capabilities": {
            "supports_hybrid_search": False,
            "supports_corrections": False,
            "supports_conflict_tracking": False,
            "supports_entity_ids": False,
            "supports_expiry": False,
            "supports_explain": True,
            "supports_hard_delete": True,
        },
        "live_unverified_items": [
            "Optional mem0 Python package not installed/verified in offline venv",
            "Live vector store configuration (no OpenAI defaults allowed)",
            "Live delete/hard-purge semantics and tenant isolation guarantees",
            "Cost, latency, and Tamil/Tanglish extraction accuracy",
        ],
    },
}


# ---------------------------------------------------------------------------
# Registry & Config-Driven Resolution
# ---------------------------------------------------------------------------

AdapterFactory = Callable[[dict[str, Any] | None], EngineAdapter]


class AdapterRegistry:
    """Config-driven registry keeping every engine adapter instance strictly isolated."""

    def __init__(self, *, active_engine: str = "card", flag_enabled: bool = False) -> None:
        self._lock = threading.RLock()
        self._factories: dict[str, AdapterFactory] = {
            "card": lambda cfg: CardEngineAdapter(config=cfg),
            "improved_anril": lambda cfg: ImprovedAnrilAdapter(config=cfg),
            "mem0": lambda cfg: Mem0OfflineAdapter(config=cfg),
        }
        self._instances: dict[str, EngineAdapter] = {}
        self.active_engine: str = active_engine
        self.flag_enabled: bool = flag_enabled

    def known_engines(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._factories.keys())

    def register(self, name: str, factory: AdapterFactory) -> None:
        if not name or not name.strip():
            raise ValueError("Engine name must be non-empty")
        with self._lock:
            self._factories[name.strip()] = factory
            self._instances.pop(name.strip(), None)

    def create(self, name: str, *, config: dict[str, Any] | None = None) -> EngineAdapter:
        """Create a brand-new isolated adapter instance for `name`."""
        with self._lock:
            factory = self._factories.get(name)
        if factory is None:
            raise ProviderUnavailableError(f"Unknown memory engine adapter: {name!r}")
        return factory(config)

    def get_or_create(self, name: str, *, config: dict[str, Any] | None = None) -> EngineAdapter:
        """Return the isolated per-engine adapter instance cached inside this registry."""
        with self._lock:
            factory = self._factories.get(name)
            if factory is None:
                raise ProviderUnavailableError(f"Unknown memory engine adapter: {name!r}")
            existing = self._instances.get(name)
            if existing is None:
                existing = factory(config)
                self._instances[name] = existing
            return existing

    def resolve(
        self,
        engine_name: str | None = None,
        *,
        flag_enabled: bool | None = None,
        config: dict[str, Any] | None = None,
    ) -> EngineAdapter:
        """Resolve an adapter without mutating registry state.

        When `flag_enabled` is False, always returns legacy `card` for known/None names
        and raises `ProviderUnavailableError` for unknown engine names.
        """
        effective_flag = self.flag_enabled if flag_enabled is None else flag_enabled
        requested = self.active_engine if engine_name is None else engine_name
        with self._lock:
            if requested not in self._factories:
                raise ProviderUnavailableError(f"Unknown memory engine adapter: {requested!r}")
        if not effective_flag:
            return self.create("card", config=config)
        return self.create(requested, config=config)

    def switch_engine(self, engine_name: str, *, flag_enabled: bool = True) -> str:
        """Switch active engine config cleanly; returns previous engine name for rollback."""
        with self._lock:
            if engine_name not in self._factories:
                raise ProviderUnavailableError(f"Unknown memory engine adapter: {engine_name!r}")
            previous = self.active_engine
            self.active_engine = engine_name
            self.flag_enabled = flag_enabled
            return previous

    def rollback_to_legacy(self) -> str:
        """Disable experiment flag and return to legacy `card` engine."""
        return self.switch_engine("card", flag_enabled=False)


_DEFAULT_REGISTRY = AdapterRegistry()


def resolve_engine_adapter(
    engine_name: str | None = None,
    *,
    flag_enabled: bool = False,
    config: dict[str, Any] | None = None,
    registry: AdapterRegistry | None = None,
) -> EngineAdapter:
    """Resolve an isolated `EngineAdapter` purely by configuration.

    Preserves legacy behavior when `flag_enabled=False` (returns `CardEngineAdapter`
    for known/default engine names; raises `ProviderUnavailableError` if unknown
    without mutating anything).
    """
    reg = registry or _DEFAULT_REGISTRY
    return reg.resolve(engine_name, flag_enabled=flag_enabled, config=config)
