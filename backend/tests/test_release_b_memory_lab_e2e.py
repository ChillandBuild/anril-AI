"""End-to-end integration tests for Release B Memory Lab v2 (Workstream G & Finding #9)."""

from __future__ import annotations

import json
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.companion import memory_lab as lab
from app.companion import memory_lab_v2 as v2
from app.dependencies.developer import get_developer
from app.routes.developer import router as developer_router


def _verdicts(overrides: dict[str, dict[str, object]] | None = None) -> dict[str, dict[str, object]]:
    base: dict[str, dict[str, object]] = {
        stage: {"verdict": "pass", "native_stage": stage, "reason_code": None}
        for stage in v2.DIAGNOSTIC_STAGES
    }
    if overrides:
        base.update(overrides)
    return base


@pytest.fixture(params=["local", "pg"])
def env_setup(monkeypatch, tmp_path, request):
    db_file = request.getfixturevalue("pg_target") if request.param == "pg" else tmp_path / "memory_lab_v2.sqlite3"
    store = v2.ReleaseBDiagnosticStore(db_file)
    lab.set_release_b_store_for_tests(store)
    monkeypatch.setenv("MEMORY_LAB_V2", "1")
    monkeypatch.setenv("MEMORY_LAB_EVENTS", "1")
    monkeypatch.setenv("MEMORY_LAB_EVENT_KEY", "k" * 32)
    monkeypatch.setenv("MEMORY_LAB_TENANTS", '{"tenant-a":"synthetic","tenant-b":"synthetic"}')
    monkeypatch.setenv("MEMORY_LAB_CONNECTED_TENANTS", "tenant-a,tenant-b")
    monkeypatch.setenv("MEMORY_LAB_READERS", '{"tenant-a":["dev-a","dev-a2"],"tenant-b":["dev-b"]}')

    app = FastAPI()
    app.include_router(developer_router, prefix="/api/v1/developer")
    current_user = {"user_id": "dev-a"}
    app.dependency_overrides[get_developer] = lambda: current_user

    client = TestClient(app)
    try:
        yield client, store, app, current_user, db_file
    finally:
        lab.set_release_b_store_for_tests(None)
        store.close()


def test_noop_when_disabled_and_never_crashes_chat(monkeypatch, tmp_path):
    store = v2.ReleaseBDiagnosticStore(tmp_path / "off.sqlite3")
    lab.set_release_b_store_for_tests(store)
    monkeypatch.delenv("MEMORY_LAB_V2", raising=False)
    monkeypatch.delenv("MEMORY_LAB_EVENTS", raising=False)
    try:
        rec = v2.build_diagnostic_record(
            tenant_id="tenant-a",
            trace_id="trace-off-1",
            source="playground",
            engine="mem0_oss",
        )
        assert lab.record_release_b_diagnostic(rec) is False
        assert store.list_diagnostics(tenant_id="tenant-a") == []

        # Enable, then pass invalid payload / secret metadata -> never raises
        monkeypatch.setenv("MEMORY_LAB_V2", "1")
        assert lab.record_release_b_diagnostic({"not": "a record"}) is False
        assert lab.record_release_b_diagnostic(rec, metadata={"preset_id": "sk-plaintextsecret1234"}) is False
        assert store.list_diagnostics(tenant_id="tenant-a") == []
    finally:
        lab.set_release_b_store_for_tests(None)
        store.close()


def test_all_nine_failure_categories_derived_deterministically():
    cases = [
        ("write_eligibility", "eligibility_blocked", "settled", "conversation_understanding"),
        ("extraction", "extraction_empty", "settled", "memory_writing"),
        ("validation", "validation_rejected", "settled", "validation"),
        ("storage", "storage_unavailable", "settled", "storage"),
        ("retrieval", "retrieval_empty", "settled", "retrieval"),
        ("prompt_inclusion", "prompt_omitted_memory", "settled", "context_assembly"),
        ("final_answer", "wrong_answer", "settled", "reply_generation"),
        ("extraction", "provider_unavailable", "unresolved", "provider_transport"),
        ("write_eligibility", "budget_blocked", "blocked", "spending_protection"),
    ]
    seen = set()
    for stage, reason, ledger_status, expected in cases:
        rec = v2.build_diagnostic_record(
            tenant_id="tenant-a",
            trace_id=f"tr-{expected}",
            source="saved_eval",
            engine="mem0_oss",
            ledger_status=ledger_status,
            operation_completed=(ledger_status == "settled"),
            stage_verdicts=_verdicts({stage: {"verdict": "fail", "native_stage": stage, "reason_code": reason}}),
        )
        derived = v2.derive_failure_category(rec)
        assert derived == expected, f"Expected {expected} for ({stage}, {reason}), got {derived}"
        seen.add(derived)
    assert seen == set(v2.FAILURE_CATEGORIES)
    assert len(v2.FAILURE_CATEGORIES) == 9

    # Completed op with not_evaluated final_answer produces None (no invented failure or pass)
    clean = v2.build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="tr-clean",
        source="connected_api",
        engine="mem0_oss",
        operation_completed=True,
        ledger_status="settled",
        stage_verdicts=_verdicts({"final_answer": {"verdict": "not_evaluated", "native_stage": "final_reply", "reason_code": None}}),
    )
    assert v2.derive_failure_category(clean) is None


