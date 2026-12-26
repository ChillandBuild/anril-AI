"""Phase 6 tests for Release B Memory Lab v2 diagnostics, blind reviews, and billing dedup."""

from __future__ import annotations

import json
import pytest

from app.companion.memory_lab_v2 import (
    ATTRIBUTION_KIND,
    DIAGNOSTIC_SOURCES,
    DIAGNOSTIC_STAGES,
    LEDGER_STATUSES,
    STAGE_VERDICT_VALUES,
    VERSION,
    BlindBatchReviewStore,
    MemoryLabV2Error,
    ReviewNotFoundError,
    ReviewOwnershipError,
    ReviewPermissionError,
    ReviewVersionError,
    aggregate_reference_cost,
    build_diagnostic_record,
    dedupe_billing_operations,
    redact_funding_source,
    redact_route_id,
    summarize_diagnostics,
)


def _all_pass_verdicts(*, final_answer: str = "pass", engine: str = "mem0_oss") -> dict[str, dict[str, object]]:
    native_map = (
        {
            "write_eligibility": "scope_check",
            "extraction": "native_extraction",
            "validation": "exact_text_dedup",
            "storage": "storage",
            "retrieval": "native_search",
            "prompt_inclusion": "reply_context",
            "interpretation": "reply_generation",
            "final_answer": "final_reply",
            "language": "reply_validation",
        }
        if engine == "mem0_oss"
        else {
            "write_eligibility": "eligibility",
            "extraction": "writer",
            "validation": "evidence_validation",
            "storage": "storage",
            "retrieval": "retrieval",
            "prompt_inclusion": "reply_context",
            "interpretation": "reply_generation",
            "final_answer": "final_reply",
            "language": "reply_validation",
        }
    )
    return {
        stage: {
            "verdict": final_answer if stage == "final_answer" else "pass",
            "native_stage": native_map[stage],
            "reason_code": None,
        }
        for stage in DIAGNOSTIC_STAGES
    }


def test_completed_operation_never_implies_final_answer_pass():
    verdicts = _all_pass_verdicts()
    verdicts.pop("final_answer")
    record = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-op-complete",
        source="connected_api",
        engine="mem0_oss",
        operation_completed=True,
        ledger_status="settled",
        stage_verdicts=verdicts,
        billing_operation_id="op-001",
        cost_usd_reference=0.004,
    )
    assert record.contract_version == VERSION
    assert record.attribution_kind == ATTRIBUTION_KIND
    assert record.operation_completed is True
    assert record.ledger_status == "settled"
    assert record.stage_verdicts["final_answer"].verdict == "not_evaluated"

    summary = summarize_diagnostics(record)
    assert summary.answer_verdict == "not_evaluated"
    assert summary.earliest_failing_stage is None
    assert "never implies answer correctness" in summary.explanation.lower()


def test_phase6_exit_1_successful_op_with_incorrect_answer():
    verdicts = _all_pass_verdicts(final_answer="fail", engine="ninai")
    verdicts["final_answer"]["reason_code"] = "wrong_answer"
    record = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-exit-1",
        source="saved_eval",
        engine="ninai",
        configuration_version="unified",
        requested_model="deepseek/deepseek-v4.1-flash-1214",
        actual_model="google/gemini-3.8-flash",
        route_id="openrouter",
        funding_source="anril_managed",
        timings_ms={"retrieval": 45, "reply_generation": 820, "total": 910},
        token_usage={"input": 1200, "output": 180, "cached": 400},
        fallback_reason="model_mismatch",
        ledger_status="settled",
        billing_operation_id="op-exit-1",
        operation_completed=True,
        stage_verdicts=verdicts,
        native_stages=[
            {"stage": "eligibility", "verdict": "pass", "latency_ms": 5},
            {"stage": "writer", "verdict": "pass", "latency_ms": 200},
            {"stage": "final_reply", "verdict": "fail", "latency_ms": 10, "reason_code": "wrong_answer"},
        ],
    )
    summary = summarize_diagnostics(record)
    assert summary.completed_op_with_wrong_answer is True
    assert summary.earliest_failing_stage == "final_answer"
    assert summary.earliest_native_stage == "final_reply"
    assert summary.confidence == "confirmed"
    assert summary.model_substituted is True
    assert summary.failure_pattern == "wrong_answer_after_completed_op"
    assert summary.reason_code == "wrong_answer"


