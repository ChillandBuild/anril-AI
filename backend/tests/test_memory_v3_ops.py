"""Offline unit tests for Anril Agents memory_v3 Operations (ops.py & inspector.py).

Zero network calls, zero live provider calls, ₹0 external spend.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.companion.memory_v3.contracts import (
    BudgetLimitError,
    CostSource,
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    Provenance,
    Scope,
    ScopeError,
    Sensitivity,
    StageStatus,
    TraceCollector,
    TraceEvent,
    WriterOp,
    WriterOpType,
)
from app.companion.memory_v3.inspector import inspect_request, main as inspector_main
from app.companion.memory_v3.memory_search import HybridMemorySearch
from app.companion.memory_v3.memory_store import LocalMemoryStore
from app.companion.memory_v3.ops import (
    CallKind,
    CostAlert,
    CostTracker,
    MetricsCollector,
    RolloutConfig,
    RolloutController,
    ShadowRunner,
    capture_queue_snapshot,
    rollout_bucket,
    snapshot_store_state,
)


def _scope(
    tenant: str = "tenant_a",
    user: str = "user_1",
    profile: str = "prof_1",
    agent: str = "agent_1",
    namespace: str = "default",
    conversation_id: str | None = "conv_1",
) -> Scope:
    return Scope(
        tenant_id=tenant,
        user_id=user,
        profile_id=profile,
        agent_id=agent,
        conversation_id=conversation_id,
        namespace=namespace,
    )


def _base_time() -> datetime:
    return datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Default-Off & Rollout Controls
# ---------------------------------------------------------------------------


def test_rollout_defaults_are_all_off() -> None:
    cfg = RolloutConfig()
    assert cfg.enabled is False
    assert cfg.default_engine == "card"
    assert cfg.per_client_engine == {}
    assert cfg.allowlist_tenants == frozenset()
    assert cfg.rollout_pct == 0
    assert cfg.emergency_disabled is False
    assert cfg.shadow_mode is False
    assert cfg.pause_workers is False

    controller = RolloutController()
    assert controller.select_engine(_scope()) == "card"
    assert controller.workers_paused() is False


def test_disabled_feature_returns_legacy_card_even_with_overrides() -> None:
    controller = RolloutController(
        RolloutConfig(
            enabled=False,
            default_engine="v3",
            allowlist_tenants=frozenset({"tenant_a"}),
            per_client_engine={"tenant_a": "v3"},
            rollout_pct=100,
        )
    )
    assert controller.select_engine(_scope("tenant_a", "user_1")) == "card"


def test_rollout_precedence_and_deterministic_sha256_bucket() -> None:
    scope_allow = _scope("tenant_allow", "user_1")
    scope_client = _scope("tenant_client", "user_1")
    scope_pct = _scope("tenant_pct", "user_x")

    # Bucket must be deterministic across repeated calls
    b1 = rollout_bucket("tenant_pct", "user_x")
    b2 = rollout_bucket("tenant_pct", "user_x")
    assert b1 == b2
    assert 0 <= b1 < 100

    cfg = RolloutConfig(
        enabled=True,
        default_engine="card",
        allowlist_tenants=frozenset({"tenant_allow"}),
        per_client_engine={"tenant_allow": "card_v2", "tenant_client": "card_v2"},
        rollout_pct=b1 + 1,  # ensures user_x is strictly inside rollout bucket
        allowlist_engine="v3",
        rollout_engine="v3",
    )
    controller = RolloutController(cfg)

    # allowlist_tenants beats per_client_engine
    assert controller.select_engine(scope_allow) == "v3"
    # per_client_engine beats rollout_pct
    assert controller.select_engine(scope_client) == "card_v2"
    # rollout_pct selects user_x deterministically
    assert controller.select_engine(scope_pct) == "v3"

    # Lowering rollout_pct to b1 excludes user_x cleanly
    controller.update_config(
        RolloutConfig(
            enabled=True,
            default_engine="card",
            rollout_pct=b1,
            rollout_engine="v3",
        ),
        reason="narrow bucket test",
    )
    assert controller.select_engine(scope_pct) == "card"


def test_emergency_rollback_forces_card_and_pauses_workers() -> None:
    controller = RolloutController(
        RolloutConfig(
            enabled=True,
            allowlist_tenants=frozenset({"tenant_a"}),
            rollout_pct=100,
        )
    )
    scope = _scope("tenant_a", "user_1")
    assert controller.select_engine(scope) == "v3"
    assert controller.workers_paused() is False

    event = controller.rollback_to_legacy(reason="safety miss detected", actor="oncall_1", now=_base_time())
    assert event["action"] == "rollback_to_legacy"
    assert event["engine_forced"] == "card"
    assert controller.config.emergency_disabled is True
    assert controller.config.pause_workers is True
    assert controller.select_engine(scope) == "card"
    assert controller.workers_paused() is True
    assert len(controller.audit_log) == 1

    # Cannot resume workers while emergency_disabled=True
    with pytest.raises(Exception):
        controller.resume_worker_execution(reason="try premature resume")


# ---------------------------------------------------------------------------
# Saved-but-Unretrieved Birthday -> first_failure_stage == "retrieval"
# ---------------------------------------------------------------------------


def test_inspector_identifies_retrieval_for_saved_but_unretrieved_birthday() -> None:
    scope = _scope()
    now = _base_time()
    store = LocalMemoryStore()
    bday = MemoryRecord(
        id="rec-bday-1",
        scope=scope,
        kind=MemoryKind.BIRTH_DATA,
        value="Daughter birthday is 14 August 2016",
        source_message_id="msg-101",
        original_language="en",
        observed_at=now,
        subject="daughter:e1",
        relationship="daughter",
        slot="birthday",
        evidence_ref="raw:msg-101:chars=0-35",
        sensitivity=Sensitivity.PROTECTED_BIRTH,
        status=MemoryStatus.ACTIVE,
    )
    store.save_record(scope, bday, now=now)

    tc = TraceCollector("req-bday-001", scope)
    tc.record("source_message", StageStatus.OK, latency_ms=5.0)
    tc.record("extraction", StageStatus.OK, latency_ms=80.0)
    tc.record("save", StageStatus.OK, latency_ms=12.0, details={"record_id": bday.id})
    # Search ran and returned an unrelated record (NOT rec-bday-1)
    tc.record(
        "retrieval",
        StageStatus.OK,
        latency_ms=40.0,
        details={"returned_count": 1, "had_hits": True, "candidate_ids": ["rec-unrelated-9"]},
    )
    tc.record("prompt_inclusion", StageStatus.OK, latency_ms=3.0, details={"included_ids": ["rec-unrelated-9"]})
    tc.record("draft", StageStatus.OK, latency_ms=200.0)
    tc.record("validation", StageStatus.OK, latency_ms=10.0)
    tc.record("final_answer", StageStatus.OK, latency_ms=2.0)
    tc.record("delivery", StageStatus.OK, latency_ms=15.0)

    audit_log: list[dict] = []
    report = inspect_request(
        tc.events,
        store,
        scope,
        record_id=bday.id,
        expected_evidence_ids=[bday.id],
        audit_log=audit_log,
        actor="qa_operator",
        now=now,
    )

    assert report.first_failure_stage == "retrieval"
    assert report.first_failure_reason == "saved_but_unretrieved"
    assert report.expected_evidence_status[bday.id]["store_status"] == "active"
    assert report.expected_evidence_status[bday.id]["retrieved"] is False
    assert report.expected_evidence_status[bday.id]["diagnosis"] == "saved_but_unretrieved"

    # Protected birth value & evidence_ref must be redacted
    rendered = report.render_text()
    assert "14 August 2016" not in rendered
    assert "raw:msg-101" not in rendered
    assert "[REDACTED:protected_birth]" in rendered

    # Audit log written cleanly without raw value
    assert len(audit_log) == 1
    assert audit_log[0]["actor"] == "qa_operator"
    assert audit_log[0]["first_failure_stage"] == "retrieval"
    assert "14 August 2016" not in json.dumps(audit_log[0])


# ---------------------------------------------------------------------------
# Metrics Separation, Provider Outage, Latency & Interrupted Job
# ---------------------------------------------------------------------------


def test_metrics_separates_search_returned_results_from_correct_evidence() -> None:
    scope = _scope()
    metrics = MetricsCollector(slow_request_threshold_ms=500.0)

    # Search returned irrelevant rows -> search_returned_results=1, retrieved_correct_evidence=0
    ev_irrelevant = TraceEvent(
        request_id="req-1",
        stage="retrieval",
        status=StageStatus.OK,
        scope=scope,
        latency_ms=120.0,
        details={
            "returned_count": 2,
            "had_hits": True,
            "candidate_ids": ["wrong-1", "wrong-2"],
            "expected_evidence_ids": ["right-1"],
        },
    )
    metrics.ingest(ev_irrelevant)
    s1 = metrics.summary()
    assert s1.search_returned_results == 1
    assert s1.retrieved_correct_evidence == 0
    assert s1.retrieval_false_positives == 1
    assert s1.retrieval_misses == 0
    assert s1.retrieval_hit_rate == 1.0
    assert s1.correct_evidence_rate == 0.0

    # Now add a genuinely correct retrieval and a miss
    metrics.record_retrieval(
        returned_count=1,
        returned_evidence_ids=["right-1"],
        expected_evidence_ids=["right-1"],
        latency_ms=600.0,  # slow request (> 500ms)
    )
    metrics.record_retrieval(returned_count=0, expected_evidence_ids=["right-2"], latency_ms=50.0)

    s2 = metrics.summary()
    assert s2.retrieval_total == 3
    assert s2.search_returned_results == 2
    assert s2.retrieved_correct_evidence == 1
    assert s2.retrieval_misses == 1
    assert s2.latency.slow_request_count == 1
    assert s2.latency.max_ms == 600.0
    assert s2.latency.p50_ms == 120.0


def test_metrics_tracks_provider_outage_extraction_and_counters() -> None:
    scope = _scope()
    metrics = MetricsCollector(slow_request_threshold_ms=200.0)
    metrics.ingest_many(
        [
            TraceEvent(
                request_id="r1",
                stage="extraction",
                status=StageStatus.OK,
                scope=scope,
                latency_ms=100.0,
                details={"provider": "local_writer"},
            ),
            TraceEvent(
                request_id="r2",
                stage="extraction",
                status=StageStatus.FAILED,
                scope=scope,
                latency_ms=250.0,
                retries=2,
                reason_code="provider_unavailable",
                details={"provider": "local_writer", "provider_unavailable": True},
            ),
            TraceEvent(
                request_id="r3",
                stage="validation",
                status=StageStatus.BLOCKED,
                scope=scope,
                reason_code="validation_schema_error",
                details={"truncated": True},
            ),
            TraceEvent(
                request_id="r4",
                stage="safety_check",
                status=StageStatus.OK,
                scope=scope,
                details={"sensitivity": "restricted_safety"},
            ),
        ]
    )

    s = metrics.summary()
    assert s.extraction_ok == 1
    assert s.extraction_failed == 1
    assert s.extraction_total == 2
    assert s.extraction_success_rate == 0.5
    assert s.extraction_error_rate == 0.5
    assert s.provider_calls == 2
    assert s.provider_ok == 1
    assert s.provider_errors == 1
    assert s.provider_unavailable == 1
    assert s.provider_availability_rate == 0.5
    assert s.provider_error_rate == 0.5
    assert s.retries == 2
    assert s.truncation_count == 1
    assert s.validation_failure_count == 1
    assert s.safety_event_count == 1
    assert s.latency.slow_request_count == 1


def test_interrupted_job_queue_snapshot_shows_depth_age_and_resume_state() -> None:
    scope = _scope()
    t0 = _base_time()
    t_now = t0 + timedelta(seconds=185)
    store = LocalMemoryStore()

    # Seed one unread message and three jobs (queued, running/interrupted, failed/interrupted)
    store.append_message(scope, "Hello", message_id="m1", created_at=t0)
    store.enqueue_job(scope, "job-old-running", "extraction", now=t0)
    store.try_claim_job(
        scope,
        "job-old-running",
        task="extraction",
        batch_signature="sig-1",
        tombstone_token=0,
        now=t0,
    )
    store.enqueue_job(scope, "job-queued", "extraction", now=t0 + timedelta(seconds=60))
    store.enqueue_job(scope, "job-failed", "extraction", now=t0 + timedelta(seconds=90))
    store.finish_job(scope, "job-failed", status="failed", error="timeout", retries=1, now=t0 + timedelta(seconds=95))

    metrics = MetricsCollector()
    snap = metrics.capture_queue_snapshot(store, scope, now=t_now)

    assert snap.depth == 2  # queued + running
    assert snap.queued_count == 1
    assert snap.running_count == 1
    assert snap.failed_count == 1
    assert snap.oldest_job_id == "job-old-running"
    assert snap.oldest_job_age_seconds == pytest.approx(185.0)
    assert set(snap.interrupted_job_ids) == {"job-old-running", "job-failed"}
    assert snap.cursor_present is False
    assert snap.unread_messages == 1

    ms = metrics.summary()
    assert ms.queue_depth == 2
    assert ms.oldest_job_age_seconds == pytest.approx(185.0)
    assert ms.interrupted_job_count == 2


# ---------------------------------------------------------------------------
# Cost Controls, BudgetLimitError, Denominators & Source Distinction
# ---------------------------------------------------------------------------


def test_cost_tracker_zero_turn_safe_and_explicit_denominators() -> None:
    tracker = CostTracker()

    # Zero-turn / zero-conversation report MUST return None (never 0.0)
    empty = tracker.report(tenant_id="tenant_a", user_id="user_1")
    assert empty.user_turns_denominator == 0
    assert empty.conversations_denominator == 0
    assert empty.cost_per_1000_turns_inr is None
    assert empty.cost_per_1000_conversations_inr is None

    # Record distinct CostSource entries and CallKinds across 2 turns in 1 conversation
    tracker.record_cost(
        "tenant_a",
        "user_1",
        CallKind.WRITER,
        0.50,
        cost_source=CostSource.SIMULATED_ESTIMATE,
        turn_id="t1",
        conversation_id="c1",
    )
    tracker.record_cost(
        "tenant_a",
        "user_1",
        CallKind.REPLY,
        1.00,
        cost_source=CostSource.REPORTED_USAGE,
        turn_id="t1",  # same turn_id -> not double-counted
        conversation_id="c1",
    )
    tracker.record_cost(
        "tenant_a",
        "user_1",
        CallKind.RETRY,
        0.25,
        cost_source=CostSource.UNRESOLVED_CHARGE,
        turn_id="t2",
        conversation_id="c1",
    )
    tracker.record_cost(
        "tenant_a",
        "user_1",
        CallKind.EMBEDDING,
        0.00,
        cost_source=CostSource.ZERO_LOCAL,
        turn_id="t2",
        conversation_id="c1",
    )
    tracker.record_cost(
        "tenant_a",
        "user_1",
        CallKind.GRADING,
        0.25,
        cost_source=CostSource.SIMULATED_ESTIMATE,
        turn_id="t2",
        conversation_id="c1",
    )

    rep = tracker.report(tenant_id="tenant_a", user_id="user_1")
    assert rep.total_inr == pytest.approx(2.00)
    assert rep.user_turns_denominator == 2
    assert rep.conversations_denominator == 1
    assert rep.cost_per_1000_turns_inr == pytest.approx(1000.0)
    assert rep.cost_per_1000_conversations_inr == pytest.approx(2000.0)

    # Cost sources kept strictly distinct
    assert rep.by_source_inr[CostSource.SIMULATED_ESTIMATE.value] == pytest.approx(0.75)
    assert rep.by_source_inr[CostSource.REPORTED_USAGE.value] == pytest.approx(1.00)
    assert rep.by_source_inr[CostSource.UNRESOLVED_CHARGE.value] == pytest.approx(0.25)
    assert rep.by_source_inr[CostSource.ZERO_LOCAL.value] == pytest.approx(0.00)
    assert rep.unresolved_count == 1
    assert len(tracker.unresolved_charges()) == 1

    # Call kind breakdown exact
    assert rep.by_call_kind_inr[CallKind.WRITER.value] == pytest.approx(0.50)
    assert rep.by_call_kind_inr[CallKind.REPLY.value] == pytest.approx(1.00)
    assert rep.by_call_kind_inr[CallKind.RETRY.value] == pytest.approx(0.25)
    assert rep.by_call_kind_inr[CallKind.EMBEDDING.value] == pytest.approx(0.00)
    assert rep.by_call_kind_inr[CallKind.GRADING.value] == pytest.approx(0.25)


def test_cost_tracker_raises_budget_limit_error_and_fires_alert() -> None:
    alerts: list[CostAlert] = []
    tracker = CostTracker(
        global_limit_inr=10.0,
        per_user_limit_inr=5.0,
        warning_threshold_ratio=0.8,
        on_alert=alerts.append,
    )

    tracker.record_cost(
        "tenant_a",
        "user_1",
        CallKind.WRITER,
        4.2,  # 84% of per-user cap -> fires warning
        cost_source=CostSource.SIMULATED_ESTIMATE,
        turn_id="t1",
        conversation_id="c1",
    )
    assert len(alerts) == 1
    assert alerts[0].level == "warning"

    with pytest.raises(BudgetLimitError):
        tracker.record_cost(
            "tenant_a",
            "user_1",
            CallKind.REPLY,
            1.0,  # would reach 5.2 > 5.0
            cost_source=CostSource.SIMULATED_ESTIMATE,
            turn_id="t2",
            conversation_id="c1",
        )

    assert tracker.per_user_limit_inr == 5.0  # cap NEVER silently raised
    assert tracker.report(tenant_id="tenant_a", user_id="user_1").total_inr == pytest.approx(4.2)
    assert any(a.level == "limit_exceeded" for a in alerts)


# ---------------------------------------------------------------------------
# Isolated Shadow Mode Proof
# ---------------------------------------------------------------------------


def test_shadow_mode_does_not_mutate_primary_store_or_send_real_messages() -> None:
    primary_scope = _scope(namespace="default")
    now = _base_time()
    primary_store = LocalMemoryStore()
    primary_store.save_record(
        primary_scope,
        MemoryRecord(
            id="prim-1",
            scope=primary_scope,
            kind=MemoryKind.FACT,
            value="Primary city is Chennai",
            source_message_id="m-prim",
            original_language="en",
            observed_at=now,
            subject="self",
            slot="home_city",
        ),
        now=now,
    )
    primary_store.enqueue_job(primary_scope, "prim-job-1", "extraction", now=now)
    before_hash = snapshot_store_state(primary_store)

    shadow_store = LocalMemoryStore()
    shadow_search = HybridMemorySearch(shadow_store)
    provider_calls: list[str] = []

    def fake_provider(query: str, retrieval) -> dict:
        provider_calls.append(query)
        return {"candidate_count": len(retrieval.candidates), "simulated": True}

    tracker = CostTracker(global_limit_inr=1.0)
    runner = ShadowRunner(
        primary_store,
        shadow_store=shadow_store,
        shadow_search=shadow_search,
        fake_provider=fake_provider,
        cost_tracker=tracker,
    )

    candidate = MemoryRecord(
        id="shadow-rec-1",
        scope=primary_scope,
        kind=MemoryKind.FACT,
        value="Lives in Madurai",
        source_message_id="m-shadow",
        original_language="en",
        observed_at=now,
        subject="self",
        slot="home_city",
    )

    res = runner.run(
        primary_scope,
        query="home city Madurai",
        records_to_save=[candidate],
        now=now,
        budget_estimate_inr=0.05,
    )

    assert res.skipped is False
    assert res.shadow_scope.namespace == "shadow"
    assert res.primary_snapshot_before == before_hash
    assert res.primary_snapshot_after == before_hash
    assert res.primary_unchanged is True
    assert res.real_sends == 0
    assert res.primary_queue_jobs_added == 0
    assert res.shadow_records_created == 1
    assert res.retrieval_result is not None and res.retrieval_result.had_hits is True
    assert provider_calls == ["home city Madurai"]

    # Record lives strictly in shadow_store under shadow namespace, NOT primary_store
    assert primary_store.get_record(primary_scope, "shadow-rec-1") is None
    assert shadow_store.get_record(res.shadow_scope, "shadow-rec-1") is not None

    # Shadow spend tracked as SIMULATED_ESTIMATE
    cost_rep = tracker.report(tenant_id=primary_scope.tenant_id, user_id=primary_scope.user_id)
    assert cost_rep.by_source_inr[CostSource.SIMULATED_ESTIMATE.value] == pytest.approx(0.05)

    # Cannot reuse primary_store as shadow_store
    with pytest.raises(ValueError):
        ShadowRunner(primary_store, shadow_store=primary_store)


# ---------------------------------------------------------------------------
# Redaction, Correction Chain, Deletion & Cross-Scope Audit Enforcement
# ---------------------------------------------------------------------------


def test_inspector_redacts_deleted_safety_and_correction_chain_without_resurrection() -> None:
    scope = _scope()
    now = _base_time()
    store = LocalMemoryStore()

    # Create v1 -> update to v2 (correction chain) -> verify SUPERSEDED shown without raw value
    v1_list = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.ADD,
                kind=MemoryKind.FACT,
                value="SECRET_OLD_CITY_COIMBATORE",
                source_message_id="m1",
                original_language="en",
                subject="self",
                slot="home_city",
                evidence_ref="secret_evidence_ref_1",
            )
        ],
        now=now,
    )
    v1_id = v1_list[0].id
    v2_list = store.apply_writer_ops(
        scope,
        [
            WriterOp(
                op=WriterOpType.UPDATE,
                kind=MemoryKind.FACT,
                value="SECRET_NEW_CITY_MADURAI",
                source_message_id="m2",
                original_language="en",
                subject="self",
                slot="home_city",
                target_record_id=v1_id,
                evidence_ref="secret_evidence_ref_2",
            )
        ],
        now=now + timedelta(minutes=1),
    )
    v2_id = v2_list[0].id

    # Safety record
    safety = store.save_record(
        scope,
        MemoryRecord(
            id="safety-1",
            scope=scope,
            kind=MemoryKind.SAFETY_STATE,
            value="HIGHLY_SENSITIVE_SAFETY_TEXT",
            source_message_id="m3",
            original_language="en",
            observed_at=now,
            sensitivity=Sensitivity.RESTRICTED_SAFETY,
            evidence_ref="safety_raw_ref",
        ),
        now=now,
    )

    # Deleted record
    to_del = store.save_record(
        scope,
        MemoryRecord(
            id="del-1",
            scope=scope,
            kind=MemoryKind.FACT,
            value="MUST_NEVER_RESURRECT_TEXT",
            source_message_id="m4",
            original_language="en",
            observed_at=now,
            subject="self",
            evidence_ref="del_raw_ref",
        ),
        now=now,
    )
    store.forget(scope, record_id=to_del.id, now=now + timedelta(minutes=2), reason="user_forget")

    audit_log: list[dict] = []

    # Correction chain check
    corr_report = inspect_request(
        [
            TraceEvent(
                request_id="req-corr",
                stage="save",
                status=StageStatus.OK,
                scope=scope,
                details={"value": "LEAKED_VALUE_IN_TRACE", "evidence_ref": "LEAKED_REF"},
            )
        ],
        store,
        scope,
        record_id=v2_id,
        audit_log=audit_log,
        actor="op_corr",
        now=now,
    )
    corr_json = json.dumps(corr_report.to_dict())
    assert "SECRET_OLD_CITY_COIMBATORE" not in corr_json
    assert "SECRET_NEW_CITY_MADURAI" not in corr_json
    assert "secret_evidence_ref_2" not in corr_json
    assert "LEAKED_VALUE_IN_TRACE" not in corr_json
    assert "LEAKED_REF" not in corr_json
    assert "[REDACTED:value]" in corr_json
    assert "[REDACTED:evidence_ref]" in corr_json
    statuses = [c["status"] for c in corr_report.record_explanation["version_chain"]]
    assert statuses == [MemoryStatus.SUPERSEDED.value, MemoryStatus.ACTIVE.value]

    # Restricted safety redaction check
    safety_report = inspect_request([], store, scope, record_id=safety.id, audit_log=audit_log, actor="op_safe")
    safety_json = json.dumps(safety_report.to_dict())
    assert "HIGHLY_SENSITIVE_SAFETY_TEXT" not in safety_json
    assert "safety_raw_ref" not in safety_json
    assert "[REDACTED:restricted_safety]" in safety_json

    # Deleted record redaction check (never resurrects text)
    del_report = inspect_request([], store, scope, record_id=to_del.id, audit_log=audit_log, actor="op_del")
    del_json = json.dumps(del_report.to_dict())
    assert "MUST_NEVER_RESURRECT_TEXT" not in del_json
    assert "del_raw_ref" not in del_json
    assert "[REDACTED:deleted]" in del_json
    assert del_report.record_explanation["tombstone"]["tombstone_token"] >= 1
    assert len(audit_log) == 3


def test_cross_scope_inspection_raises_scope_error_and_audits_denial() -> None:
    scope_a = _scope(tenant="tenant_a", user="user_1")
    scope_b = _scope(tenant="tenant_b", user="user_2")
    store = LocalMemoryStore()
    store.save_record(
        scope_b,
        MemoryRecord(
            id="rec-b",
            scope=scope_b,
            kind=MemoryKind.FACT,
            value="TENANT_B_SECRET",
            source_message_id="mb1",
            original_language="en",
            observed_at=_base_time(),
            subject="self",
        ),
    )

    audit_log: list[dict] = []
    # Cross-scope trace event
    with pytest.raises(ScopeError):
        inspect_request(
            [TraceEvent(request_id="req-x", stage="retrieval", status=StageStatus.OK, scope=scope_b)],
            store,
            scope_a,
            audit_log=audit_log,
            actor="op_x",
        )
    # Cross-scope record_id
    with pytest.raises(ScopeError):
        inspect_request([], store, scope_a, record_id="rec-b", audit_log=audit_log, actor="op_x")

    assert len(audit_log) == 2
    assert all(entry["outcome"] == "scope_denied" for entry in audit_log)
    assert "TENANT_B_SECRET" not in json.dumps(audit_log)


def test_inspector_cli_offline_text_json_and_scope_denied(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bundle_path = tmp_path / "bundle.json"
    audit_path = tmp_path / "audit.jsonl"
    bundle = {
        "scope": {
            "tenant_id": "tenant_a",
            "user_id": "user_1",
            "profile_id": "prof_1",
            "agent_id": "agent_1",
            "namespace": "default",
        },
        "record_id": "bday-cli",
        "expected_evidence_ids": ["bday-cli"],
        "records": [
            {
                "id": "bday-cli",
                "kind": "birth_data",
                "value": "SECRET_CLI_DOB_1990",
                "source_message_id": "m-cli",
                "sensitivity": "protected_birth",
                "subject": "self",
                "status": "active",
            }
        ],
        "trace_events": [
            {"request_id": "req-cli", "stage": "save", "status": "ok"},
            {
                "request_id": "req-cli",
                "stage": "retrieval",
                "status": "ok",
                "details": {"returned_count": 0, "had_hits": False, "candidate_ids": []},
            },
        ],
    }
    bundle_path.write_text(json.dumps(bundle), encoding="utf-8")

    rc = inspector_main(
        [
            "--input",
            str(bundle_path),
            "--audit-log",
            str(audit_path),
            "--actor",
            "cli_op",
            "--format",
            "json",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "SECRET_CLI_DOB_1990" not in out
    parsed = json.loads(out)
    assert parsed["first_failure_stage"] == "retrieval"
    assert audit_path.exists()

    # Cross-scope CLI attempt exits 2
    rc_deny = inspector_main(
        [
            "--input",
            str(bundle_path),
            "--tenant-id",
            "other_tenant",
            "--audit-log",
            str(audit_path),
        ]
    )
    assert rc_deny == 2
    lines = audit_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[-1])["outcome"] == "scope_denied"