def test_full_e2e_auth_source_separation_billing_dedup_reviews_and_deletion(env_setup):
    client, store, app, current_user, db_file = env_setup

    # 1. Emit real records across sources with replayed billing_operation_id + metadata
    r_reserved = v2.build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-live-1",
        turn_id="t1",
        source="connected_api",
        engine="mem0_oss",
        configuration_version="v1",
        requested_model="deepseek/deepseek-v4.1-flash-1214",
        actual_model="deepseek/deepseek-v4.1-flash-1214",
        route_id="openrouter",
        funding_source="anril_managed",
        timings_ms={"retrieval": 25, "reply_generation": 410},
        token_usage={"input": 400, "output": 80, "cached": 100},
        ledger_status="reserved",
        billing_operation_id="op-live-dup",
        operation_completed=False,
        cost_usd_reference=0.015,
        agent_id="agent-1",
        conversation_id="conv-1",
        message_id="msg-1",
        end_user_hash="uhash-1",
        created_at="2026-12-23T05:00:00+00:00",
        stage_verdicts=_verdicts({"final_answer": {"verdict": "not_evaluated", "native_stage": "final_reply", "reason_code": None}}),
    )
    r_settled = v2.build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-live-2",
        turn_id="t1",
        source="connected_api",
        engine="mem0_oss",
        configuration_version="v1",
        requested_model="deepseek/deepseek-v4.1-flash-1214",
        actual_model="google/gemini-3.8-flash",
        route_id="openrouter",
        funding_source="anril_managed",
        timings_ms={"retrieval": 22, "reply_generation": 380},
        token_usage={"input": 400, "output": 80, "cached": 100},
        fallback_reason="model_mismatch",
        ledger_status="settled",
        billing_operation_id="op-live-dup",
        operation_completed=True,
        cost_usd_reference=0.015,
        agent_id="agent-1",
        conversation_id="conv-1",
        message_id="msg-2",
        end_user_hash="uhash-1",
        created_at="2026-12-23T05:00:10+00:00",
        stage_verdicts=_verdicts({"final_answer": {"verdict": "fail", "native_stage": "final_reply", "reason_code": "model_mismatch"}}),
    )
    r_demo = v2.build_diagnostic_record(
        tenant_id="tenant-a",
        trace_id="trace-demo-1",
        turn_id="t1",
        source="demo",
        engine="ninai",
        configuration_version="unified",
        route_id="openrouter",
        funding_source="customer_byok",
        ledger_status="settled",
        billing_operation_id="op-demo-99",
        operation_completed=True,
        cost_usd_reference=9.99,
        created_at="2026-12-23T05:01:00+00:00",
        stage_verdicts=_verdicts({"storage": {"verdict": "fail", "native_stage": "storage", "reason_code": "storage_unavailable"}}),
    )
    r_tenant_b = v2.build_diagnostic_record(
        tenant_id="tenant-b",
        trace_id="trace-b-1",
        turn_id="t1",
        source="playground",
        engine="mem0_oss",
        ledger_status="settled",
        billing_operation_id="op-b-1",
        operation_completed=True,
        cost_usd_reference=0.5,
    )

    assert lab.record_release_b_diagnostic(
        r_reserved,
        metadata={
            "requested_engine": "mem0_oss",
            "preset_id": "balanced",
            "writer_mode": "inline",
            "extraction_timing": "post_reply",
            "memory_outcomes": {"add": 1, "update": 0, "delete": 0, "noop": 2},
            "retrieved_evidence_count": 2,
            "retrieved_evidence_ids": ["mem-1", "mem-2"],
            "fallback_attempts": 0,
            "queue_status": "queued",
            "reserved_cost_usd_reference": 0.015,
            "credential_owner": "anril_managed",
        },
    ) is True
    assert lab.record_release_b_diagnostic(
        r_settled,
        create_blind_batch_id="batch-1",
        assigned_reviewers=["dev-a"],
    ) is True
    assert lab.record_release_b_diagnostic(r_demo) is True
    assert lab.record_release_b_diagnostic(r_tenant_b) is True

    # Confirm SQLite file durability by reopening a new store instance
    reopened = v2.ReleaseBDiagnosticStore(db_file)
    try:
        assert len(reopened.list_diagnostics(tenant_id="tenant-a")) == 3
    finally:
        reopened.close()

    # 2. Unauthenticated / non-developer denied 403
    def _deny():
        raise HTTPException(403, "Developer access required")

    app.dependency_overrides[get_developer] = _deny
    assert client.get("/api/v1/developer/memory-lab/v2/diagnostics?tenant_id=tenant-a").status_code == 403
    assert client.get("/api/v1/developer/memory-lab/v2/summary?tenant_id=tenant-a").status_code == 403
    assert client.get("/api/v1/developer/memory-lab/v2/blind-items?tenant_id=tenant-a").status_code == 403

    # 3. Cross-tenant reader denied 404
    app.dependency_overrides[get_developer] = lambda: current_user
    current_user["user_id"] = "dev-a"
    res_cross = client.get("/api/v1/developer/memory-lab/v2/diagnostics?tenant_id=tenant-b")
    assert res_cross.status_code == 404
    assert res_cross.headers["cache-control"] == "private, no-store"

    # 4. Authorised diagnostics query with source & engine filters + metadata intact
    res_diag = client.get("/api/v1/developer/memory-lab/v2/diagnostics?tenant_id=tenant-a&source=connected_api&engine=mem0_oss")
    assert res_diag.status_code == 200
    assert res_diag.headers["cache-control"] == "private, no-store"
    diag_body = res_diag.json()
    assert diag_body["count"] == 2
    assert all(item["record"]["source"] == "connected_api" for item in diag_body["items"])
    live_meta_item = next(i for i in diag_body["items"] if i["record"]["trace_id"] == "trace-live-1")
    assert live_meta_item["metadata"]["memory_outcomes"]["add"] == 1
    assert live_meta_item["metadata"]["preset_id"] == "balanced"
    assert live_meta_item["record"]["stage_verdicts"]["final_answer"]["verdict"] == "not_evaluated"
    assert "sk-" not in res_diag.text

    # 5. Summary: billing deduped, sources strictly separated, customer_invoice=False, 9 categories present
    res_sum = client.get("/api/v1/developer/memory-lab/v2/summary?tenant_id=tenant-a")
    assert res_sum.status_code == 200
    assert res_sum.headers["cache-control"] == "private, no-store"
    sum_body = res_sum.json()
    assert sum_body["customer_invoice"] is False
    assert sum_body["attribution_kind"] == "internal_reference_only"
    assert sum_body["has_simulated_data"] is True
    assert set(sum_body["failure_breakdown"].keys()) == set(v2.FAILURE_CATEGORIES)
    assert sum_body["by_source"]["connected_api"]["replayed_duplicates_removed"] == 1
    assert sum_body["by_source"]["connected_api"]["confirmed_cost_usd_reference"] == pytest.approx(0.015)
    assert sum_body["by_source"]["connected_api"]["total_reference_cost_usd"] == pytest.approx(0.015)
    assert sum_body["by_source"]["demo"]["confirmed_cost_usd_reference"] == pytest.approx(9.99)
    assert sum_body["by_source"]["demo"]["failure_breakdown"]["storage"] == 1
    assert sum_body["by_source"]["connected_api"]["failure_breakdown"]["provider_transport"] == 1

    # 6. Blind items hide engine/model/trace/native stage names
    res_blind = client.get("/api/v1/developer/memory-lab/v2/blind-items?tenant_id=tenant-a")
    assert res_blind.status_code == 200
    assert res_blind.headers["cache-control"] == "private, no-store"
    blind_items = res_blind.json()["items"]
    assert len(blind_items) == 1
    blind_item = blind_items[0]
    blind_serialized = json.dumps(blind_item)
    for forbidden in ("engine", "requested_model", "actual_model", "trace_id", "route_id", "funding_source", "native_stage"):
        assert forbidden not in blind_item
    assert "mem0_oss" not in blind_serialized
    assert "gemini-3.8-flash" not in blind_serialized

    # 7. Blind review submission: wrong version -> 409, wrong reviewer -> 403, valid -> 200
    bad_ver = client.post(
        "/api/v1/developer/memory-lab/v2/reviews",
        json={
            "tenant_id": "tenant-a",
            "blind_id": blind_item["blind_id"],
            "record_version": 99,
            "record_digest": blind_item["record_digest"],
            "final_answer_verdict": "fail",
        },
    )
    assert bad_ver.status_code == 409

    # Spoofed reviewer_id rejected
    spoof = client.post(
        "/api/v1/developer/memory-lab/v2/reviews",
        json={
            "tenant_id": "tenant-a",
            "blind_id": blind_item["blind_id"],
            "record_version": blind_item["record_version"],
            "record_digest": blind_item["record_digest"],
            "final_answer_verdict": "fail",
            "reviewer_id": "dev-a2",
        },
    )
    assert spoof.status_code == 403

    # Unassigned reader dev-a2 denied blind item & review submission
    current_user["user_id"] = "dev-a2"
    assert client.get("/api/v1/developer/memory-lab/v2/blind-items?tenant_id=tenant-a").json()["items"] == []
    unassigned = client.post(
        "/api/v1/developer/memory-lab/v2/reviews",
        json={
            "tenant_id": "tenant-a",
            "blind_id": blind_item["blind_id"],
            "record_version": blind_item["record_version"],
            "record_digest": blind_item["record_digest"],
            "final_answer_verdict": "fail",
        },
    )
    assert unassigned.status_code == 403

    # Assigned reviewer submits & revokes own review
    current_user["user_id"] = "dev-a"
    ok_rev = client.post(
        "/api/v1/developer/memory-lab/v2/reviews",
        json={
            "tenant_id": "tenant-a",
            "blind_id": blind_item["blind_id"],
            "record_version": blind_item["record_version"],
            "record_digest": blind_item["record_digest"],
            "final_answer_verdict": "fail",
            "reason_code": "model_mismatch",
        },
    )
    assert ok_rev.status_code == 200
    assert ok_rev.json()["status"] == "active"

    # Cross-reviewer revoke denied
    current_user["user_id"] = "dev-a2"
    bad_revoke = client.post(
        "/api/v1/developer/memory-lab/v2/reviews",
        json={
            "tenant_id": "tenant-a",
            "blind_id": blind_item["blind_id"],
            "record_version": blind_item["record_version"],
            "record_digest": blind_item["record_digest"],
            "final_answer_verdict": "fail",
            "reviewer_id": "dev-a",
            "action": "revoke",
        },
    )
    assert bad_revoke.status_code == 403

    # 8. Deletion propagation removes diagnostic AND blind item/reviews/events
    current_user["user_id"] = "dev-a"
    del_res = client.delete("/api/v1/developer/memory-lab/v2/traces/trace-live-2?tenant_id=tenant-a")
    assert del_res.status_code == 200
    assert del_res.headers["cache-control"] == "private, no-store"
    deleted = del_res.json()["deleted"]
    assert deleted["diagnostics"] == 1
    assert deleted["blind_items"] == 1
    assert deleted["blind_reviews"] == 1
    assert deleted["blind_events"] >= 1

    # Confirm trace is gone from both diagnostics & blind-items, while tenant-b stays untouched
    after_diag = client.get("/api/v1/developer/memory-lab/v2/diagnostics?tenant_id=tenant-a").json()
    assert {i["record"]["trace_id"] for i in after_diag["items"]} == {"trace-live-1", "trace-demo-1"}
    assert client.get("/api/v1/developer/memory-lab/v2/blind-items?tenant_id=tenant-a").json()["items"] == []
    assert len(store.list_diagnostics(tenant_id="tenant-b")) == 1