def test_phase6_exit_2_missing_memory():
    verdicts = _all_pass_verdicts(final_answer="fail", engine="mem0_oss")
    verdicts["extraction"] = {
        "verdict": "fail",
        "native_stage": "native_extraction",
        "reason_code": "missing_memory",
    }
    verdicts["storage"] = {"verdict": "not_recorded", "native_stage": "storage", "reason_code": None}
    verdicts["retrieval"] = {"verdict": "fail", "native_stage": "native_search", "reason_code": "no_memory"}
    record = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-exit-2",
        source="playground",
        engine="mem0_oss",
        operation_completed=True,
        ledger_status="settled",
        stage_verdicts=verdicts,
    )
    summary = summarize_diagnostics(record)
    assert summary.earliest_failing_stage == "extraction"
    assert summary.earliest_native_stage == "native_extraction"
    assert summary.downstream_failing_stages == ("retrieval", "final_answer")
    assert summary.failure_pattern == "missing_memory"
    assert summary.confidence == "confirmed"


def test_phase6_exit_3_rejected_proposal():
    verdicts = _all_pass_verdicts(final_answer="fail", engine="ninai")
    verdicts["validation"] = {
        "verdict": "fail",
        "native_stage": "evidence_validation",
        "reason_code": "rejected_proposal",
    }
    verdicts["storage"] = {"verdict": "not_recorded", "native_stage": "storage", "reason_code": None}
    record = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-exit-3",
        source="saved_eval",
        engine="ninai",
        configuration_version="unified",
        operation_completed=True,
        ledger_status="settled",
        stage_verdicts=verdicts,
    )
    summary = summarize_diagnostics(record)
    assert summary.earliest_failing_stage == "validation"
    assert summary.earliest_native_stage == "evidence_validation"
    assert summary.failure_pattern == "rejected_proposal"
    assert summary.reason_code == "rejected_proposal"
    assert summary.confidence == "confirmed"


def test_phase6_exit_4_stale_retrieval():
    verdicts = _all_pass_verdicts(final_answer="fail", engine="mem0_oss")
    verdicts["retrieval"] = {
        "verdict": "fail",
        "native_stage": "native_search",
        "reason_code": "stale_retrieval",
    }
    verdicts["prompt_inclusion"] = {"verdict": "fail", "native_stage": "reply_context", "reason_code": "no_context"}
    record = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-exit-4",
        source="staging_replay",
        engine="mem0_oss",
        operation_completed=True,
        ledger_status="settled",
        stage_verdicts=verdicts,
    )
    summary = summarize_diagnostics(record)
    assert summary.earliest_failing_stage == "retrieval"
    assert summary.earliest_native_stage == "native_search"
    assert summary.failure_pattern == "stale_retrieval"
    assert summary.downstream_failing_stages == ("prompt_inclusion", "final_answer")


def test_phase6_exit_5_replayed_charge_counted_once():
    first = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-dup-1",
        turn_id="t1",
        source="connected_api",
        engine="mem0_oss",
        billing_operation_id="op-batch-99",
        ledger_status="reserved",
        token_usage={"input": 500, "output": 100, "cached": 0},
        cost_usd_reference=0.012,
        created_at="2026-12-23T01:00:00+00:00",
    )
    replayed_settled = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-dup-1",
        turn_id="t1",
        source="connected_api",
        engine="mem0_oss",
        billing_operation_id="op-batch-99",
        ledger_status="settled",
        token_usage={"input": 500, "output": 100, "cached": 0},
        cost_usd_reference=0.012,
        created_at="2026-12-23T01:00:05+00:00",
    )
    batched_second_turn = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-dup-2",
        turn_id="t2",
        source="connected_api",
        engine="mem0_oss",
        billing_operation_id="op-batch-99",
        ledger_status="settled",
        token_usage={"input": 500, "output": 100, "cached": 0},
        cost_usd_reference=0.012,
        created_at="2026-12-23T01:00:06+00:00",
    )
    released = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-rel",
        source="connected_api",
        engine="mem0_oss",
        billing_operation_id="op-released-1",
        ledger_status="released_unbilled",
        cost_usd_reference=0.05,
    )
    demo_record = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-demo",
        source="demo",
        engine="ninai",
        billing_operation_id="op-demo-1",
        ledger_status="settled",
        cost_usd_reference=9.99,
    )
    unattributed_1 = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-u1",
        source="playground",
        engine="mem0_oss",
        billing_operation_id=None,
        ledger_status="not_recorded",
        cost_usd_reference=0.001,
    )
    unattributed_2 = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-u2",
        source="playground",
        engine="mem0_oss",
        billing_operation_id=None,
        ledger_status="not_recorded",
        cost_usd_reference=0.002,
    )

    deduped, removed, conflicts = dedupe_billing_operations(
        [first, replayed_settled, batched_second_turn, released, demo_record, unattributed_1, unattributed_2]
    )
    assert removed == 2
    assert conflicts == []
    assert len(deduped) == 5

    report = aggregate_reference_cost(
        [first, replayed_settled, batched_second_turn, released, demo_record, unattributed_1, unattributed_2]
    )
    assert report["attribution_kind"] == "internal_reference_only"
    assert report["customer_invoice"] is False
    assert report["replayed_duplicates_removed"] == 2
    assert report["unattributed_count"] == 2

    # Distinct sources stay separated — demo $9.99 never contaminates connected_api!
    assert report["by_source"]["connected_api"]["total_reference_cost_usd"] == pytest.approx(0.012)
    assert report["by_source"]["connected_api"]["tokens"] == {"input": 500, "output": 100, "cached": 0}
    assert report["by_source"]["connected_api"]["by_ledger_status"]["settled"] == 1
    assert report["by_source"]["connected_api"]["by_ledger_status"]["released_unbilled"] == 1
    assert report["by_source"]["demo"]["total_reference_cost_usd"] == pytest.approx(9.99)
    assert report["by_source"]["playground"]["total_reference_cost_usd"] == pytest.approx(0.003)


