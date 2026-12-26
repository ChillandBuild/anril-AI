"""A migration runs only under an Anril admin's approval of exactly the plan that was shown, once."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.companion.agent_config import PermissionDeniedError
from app.companion.migration import InMemorySourceBackend, MigrationPlanRequest, MigrationService, RetrievalProbe
from app.companion.migration.service import MigrationApprovalError
from tests.test_release_b_migration_e2e import ADMIN, NOW, OWNER_A, _embed, _policy

AT = datetime.fromisoformat(NOW)
PROBES = [RetrievalProbe(probe_id="p1", client_id="c1", query="Chennai", expected_record_ids=("r1",))]


def _svc(tmp_path: Path, migration_id="mig-ap-1", target="mem0_oss"):
    backend = InMemorySourceBackend()
    backend.seed_card_v1([{
        "id": "r1", "tenant_id": "tenant-a", "companion_id": "agent-1", "end_user_id": "c1",
        "section": "profile", "text": "Lives in Chennai", "status": "active",
        "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:00:00+00:00",
        "source_message_id": "m1"}])
    svc = MigrationService(tmp_path / "mig.sqlite", source_backend=backend)
    svc.preview(MigrationPlanRequest(migration_id=migration_id, tenant_id="tenant-a", agent_id="agent-1",
                                     source_engine="card", target_engine=target, policy=_policy("tenant-a"),
                                     embedding_route="google_byok", now_iso=NOW), actor=OWNER_A)
    return svc


def _run(svc, approval_id, **kw):
    args = dict(approval_id=approval_id, actor=ADMIN, tenant_id="tenant-a", agent_id="agent-1",
                embedder=_embed, probes=PROBES, now=AT)
    args.update(kw)
    return svc.execute_approved("mig-ap-1", **args)


def test_an_approved_plan_runs_once_and_cuts_over(tmp_path):
    svc = _svc(tmp_path)
    ap = svc.issue_approval("mig-ap-1", actor=ADMIN, expected_fingerprint=svc.plan_fingerprint("mig-ap-1"), now=AT)
    out = _run(svc, ap["approval_id"])
    assert (out["status"], out["active_engine"], out["paid_calls"]) == ("cut_over", "mem0_oss", 1)
    with pytest.raises(MigrationApprovalError) as again:
        _run(svc, ap["approval_id"])
    assert again.value.reason == "approval_used"


def test_only_an_anril_admin_approves_or_runs(tmp_path):
    svc = _svc(tmp_path)
    fp = svc.plan_fingerprint("mig-ap-1")
    with pytest.raises(PermissionDeniedError):
        svc.issue_approval("mig-ap-1", actor=OWNER_A, expected_fingerprint=fp, now=AT)
    ap = svc.issue_approval("mig-ap-1", actor=ADMIN, expected_fingerprint=fp, now=AT)
    with pytest.raises(PermissionDeniedError):
        _run(svc, ap["approval_id"], actor=OWNER_A)


def test_an_approval_for_a_plan_that_changed_is_refused(tmp_path):
    svc = _svc(tmp_path)
    with pytest.raises(MigrationApprovalError) as stale:
        svc.issue_approval("mig-ap-1", actor=ADMIN, expected_fingerprint="0" * 64, now=AT)
    assert stale.value.reason == "plan_changed"
    ap = svc.issue_approval("mig-ap-1", actor=ADMIN, expected_fingerprint=svc.plan_fingerprint("mig-ap-1"), now=AT)
    import json
    with svc._tx() as conn:                                   # the plan is edited after approval
        plan = json.loads(conn.execute("SELECT plan_json FROM migrations WHERE migration_id='mig-ap-1'")
                          .fetchone()[0])
        plan["eligible_record_ids"] = list(plan["eligible_record_ids"]) + ["r-added-later"]
        conn.execute("UPDATE migrations SET plan_json = ? WHERE migration_id='mig-ap-1'", (json.dumps(plan),))
    with pytest.raises(MigrationApprovalError) as changed:
        _run(svc, ap["approval_id"])
    assert changed.value.reason == "plan_changed"


@pytest.mark.parametrize("kw, reason", [
    ({"agent_id": "agent-2"}, "approval_scope_mismatch"),
    ({"tenant_id": "tenant-b"}, "approval_scope_mismatch"),
    ({"now": AT + timedelta(hours=1)}, "approval_expired"),
    ({"approval_id": "mapr_unknown"}, "approval_missing"),
])
def test_an_approval_never_stretches_to_other_parameters(tmp_path, kw, reason):
    svc = _svc(tmp_path)
    ap = svc.issue_approval("mig-ap-1", actor=ADMIN, expected_fingerprint=svc.plan_fingerprint("mig-ap-1"),
                            ttl_seconds=900, now=AT)
    with pytest.raises(MigrationApprovalError) as refused:
        options = kw.copy()  # pytest shares the same parameter across both storage backends
        _run(svc, options.pop("approval_id", ap["approval_id"]), **options)
    assert refused.value.reason == reason


def test_more_paid_calls_than_approved_stops_the_copy(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    ap = svc.issue_approval("mig-ap-1", actor=ADMIN, expected_fingerprint=svc.plan_fingerprint("mig-ap-1"), now=AT)
    with svc._tx() as conn:
        conn.execute("UPDATE migration_run_approvals SET max_embedding_calls = 0 WHERE approval_id = ?",
                     (ap["approval_id"],))
    calls = []
    out_or_err = None
    try:
        out_or_err = _run(svc, ap["approval_id"], embedder=lambda rec: calls.append(rec) or _embed(rec))
    except Exception as exc:
        out_or_err = exc
    assert calls == []                                          # nothing paid beyond the approval
    assert not (isinstance(out_or_err, dict) and out_or_err.get("status") == "cut_over")


# --- the admin routes --------------------------------------------------------------------------------

PROBE_BODY = [{"probe_id": "p1", "client_id": "c1", "query": "Chennai", "expected_record_ids": ["r1"]}]


def test_routes_refuse_non_admins_and_run_nothing_while_release_b_is_off(tmp_path):
    """Probes are bound into the approval (not sent at execute). A stale fingerprint through the routes
    is covered on the real running services in test_release_b_jothidar_migration_e2e."""
    from app.routes import release_b_config
    from tests.test_release_b_routes import _make_app
    svc = _svc(tmp_path)
    release_b_config.set_migration_service_for_tests(svc)
    try:
        base = "/api/v1/operator/clients/tenant-a/agents/agent-1/migrations/mig-ap-1"
        owner_client, _ = _make_app(is_admin=False)
        assert owner_client.get(f"{base}/fingerprint").status_code == 403
        assert owner_client.post(f"{base}/approval", json={"fingerprint": "0" * 64,
                                                           "probes": PROBE_BODY}).status_code == 403
        assert owner_client.post(f"{base}/execute", json={"approval_id": "mapr_12345678"}).status_code == 403

        admin, _ = _make_app(is_admin=True)
        release_b_config.set_migration_service_for_tests(svc)
        fp = admin.get(f"{base}/fingerprint").json()["fingerprint"]
        other = admin.get("/api/v1/operator/clients/tenant-b/agents/agent-1/migrations/mig-ap-1/fingerprint")
        assert other.status_code == 404                     # another client's path never sees this plan
        assert admin.post(f"{base}/approval", json={"fingerprint": fp}).status_code == 422   # probes required
        ap = admin.post(f"{base}/approval", json={"fingerprint": fp, "probes": PROBE_BODY})
        assert ap.status_code == 503                        # Release B is not running in this test
        run = admin.post(f"{base}/execute", json={"approval_id": "mapr_12345678"})
        assert run.status_code == 503
        assert admin.post(f"{base}/execute", json={"approval_id": "mapr_12345678",
                                                   "probes": PROBE_BODY}).status_code == 422  # old shape refused
        assert svc.get_report("tenant-a", "agent-1", actor=ADMIN)["status"] != "cut_over"
    finally:
        release_b_config.set_migration_service_for_tests(None)


def test_running_a_migration_is_refused_until_the_copy_reaches_the_live_engine(tmp_path, monkeypatch):
    """Without a live engine that can import, cutting over would leave the agent on an engine with none
    of its memories. Approval and execute both refuse and change nothing."""
    from app.companion import release_b_bootstrap
    from app.routes import release_b_config
    from tests.test_release_b_routes import _make_app
    svc = _svc(tmp_path)
    from types import SimpleNamespace
    running = SimpleNamespace(gateway=object(), ledger=object(), config_store=object(),
                              data_dir=tmp_path, engines={})                    # no engine can import
    monkeypatch.setattr(release_b_bootstrap, "services", lambda: running)     # Release B "running"
    admin, _ = _make_app(is_admin=True)
    release_b_config.set_migration_service_for_tests(svc)
    try:
        base = "/api/v1/operator/clients/tenant-a/agents/agent-1/migrations/mig-ap-1"
        ap = admin.post(f"{base}/approval", json={"fingerprint": svc.plan_fingerprint("mig-ap-1"),
                                                  "probes": PROBE_BODY})
        assert ap.status_code == 409 and ap.json()["detail"]["code"] == "migration_import_not_available"
        run = admin.post(f"{base}/execute", json={"approval_id": "mapr_12345678"})
        assert run.status_code == 409 and run.json()["detail"]["code"] == "migration_import_not_available"
        report = svc.get_report("tenant-a", "agent-1", actor=ADMIN)
        assert report["status"] != "cut_over"
    finally:
        release_b_config.set_migration_service_for_tests(None)


def test_the_old_copy_and_cut_over_method_never_moves_a_live_agent(tmp_path):
    from app.companion.agent_config import AgentConfigStore
    svc = _svc(tmp_path)
    ap = svc.issue_approval("mig-ap-1", actor=ADMIN, expected_fingerprint=svc.plan_fingerprint("mig-ap-1"), now=AT)
    with pytest.raises(MigrationApprovalError) as refused:
        _run(svc, ap["approval_id"], config_store=AgentConfigStore())
    assert refused.value.reason == "use_live_migration_runner"