@pytest.mark.parametrize("scope", [{"conversations": ["c1"]}, {"agent": "a1"}, {"tenant_wide": True}])
def test_normal_erasure_also_clears_v2_and_prevents_delayed_writes(env_setup, monkeypatch, scope):
    _, store, *_ = env_setup
    monkeypatch.delenv("MEMORY_LAB_TENANTS")
    def record(tenant, n):
        return v2.build_diagnostic_record(
            tenant_id=tenant, trace_id=f"trace-{n}", turn_id="turn1",
            source="connected_api", engine="mem0_oss", agent_id=f"a{n}",
            conversation_id=f"c{n}", stage_verdicts=_verdicts())
    first = record("tenant-a", 1)
    store.record_turn_diagnostic(first, create_blind_batch_id="b1", assigned_reviewers=["dev-a"])
    store.record_turn_diagnostic(record("tenant-a", 2))
    store.record_turn_diagnostic(record("tenant-b", 1))
    from dataclasses import replace
    separate = replace(first, trace_id="independent")
    store.review_store.create_batch("tenant-a", "separate", [separate], assigned_reviewers=["dev-a"])
    monkeypatch.setenv("MEMORY_LAB_V2", "0")
    monkeypatch.setenv("MEMORY_LAB_EVENTS", "0")
    lab.erase("tenant-a", **scope)
    assert len(store.list_records(tenant_id="tenant-a")) == (0 if "tenant_wide" in scope else 1)
    assert len(store.list_records(tenant_id="tenant-b")) == 1
    with v2._lab_scope(store, "tenant-a"):
        assert not store._conn.execute("SELECT 1 FROM blind_items WHERE tenant_id=?", ("tenant-a",)).fetchone()
    with pytest.raises(v2.MemoryLabV2Error, match="erased"):
        store.record_turn_diagnostic(first)
    with pytest.raises(v2.MemoryLabV2Error, match="erased"):
        store.review_store.create_batch("tenant-a", "late", [first], assigned_reviewers=["dev-a"])