def test_replayed_charge_cost_conflict_is_flagged():
    a = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="t1",
        source="connected_api",
        engine="mem0_oss",
        billing_operation_id="op-conflict",
        ledger_status="reserved",
        cost_usd_reference=0.01,
    )
    b = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="t1",
        source="connected_api",
        engine="mem0_oss",
        billing_operation_id="op-conflict",
        ledger_status="settled",
        cost_usd_reference=0.025,
    )
    report = aggregate_reference_cost([a, b])
    assert report["conflict_operation_ids"] == ["op-conflict"]
    assert report["total_reference_cost_usd"] == pytest.approx(0.025)
    assert report["replayed_duplicates_removed"] == 1


def test_phase6_exit_6_unavailable_provider():
    record = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-exit-6",
        source="connected_api",
        engine="mem0_oss",
        requested_model="deepseek/deepseek-v4.1-flash-1214",
        actual_model=None,
        route_id="openrouter",
        funding_source="customer_byok",
        fallback_reason="provider_unavailable",
        ledger_status="blocked",
        operation_completed=False,
        stage_verdicts={
            "write_eligibility": "pass",
            "extraction": {"verdict": "fail", "native_stage": "native_extraction", "reason_code": "provider_unavailable"},
            "final_answer": "not_evaluated",
        },
    )
    summary = summarize_diagnostics(record)
    assert summary.failure_pattern == "provider_unavailable"
    assert summary.earliest_failing_stage == "extraction"
    assert summary.operation_completed is False
    assert summary.answer_verdict == "not_evaluated"
    assert summary.fallback_reason == "provider_unavailable"


def test_unseen_earlier_stage_lowers_confidence_to_suspected():
    record = build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-unseen",
        source="saved_eval",
        engine="ninai",
        stage_verdicts={
            "write_eligibility": "not_recorded",
            "extraction": "pass",
            "retrieval": {"verdict": "fail", "native_stage": "retrieval", "reason_code": "retrieval_empty"},
        },
    )
    summary = summarize_diagnostics(record)
    assert summary.earliest_failing_stage == "retrieval"
    assert summary.confidence == "suspected"
    assert "write_eligibility" in summary.unseen_before_stages


def test_enums_and_legacy_mem0_token_rejected():
    assert set(DIAGNOSTIC_SOURCES) == {"playground", "connected_api", "saved_eval", "demo", "staging_replay"}
    assert set(LEDGER_STATUSES) == {
        "settled",
        "reserved",
        "unresolved",
        "released_unbilled",
        "blocked",
        "not_recorded",
    }
    assert set(STAGE_VERDICT_VALUES) == {"pass", "fail", "not_recorded", "not_evaluated", "inconclusive"}

    with pytest.raises(MemoryLabV2Error, match="mem0"):
        build_diagnostic_record(
            tenant_id="tenant-a",
            trace_id="t-bad-engine",
            source="playground",
            engine="mem0",  # type: ignore[arg-type]
        )


