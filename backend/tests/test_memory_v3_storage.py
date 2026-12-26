"""Offline unit & integration tests for Anril Agents memory_v3 storage layer.

Zero network calls, zero live DB calls, zero external spend.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.companion.memory_v3.contracts import (
    AmbiguityState,
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    Provenance,
    Scope,
    ScopeError,
    Sensitivity,
    StageStatus,
    TraceCollector,
    ValidationFailureError,
    WriterOp,
    WriterOpType,
    WriterResult,
    WriterTask,
)
from app.companion.memory_v3.memory_search import HybridMemorySearch, LocalFakeEmbedder
from app.companion.memory_v3.memory_store import (
    LocalMemoryStore,
    StaleTombstoneError,
)
from app.companion.memory_v3.memory_worker import MemoryWorker

T0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)


def make_scope(
    tenant_id: str = "biz_1",
    user_id: str = "user_1",
    profile_id: str = "prof_1",
    agent_id: str = "agent_1",
    namespace: str = "v3",
) -> Scope:
    return Scope(
        tenant_id=tenant_id,
        user_id=user_id,
        profile_id=profile_id,
        agent_id=agent_id,
        namespace=namespace,
    )


class FakeWriter:
    """Deterministic local WriterAdapter recording seen messages and supporting failure/gates."""

    writer_name = "fake_local"
    model_id = "local-deterministic-v0"

    def __init__(
        self,
        *,
        fail_times: int = 0,
        return_error: str | None = None,
        gate: asyncio.Event | None = None,
        started: asyncio.Event | None = None,
        ops_fn=None,
    ) -> None:
        self.fail_times = fail_times
        self.return_error = return_error
        self.gate = gate
        self.started = started
        self.ops_fn = ops_fn
        self.calls: list[list[str]] = []
        self.seen_message_ids: list[str] = []

    async def run(
        self,
        scope: Scope,
        task: WriterTask,
        messages: list[dict[str, Any]],
        *,
        existing_records: list[MemoryRecord] | None = None,
        now: datetime | None = None,
    ) -> WriterResult:
        msg_ids = [m["message_id"] for m in messages]
        self.calls.append(msg_ids)

        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            await self.gate.wait()

        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("injected_writer_failure")

        if self.return_error is not None:
            return WriterResult(
                schema_version="1",
                writer_name=self.writer_name,
                model_id=self.model_id,
                task=task,
                ops=(),
                raw_error=self.return_error,
            )

        self.seen_message_ids.extend(msg_ids)
        if self.ops_fn is not None:
            ops = tuple(self.ops_fn(scope, messages, existing_records or [], now or T0))
        else:
            ops = tuple(
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.EVENT,
                    value=m["content"],
                    source_message_id=m["message_id"],
                    original_language=m.get("language", "en"),
                    subject="self",
                    effective_at=datetime.fromisoformat(m["created_at"]),
                )
                for m in messages
            )
        return WriterResult(
            schema_version="1",
            writer_name=self.writer_name,
            model_id=self.model_id,
            task=task,
            ops=ops,
        )


def _seed_48(store: LocalMemoryStore, scope: Scope, *, equal_timestamps: bool = False) -> list[str]:
    ids: list[str] = []
    for i in range(48):
        msg_id = f"m{i + 1:03d}"
        ts = T0 if equal_timestamps else T0 + timedelta(seconds=i)
        store.append_message(
            scope,
            f"Note number {i + 1}",
            message_id=msg_id,
            created_at=ts,
        )
        ids.append(msg_id)
    return ids


# ---------------------------------------------------------------------------
# 1. Worker paging, failures, equal timestamps, restart, concurrent locking
# ---------------------------------------------------------------------------


def test_worker_48_messages_batch_40_no_gaps_no_dups() -> None:
    async def run() -> None:
        store = LocalMemoryStore()
        scope = make_scope()
        expected_ids = _seed_48(store, scope)
        writer = FakeWriter()
        worker = MemoryWorker(store, writer, batch_size=40)
        trace = TraceCollector("req-48", scope)

        results = await worker.run_backlog(scope, now=T0 + timedelta(minutes=5), trace=trace)

        assert [r.processed_count for r in results] == [40, 8]
        assert [r.status for r in results] == ["completed", "completed"]
        assert writer.seen_message_ids == expected_ids
        assert len(set(writer.seen_message_ids)) == 48
        assert store.read_unread_batch(scope, batch_size=40) == []
        records = store.list_records(scope, now=T0 + timedelta(minutes=5))
        assert len(records) == 48
        assert store.get_cursor(scope).message_id == "m048"
        assert [e.status for e in trace.events] == [StageStatus.OK, StageStatus.OK, StageStatus.SKIPPED]

    asyncio.run(run())


def test_worker_injected_failure_does_not_advance_cursor_and_retry_succeeds() -> None:
    async def run() -> None:
        store = LocalMemoryStore()
        scope = make_scope()
        expected_ids = _seed_48(store, scope)
        writer = FakeWriter(fail_times=1)
        worker = MemoryWorker(store, writer, batch_size=40, base_backoff_seconds=2.0)

        first = await worker.run_once(scope, job_id="batch-1", now=T0 + timedelta(minutes=5))
        assert first.status == "failed"
        assert first.retries == 1
        assert first.backoff_seconds == 2.0
        assert first.cursor_after is None
        assert store.get_cursor(scope) is None
        assert store.list_records(scope) == []

        # Retry same job_id -> succeeds cleanly without duplicates
        second = await worker.run_once(scope, job_id="batch-1", now=T0 + timedelta(minutes=5))
        assert second.status == "completed"
        assert second.processed_count == 40
        assert second.retries == 1
        assert store.get_cursor(scope).message_id == "m040"

        third = await worker.run_once(scope, job_id="batch-2", now=T0 + timedelta(minutes=5))
        assert third.status == "completed"
        assert third.processed_count == 8
        assert writer.seen_message_ids == expected_ids
        assert len(store.list_records(scope)) == 48

        # Re-running completed job_id is skipped as duplicate
        dup = await worker.run_once(scope, job_id="batch-1", now=T0 + timedelta(minutes=5))
        assert dup.status == "skipped_duplicate"

    asyncio.run(run())


def test_worker_raw_error_does_not_advance_cursor() -> None:
    async def run() -> None:
        store = LocalMemoryStore()
        scope = make_scope()
        _seed_48(store, scope)
        writer = FakeWriter(return_error="schema_mismatch")
        worker = MemoryWorker(store, writer, batch_size=40)

        res = await worker.run_once(scope, now=T0 + timedelta(minutes=5))
        assert res.status == "failed"
        assert store.get_cursor(scope) is None
        assert store.list_records(scope) == []

    asyncio.run(run())


def test_worker_equal_timestamps_stable_tie_breaker() -> None:
    async def run() -> None:
        store = LocalMemoryStore()
        scope = make_scope()
        expected_ids = _seed_48(store, scope, equal_timestamps=True)
        writer = FakeWriter()
        worker = MemoryWorker(store, writer, batch_size=40)

        results = await worker.run_backlog(scope, now=T0 + timedelta(minutes=5))
        assert [r.processed_count for r in results] == [40, 8]
        assert writer.seen_message_ids == expected_ids
        cursor = store.get_cursor(scope)
        assert cursor is not None
        assert cursor.created_at == T0
        assert cursor.seq == 48
        assert cursor.message_id == "m048"

    asyncio.run(run())


def test_worker_simulated_restart_resumes_from_persisted_cursor() -> None:
    async def run() -> None:
        store = LocalMemoryStore()
        scope = make_scope()
        expected_ids = _seed_48(store, scope)

        writer1 = FakeWriter()
        worker1 = MemoryWorker(store, writer1, batch_size=40)
        batch1 = await worker1.run_once(scope, now=T0 + timedelta(minutes=5))
        assert batch1.status == "completed"
        assert batch1.processed_count == 40
        assert store.get_cursor(scope).message_id == "m040"

        # Simulate process restart with a brand new worker & writer instance
        writer2 = FakeWriter()
        worker2 = MemoryWorker(store, writer2, batch_size=40)
        batch2 = await worker2.run_once(scope, now=T0 + timedelta(minutes=6))
        assert batch2.status == "completed"
        assert batch2.processed_count == 8
        assert writer1.seen_message_ids + writer2.seen_message_ids == expected_ids
        assert len(store.list_records(scope)) == 48

    asyncio.run(run())


def test_worker_concurrent_duplicate_job_lock() -> None:
    async def run() -> None:
        store = LocalMemoryStore()
        scope = make_scope()
        _seed_48(store, scope)
        started = asyncio.Event()
        gate = asyncio.Event()
        writer = FakeWriter(started=started, gate=gate)
        worker_a = MemoryWorker(store, writer, batch_size=40)
        worker_b = MemoryWorker(store, writer, batch_size=40)

        task_a = asyncio.create_task(worker_a.run_once(scope, job_id="job-a", now=T0 + timedelta(minutes=5)))
        await started.wait()

        # Different worker & different job_id reading same batch MUST be locked out
        res_b = await worker_b.run_once(scope, job_id="job-b", now=T0 + timedelta(minutes=5))
        assert res_b.status == "skipped_duplicate"

        gate.set()
        res_a = await task_a
        assert res_a.status == "completed"
        assert res_a.processed_count == 40
        assert len(writer.calls) == 1
        assert len(store.list_records(scope)) == 40

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 2. Corrections vs new events vs contradictions
# ---------------------------------------------------------------------------


def test_corrections_vs_new_events_vs_contradictions() -> None:
    store = LocalMemoryStore()
    search = HybridMemorySearch(store)
    scope = make_scope()

    # UPDATE (correction): supersedes old version, increments version, preserves history
    v1 = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.FACT,
                value="Lives in Madurai",
                source_message_id="m1",
                original_language="en",
                subject="self",
                slot="home_city",
            )
        ],
        now=T0,
    )[0]
    v2 = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.UPDATE,
                kind=MemoryKind.FACT,
                value="Lives in Chennai",
                source_message_id="m2",
                original_language="en",
                subject="self",
                slot="home_city",
            )
        ],
        now=T0 + timedelta(hours=1),
    )[0]
    assert v2.version == 2
    assert v2.supersedes == v1.id
    v1_after = store.get_record(scope, v1.id)
    assert v1_after.status == MemoryStatus.SUPERSEDED
    assert v1_after.superseded_by == v2.id
    assert v1_after.value == "Lives in Madurai"

    res = search.search(scope, "Madurai Chennai lives", now=T0 + timedelta(hours=2))
    returned_ids = {c.record.id for c in res.candidates}
    assert v2.id in returned_ids
    assert v1.id not in returned_ids

    # NEW_EVENT: never overwrites prior event
    ev1 = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.NEW_EVENT,
                kind=MemoryKind.EVENT,
                value="Visited Tirupati temple",
                source_message_id="m3",
                original_language="en",
                subject="self",
                effective_at=T0,
            )
        ],
        now=T0,
    )[0]
    ev2 = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.NEW_EVENT,
                kind=MemoryKind.EVENT,
                value="Visited Tirupati temple",
                source_message_id="m4",
                original_language="en",
                subject="self",
                effective_at=T0 + timedelta(days=30),
            )
        ],
        now=T0 + timedelta(days=30),
    )[0]
    assert ev1.id != ev2.id
    assert store.get_record(scope, ev1.id).status == MemoryStatus.ACTIVE
    assert store.get_record(scope, ev2.id).status == MemoryStatus.ACTIVE

    # CONFLICT: marks BOTH records CONFLICTED and keeps distinct from UPDATE
    pref1 = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.PREFERENCE,
                value="Prefers morning meetings",
                source_message_id="m5",
                original_language="en",
                subject="self",
                slot="meeting_time",
            )
        ],
        now=T0,
    )[0]
    pref2 = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.CONFLICT,
                kind=MemoryKind.PREFERENCE,
                value="Prefers late night meetings",
                source_message_id="m6",
                original_language="en",
                subject="self",
                slot="meeting_time",
            )
        ],
        now=T0 + timedelta(hours=2),
    )[0]
    p1_after = store.get_record(scope, pref1.id)
    p2_after = store.get_record(scope, pref2.id)
    assert p1_after.status == MemoryStatus.CONFLICTED
    assert p2_after.status == MemoryStatus.CONFLICTED
    assert p2_after.ambiguity == AmbiguityState.CLARIFICATION_PENDING
    assert pref2.id in p1_after.metadata["conflicts_with"]
    assert pref1.id in p2_after.metadata["conflicts_with"]


# ---------------------------------------------------------------------------
# 3. Identity collisions, ambiguous ownership, delivery-gated clarification
# ---------------------------------------------------------------------------


def test_identity_collision_same_display_name_kept_separate_by_entity_id() -> None:
    store = LocalMemoryStore()
    scope = make_scope()

    r1 = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.FACT,
                value="Priya works at TCS in Chennai",
                source_message_id="m1",
                original_language="en",
                entity_id="ent_priya_sister",
                subject="Priya",
                relationship="sister",
                slot="workplace",
            )
        ],
        now=T0,
    )[0]
    r2 = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.FACT,
                value="Priya works at Zoho in Madurai",
                source_message_id="m2",
                original_language="en",
                entity_id="ent_priya_friend",
                subject="Priya",
                relationship="friend",
                slot="workplace",
            )
        ],
        now=T0 + timedelta(minutes=1),
    )[0]

    assert r1.id != r2.id
    # Updating ent_priya_sister MUST NOT affect ent_priya_friend
    r1_v2 = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.UPDATE,
                kind=MemoryKind.FACT,
                value="Priya works at Infosys in Bengaluru",
                source_message_id="m3",
                original_language="en",
                entity_id="ent_priya_sister",
                subject="Priya",
                relationship="sister",
                slot="workplace",
            )
        ],
        now=T0 + timedelta(minutes=2),
    )[0]
    assert r1_v2.supersedes == r1.id
    assert store.get_record(scope, r2.id).status == MemoryStatus.ACTIVE
    assert "Zoho" in store.get_record(scope, r2.id).value


def test_ambiguous_ownership_and_delivery_gated_clarification() -> None:
    store = LocalMemoryStore()
    search = HybridMemorySearch(store)
    scope = make_scope()

    # Unknown subject + writer tries to smuggle CLARIFICATION_ASKED -> downgraded!
    rec = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.FACT,
                value="Has a knee surgery next month",
                source_message_id="m1",
                original_language="en",
                subject=None,
                ambiguity=AmbiguityState.CLARIFICATION_ASKED,
            )
        ],
        now=T0,
    )[0]
    assert rec.status == MemoryStatus.TENTATIVE
    assert rec.ambiguity == AmbiguityState.CLARIFICATION_PENDING

    # Excluded from default retrieval, visible only when include_tentative=True
    assert search.search(scope, "knee surgery", now=T0).candidates == ()
    assert len(search.search(scope, "knee surgery", now=T0, include_tentative=True).candidates) == 1

    # Failed delivery MUST NOT mark CLARIFICATION_ASKED
    after_fail = store.mark_clarification_delivered(scope, rec.id, delivered=False, now=T0 + timedelta(minutes=1))
    assert after_fail.ambiguity != AmbiguityState.CLARIFICATION_ASKED

    # Successful delivery marks CLARIFICATION_ASKED
    after_ok = store.mark_clarification_delivered(scope, rec.id, delivered=True, now=T0 + timedelta(minutes=2))
    assert after_ok.ambiguity == AmbiguityState.CLARIFICATION_ASKED

    # Confirming ownership promotes to ACTIVE / CONFIRMED
    confirmed = store.confirm_record(scope, rec.id, subject="mother:e9", entity_id="e9", relationship="mother", now=T0 + timedelta(minutes=3))
    assert confirmed.status == MemoryStatus.ACTIVE
    assert confirmed.ambiguity == AmbiguityState.CONFIRMED
    assert len(search.search(scope, "knee surgery", now=T0 + timedelta(minutes=4)).candidates) == 1


# ---------------------------------------------------------------------------
# 4. Sensitive safety TTL & zero-similarity urgent safety bypass
# ---------------------------------------------------------------------------


def test_safety_state_ttl_expiry_and_urgent_context_bypasses_similarity() -> None:
    store = LocalMemoryStore(default_safety_ttl=timedelta(hours=2))
    search = HybridMemorySearch(store)
    scope = make_scope()

    safety = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.SAFETY_STATE,
                value="User reported acute distress and crisis support need",
                source_message_id="m_safe",
                original_language="en",
                sensitivity=Sensitivity.RESTRICTED_SAFETY,
                importance=1.0,
            )
        ],
        now=T0,
    )[0]
    assert safety.expires_at == T0 + timedelta(hours=2)

    # Normal similarity search with unrelated query returns 0 hits & excludes restricted safety
    normal = search.search(scope, "favorite dosa chutney recipe", now=T0 + timedelta(minutes=10))
    assert normal.candidates == ()

    # Urgent safety context returns it even with zero similarity
    urgent = search.get_urgent_safety_context(scope, now=T0 + timedelta(minutes=10))
    assert len(urgent) == 1
    assert urgent[0].method == "urgent_safety"
    assert urgent[0].source_message_id == "m_safe"
    assert urgent[0].record.id == safety.id

    # After TTL expiry, urgent safety context is empty and record status is EXPIRED
    after_ttl = search.get_urgent_safety_context(scope, now=T0 + timedelta(hours=3))
    assert after_ttl == ()
    assert store.get_record(scope, safety.id).status == MemoryStatus.EXPIRED


# ---------------------------------------------------------------------------
# 5. All MemoryKinds, Provenance, Source Tracing, Multilingual, Budget
# ---------------------------------------------------------------------------


def test_all_memory_kinds_and_provenance_separation() -> None:
    store = LocalMemoryStore()
    scope = make_scope()
    kind_prov_pairs = [
        (MemoryKind.FACT, Provenance.USER_STATEMENT),
        (MemoryKind.RELATIONSHIP, Provenance.USER_STATEMENT),
        (MemoryKind.PREFERENCE, Provenance.USER_STATEMENT),
        (MemoryKind.COMMUNICATION_RULE, Provenance.SYSTEM_POLICY),
        (MemoryKind.EVENT, Provenance.USER_STATEMENT),
        (MemoryKind.FUTURE_PLAN, Provenance.USER_STATEMENT),
        (MemoryKind.SUMMARY, Provenance.DERIVED_SUMMARY),
        (MemoryKind.SAFETY_STATE, Provenance.SYSTEM_POLICY),
        (MemoryKind.APP_DATA, Provenance.APP_DATA),
        (MemoryKind.PREDICTION, Provenance.AI_PREDICTION),
        (MemoryKind.BIRTH_DATA, Provenance.USER_STATEMENT),
    ]
    ops = [
        WriterOp(
            op=WriterOpType.ADD,
            kind=k,
            value=f"sample {k.value}",
            source_message_id=f"m_{k.value}",
            original_language="en",
            subject="self",
            provenance=p,
            sensitivity=Sensitivity.RESTRICTED_SAFETY if k == MemoryKind.SAFETY_STATE else Sensitivity.NORMAL,
        )
        for k, p in kind_prov_pairs
    ]
    saved = store.apply_writer_ops(scope, ops, now=T0)
    assert len(saved) == len(MemoryKind)
    assert {r.kind for r in saved} == set(MemoryKind)
    for r, (k, p) in zip(saved, kind_prov_pairs):
        assert r.kind == k
        assert r.provenance == p


def test_source_tracing_multilingual_chronological_and_recent_unsaved() -> None:
    embedder = LocalFakeEmbedder(dimensions=128)
    assert embedder.embed("மகள் வேலை") == embedder.embed("மகள் வேலை")

    store = LocalMemoryStore()
    search = HybridMemorySearch(store, embedder=embedder)
    scope = make_scope()

    # Deliberately insert newer first and older second to verify chronological assembly
    r_new = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.EVENT,
                value="மகள் சென்னை அலுவலகத்தில் வேலை தொடங்கினார்",
                source_message_id="m_ta_new",
                original_language="ta",
                subject="daughter:e1",
                effective_at=T0 + timedelta(days=10),
                importance=0.9,
            )
        ],
        now=T0 + timedelta(days=10),
    )[0]
    r_old = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.FACT,
                value="My daughter magal graduated college before getting a job",
                source_message_id="m_en_old",
                original_language="en",
                subject="daughter:e1",
                effective_at=T0,
                importance=0.6,
            )
        ],
        now=T0,
    )[0]

    unsaved = [{"role": "user", "message_id": "u_live", "content": "Did I tell you about her promotion?"}]
    res = search.search(
        scope,
        "daughter job மகள்",
        now=T0 + timedelta(days=12),
        recent_unsaved=unsaved,
        token_budget=400,
    )
    assert res.had_hits is True
    assert len(res.candidates) == 2
    # Chronological order in result & context: older first, newer second!
    assert [c.record.id for c in res.candidates] == [r_old.id, r_new.id]
    for c in res.candidates:
        assert c.source_message_id
        assert c.reason
    assert "Did I tell you about her promotion?" in res.context_text
    assert res.context_text.index("m_en_old") < res.context_text.index("m_ta_new")

    # Tight budget still preserves recent_unsaved turns verbatim
    tight = search.search(
        scope,
        "daughter job மகள்",
        now=T0 + timedelta(days=12),
        recent_unsaved=unsaved,
        token_budget=30,
    )
    assert "Did I tell you about her promotion?" in tight.context_text
    assert tight.truncated_for_budget is True


# ---------------------------------------------------------------------------
# 6. Deletion propagation, explain redaction, rebuild, stale tombstone fencing
# ---------------------------------------------------------------------------


def test_forget_propagates_everywhere_and_fences_stale_worker_and_rebuild() -> None:
    async def run() -> None:
        store = LocalMemoryStore()
        search = HybridMemorySearch(store)
        scope = make_scope()

        fact = store.apply_writer_ops(
            scope,
            [
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.FACT,
                    value="Secret home address is 42 Temple Street Madurai",
                    source_message_id="m_addr",
                    original_language="en",
                    subject="self",
                    slot="home_address",
                )
            ],
            now=T0,
        )[0]
        # Summary derived from fact
        summary = store.save_record(
            scope,
            MemoryRecord(
                scope=scope,
                kind=MemoryKind.SUMMARY,
                value="User lives at 42 Temple Street Madurai",
                source_message_id="m_sum",
                original_language="en",
                observed_at=T0 + timedelta(minutes=5),
                provenance=Provenance.DERIVED_SUMMARY,
                metadata={"derived_from_ids": [fact.id]},
            ),
            now=T0 + timedelta(minutes=5),
        )
        # Keep one unrelated record
        keep = store.apply_writer_ops(
            scope,
            [
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.PREFERENCE,
                    value="Loves filter coffee",
                    source_message_id="m_coffee",
                    original_language="en",
                    subject="self",
                )
            ],
            now=T0,
        )[0]

        # Warm cache & enqueue a job referencing the fact
        warm = search.search(scope, "Temple Street Madurai", now=T0 + timedelta(minutes=6))
        assert len(warm.candidates) == 2
        assert search.index_stats(scope)["cached_queries"] == 1
        store.enqueue_job(scope, "job_sum", "consolidation", target_record_ids=(fact.id,), now=T0)

        # Forget the fact -> propagates across records, summaries, vectors, keyword docs, cache, queued jobs
        forget_res = store.forget(scope, record_id=fact.id, now=T0 + timedelta(minutes=10))
        assert fact.id in forget_res.deleted_ids
        assert summary.id in forget_res.deleted_ids
        assert forget_res.purged_summaries == 1
        assert forget_res.purged_vectors == 2
        assert forget_res.purged_cache_keys == 1
        assert forget_res.cancelled_jobs == 1
        assert forget_res.tombstone_token == 1
        assert store.get_job(scope, "job_sum").status == "cancelled"

        # Cache invalidated & search never returns deleted fact or summary
        after_search = search.search(scope, "Temple Street Madurai", now=T0 + timedelta(minutes=11))
        assert after_search.candidates == ()
        # Unrelated record remains intact
        assert len(search.search(scope, "filter coffee", now=T0 + timedelta(minutes=11)).candidates) == 1

        # explain() shows tombstone status WITHOUT resurrecting deleted text
        exp = store.explain(scope, fact.id)
        assert exp["is_tombstoned"] is True
        assert exp["redacted"] is True
        assert exp["value"] is None
        assert "Temple Street" not in str(exp)

        # rebuild_indexes() MUST NOT resurrect deleted records or summaries
        rebuilt = store.rebuild_indexes(scope, now=T0 + timedelta(minutes=12))
        assert rebuilt["indexed"] == 1
        assert rebuilt["skipped_tombstoned"] == 2
        assert search.search(scope, "Temple Street Madurai", now=T0 + timedelta(minutes=12)).candidates == ()
        assert search.index_stats(scope)["vectors"] == 1

        # Direct stale write with old tombstone_token is rejected
        with pytest.raises(StaleTombstoneError):
            store.apply_writer_ops(
                scope,
                [
                    WriterOp(
                        op=WriterOpType.ADD,
                        kind=MemoryKind.FACT,
                        value="Resurrected Temple Street",
                        source_message_id="m_stale",
                        original_language="en",
                        subject="self",
                    )
                ],
                now=T0 + timedelta(minutes=15),
                expected_tombstone_token=0,
            )

        # Background worker started before forget() MUST be fenced off mid-flight
        store.append_message(scope, "Old address mention", message_id="m_bg", created_at=T0)
        worker = MemoryWorker(store, FakeWriter(), batch_size=40)

        def mid_flight_forget() -> None:
            store.forget(scope, record_id=keep.id, now=T0 + timedelta(minutes=20))

        fenced = await worker.run_once(
            scope,
            job_id="stale-worker-job",
            now=T0 + timedelta(minutes=19),
            pre_commit_hook=mid_flight_forget,
        )
        assert fenced.status == "fenced_stale_tombstone"
        assert fenced.applied_records == 0
        assert store.get_cursor(scope) is None
        assert fenced.tombstone_token_end > fenced.tombstone_token_start

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 7. Validation & full cross-scope isolation
# ---------------------------------------------------------------------------


def test_validation_and_missing_source_message_id_is_atomic() -> None:
    store = LocalMemoryStore()
    scope = make_scope()

    with pytest.raises(ValidationFailureError):
        store.apply_writer_ops(
            scope,
            [
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.FACT,
                    value="Valid op",
                    source_message_id="m1",
                    original_language="en",
                    subject="self",
                ),
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.FACT,
                    value="Missing source",
                    source_message_id="   ",
                    original_language="en",
                    subject="self",
                ),
            ],
            now=T0,
        )
    # First op MUST NOT have committed
    assert store.list_records(scope) == []


def test_cross_tenant_user_profile_agent_namespace_isolation() -> None:
    store = LocalMemoryStore()
    search = HybridMemorySearch(store)

    s_a = make_scope(tenant_id="biz_a", user_id="u1", profile_id="p1", agent_id="ag1", namespace="v3")
    other_scopes = [
        make_scope(tenant_id="biz_b", user_id="u1", profile_id="p1", agent_id="ag1", namespace="v3"),
        make_scope(tenant_id="biz_a", user_id="u2", profile_id="p1", agent_id="ag1", namespace="v3"),
        make_scope(tenant_id="biz_a", user_id="u1", profile_id="p2", agent_id="ag1", namespace="v3"),
        make_scope(tenant_id="biz_a", user_id="u1", profile_id="p1", agent_id="ag2", namespace="v3"),
        make_scope(tenant_id="biz_a", user_id="u1", profile_id="p1", agent_id="ag1", namespace="shadow"),
    ]

    rec_a = store.apply_writer_ops(
        s_a,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.FACT,
                value="Tenant A secret code is sapphire",
                source_message_id="m_a",
                original_language="en",
                subject="self",
            )
        ],
        now=T0,
    )[0]
    store.apply_writer_ops(
        s_a,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.SAFETY_STATE,
                value="Tenant A urgent alert",
                source_message_id="m_safe_a",
                original_language="en",
                sensitivity=Sensitivity.RESTRICTED_SAFETY,
            )
        ],
        now=T0,
    )
    store.append_message(s_a, "Tenant A inbox message", message_id="inbox_a", created_at=T0)
    store.enqueue_job(s_a, "job_a", "extraction", now=T0)

    # Invalid/missing scope rejected everywhere
    with pytest.raises(ScopeError):
        Scope(tenant_id="", user_id="u1", profile_id="p1", agent_id="ag1")
    with pytest.raises(ScopeError):
        store.list_records(None)  # type: ignore[arg-type]
    with pytest.raises(ScopeError):
        search.search("bad_scope", "sapphire")  # type: ignore[arg-type]

    for s_other in other_scopes:
        assert store.list_records(s_other) == []
        assert search.search(s_other, "sapphire", now=T0).candidates == ()
        assert search.get_urgent_safety_context(s_other, now=T0) == ()
        assert store.read_unread_batch(s_other) == []
        assert store.get_cursor(s_other) is None

        # Cross-scope access by ID MUST raise ScopeError
        with pytest.raises(ScopeError):
            store.get_record(s_other, rec_a.id)
        with pytest.raises(ScopeError):
            store.explain(s_other, rec_a.id)
        with pytest.raises(ScopeError):
            store.forget(s_other, record_id=rec_a.id, now=T0)
        with pytest.raises(ScopeError):
            store.mark_clarification_delivered(s_other, rec_a.id, delivered=True, now=T0)
        with pytest.raises(ScopeError):
            store.confirm_record(s_other, rec_a.id, subject="self", now=T0)
        with pytest.raises(ScopeError):
            store.get_job(s_other, "job_a")
        with pytest.raises(ScopeError):
            store.save_record(s_other, rec_a, now=T0)
        with pytest.raises(ScopeError):
            store.apply_writer_ops(
                s_other,
                [
                    WriterOp(
                        op=WriterOpType.UPDATE,
                        kind=MemoryKind.FACT,
                        value="hijack",
                        source_message_id="m_hijack",
                        original_language="en",
                        target_record_id=rec_a.id,
                    )
                ],
                now=T0,
            )