@pytest.mark.parametrize("by_user", [True, False])
def test_direct_erasure_prevents_recreation(env_setup, by_user):
    _, store, *_ = env_setup
    record = v2.build_diagnostic_record(tenant_id="t", trace_id="trace1", turn_id="turn1",
                                        source="connected_api", engine="mem0_oss",
                                        end_user_hash="userhash", stage_verdicts=_verdicts())
    store.record_turn_diagnostic(record)
    if by_user:
        store.delete_by_end_user_hash(tenant_id="t", end_user_hash="userhash")
    else:
        store.delete_trace(tenant_id="t", trace_id="trace1")
    with pytest.raises(v2.MemoryLabV2Error, match="erased"):
        store.record_turn_diagnostic(record)


@pytest.mark.parametrize("by_user", [True, False])
def test_direct_erasure_also_stops_late_blind_copies_and_leaves_others_alone(env_setup, by_user):
    _, store, *_ = env_setup
    def record(tenant, trace, user):
        return v2.build_diagnostic_record(tenant_id=tenant, trace_id=trace, turn_id="turn1", source="connected_api",
                                          engine="mem0_oss", end_user_hash=user, stage_verdicts=_verdicts())
    gone = record("t", "trace1", "userhash")
    # erased before anything was saved: a write still in flight must not land afterwards
    if by_user:
        store.delete_by_end_user_hash(tenant_id="t", end_user_hash="userhash")
        blocked = [gone, record("t", "trace9", "userhash")]          # any trace of that person
        allowed = [record("t", "trace1", "someone"), record("t", "trace2", None), record("u", "trace1", "userhash")]
    else:
        store.delete_trace(tenant_id="t", trace_id="trace1")
        blocked = [gone]
        allowed = [record("t", "trace9", "userhash"), record("t", "trace2", None), record("u", "trace1", "userhash")]
    for n, late in enumerate(blocked):
        with pytest.raises(v2.MemoryLabV2Error, match="erased"):
            store.record_turn_diagnostic(late)
        with pytest.raises(v2.MemoryLabV2Error, match="erased"):
            store.create_blind_batch("t", f"late{n}", [late], assigned_reviewers=["dev-a"])
        with pytest.raises(v2.ReviewNotFoundError):                  # the refused batch left nothing behind
            store.review_store.list_blind_batch("t", f"late{n}", reviewer_id="dev-a")
    for ok in allowed:
        store.record_turn_diagnostic(ok)
    with v2._lab_scope(store, "t"):                                   # markers hold hashes, never the ids
        kept = [r["scope_hash"] for r in store._conn.execute("SELECT scope_hash FROM lab_erased_scopes WHERE tenant_id='t'")]
    assert kept and all(len(k) == 64 and "userhash" not in k and "trace1" not in k for k in kept)


def test_erasure_covers_older_review_copies_that_name_no_scope(env_setup, monkeypatch):
    _, store, *_ = env_setup
    monkeypatch.delenv("MEMORY_LAB_TENANTS")
    def record(trace, agent):
        return v2.build_diagnostic_record(tenant_id="t", trace_id=trace, turn_id="turn1", source="connected_api",
                                          engine="mem0_oss", agent_id=agent, stage_verdicts=_verdicts())
    other = record("known", "a2")
    store.record_turn_diagnostic(other)
    store.create_blind_batch("t", "old", [record("orphan", "a1"), other], assigned_reviewers=["dev-a"])
    with v2._lab_scope(store, "t"):
        store._conn.execute("DELETE FROM lab_blind_scopes WHERE tenant_id='t'")      # as saved by the older version
        store._conn.commit()
    lab.erase("t", agent="a1")
    with v2._lab_scope(store, "t"):
        left = {r["trace_id"] for r in store._conn.execute("SELECT trace_id FROM blind_items WHERE tenant_id='t'")}
    assert left == {"known"}                                          # a2's own copy is attributable, so it stays