def test_zero_secret_and_raw_text_leaks():
    # Routes and funding sources redact secrets cleanly
    assert redact_route_id("sk-proj-1234567890abcdef") == "redacted"
    assert redact_route_id("vault://tenant-a/secret-key") == "redacted"
    assert redact_route_id("https://user:pass@openrouter.ai/api") == "redacted"
    assert redact_route_id("openrouter_standard") == "openrouter_standard"
    assert redact_funding_source("Bearer eyJhbGciOiJIUzI1NiJ9.foo") == "redacted"
    assert redact_funding_source("tenant_byok_key_99") == "customer_byok"
    assert redact_funding_source("anril_managed") == "anril_managed"

    # Secrets and raw conversational text rejected in reason codes / fallback / model / billing op ID
    for bad in [
        "sk-1234567890abcdef",
        "AIzaSyDummySecretValue12345",
        "user said my birthday is June 5th in Chennai",
        "Bearer abcdef.12345",
    ]:
        with pytest.raises(MemoryLabV2Error):
            build_diagnostic_record(
                tenant_id="tenant-a",
                trace_id="t-leak",
                source="connected_api",
                engine="mem0_oss",
                fallback_reason=bad,
            )
        with pytest.raises(MemoryLabV2Error):
            build_diagnostic_record(
                tenant_id="tenant-a",
                trace_id="t-leak",
                source="connected_api",
                engine="mem0_oss",
                stage_verdicts={"final_answer": {"verdict": "fail", "reason_code": bad}},
            )
        with pytest.raises(MemoryLabV2Error):
            build_diagnostic_record(
                tenant_id="tenant-a",
                trace_id="t-leak",
                source="connected_api",
                engine="mem0_oss",
                requested_model=bad,
            )


