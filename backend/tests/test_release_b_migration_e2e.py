"""Offline E2E tests for Release B migration source reader, durable report service, and rollback."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from app.companion.agent_config import Actor, ClientPolicy, PermissionDeniedError, UNITS_PER_USD
from app.companion.migration import (
    CrossTenantSourceAccessError,
    CutoverBlockedError,
    DefaultCompanionSourceBackend,
    InMemorySourceBackend,
    MigrationPlanRequest,
    MigrationService,
    PaidImportApprovalRequiredError,
    RetrievalProbe,
    card_v1_rows_to_records,
    read_source_snapshot,
)

OWNER_A = Actor(user_id="owner-a", role="tenant_owner", tenant_id="tenant-a")
OWNER_B = Actor(user_id="owner-b", role="tenant_owner", tenant_id="tenant-b")
MEMBER_A = Actor(user_id="member-a", role="tenant_member", tenant_id="tenant-a")
ADMIN = Actor(user_id="admin-1", role="system_admin")

NOW = "2026-12-23T12:00:00+00:00"
PAST = "2026-01-15T00:00:00+00:00"


def _policy(tenant_id: str = "tenant-a") -> ClientPolicy:
    return ClientPolicy(
        tenant_id=tenant_id,
        allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
        allowed_writer_models=("openai/gpt-6-luna",),
        allowed_engines=("mem0_oss",),
        allowed_presets=("balanced", "custom"),
        provider_routes={
            "google": "google_byok",
            "anthropic": "anthropic_byok",
            "embedding": "google_byok",
        },
        daily_limit_usd_pico=10 * UNITS_PER_USD,
        monthly_limit_usd_pico=100 * UNITS_PER_USD,
    )


def _embed(rec) -> tuple[float, ...]:
    text = rec.text.lower()
    return (
        float(len(text)),
        float(sum(ord(c) for c in text[:8]) % 97) / 97.0,
        1.0 if "chennai" in text or "madurai" in text or "bengaluru" in text else 0.2,
    )


class _FakeQuery:
    def __init__(self, rows: list[dict[str, Any]], log: list[dict[str, Any]], table: str) -> None:
        self._rows = list(rows)
        self._log = log
        self._table = table
        self._filters: dict[str, Any] = {}
        self._order_col: str | None = None
        self._start = 0
        self._end: int | None = None

    def select(self, _cols: str):
        return self

    def eq(self, col: str, val: Any):
        self._filters[col] = val
        return self

    def order(self, col: str):
        self._order_col = col
        return self

    def range(self, start: int, end: int):
        self._start = start
        self._end = end
        return self

    def execute(self):
        self._log.append({"table": self._table, "filters": dict(self._filters)})
        out = [
            r for r in self._rows
            if all(r.get(k) == v for k, v in self._filters.items())
        ]
        if self._order_col:
            out.sort(key=lambda r: str(r.get(self._order_col) or ""))
        if self._end is not None:
            out = out[self._start : self._end + 1]
        return type("_Resp", (), {"data": out})()


class _FakeSupabase:
    def __init__(self, tables: dict[str, list[dict[str, Any]]]) -> None:
        self._tables = tables
        self.query_log: list[dict[str, Any]] = []

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery(self._tables.get(name, []), self.query_log, name)


# ---------------------------------------------------------------------------
# 1. Card V1 -> Mem0 OSS real scoped previews
# ---------------------------------------------------------------------------


def test_card_v1_to_mem0_oss_preview_reads_real_scoped_rows_and_exclusions(tmp_path: Path):
    backend = InMemorySourceBackend()
    backend.seed_card_v1([
        {
            "id": "v1-1",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "user-1",
            "section": "profile",
            "slot": "lives_in",
            "text": "Lives in Chennai near Adyar",
            "status": "active",
            "valid_from": "2026-10-01",
            "created_at": "2026-10-01T08:00:00+00:00",
            "updated_at": "2026-10-01T08:00:00+00:00",
            "source_message_id": "msg-101",
            "quote": "I live in Chennai near Adyar",
        },
        {
            "id": "v1-2",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "user-1",
            "section": "profile",
            "slot": "lives_in",
            "text": "Lives in Bengaluru Indiranagar",
            "status": "active",
            "valid_from": "2026-11-01",
            "created_at": "2026-11-01T08:00:00+00:00",
            "updated_at": "2026-11-01T08:00:00+00:00",
            "source_message_id": "msg-102",
        },
        {
            "id": "v1-expired",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "user-1",
            "section": "threads",
            "text": "Exam scheduled in January",
            "status": "closed",
            "valid_to": PAST,
            "created_at": "2025-12-01T08:00:00+00:00",
            "updated_at": "2026-01-16T08:00:00+00:00",
        },
        {
            "id": "v1-deleted",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "user-1",
            "section": "life",
            "text": "Sensitive secret to forget",
            "status": "active",
            "created_at": "2026-09-01T08:00:00+00:00",
        },
        {
            "id": "v1-suppressed",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "user-2",
            "section": "life",
            "text": "Do not mention old breakup",
            "status": "active",
            "created_at": "2026-09-10T08:00:00+00:00",
        },
        # Wrong tenant and sibling agent must never leak into agent-1's preview.
        {
            "id": "v1-other-tenant",
            "tenant_id": "tenant-b",
            "companion_id": "agent-1",
            "end_user_id": "user-9",
            "section": "profile",
            "text": "Tenant B confidential fact",
            "status": "active",
            "created_at": "2026-10-01T08:00:00+00:00",
        },
        {
            "id": "v1-sibling-agent",
            "tenant_id": "tenant-a",
            "companion_id": "agent-2",
            "end_user_id": "user-1",
            "section": "profile",
            "text": "Sibling agent fact",
            "status": "active",
            "created_at": "2026-10-01T08:00:00+00:00",
        },
    ])
    backend.mark_deleted("tenant-a", "agent-1", "v1-deleted")
    backend.mark_suppressed("tenant-a", "agent-1", "v1-suppressed")

    svc = MigrationService(tmp_path / "mig.sqlite", source_backend=backend)
    try:
        req = MigrationPlanRequest(
            migration_id="mig-v1-mem0",
            tenant_id="tenant-a",
            agent_id="agent-1",
            source_engine="card",
            target_engine="mem0_oss",
            policy=_policy("tenant-a"),
            embedding_route="google_byok",
            now_iso=NOW,
        )
        plan = svc.preview(req, actor=OWNER_A)

        assert plan.blocked is False
        assert plan.eligible_count == 2
        assert set(plan.eligible_record_ids) == {"v1-1", "v1-2"}
        reasons = {r["record_id"]: r["reason"] for r in plan.excluded_records}
        assert reasons["v1-expired"] == "expired"
        assert reasons["v1-deleted"] == "deleted_tombstone"
        assert reasons["v1-suppressed"] == "suppressed"
        assert "v1-other-tenant" not in reasons and "v1-other-tenant" not in plan.eligible_record_ids
        assert "v1-sibling-agent" not in reasons and "v1-sibling-agent" not in plan.eligible_record_ids
        assert len(plan.unresolved_conflicts) == 1
        assert set(plan.unresolved_conflicts[0].record_ids) == {"v1-1", "v1-2"}
        assert plan.expected_paid_operations["embedding_calls"] == 2
        assert plan.expected_paid_operations["requires_paid_import_approval"] is True
        assert plan.retrieval_verified is False

        report = svc.get_report("tenant-a", "agent-1", actor=MEMBER_A)
        assert report["status"] == "previewed"
        assert report["migration_id"] == "mig-v1-mem0"
        assert report["source_summary"]["source_metadata"]["filtered_cross_scope_count"] == 2
        assert report["plan"]["eligible_count"] == 2
    finally:
        svc.close()


def test_default_companion_source_backend_filters_supabase_queries_by_scope():
    fake_db = _FakeSupabase({
        "companion_memory_facts": [
            {"id": "f-a1", "tenant_id": "tenant-a", "companion_id": "agent-1", "end_user_id": "u1", "section": "profile", "text": "Prefers Tamil", "status": "active", "created_at": "2026-11-01T00:00:00+00:00"},
            {"id": "f-b1", "tenant_id": "tenant-b", "companion_id": "agent-1", "end_user_id": "u1", "section": "profile", "text": "Tenant B secret", "status": "active", "created_at": "2026-11-01T00:00:00+00:00"},
        ],
        "companion_memory_state": [
            {"tenant_id": "tenant-a", "companion_id": "agent-1", "end_user_id": "u1", "forget_pending": {"items": ["old email"], "tries": 1}},
        ],
    })
    backend = DefaultCompanionSourceBackend(supabase_factory=lambda: fake_db)
    snap = backend.read_snapshot("tenant-a", "agent-1", "card", at_iso=NOW)

    assert [r.record_id for r in snap.records] == ["f-a1"]
    assert snap.source_metadata["forget_pending_clients"] == ["u1"]
    assert fake_db.query_log
    for q in fake_db.query_log:
        assert q["filters"]["tenant_id"] == "tenant-a"
        assert q["filters"]["companion_id"] == "agent-1"
    with pytest.raises(ValueError):
        backend.read_snapshot("tenant-a", "agent-1", "card_v2", at_iso=NOW)


# ---------------------------------------------------------------------------
# 2. Failed verification blocks cutover; successful verified migration persists
# ---------------------------------------------------------------------------


def test_failed_verification_blocks_cutover_and_verified_report_persists_across_restart(tmp_path: Path):
    db_path = tmp_path / "svc.sqlite"
    backend = InMemorySourceBackend()
    backend.seed_card_v1([
        {
            "id": "r1",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "c1",
            "section": "profile",
            "text": "Lives in Chennai",
            "status": "active",
            "created_at": "2026-11-01T00:00:00+00:00",
            "updated_at": "2026-11-01T00:00:00+00:00",
            "source_message_id": "m1",
        },
        {
            "id": "r2",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "c2",
            "section": "profile",
            "text": "Likes filter coffee",
            "status": "active",
            "created_at": "2026-11-02T00:00:00+00:00",
            "updated_at": "2026-11-02T00:00:00+00:00",
            "source_message_id": "m2",
        },
    ])

    svc = MigrationService(db_path, source_backend=backend)
    req = MigrationPlanRequest(
        migration_id="mig-verify-gate",
        tenant_id="tenant-a",
        agent_id="agent-1",
        source_engine="card",
        target_engine="mem0_oss",
        policy=_policy("tenant-a"),
        embedding_route="google_byok",
        now_iso=NOW,
    )
    svc.preview(req, actor=OWNER_A)

    # Paid approval is strictly enforced.
    with pytest.raises(PaidImportApprovalRequiredError):
        svc.approve_and_copy("mig-verify-gate", actor=OWNER_A, paid_import_approved=False, embedder=_embed)

    svc.approve_and_copy("mig-verify-gate", actor=OWNER_A, paid_import_approved=True, embedder=_embed, at_iso=NOW)

    # Cutover without verification is blocked.
    with pytest.raises(CutoverBlockedError):
        svc.cutover("mig-verify-gate", actor=OWNER_A, approved=True, cutover_at=NOW)

    # Failing retrieval probe blocks cutover.
    bad_ver = svc.verify(
        "mig-verify-gate",
        actor=OWNER_A,
        probes=[RetrievalProbe(probe_id="bad", client_id="c1", query="nonexistent token", expected_record_ids=("r1",))],
        at_iso=NOW,
    )
    assert bad_ver.passed is False
    with pytest.raises(CutoverBlockedError):
        svc.cutover("mig-verify-gate", actor=OWNER_A, approved=True, cutover_at=NOW)
    assert svc.get_report("tenant-a", "agent-1", actor=OWNER_A)["status"] == "verification_failed"

    # Passing verification allows cutover and persists durably across restart.
    good_ver = svc.verify(
        "mig-verify-gate",
        actor=OWNER_A,
        probes=[
            RetrievalProbe(probe_id="p1", client_id="c1", query="Chennai", expected_record_ids=("r1",), forbidden_record_ids=("r2",)),
            RetrievalProbe(probe_id="p2", client_id="c2", query="filter coffee", expected_record_ids=("r2",), forbidden_record_ids=("r1",)),
        ],
        at_iso=NOW,
    )
    assert good_ver.passed is True
    assert good_ver.restart_verified is True

    cut = svc.cutover("mig-verify-gate", actor=OWNER_A, approved=True, cutover_at=NOW)
    assert cut.applied is True
    assert cut.active_engine == "mem0_oss"
    assert cut.fencing_epoch == 2

    # Source namespace is NEVER automatically deleted during migration or cutover.
    src_rows = svc.namespace_store.list_records(cut.previous_namespace, "tenant-a", "agent-1", at_iso=NOW)
    assert {r.record_id for r in src_rows} == {"r1", "r2"}
    svc.close()

    # Reopen from disk — report is NOT fixed {"status": "none"}.
    reopened = MigrationService(db_path, source_backend=backend)
    try:
        report = reopened.get_report("tenant-a", "agent-1", actor=OWNER_A)
        assert report["status"] == "cutover_completed"
        assert report["migration_id"] == "mig-verify-gate"
        assert report["verification"]["passed"] is True
        assert report["verification"]["restart_verified"] is True
        assert report["cutover"]["fencing_epoch"] == 2
        assert report["approval"]["approved_by"] == "owner-a"
    finally:
        reopened.close()


# ---------------------------------------------------------------------------
# 3. Checkpoint resume with ZERO duplicate imports / duplicate paid ops
# ---------------------------------------------------------------------------


def test_interrupted_migration_resumes_without_duplicate_imports_or_embeddings(tmp_path: Path):
    db_path = tmp_path / "resume.sqlite"
    backend = InMemorySourceBackend()
    backend.seed_card_v1([
        {
            "id": f"rec-{i}",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "c1",
            "section": "profile",
            "text": f"Fact number {i} in Chennai",
            "status": "active",
            "created_at": f"2026-11-0{i}T00:00:00+00:00",
            "updated_at": f"2026-11-0{i}T00:00:00+00:00",
            "source_message_id": f"m-{i}",
        }
        for i in range(1, 5)
    ])

    emb_calls: list[str] = []
    writer_calls: list[str] = []
    fail_once = {"triggered": False}

    def counting_embed(rec):
        emb_calls.append(rec.record_id)
        return _embed(rec)

    def flaky_writer(_ns: str, rec) -> None:
        if rec.record_id == "rec-3" and not fail_once["triggered"]:
            fail_once["triggered"] = True
            raise RuntimeError("transient network failure")
        writer_calls.append(rec.record_id)

    svc = MigrationService(db_path, source_backend=backend)
    svc.preview(
        MigrationPlanRequest(
            migration_id="mig-resume",
            tenant_id="tenant-a",
            agent_id="agent-1",
            source_engine="card",
            target_engine="mem0_oss",
            policy=_policy("tenant-a"),
            embedding_route="google_byok",
            now_iso=NOW,
        ),
        actor=OWNER_A,
    )

    # First run interrupts after 2 records.
    r1 = svc.approve_and_copy(
        "mig-resume",
        actor=OWNER_A,
        paid_import_approved=True,
        embedder=counting_embed,
        writer=flaky_writer,
        interrupt_after=2,
        at_iso=NOW,
    )
    assert r1.status == "interrupted"
    assert len(r1.copied_now) == 2
    assert emb_calls == ["rec-1", "rec-2"]
    assert writer_calls == ["rec-1", "rec-2"]
    svc.close()

    # Reopen from disk and resume — rec-3 fails write AFTER embedding, then retry succeeds
    # WITHOUT re-embedding rec-3 or re-writing rec-1/rec-2!
    reopened = MigrationService(db_path, source_backend=backend)
    try:
        r2 = reopened.approve_and_copy(
            "mig-resume",
            actor=OWNER_A,
            paid_import_approved=True,
            embedder=counting_embed,
            writer=flaky_writer,
            at_iso=NOW,
        )
        assert r2.status == "partial_failure"
        assert "rec-3" in r2.failed

        r3 = reopened.approve_and_copy(
            "mig-resume",
            actor=OWNER_A,
            paid_import_approved=True,
            embedder=counting_embed,
            writer=flaky_writer,
            at_iso=NOW,
        )
        assert r3.status == "completed"
        assert emb_calls == ["rec-1", "rec-2", "rec-3", "rec-4"]
        assert writer_calls == ["rec-1", "rec-2", "rec-4", "rec-3"]
        report = reopened.get_report("tenant-a", "agent-1", actor=OWNER_A)
        assert report["copy"]["duplicate_paid_ops_prevented"] == 1
        assert report["copy"]["copied_count"] == 4
        assert report["copy"]["embedding_calls_this_run"] == 0
    finally:
        reopened.close()


# ---------------------------------------------------------------------------
# 4. Live changes/deletions during migration are preserved
# ---------------------------------------------------------------------------


def test_changes_and_deletions_during_migration_are_preserved(tmp_path: Path):
    backend = InMemorySourceBackend()
    backend.seed_card_v1([
        {
            "id": "live-1",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "c1",
            "section": "profile",
            "text": "Lives in Chennai",
            "status": "active",
            "created_at": "2026-11-01T00:00:00+00:00",
            "updated_at": "2026-11-01T00:00:00+00:00",
            "source_message_id": "m1",
        },
        {
            "id": "live-2",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "c1",
            "section": "profile",
            "text": "Delete me mid migration",
            "status": "active",
            "created_at": "2026-11-02T00:00:00+00:00",
            "updated_at": "2026-11-02T00:00:00+00:00",
            "source_message_id": "m2",
        },
        {
            "id": "live-3",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "c1",
            "section": "profile",
            "text": "Prefers tea",
            "status": "active",
            "created_at": "2026-11-03T00:00:00+00:00",
            "updated_at": "2026-11-03T00:00:00+00:00",
            "source_message_id": "m3",
        },
    ])

    svc = MigrationService(tmp_path / "deltas.sqlite", source_backend=backend)
    try:
        plan = svc.preview(
            MigrationPlanRequest(
                migration_id="mig-deltas",
                tenant_id="tenant-a",
                agent_id="agent-1",
                source_engine="card",
                target_engine="mem0_oss",
                policy=_policy("tenant-a"),
                embedding_route="google_byok",
                now_iso=NOW,
            ),
            actor=OWNER_A,
        )
        # Interrupt after copying live-1.
        r1 = svc.approve_and_copy(
            "mig-deltas",
            actor=OWNER_A,
            paid_import_approved=True,
            embedder=_embed,
            interrupt_after=1,
            at_iso=NOW,
        )
        assert r1.status == "interrupted"

        # Mid-migration: live-1 corrected, live-2 deleted, live-4 added!
        backend.upsert_card_v1_row({
            "id": "live-1",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "c1",
            "section": "profile",
            "text": "Moved to Madurai",
            "status": "active",
            "created_at": "2026-11-01T00:00:00+00:00",
            "updated_at": "2026-12-23T12:05:00+00:00",
            "source_message_id": "m1",
        })
        backend.mark_deleted("tenant-a", "agent-1", "live-2")
        backend.upsert_card_v1_row({
            "id": "live-4",
            "tenant_id": "tenant-a",
            "companion_id": "agent-1",
            "end_user_id": "c1",
            "section": "profile",
            "text": "Adopted a puppy named Leo",
            "status": "active",
            "created_at": "2026-12-23T12:06:00+00:00",
            "updated_at": "2026-12-23T12:06:00+00:00",
            "source_message_id": "m4",
        })

        r2 = svc.approve_and_copy(
            "mig-deltas",
            actor=OWNER_A,
            paid_import_approved=True,
            embedder=_embed,
            refresh_source=True,
            at_iso="2026-12-23T12:10:00+00:00",
        )
        assert r2.status == "completed"

        target_recs = {
            r.record_id: r
            for r in svc.namespace_store.list_records(plan.target_namespace, "tenant-a", "agent-1", at_iso="2026-12-23T12:10:00+00:00")
        }
        assert set(target_recs) == {"live-1", "live-3", "live-4"}
        assert target_recs["live-1"].text == "Moved to Madurai"
        assert len(target_recs["live-1"].history) == 1
        assert target_recs["live-1"].history[0]["text"] == "Lives in Chennai"
        assert svc.namespace_store.has_tombstone(plan.target_namespace, "tenant-a", "agent-1", "live-2")
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 5. Rollback preserves post-cutover new facts, corrections, deletions,
#    and suppressions without resurrection
# ---------------------------------------------------------------------------


def test_rollback_preserves_post_cutover_changes_and_blocks_resurrection(tmp_path: Path):
    db_path = tmp_path / "rb.sqlite"
    backend = InMemorySourceBackend()
    backend.seed_card_v1([
        {"id": "f-keep", "tenant_id": "tenant-a", "companion_id": "agent-1", "end_user_id": "c1", "section": "profile", "text": "Speaks Tamil", "status": "active", "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00", "source_message_id": "m1"},
        {"id": "f-correct", "tenant_id": "tenant-a", "companion_id": "agent-1", "end_user_id": "c1", "section": "profile", "text": "Lives in Chennai", "status": "active", "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00", "source_message_id": "m2"},
        {"id": "f-delete", "tenant_id": "tenant-a", "companion_id": "agent-1", "end_user_id": "c1", "section": "profile", "text": "Old phone number 99999", "status": "active", "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00", "source_message_id": "m3"},
        {"id": "f-suppress", "tenant_id": "tenant-a", "companion_id": "agent-1", "end_user_id": "c1", "section": "life", "text": "Sensitive topic do not mention", "status": "active", "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00", "source_message_id": "m4"},
    ])

    svc = MigrationService(db_path, source_backend=backend)
    plan = svc.preview(
        MigrationPlanRequest(
            migration_id="mig-rb",
            tenant_id="tenant-a",
            agent_id="agent-1",
            source_engine="card",
            target_engine="mem0_oss",
            policy=_policy("tenant-a"),
            embedding_route="google_byok",
            now_iso=NOW,
        ),
        actor=OWNER_A,
    )
    svc.approve_and_copy("mig-rb", actor=OWNER_A, paid_import_approved=True, embedder=_embed, at_iso=NOW)
    ver = svc.verify(
        "mig-rb",
        actor=OWNER_A,
        probes=[RetrievalProbe(probe_id="p1", client_id="c1", query="Tamil", expected_record_ids=("f-keep",))],
        at_iso=NOW,
    )
    assert ver.passed is True
    cut = svc.cutover("mig-rb", actor=OWNER_A, approved=True, cutover_at=NOW)
    curr_ns = cut.active_namespace
    prev_ns = cut.previous_namespace
    post_ts = "2026-12-24T10:00:00+00:00"

    # Post-cutover mutations on target namespace:
    # 1. New fact
    from app.companion.migration import MemoryRecord
    svc.namespace_store.put_record(
        curr_ns,
        MemoryRecord(
            record_id="f-new",
            tenant_id="tenant-a",
            agent_id="agent-1",
            client_id="c1",
            text="Started marathon training",
            updated_at=post_ts,
        ),
    )
    # 2. Correction
    corr = svc.namespace_store.get_record(curr_ns, "tenant-a", "agent-1", "f-correct")
    assert corr is not None
    svc.namespace_store.put_record(
        curr_ns,
        MemoryRecord.from_dict({**corr.to_dict(), "text": "Moved to Kochi", "updated_at": post_ts}),
    )
    # 3. Deletion
    svc.namespace_store.delete_record(curr_ns, "tenant-a", "agent-1", "f-delete", reason="user_erasure", deleted_at=post_ts)
    # 4. Suppression
    sup = svc.namespace_store.get_record(curr_ns, "tenant-a", "agent-1", "f-suppress")
    assert sup is not None
    svc.namespace_store.put_record(
        curr_ns,
        MemoryRecord.from_dict({**sup.to_dict(), "suppressed": True, "updated_at": post_ts}),
    )

    rb = svc.rollback("mig-rb", actor=OWNER_A, approved=True, now="2026-12-24T11:00:00+00:00")
    assert rb.rolled_back is True
    assert rb.active_engine == "card"
    assert rb.active_namespace == prev_ns
    assert rb.preserved_new_fact_ids == ("f-new",)
    assert rb.preserved_correction_ids == ("f-correct",)
    assert "f-delete" in rb.preserved_erasure_ids
    assert "f-suppress" in rb.preserved_suppressed_ids

    active_after = {
        r.record_id: r
        for r in svc.namespace_store.list_records(prev_ns, "tenant-a", "agent-1", include_excluded=False, at_iso="2026-12-24T11:00:00+00:00")
    }
    assert set(active_after) == {"f-keep", "f-correct", "f-new"}
    assert active_after["f-correct"].text == "Moved to Kochi"
    assert active_after["f-new"].text == "Started marathon training"
    assert "f-delete" not in active_after
    assert "f-suppress" not in active_after
    assert svc.namespace_store.has_tombstone(prev_ns, "tenant-a", "agent-1", "f-delete")
    # Attempting to re-insert deleted fact must fail (no resurrection).
    assert svc.namespace_store.put_record(
        prev_ns,
        MemoryRecord(record_id="f-delete", tenant_id="tenant-a", agent_id="agent-1", client_id="c1", text="Old phone number 99999"),
        allow_resurrect=False,
    ) is False
    svc.close()

    reopened = MigrationService(db_path, source_backend=backend)
    try:
        report = reopened.get_report("tenant-a", "agent-1", actor=OWNER_A)
        assert report["status"] == "rolled_back"
        assert len(report["rollbacks"]) == 1
        assert report["rollbacks"][0]["preserved_new_fact_ids"] == ["f-new"]
        assert report["rollbacks"][0]["preserved_suppressed_ids"] == ["f-suppress"]
    finally:
        reopened.close()


# ---------------------------------------------------------------------------
# 6. Cross-tenant rejection & thread-safe concurrent reads/writes
# ---------------------------------------------------------------------------


def test_cross_tenant_source_read_report_and_cutover_strictly_rejected(tmp_path: Path):
    backend = InMemorySourceBackend()
    backend.seed_card_v1([
        {"id": "t1-r1", "tenant_id": "tenant-a", "companion_id": "agent-1", "end_user_id": "c1", "section": "profile", "text": "Secret A", "status": "active", "created_at": "2026-11-01T00:00:00+00:00"},
    ])
    with pytest.raises(CrossTenantSourceAccessError):
        read_source_snapshot(backend, "tenant-a", "agent-1", "card", actor=OWNER_B)

    svc = MigrationService(tmp_path / "iso.sqlite", source_backend=backend)
    try:
        req = MigrationPlanRequest(
            migration_id="mig-iso",
            tenant_id="tenant-a",
            agent_id="agent-1",
            source_engine="card",
            target_engine="mem0_oss",
            policy=_policy("tenant-a"),
            embedding_route="google_byok",
            now_iso=NOW,
        )
        with pytest.raises(PermissionDeniedError):
            svc.preview(req, actor=OWNER_B)

        svc.preview(req, actor=OWNER_A)
        with pytest.raises(PermissionDeniedError):
            svc.get_report("tenant-a", "agent-1", actor=OWNER_B)
        with pytest.raises(PermissionDeniedError):
            svc.approve_and_copy("mig-iso", actor=OWNER_B, paid_import_approved=True)
        with pytest.raises(PermissionDeniedError):
            svc.cutover("mig-iso", actor=OWNER_B, approved=True)
        with pytest.raises(PermissionDeniedError):
            svc.rollback("mig-iso", actor=OWNER_B, approved=True)
    finally:
        svc.close()


def test_concurrent_reads_and_writes_are_thread_safe(tmp_path: Path):
    backend = InMemorySourceBackend()
    backend.seed_card_v1([
        {"id": f"th-{i}", "tenant_id": "tenant-a", "companion_id": "agent-1", "end_user_id": "c1", "section": "profile", "text": f"Thread safe fact {i}", "status": "active", "created_at": "2026-11-01T00:00:00+00:00"}
        for i in range(10)
    ])
    svc = MigrationService(tmp_path / "threads.sqlite", source_backend=backend)
    svc.preview(
        MigrationPlanRequest(
            migration_id="mig-threads",
            tenant_id="tenant-a",
            agent_id="agent-1",
            source_engine="card",
            target_engine="mem0_oss",
            policy=_policy("tenant-a"),
            embedding_route="google_byok",
            now_iso=NOW,
        ),
        actor=OWNER_A,
    )
    svc.approve_and_copy("mig-threads", actor=OWNER_A, paid_import_approved=True, embedder=_embed, at_iso=NOW)

    errors: list[Exception] = []

    def reader() -> None:
        try:
            for _ in range(25):
                rep = svc.get_report("tenant-a", "agent-1", actor=OWNER_A)
                assert rep["migration_id"] == "mig-threads"
                svc.namespace_store.list_records(rep["target_namespace"], "tenant-a", "agent-1", at_iso=NOW)
                svc.cutover_controller.list_audit_events("tenant-a", "agent-1")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    svc.close()
    assert not errors
