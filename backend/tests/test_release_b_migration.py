"""Offline tests for Release B Phase 5: Per-Agent Migration & Rollback Engine."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Sequence

import pytest

from app.companion import config_catalog as cat
from app.companion.agent_config import (
    Actor,
    AgentConfigStore,
    ClientPolicy,
    PermissionDeniedError,
    UNITS_PER_USD,
)
from app.companion.migration import (
    CutoverApproval,
    CutoverBlockedError,
    CutoverController,
    EngineNamespaceStore,
    FencedJob,
    MemoryRecord,
    MigrationPlanRequest,
    PaidImportApprovalRequiredError,
    RetrievalProbe,
    RollbackBlockedError,
    RollbackWindowActiveError,
    RollbackWindowExpiredError,
    SnapshotPurgedError,
    StaleEpochError,
    TranscriptReextractionBlockedError,
    build_target_namespace,
    copy_snapshot,
    execute_rollback,
    plan_migration,
    purge_old_snapshot,
    reconcile_deltas,
    rehearse_rollback,
    verify_migration,
)

ADMIN = Actor(user_id="admin-1", role="system_admin")
OWNER_A = Actor(user_id="owner-a", role="tenant_owner", tenant_id="tenant-a")
OWNER_B = Actor(user_id="owner-b", role="tenant_owner", tenant_id="tenant-b")
MEMBER_A = Actor(user_id="member-a", role="tenant_member", tenant_id="tenant-a")

NOW = "2026-12-23T12:00:00+00:00"
PAST = "2026-01-01T00:00:00+00:00"
FUTURE = "2027-06-01T00:00:00+00:00"


PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}      # what whoever creates the agent picks


def _policy(tenant_id: str = "tenant-a", **overrides) -> ClientPolicy:
    data = dict(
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
    data.update(overrides)
    return ClientPolicy(**data)


def _rec(
    record_id: str,
    text: str,
    *,
    tenant_id: str = "tenant-a",
    agent_id: str = "agent-1",
    client_id: str = "client-1",
    category: str = "semantic",
    canonical_key: str | None = None,
    observation_at: str = "2026-11-10T09:00:00+00:00",
    effective_at: str = "2026-11-10T09:00:00+00:00",
    expires_at: str | None = None,
    confidence: float = 0.92,
    certainty: str = "stated",
    consent_scope: str = "long_term_memory",
    history: tuple[dict, ...] = (),
    source_links: tuple[str, ...] = ("turn-1",),
    deleted: bool = False,
    suppressed: bool = False,
    reworded_from: str | None = None,
    conflict_group: str | None = None,
    updated_at: str = "2026-11-10T09:00:00+00:00",
    metadata: dict | None = None,
) -> MemoryRecord:
    return MemoryRecord(
        record_id=record_id,
        tenant_id=tenant_id,
        agent_id=agent_id,
        client_id=client_id,
        text=text,
        category=category,
        canonical_key=canonical_key,
        observation_at=observation_at,
        effective_at=effective_at,
        expires_at=expires_at,
        confidence=confidence,
        certainty=certainty,
        consent_scope=consent_scope,
        history=history,
        source_links=source_links,
        deleted=deleted,
        suppressed=suppressed,
        reworded_from=reworded_from,
        conflict_group=conflict_group,
        metadata=dict(metadata or {}),
        updated_at=updated_at,
    )


def _deterministic_embed(rec: MemoryRecord) -> list[float]:
    t = rec.text.lower()
    return [
        1.0 if "chennai" in t else 0.0,
        1.0 if "allergic" in t or "peanut" in t else 0.0,
        1.0 if "tamil" in t else 0.0,
        1.0 if "budget" in t or "rupees" in t else 0.0,
        0.1,
    ]


def _seed_store(store: EngineNamespaceStore, ns: str, records: Sequence[MemoryRecord]) -> None:
    for r in records:
        store.put_record(ns, r)


# ---------------------------------------------------------------------------
# 1. Planner (dry-run, zero mutations, blocking unsupported paths)
# ---------------------------------------------------------------------------

def test_dry_run_planner_causes_zero_mutations_and_reports_details():
    cfg_store = AgentConfigStore()
    policy = _policy()
    cfg_store.put_policy(policy, ADMIN)
    cfg = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    before_audit_count = len(cfg_store.list_audit_events("tenant-a", ADMIN))

    records = [
        _rec("r1", "Lives in Chennai", canonical_key="city"),
        _rec("r2", "Lives in Madurai", canonical_key="city", reworded_from="stays madurai"),
        _rec("r3", "Prefers Tamil replies", source_links=()),
        _rec("r4", "Old deleted phone number", deleted=True),
        _rec("r5", "Suppressed internal note", suppressed=True),
        _rec("r6", "Expired coupon preference", expires_at=PAST),
        _rec("r8", "Wrong tenant fact", tenant_id="tenant-b"),
        _rec("r9", "Sibling agent fact", agent_id="agent-2"),
        _rec("r10", "Valid future memory", expires_at=FUTURE, category="procedural"),
        _rec("r11", "Tombstoned fact"),
    ]
    snapshot_before = copy.deepcopy([r.to_dict() for r in records])

    plan = plan_migration(
        MigrationPlanRequest(
            migration_id="mig-001",
            tenant_id="tenant-a",
            agent_id="agent-1",
            source_engine="card",
            target_engine="mem0_oss",
            embedding_route="google_byok",
            memory_lab_visible=True,
            now_iso=NOW,
        ),
        records,
        tombstone_ids={"r11"},
        config_store=cfg_store,
    )

    assert plan.mutated is False
    assert plan.supported is True
    assert plan.blocked is False
    assert plan.target_namespace == "migration_mig-001_agent-1"
    assert plan.eligible_record_ids == ("r1", "r2", "r3", "r10")
    assert plan.eligible_count == 4
    excluded_map = {e["record_id"]: e["reason"] for e in plan.excluded_records}
    assert excluded_map == {
        "r4": "deleted",
        "r5": "suppressed",
        "r6": "expired",
        "r8": "wrong_tenant",
        "r9": "wrong_agent",
        "r11": "deleted_tombstone",
    }
    assert len(plan.unresolved_conflicts) == 1
    assert plan.unresolved_conflicts[0].record_ids == ("r1", "r2")
    assert plan.expected_paid_operations["embedding_calls"] == 4
    assert plan.expected_paid_operations["requires_paid_import_approval"] is True
    assert plan.expected_paid_operations["transcript_reextraction_used"] is False
    assert plan.expected_paid_operations["embedding_model"] == cat.FIXED_EMBEDDING_MODEL
    assert plan.expected_paid_operations["embedding_dims"] == cat.FIXED_EMBEDDING_DIMS

    diff_kinds = {d.kind for d in plan.irrecoverable_differences}
    assert "reworded_memory" in diff_kinds
    assert "missing_source_link" in diff_kinds
    assert "legacy_card_schema_conversion" in diff_kinds
    assert "memory_lab_visibility_not_retrieval_proof" in diff_kinds

    # Never assumes Memory Lab visibility proves retrieval works.
    assert plan.retrieval_verified is False
    assert "Memory Lab" in plan.retrieval_verification_note

    # Zero mutations verified.
    assert [r.to_dict() for r in records] == snapshot_before
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-1") == cfg
    assert len(cfg_store.list_audit_events("tenant-a", ADMIN)) == before_audit_count
    cfg_store.close()


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        ("card", "mem0_oss"),
    ],
)
def test_planner_supports_all_phase5_paths(src: str, dst: str):
    plan = plan_migration(
        MigrationPlanRequest(
            migration_id=f"m-{src}-{dst}",
            tenant_id="tenant-a",
            agent_id="agent-1",
            source_engine=src,
            target_engine=dst,
            embedding_route="google_byok",
            now_iso=NOW,
        ),
        [_rec("r1", "Fact one")],
    )
    assert plan.supported is True
    assert plan.blocked is False
    assert plan.block_reasons == ()


@pytest.mark.parametrize(
    ("src", "dst"),
    [("card", "ninai"), ("card_v2", "mem0_oss"), ("mem0_oss", "ninai"), ("ninai", "mem0_oss")],
)
def test_planner_blocks_retired_engines(src: str, dst: str):
    plan = plan_migration(
        MigrationPlanRequest(
            migration_id=f"m-{src}-{dst}", tenant_id="tenant-a", agent_id="agent-1",
            source_engine=src, target_engine=dst, embedding_route="google_byok", now_iso=NOW,
        ),
        [_rec("r1", "Fact one")],
    )
    assert plan.blocked is True


def test_planner_blocks_unsupported_paths():
    recs = [_rec("r1", "Fact")]

    # Legacy 'mem0' token rejected on both source and target.
    p_mem0_src = plan_migration(
        MigrationPlanRequest(
            migration_id="b1", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="mem0", target_engine="mem0_oss", embedding_route="google_byok", now_iso=NOW,
        ),
        recs,
    )
    assert p_mem0_src.blocked is True
    assert "legacy_engine_token_rejected:source:mem0" in p_mem0_src.block_reasons

    p_mem0_dst = plan_migration(
        MigrationPlanRequest(
            migration_id="b2", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="card", target_engine="mem0", embedding_route="google_byok", now_iso=NOW,
        ),
        recs,
    )
    assert p_mem0_dst.blocked is True
    assert "legacy_engine_token_rejected:target:mem0" in p_mem0_dst.block_reasons

    # Cross-tenant target blocked.
    p_xt = plan_migration(
        MigrationPlanRequest(
            migration_id="b3", tenant_id="tenant-a", agent_id="agent-1",
            target_tenant_id="tenant-b",
            source_engine="card", target_engine="mem0_oss", embedding_route="google_byok", now_iso=NOW,
        ),
        recs,
    )
    assert p_xt.blocked is True
    assert any("cross_tenant_target_blocked" in r for r in p_xt.block_reasons)

    # Missing embedding route blocked.
    p_no_emb = plan_migration(
        MigrationPlanRequest(
            migration_id="b4", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="card", target_engine="mem0_oss", embedding_route=None, now_iso=NOW,
        ),
        recs,
    )
    assert p_no_emb.blocked is True
    assert "missing_embedding_route" in p_no_emb.block_reasons

    # Downgrade without policy approval blocked.
    p_down = plan_migration(
        MigrationPlanRequest(
            migration_id="b5", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="mem0_oss", target_engine="card", embedding_route="google_byok", now_iso=NOW,
        ),
        recs,
    )
    assert p_down.blocked is True
    assert any("downgrade_without_policy_approval" in r for r in p_down.block_reasons)

    # Policy disallowing target engine blocked.
    p_pol = plan_migration(
        MigrationPlanRequest(
            migration_id="b6", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="card", target_engine="mem0_oss",
            policy=_policy(allowed_engines=()),
            embedding_route="google_byok", now_iso=NOW,
        ),
        recs,
    )
    assert p_pol.blocked is True
    assert "target_engine_not_allowed_by_policy:mem0_oss" in p_pol.block_reasons

# ---------------------------------------------------------------------------
# 2. Copier (approval gate, checkpoint resume, partial failure, deltas)
# ---------------------------------------------------------------------------

def test_copier_blocks_unapproved_paid_import_and_transcript_reextraction():
    store = EngineNamespaceStore()
    src_ns = "legacy_card_a1"
    recs = [_rec("r1", "Lives in Chennai"), _rec("r2", "Prefers Tamil")]
    _seed_store(store, src_ns, recs)
    plan = plan_migration(
        MigrationPlanRequest(
            migration_id="mig-gate", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="card", target_engine="mem0_oss", embedding_route="google_byok", now_iso=NOW,
        ),
        recs,
    )
    called = []

    with pytest.raises(PaidImportApprovalRequiredError):
        copy_snapshot(
            plan,
            store,
            source_namespace=src_ns,
            paid_import_approved=False,
            embedder=lambda r: (called.append(r.record_id), _deterministic_embed(r))[1],
            at_iso=NOW,
        )
    assert called == []
    assert store.list_records(plan.target_namespace, "tenant-a", "agent-1") == []

    with pytest.raises(TranscriptReextractionBlockedError):
        copy_snapshot(
            plan,
            store,
            source_namespace=src_ns,
            paid_import_approved=True,
            transcript_reextraction=True,
            allow_transcript_reextraction=False,
            embedder=_deterministic_embed,
            at_iso=NOW,
        )
    store.close()


def test_copier_checkpoint_resume_and_metadata_preservation():
    store = EngineNamespaceStore()
    src_ns = "legacy_card_a1"
    recs = [
        _rec(
            "r1", "Lives in Chennai",
            observation_at="2026-09-01T10:00:00+00:00",
            effective_at="2026-09-02T10:00:00+00:00",
            confidence=0.88,
            certainty="confirmed",
            consent_scope="explicit_crm",
            history=({"text": "Lived in Trichy", "replaced_at": "2026-09-01T10:00:00+00:00"},),
            source_links=("msg-10", "msg-11"),
        ),
        _rec("r2", "Prefers Tamil replies"),
        _rec("r3", "Budget is 5000 rupees"),
        _rec("r4", "Deleted record", deleted=True),
        _rec("r5", "Suppressed record", suppressed=True),
        _rec("r6", "Expired record", expires_at=PAST),
    ]
    _seed_store(store, src_ns, recs)
    plan = plan_migration(
        MigrationPlanRequest(
            migration_id="mig-resume", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="card", target_engine="mem0_oss", embedding_route="google_byok", now_iso=NOW,
        ),
        recs,
    )
    embed_calls: list[str] = []

    def tracking_embed(r: MemoryRecord) -> list[float]:
        embed_calls.append(r.record_id)
        return _deterministic_embed(r)

    # Interrupt after 2 records.
    res1 = copy_snapshot(
        plan,
        store,
        source_namespace=src_ns,
        paid_import_approved=True,
        embedder=tracking_embed,
        interrupt_after=2,
        at_iso=NOW,
    )
    assert res1.status == "interrupted"
    assert res1.copied_now == ("r1", "r2")
    assert embed_calls == ["r1", "r2"]

    # Resume finishes remaining record without re-embedding r1 or r2!
    res2 = copy_snapshot(
        plan,
        store,
        source_namespace=src_ns,
        paid_import_approved=True,
        embedder=tracking_embed,
        at_iso=NOW,
    )
    assert res2.status == "completed"
    assert res2.copied_now == ("r3",)
    assert res2.skipped_already_copied == ("r1", "r2")
    assert embed_calls == ["r1", "r2", "r3"]

    # Verify excluded records were never copied and metadata carried over faithfully.
    dst_recs = {r.record_id: r for r in store.list_records(plan.target_namespace, "tenant-a", "agent-1", include_excluded=True)}
    assert set(dst_recs) == {"r1", "r2", "r3"}
    r1 = dst_recs["r1"]
    assert r1.observation_at == "2026-09-01T10:00:00+00:00"
    assert r1.effective_at == "2026-09-02T10:00:00+00:00"
    assert r1.confidence == pytest.approx(0.88)
    assert r1.certainty == "confirmed"
    assert r1.consent_scope == "explicit_crm"
    assert len(r1.history) == 1
    assert r1.source_links == ("msg-10", "msg-11")
    assert r1.metadata["migrated_from_engine"] == "card"
    assert r1.metadata["migration_id"] == "mig-resume"
    store.close()


def test_copier_partial_embedding_failure_leaves_source_intact_and_recovers():
    store = EngineNamespaceStore()
    src_ns = "legacy_card_v2_a1"
    recs = [
        _rec("r1", "Lives in Chennai"),
        _rec("r2", "Allergic to peanuts"),
        _rec("r3", "Prefers Tamil"),
    ]
    _seed_store(store, src_ns, recs)
    plan = plan_migration(
        MigrationPlanRequest(
            migration_id="mig-fail", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="card", target_engine="mem0_oss", embedding_route="google_byok", now_iso=NOW,
        ),
        recs,
    )

    def flaky_embed(r: MemoryRecord) -> list[float]:
        if r.record_id == "r2":
            raise RuntimeError("transient embedding timeout")
        return _deterministic_embed(r)

    res1 = copy_snapshot(
        plan,
        store,
        source_namespace=src_ns,
        paid_import_approved=True,
        embedder=flaky_embed,
        at_iso=NOW,
    )
    assert res1.status == "partial_failure"
    assert res1.copied_now == ("r1", "r3")
    assert "r2" in res1.failed
    # Source completely intact and serving!
    assert len(store.list_records(src_ns, "tenant-a", "agent-1")) == 3

    # Retry only embeds r2.
    retry_calls: list[str] = []
    res2 = copy_snapshot(
        plan,
        store,
        source_namespace=src_ns,
        paid_import_approved=True,
        embedder=lambda r: (retry_calls.append(r.record_id), _deterministic_embed(r))[1],
        at_iso=NOW,
    )
    assert res2.status == "completed"
    assert res2.copied_now == ("r2",)
    assert retry_calls == ["r2"]
    assert res2.failed == {}
    assert len(store.list_records(plan.target_namespace, "tenant-a", "agent-1")) == 3
    store.close()


def test_copier_delta_reconciliation_and_no_deletion_resurrection():
    store = EngineNamespaceStore()
    src_ns = "legacy_card_a1"
    initial = [
        _rec("r1", "Lives in Chennai", updated_at="2026-12-20T10:00:00+00:00"),
        _rec("r2", "Phone number 9876543210", updated_at="2026-12-20T10:00:00+00:00"),
        _rec("r3", "Prefers WhatsApp morning alerts", updated_at="2026-12-20T10:00:00+00:00"),
    ]
    _seed_store(store, src_ns, initial)
    plan = plan_migration(
        MigrationPlanRequest(
            migration_id="mig-delta", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="card", target_engine="mem0_oss", embedding_route="google_byok", now_iso=NOW,
        ),
        initial,
    )
    copy_snapshot(plan, store, source_namespace=src_ns, paid_import_approved=True, embedder=_deterministic_embed, at_iso=NOW)

    # Deltas arrive while source keeps serving!
    store.record_delta(
        src_ns, tenant_id="tenant-a", agent_id="agent-1", client_id="client-1",
        event_type="correction", record_id="r1",
        record=_rec("r1", "Lives in Coimbatore", updated_at="2026-12-23T12:05:00+00:00"),
        reason="user moved",
        created_at="2026-12-23T12:05:00+00:00",
    )
    store.record_delta(
        src_ns, tenant_id="tenant-a", agent_id="agent-1", client_id="client-1",
        event_type="upsert", record_id="r4",
        record=_rec("r4", "Allergic to peanuts", updated_at="2026-12-23T12:06:00+00:00"),
        created_at="2026-12-23T12:06:00+00:00",
    )
    store.record_delta(
        src_ns, tenant_id="tenant-a", agent_id="agent-1", client_id="client-1",
        event_type="delete", record_id="r2", reason="gdpr_erasure",
        created_at="2026-12-23T12:07:00+00:00",
    )
    store.record_delta(
        src_ns, tenant_id="tenant-a", agent_id="agent-1", client_id="client-1",
        event_type="suppress", record_id="r3", reason="user_hide",
        created_at="2026-12-23T12:08:00+00:00",
    )
    # Stale upsert trying to resurrect deleted r2!
    store.record_delta(
        src_ns, tenant_id="tenant-a", agent_id="agent-1", client_id="client-1",
        event_type="upsert", record_id="r2",
        record=_rec("r2", "Phone number 9876543210", updated_at="2026-12-23T12:09:00+00:00"),
        created_at="2026-12-23T12:09:00+00:00",
        apply_to_source=False,
    )

    dres = reconcile_deltas(
        plan, store, source_namespace=src_ns, paid_import_approved=True, embedder=_deterministic_embed
    )
    assert dres.upserted_ids == ("r4",)
    assert dres.corrected_ids == ("r1",)
    assert dres.deleted_ids == ("r2",)
    assert dres.suppressed_ids == ("r3",)
    assert dres.blocked_resurrection_ids == ("r2",)

    dst_r1 = store.get_record(plan.target_namespace, "tenant-a", "agent-1", "r1")
    assert dst_r1 is not None and dst_r1.text == "Lives in Coimbatore"
    assert any(h["text"] == "Lives in Chennai" for h in dst_r1.history)
    assert store.get_record(plan.target_namespace, "tenant-a", "agent-1", "r2") is None
    assert store.has_tombstone(plan.target_namespace, "tenant-a", "agent-1", "r2") is True
    assert store.get_record(plan.target_namespace, "tenant-a", "agent-1", "r4") is not None
    # r3 suppressed -> excluded from active list.
    active_ids = {r.record_id for r in store.list_records(plan.target_namespace, "tenant-a", "agent-1")}
    assert active_ids == {"r1", "r4"}
    store.close()


# ---------------------------------------------------------------------------
# 3. Verifier (meaning > counts, isolation, post-restart reload)
# ---------------------------------------------------------------------------

def test_verifier_passes_with_post_restart_persistence(tmp_path: Path):
    db_file = tmp_path / "migration_store.db"
    store = EngineNamespaceStore(db_file)
    src_ns = "legacy_card_a1"
    recs = [
        _rec("r1", "Lives in Chennai", client_id="c1", canonical_key="city"),
        _rec("r2", "Allergic to peanuts", client_id="c2", canonical_key="allergy"),
        _rec("r3", "Deleted secret", client_id="c1", deleted=True),
    ]
    _seed_store(store, src_ns, recs)
    plan = plan_migration(
        MigrationPlanRequest(
            migration_id="mig-ok", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="card", target_engine="mem0_oss", embedding_route="google_byok", now_iso=NOW,
        ),
        recs,
    )
    copy_snapshot(plan, store, source_namespace=src_ns, paid_import_approved=True, embedder=_deterministic_embed, at_iso=NOW)

    probes = [
        RetrievalProbe("p1", "c1", "where does client live Chennai", ("r1",), forbidden_record_ids=("r2", "r3")),
        RetrievalProbe("p2", "c2", "allergic peanuts", ("r2",), forbidden_record_ids=("r1", "r3")),
    ]
    report = verify_migration(
        migration_id="mig-ok",
        tenant_id="tenant-a",
        agent_id="agent-1",
        source_namespace=src_ns,
        target_namespace=plan.target_namespace,
        store=store,
        probes=probes,
        require_restart_check=True,
        at_iso=NOW,
    )
    assert report.passed is True
    assert report.counts_match is True
    assert report.meaning_checks_passed is True
    assert report.restart_verified is True
    assert report.failure_reasons == ()
    store.close()


def test_verifier_fails_when_counts_match_but_meaning_or_facts_wrong():
    store = EngineNamespaceStore()
    src_ns = "src"
    dst_ns = build_target_namespace("mig-bad", "agent-1")
    _seed_store(store, src_ns, [
        _rec("r1", "Client is allergic to peanuts", client_id="c1", canonical_key="allergy"),
        _rec("r2", "Lives in Chennai", client_id="c1", canonical_key="city"),
    ])
    # Same count (2 vs 2) — but r1 flips meaning (negation!) and r2 is missing/replaced by phantom!
    _seed_store(store, dst_ns, [
        _rec("r1", "Client is not allergic to peanuts", client_id="c1", canonical_key="allergy"),
        _rec("r_phantom", "Lives in Mumbai", client_id="c1", canonical_key="other"),
    ])
    report = verify_migration(
        migration_id="mig-bad",
        tenant_id="tenant-a",
        agent_id="agent-1",
        source_namespace=src_ns,
        target_namespace=dst_ns,
        store=store,
        probes=[RetrievalProbe("p1", "c1", "Chennai", ("r2",))],
        require_restart_check=False,
        at_iso=NOW,
    )
    assert report.counts_match is True
    assert report.passed is False
    assert report.meaning_checks_passed is False
    assert report.missing_record_ids == ("r2",)
    assert report.extra_record_ids == ("r_phantom",)
    assert any(m["record_id"] == "r1" for m in report.meaning_mismatches)
    assert any("missing_facts" in r for r in report.failure_reasons)
    assert any("meaning_mismatch" in r for r in report.failure_reasons)
    store.close()


def test_verifier_fails_without_probes_and_catches_cross_client_leak_and_resurrection():
    store = EngineNamespaceStore()
    src_ns = "src"
    dst_ns = build_target_namespace("mig-leak", "agent-1")
    _seed_store(store, src_ns, [
        _rec("r1", "Alice lives in Chennai", client_id="alice"),
        _rec("r2", "Bob allergic to peanuts", client_id="bob"),
    ])
    store.delete_record(src_ns, "tenant-a", "agent-1", "r_del", reason="erasure")

    # Resurrect r_del in target + copy r2 under alice's client_id (cross-client corruption!).
    _seed_store(store, dst_ns, [
        _rec("r1", "Alice lives in Chennai", client_id="alice"),
        _rec("r2", "Bob allergic to peanuts", client_id="alice"),  # leaked to alice!
        _rec("r_del", "Erased secret", client_id="alice"),
    ])

    report = verify_migration(
        migration_id="mig-leak",
        tenant_id="tenant-a",
        agent_id="agent-1",
        source_namespace=src_ns,
        target_namespace=dst_ns,
        store=store,
        probes=[],  # counts alone must fail!
        require_retrieval_probes=True,
        require_restart_check=True,
        at_iso=NOW,
    )
    assert report.passed is False
    assert "missing_retrieval_probes" in report.failure_reasons
    assert "restart_verification_unavailable" in report.failure_reasons
    assert report.resurrected_deleted_ids == ("r_del",)
    assert any("client_id" in d for m in report.metadata_mismatches for d in m["diffs"])
    store.close()


def test_verifier_catches_search_level_cross_client_leak(monkeypatch):
    store = EngineNamespaceStore()
    src_ns = "src"
    dst_ns = build_target_namespace("mig-sleak", "agent-1")
    r1 = _rec("r1", "Alice salary note", client_id="alice")
    r2 = _rec("r2", "Bob medical note", client_id="bob")
    _seed_store(store, src_ns, [r1, r2])
    _seed_store(store, dst_ns, [r1, r2])

    orig_search = store.search

    def leaky_search(ns, tid, aid, cid, q, **kw):
        res = orig_search(ns, tid, aid, cid, q, **kw)
        if cid == "alice" and "medical" in q.lower():
            return res + [r2]  # simulate engine isolation bug!
        return res

    monkeypatch.setattr(store, "search", leaky_search)
    report = verify_migration(
        migration_id="mig-sleak",
        tenant_id="tenant-a",
        agent_id="agent-1",
        source_namespace=src_ns,
        target_namespace=dst_ns,
        store=store,
        probes=[RetrievalProbe("p1", "alice", "salary", ("r1",))],
        require_restart_check=False,
        at_iso=NOW,
    )
    assert report.passed is False
    assert len(report.cross_client_leaks) >= 1
    assert any("cross_client_isolation_leak" in r for r in report.failure_reasons)
    store.close()


def test_verifier_catches_duplicates_and_post_restart_loss():
    store = EngineNamespaceStore()
    empty_reloaded = EngineNamespaceStore()
    src_ns = "src"
    dst_ns = build_target_namespace("mig-dup", "agent-1")
    _seed_store(store, src_ns, [
        _rec("r1", "Lives in Chennai", client_id="c1", canonical_key="city"),
    ])
    _seed_store(store, dst_ns, [
        _rec("r1", "Lives in Chennai", client_id="c1", canonical_key="city"),
        _rec("r1_dup", "Lives in Chennai", client_id="c1", canonical_key="city"),
    ])
    report = verify_migration(
        migration_id="mig-dup",
        tenant_id="tenant-a",
        agent_id="agent-1",
        source_namespace=src_ns,
        target_namespace=dst_ns,
        store=store,
        probes=[RetrievalProbe("p1", "c1", "Chennai", ("r1",))],
        store_reloader=lambda: empty_reloaded,
        at_iso=NOW,
    )
    assert report.passed is False
    assert any("canonical_key:c1:city" in d for d in report.duplicate_keys)
    assert report.restart_verified is False
    assert "post_restart_verification_failed" in report.failure_reasons
    store.close()
    empty_reloaded.close()


# ---------------------------------------------------------------------------
# 4. Cutover (approval, atomic single-agent switch, fencing, sibling intact)
# ---------------------------------------------------------------------------

def _allow_legacy_card(cfg_store: AgentConfigStore, tenant_id: str) -> None:
    """put_policy only accepts engines offered to new agents, so a saved policy that still permits the
    legacy card engine (the migration source and rollback target) is written straight to the row."""
    row = cfg_store._conn.execute("SELECT payload FROM tenant_ai_policies WHERE tenant_id = ?", (tenant_id,)).fetchone()
    payload = json.loads(row[0])
    payload["allowed_engines"] = ["mem0_oss", "card"]
    with cfg_store._conn:
        cfg_store._conn.execute("UPDATE tenant_ai_policies SET payload = ? WHERE tenant_id = ?",
                                (json.dumps(payload), tenant_id))


def _full_verified_migration(tmp_path: Path, *, pg_target=None):
    store = EngineNamespaceStore(pg_target or tmp_path / "engine.db")
    cfg_store = AgentConfigStore(pg_target or tmp_path / "cfg.db")
    cfg_store.put_policy(_policy(), ADMIN)
    cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    cfg_store.create_agent_config("tenant-a", "agent-2", OWNER_A, overrides=PICKS)

    # agent-1 starts on the legacy card engine (the only supported migration source).
    _allow_legacy_card(cfg_store, "tenant-a")
    cfg_store.update_agent_config("tenant-a", "agent-1", {"engine": "card"}, ADMIN, expected_version=1,
                                  allow_engine_switch=True)

    controller = CutoverController(pg_target or tmp_path / "routing.db")
    src_ns_1 = "src_mem0_a1"
    src_ns_2 = "src_mem0_a2"
    controller.register_agent(tenant_id="tenant-a", agent_id="agent-1", engine="card", namespace=src_ns_1)
    controller.register_agent(tenant_id="tenant-a", agent_id="agent-2", engine="mem0_oss", namespace=src_ns_2)

    a1_recs = [
        _rec("r1", "Lives in Chennai", client_id="c1", canonical_key="city"),
        _rec("r2", "Prefers Tamil replies", client_id="c1", canonical_key="lang"),
        _rec("r_pre_del", "Deleted before cutover", client_id="c1"),
    ]
    _seed_store(store, src_ns_1, a1_recs)
    store.delete_record(src_ns_1, "tenant-a", "agent-1", "r_pre_del", reason="pre_cutover_erasure")

    # Sibling agent data stays on original namespace.
    _seed_store(store, src_ns_2, [_rec("s1", "Sibling fact", agent_id="agent-2")])

    plan = plan_migration(
        MigrationPlanRequest(
            migration_id="mig-cut-1", tenant_id="tenant-a", agent_id="agent-1",
            source_engine="card", target_engine="mem0_oss", embedding_route="google_byok", now_iso=NOW,
        ),
        store.list_records(src_ns_1, "tenant-a", "agent-1", include_excluded=True),
        tombstone_ids=set(store.list_tombstones(src_ns_1, "tenant-a", "agent-1")),
        config_store=cfg_store,
    )
    copy_snapshot(plan, store, source_namespace=src_ns_1, paid_import_approved=True, embedder=_deterministic_embed, at_iso=NOW)
    report = verify_migration(
        migration_id="mig-cut-1",
        tenant_id="tenant-a",
        agent_id="agent-1",
        source_namespace=src_ns_1,
        target_namespace=plan.target_namespace,
        store=store,
        probes=[
            RetrievalProbe("p1", "c1", "Chennai", ("r1",), forbidden_record_ids=("r_pre_del",)),
            RetrievalProbe("p2", "c1", "Tamil", ("r2",)),
        ],
        at_iso=NOW,
    )
    assert report.passed is True
    return store, cfg_store, controller, plan, report, src_ns_1, src_ns_2


def test_cutover_rejected_approval_and_permissions_leave_source_intact(tmp_path: Path):
    store, cfg_store, controller, plan, report, src_ns_1, src_ns_2 = _full_verified_migration(tmp_path)

    # Member and cross-tenant owner denied.
    approval_ok = CutoverApproval("mig-cut-1", "tenant-a", "agent-1", True, "admin-1", "system_admin")
    with pytest.raises(PermissionDeniedError):
        controller.execute_cutover(
            tenant_id="tenant-a", agent_id="agent-1", target_engine="mem0_oss",
            report=report, approval=approval_ok, actor=MEMBER_A, config_store=cfg_store,
        )
    with pytest.raises(PermissionDeniedError):
        controller.execute_cutover(
            tenant_id="tenant-a", agent_id="agent-1", target_engine="mem0_oss",
            report=report, approval=approval_ok, actor=OWNER_B, config_store=cfg_store,
        )

    # Rejected approval leaves source completely intact.
    rejected = CutoverApproval("mig-cut-1", "tenant-a", "agent-1", False, "owner-a", "tenant_owner", notes="wait")
    with pytest.raises(CutoverBlockedError, match="rejected"):
        controller.execute_cutover(
            tenant_id="tenant-a", agent_id="agent-1", target_engine="mem0_oss",
            report=report, approval=rejected, actor=OWNER_A, config_store=cfg_store,
        )

    state = controller.get_state("tenant-a", "agent-1")
    assert state.active_engine == "card"
    assert state.active_namespace == src_ns_1
    assert state.fencing_epoch == 1
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-1").engine == "card"
    assert controller.get_state("tenant-a", "agent-2").active_namespace == src_ns_2
    store.close()
    cfg_store.close()
    controller.close()


def test_cutover_atomic_single_agent_switch_and_stale_job_fencing(tmp_path: Path):
    store, cfg_store, controller, plan, report, src_ns_1, src_ns_2 = _full_verified_migration(tmp_path)
    pre_cutover_job = FencedJob("job-old-1", "tenant-a", "agent-1", epoch=1, target_namespace=src_ns_1, kind="write")
    sibling_job = FencedJob("job-sib-1", "tenant-a", "agent-2", epoch=1, target_namespace=src_ns_2, kind="write")

    # Before cutover, pre-cutover job is valid.
    controller.assert_job_fenced(pre_cutover_job)

    res = controller.execute_cutover(
        tenant_id="tenant-a",
        agent_id="agent-1",
        target_engine="mem0_oss",
        report=report,
        approval=CutoverApproval("mig-cut-1", "tenant-a", "agent-1", True, "admin-1", "system_admin"),
        actor=ADMIN,
        rollback_window_hours=24,
        config_store=cfg_store,
        cutover_at=NOW,
    )
    assert res.applied is True
    assert res.fencing_epoch == 2
    st1 = controller.get_state("tenant-a", "agent-1")
    # All 4 surfaces switched together!
    assert st1.reads_namespace == plan.target_namespace
    assert st1.writes_namespace == plan.target_namespace
    assert st1.workers_namespace == plan.target_namespace
    assert st1.manual_actions_namespace == plan.target_namespace
    assert st1.active_engine == "mem0_oss"
    assert st1.previous_engine == "card"
    assert st1.previous_namespace == src_ns_1
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-1").engine == "mem0_oss"

    # Stale pre-cutover job MUST be rejected (zero dual active writers!).
    with pytest.raises(StaleEpochError):
        controller.assert_job_fenced(pre_cutover_job)
    with pytest.raises(StaleEpochError):
        controller.assert_writer_epoch("tenant-a", "agent-1", epoch=1, namespace=src_ns_1)

    # New epoch job targeting new namespace passes.
    controller.assert_job_fenced(
        FencedJob("job-new-1", "tenant-a", "agent-1", epoch=2, target_namespace=plan.target_namespace, kind="worker")
    )

    # Sibling agent remains 100% untouched!
    st2 = controller.get_state("tenant-a", "agent-2")
    assert st2.active_engine == "mem0_oss"
    assert st2.active_namespace == src_ns_2
    assert st2.fencing_epoch == 1
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-2").engine == "mem0_oss"
    controller.assert_job_fenced(sibling_job)

    store.close()
    cfg_store.close()
    controller.close()


# ---------------------------------------------------------------------------
# 5. Rollback (preserves post-cutover changes, never resurrects) & Purge
# ---------------------------------------------------------------------------

def test_rollback_preserves_post_cutover_facts_corrections_erasures_and_never_resurrects(tmp_path: Path):
    store, cfg_store, controller, plan, report, src_ns_1, src_ns_2 = _full_verified_migration(tmp_path)
    controller.execute_cutover(
        tenant_id="tenant-a",
        agent_id="agent-1",
        target_engine="mem0_oss",
        report=report,
        approval=CutoverApproval("mig-cut-1", "tenant-a", "agent-1", True, "admin-1", "system_admin"),
        actor=ADMIN,
        rollback_window_hours=24,
        config_store=cfg_store,
        cutover_at=NOW,
    )
    active_ns = plan.target_namespace

    # Post-cutover mutations on the new engine:
    # 1. New fact created after cutover.
    store.put_record(
        active_ns,
        _rec("r_new", "Allergic to shellfish", client_id="c1", updated_at="2026-12-23T13:00:00+00:00"),
    )
    # 2. Correction to existing fact after cutover.
    store.put_record(
        active_ns,
        _rec(
            "r1",
            "Lives in Bengaluru",
            client_id="c1",
            canonical_key="city",
            history=({"text": "Lives in Chennai", "replaced_at": "2026-12-23T13:10:00+00:00"},),
            updated_at="2026-12-23T13:10:00+00:00",
        ),
    )
    # 3. Erasure of r2 after cutover.
    store.delete_record(active_ns, "tenant-a", "agent-1", "r2", reason="post_cutover_gdpr", deleted_at="2026-12-23T13:20:00+00:00")
    # 4. Also simulate a stale row still sitting in old snapshot for r_pre_del to prove it is never resurrected.
    store.put_record(src_ns_1, _rec("r_pre_del", "Stale ghost", client_id="c1"), allow_resurrect=True)
    # Re-ensure tombstone exists on active namespace too (pre-cutover erasure).
    store.delete_record(active_ns, "tenant-a", "agent-1", "r_pre_del", reason="pre_cutover_erasure")

    # Non-mutating rehearsal first.
    rb_plan = rehearse_rollback(
        tenant_id="tenant-a",
        agent_id="agent-1",
        store=store,
        controller=controller,
        now="2026-12-23T14:00:00+00:00",
    )
    assert rb_plan.mutated is False
    assert rb_plan.can_rollback is True
    assert rb_plan.new_fact_ids == ("r_new",)
    assert rb_plan.corrected_ids == ("r1",)
    assert "r2" in rb_plan.erasure_ids
    assert "r_pre_del" in rb_plan.erasure_ids
    assert "r_pre_del" in rb_plan.resurrection_blocked_ids
    assert "r2" in rb_plan.resurrection_blocked_ids

    # Unapproved rollback refused.
    with pytest.raises(RollbackBlockedError):
        execute_rollback(
            tenant_id="tenant-a", agent_id="agent-1", store=store, controller=controller,
            actor=ADMIN, approved=False, config_store=cfg_store, now="2026-12-23T14:00:00+00:00",
        )

    # Execute approved rollback inside window.
    rb_res = execute_rollback(
        tenant_id="tenant-a",
        agent_id="agent-1",
        store=store,
        controller=controller,
        actor=ADMIN,
        approved=True,
        config_store=cfg_store,
        now="2026-12-23T14:00:00+00:00",
    )
    assert rb_res.rolled_back is True
    assert rb_res.active_engine == "card"
    assert rb_res.active_namespace == src_ns_1
    assert rb_res.fencing_epoch == 3
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-1").engine == "card"

    # Verify old-engine jobs from the rolled-back epoch 2 are fenced out!
    with pytest.raises(StaleEpochError):
        controller.assert_writer_epoch("tenant-a", "agent-1", epoch=2, namespace=active_ns)

    # Verify data integrity after rollback:
    assert store.get_record(src_ns_1, "tenant-a", "agent-1", "r_new").text == "Allergic to shellfish"
    assert store.get_record(src_ns_1, "tenant-a", "agent-1", "r1").text == "Lives in Bengaluru"
    assert store.get_record(src_ns_1, "tenant-a", "agent-1", "r2") is None
    assert store.has_tombstone(src_ns_1, "tenant-a", "agent-1", "r2") is True
    assert store.get_record(src_ns_1, "tenant-a", "agent-1", "r_pre_del") is None
    assert store.has_tombstone(src_ns_1, "tenant-a", "agent-1", "r_pre_del") is True

    # Sibling agent unaffected throughout.
    assert controller.get_state("tenant-a", "agent-2").active_namespace == src_ns_2
    assert controller.get_state("tenant-a", "agent-2").fencing_epoch == 1
    store.close()
    cfg_store.close()
    controller.close()


def test_rollback_window_and_authorized_post_window_purge(tmp_path: Path):
    store, cfg_store, controller, plan, report, src_ns_1, _ = _full_verified_migration(tmp_path)
    controller.execute_cutover(
        tenant_id="tenant-a",
        agent_id="agent-1",
        target_engine="mem0_oss",
        report=report,
        approval=CutoverApproval("mig-cut-1", "tenant-a", "agent-1", True, "admin-1", "system_admin"),
        actor=ADMIN,
        rollback_window_hours=24,
        config_store=cfg_store,
        cutover_at="2026-12-23T12:00:00+00:00",
    )

    # Purge denied for non-admin or unauthorized.
    with pytest.raises(PermissionDeniedError):
        purge_old_snapshot(
            tenant_id="tenant-a", agent_id="agent-1", store=store, controller=controller,
            actor=OWNER_A, authorized=True, now="2026-12-25T12:00:00+00:00",
        )
    with pytest.raises(PermissionDeniedError):
        purge_old_snapshot(
            tenant_id="tenant-a", agent_id="agent-1", store=store, controller=controller,
            actor=ADMIN, authorized=False, now="2026-12-25T12:00:00+00:00",
        )

    # Purge refused while rollback window is still active.
    with pytest.raises(RollbackWindowActiveError):
        purge_old_snapshot(
            tenant_id="tenant-a", agent_id="agent-1", store=store, controller=controller,
            actor=ADMIN, authorized=True, now="2026-12-23T18:00:00+00:00",
        )

    # Rollback refused after retention window expired.
    rb_expired = rehearse_rollback(
        tenant_id="tenant-a", agent_id="agent-1", store=store, controller=controller,
        now="2026-12-25T00:00:00+00:00",
    )
    assert rb_expired.can_rollback is False
    assert "rollback_window_expired" in rb_expired.block_reasons
    with pytest.raises(RollbackWindowExpiredError):
        execute_rollback(
            tenant_id="tenant-a", agent_id="agent-1", store=store, controller=controller,
            actor=ADMIN, approved=True, now="2026-12-25T00:00:00+00:00",
        )

    # Authorized admin purge succeeds AFTER rollback window expires.
    pres = purge_old_snapshot(
        tenant_id="tenant-a", agent_id="agent-1", store=store, controller=controller,
        actor=ADMIN, authorized=True, now="2026-12-25T00:00:00+00:00",
    )
    assert pres.purged_namespace == src_ns_1
    assert pres.records_deleted == 2
    assert store.is_purged(src_ns_1) is True
    assert store.list_records(src_ns_1, "tenant-a", "agent-1", include_excluded=True) == []

    # Writing back to purged snapshot is blocked.
    with pytest.raises(SnapshotPurgedError):
        store.put_record(src_ns_1, _rec("x", "Should fail"))

    # Active post-cutover namespace stays completely intact.
    assert len(store.list_records(plan.target_namespace, "tenant-a", "agent-1")) == 2
    store.close()
    cfg_store.close()
    controller.close()


# --- the memory writer is somebody's pick: a switch never chooses one ------------------------------------------

_OLD_WRITERS = {
    "specialised": {"writer_mode": "specialised", "writer_model_id": None, "specialised_writers": {
        "semantic": "deepseek/deepseek-v4.1-flash-1214", "episodic": "openai/gpt-6-luna",
        "procedural": "openai/gpt-6-luna"}},
    "never_picked": {"writer_model_id": None},
    "left_the_list": {"writer_model_id": "anthropic/claude-sonnet-5.5"},
}


def _save_as_an_older_build(cfg_store: AgentConfigStore, values: dict) -> None:
    payload = {**cfg_store.get_agent_config_internal("tenant-a", "agent-1").to_dict(), **values}
    with cfg_store._conn:
        cfg_store._conn.execute("UPDATE agent_configs SET payload = ? WHERE tenant_id = ? AND agent_id = ?",
                                (json.dumps(payload), "tenant-a", "agent-1"))


def _cut_over(controller, cfg_store, report):
    return controller.execute_cutover(
        tenant_id="tenant-a", agent_id="agent-1", target_engine="mem0_oss", report=report,
        approval=CutoverApproval("mig-cut-1", "tenant-a", "agent-1", True, "admin-1", "system_admin"),
        actor=ADMIN, rollback_window_hours=24, config_store=cfg_store, cutover_at=NOW)


@pytest.mark.parametrize("old", _OLD_WRITERS)
def test_cutover_refuses_to_pick_a_writer_and_changes_nothing(tmp_path: Path, old: str):
    _store, cfg_store, controller, _plan, report, src_ns_1, _ = _full_verified_migration(tmp_path)
    _save_as_an_older_build(cfg_store, _OLD_WRITERS[old])
    before = cfg_store.get_agent_config_internal("tenant-a", "agent-1")
    with pytest.raises(CutoverBlockedError, match="memory writer"):
        _cut_over(controller, cfg_store, report)
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-1") == before
    assert controller.pending_intents() == []
    state = controller.get_state("tenant-a", "agent-1")
    assert (state.active_engine, state.active_namespace, state.fencing_epoch) == ("card", src_ns_1, 1)


@pytest.mark.parametrize("old", _OLD_WRITERS)
def test_rollback_to_card_works_whatever_the_writer_and_picks_none(tmp_path: Path, old: str):
    store, cfg_store, controller, _plan, report, _src, _ = _full_verified_migration(tmp_path)
    _cut_over(controller, cfg_store, report)
    _save_as_an_older_build(cfg_store, _OLD_WRITERS[old])
    assert execute_rollback(tenant_id="tenant-a", agent_id="agent-1", store=store, controller=controller, actor=ADMIN,
                            approved=True, config_store=cfg_store, now="2026-12-23T14:00:00+00:00").rolled_back
    cfg = cfg_store.get_agent_config_internal("tenant-a", "agent-1")
    assert (cfg.engine, cfg.writer_mode, cfg.specialised_writers) == ("card", "single", None)
    assert cfg.writer_model_id == _OLD_WRITERS[old]["writer_model_id"]


@pytest.mark.parametrize("old", _OLD_WRITERS)
def test_rollback_to_an_engine_that_needs_a_writer_stops_before_any_fact_moves(tmp_path: Path, old: str):
    store, cfg_store, controller, plan, report, src_ns_1, _ = _full_verified_migration(tmp_path)
    _cut_over(controller, cfg_store, report)
    controller.save_state_internal(
        replace(controller.get_state("tenant-a", "agent-1"), previous_engine="mem0_oss"),
        migration_id="mig-cut-1", actor_id="admin-1", action="test.previous_engine", details={})
    store.put_record(plan.target_namespace, _rec("r_new", "Allergic to shellfish", client_id="c1",
                                                 updated_at="2026-12-23T13:00:00+00:00"))
    _save_as_an_older_build(cfg_store, _OLD_WRITERS[old])
    with pytest.raises(RollbackBlockedError, match="memory writer"):
        execute_rollback(tenant_id="tenant-a", agent_id="agent-1", store=store, controller=controller, actor=ADMIN,
                         approved=True, config_store=cfg_store, now="2026-12-23T14:00:00+00:00")
    assert store.get_record(src_ns_1, "tenant-a", "agent-1", "r_new") is None
    assert controller.get_state("tenant-a", "agent-1").active_engine == "mem0_oss"