def test_blind_batch_review_masking_ownership_version_late_revoked_and_cleanup():
    store = BlindBatchReviewStore(":memory:")
    try:
        rec_a1 = build_diagnostic_record(
            tenant_id="tenant-a",
            trace_id="trace-1",
            end_user_hash="userhash-alice",
            source="connected_api",
            engine="mem0_oss",
            configuration_version="unified",
            requested_model="deepseek/deepseek-v4.1-flash-1214",
            actual_model="google/gemini-3.8-flash",
            route_id="openrouter",
            funding_source="customer_byok",
            billing_operation_id="op-blind-1",
            stage_verdicts=_all_pass_verdicts(final_answer="fail", engine="mem0_oss"),
            created_at="2026-11-01T10:00:00+00:00",
        )
        rec_a2 = build_diagnostic_record(
            tenant_id="tenant-a",
            trace_id="trace-2",
            end_user_hash="userhash-bob",
            source="playground",
            engine="ninai",
            configuration_version="card_v2",
            requested_model="openai/gpt-6-luna",
            actual_model="openai/gpt-6-luna",
            route_id="openrouter_standard",
            funding_source="anril_managed",
            billing_operation_id="op-blind-2",
            stage_verdicts=_all_pass_verdicts(final_answer="pass", engine="ninai"),
            created_at="2026-12-20T10:00:00+00:00",
        )
        rec_b = build_diagnostic_record(
            tenant_id="tenant-b",
            trace_id="trace-b1",
            end_user_hash="userhash-alice",
            source="connected_api",
            engine="mem0_oss",
            created_at="2026-11-01T10:00:00+00:00",
        )

        # Cross-tenant record rejected at batch creation
        with pytest.raises(ReviewPermissionError):
            store.create_batch(
                "tenant-a",
                "batch-bad",
                [rec_b],
                assigned_reviewers=["rev-1"],
            )

        blind_ids = store.create_batch(
            "tenant-a",
            "batch-1",
            [rec_a1, rec_a2],
            assigned_reviewers=["rev-1", "rev-2"],
            deadline_at="2026-12-21T00:00:00+00:00",
        )
        blind_1, blind_2 = blind_ids

        # Blind view hides engine, model, route, funding, trace, end_user_hash, native_stage
        item = store.get_blind_item("tenant-a", blind_1, reviewer_id="rev-1")
        serialized = json.dumps(item)
        for forbidden_key in (
            "engine",
            "requested_model",
            "actual_model",
            "configuration_version",
            "route_id",
            "funding_source",
            "trace_id",
            "end_user_hash",
            "billing_operation_id",
            "native_stage",
        ):
            assert forbidden_key not in serialized
        for forbidden_val in ("mem0_oss", "deepseek", "gemini-3.8-flash", "openrouter", "userhash-alice", "trace-1"):
            assert forbidden_val not in serialized
        assert item["blind_id"] == blind_1
        assert item["record_version"] == 1

        # Unauthorised reviewer rejected
        with pytest.raises(ReviewPermissionError):
            store.get_blind_item("tenant-a", blind_1, reviewer_id="rev-outsider")

        # Immutable record_version & record_digest validated
        with pytest.raises(ReviewVersionError):
            store.submit_review(
                "tenant-a",
                blind_1,
                reviewer_id="rev-1",
                record_version=2,
                record_digest=item["record_digest"],
                final_answer_verdict="fail",
            )
        with pytest.raises(ReviewVersionError):
            store.submit_review(
                "tenant-a",
                blind_1,
                reviewer_id="rev-1",
                record_version=1,
                record_digest="0" * 64,
                final_answer_verdict="fail",
            )

        # On-time review by rev-1
        rv1 = store.submit_review(
            "tenant-a",
            blind_1,
            reviewer_id="rev-1",
            record_version=1,
            record_digest=item["record_digest"],
            final_answer_verdict="fail",
            stage_verdicts={"final_answer": "fail"},
            reason_code="wrong_answer",
            submitted_at="2026-12-20T12:00:00+00:00",
        )
        assert rv1["status"] == "active"
        assert rv1["revision"] == 1

        # Late review past deadline by rev-2
        rv2 = store.submit_review(
            "tenant-a",
            blind_1,
            reviewer_id="rev-2",
            record_version=1,
            record_digest=item["record_digest"],
            final_answer_verdict="pass",
            submitted_at="2026-12-22T12:00:00+00:00",
        )
        assert rv2["status"] == "late"

        # Another reviewer cannot revoke rev-1's review
        with pytest.raises(ReviewOwnershipError):
            store.revoke_review(
                "tenant-a",
                blind_1,
                reviewer_id="rev-2",
                target_reviewer_id="rev-1",
            )

        # Unblinded report keeps sources/engines separate and hides late by default
        default_report = store.get_unblinded_report("tenant-a", "batch-1")
        assert default_report["late_review_count"] == 1
        assert default_report["revoked_review_count"] == 0
        assert default_report["by_source_engine"]["connected_api"]["mem0_oss"]["fail"] == 1
        assert default_report["by_source_engine"]["connected_api"]["mem0_oss"]["pass"] == 0

        with_late = store.get_unblinded_report("tenant-a", "batch-1", include_late=True)
        assert with_late["by_source_engine"]["connected_api"]["mem0_oss"]["pass"] == 1

        # Owner revokes their own review -> excluded from active verdicts, kept in audit trail
        revoked = store.revoke_review("tenant-a", blind_1, reviewer_id="rev-1")
        assert revoked["status"] == "revoked"
        after_revoke = store.get_unblinded_report("tenant-a", "batch-1")
        assert after_revoke["revoked_review_count"] == 1
        assert after_revoke["by_source_engine"]["connected_api"]["mem0_oss"]["fail"] == 0
        events = store.list_review_events("tenant-a", blind_1)
        assert [e["event_type"] for e in events] == ["submitted", "submitted", "revoked"]

        # Create tenant-b batch with same end_user_hash to verify tenant-scoped deletion
        store.create_batch("tenant-b", "batch-b", [rec_b], assigned_reviewers=["rev-b"])

        # Delete by (tenant_id, trace_id)
        del_trace = store.delete_by_trace("tenant-a", "trace-2")
        assert del_trace["items"] == 1
        with pytest.raises(ReviewNotFoundError):
            store.get_blind_item("tenant-a", blind_2, reviewer_id="rev-1")

        # Delete by (tenant_id, end_user_hash) removes Alice's tenant-a item + reviews/events, NOT tenant-b
        del_user = store.delete_by_end_user_hash("tenant-a", "userhash-alice")
        assert del_user == {"items": 1, "reviews": 2, "events": 3}
        assert store.get_unblinded_report("tenant-b", "batch-b")["item_count"] == 1

        # Retention cleanup removes expired tenant-b record
        expired = store.cleanup_expired(retention_days=30, now="2026-12-23T00:00:00+00:00")
        assert expired["items"] == 1
        assert store.get_unblinded_report("tenant-b", "batch-b")["item_count"] == 0
    finally:
        store.close()
