"""Regression tests for every HIGH & MEDIUM finding from the Independent Security Review."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion.agent_config import Actor, AgentConfigStore, ClientPolicy, ConfigError, CredentialRef, UNITS_PER_USD
from app.companion.gateway.credentials import CredentialIsolationError, CredentialVault
from app.companion.gateway.ledger import SpendingLedger
from app.companion.migration.copier import EngineNamespaceStore
from app.companion.migration.cutover import CutoverApproval, CutoverController
from app.companion.migration.planner import MemoryRecord, MigrationPlanRequest, plan_migration
from app.companion.migration.rollback import execute_rollback
from app.companion.migration.verifier import RetrievalProbe, verify_migration
from app.routes import release_b_config

ADMIN = Actor(user_id="admin-1", role="system_admin")
OWNER_A = Actor(user_id="owner-a", role="tenant_owner", tenant_id="tenant-a")


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


@pytest.fixture(autouse=True)
def _offline_migration_source():
    """Preview reads source memories; keep it in memory so no test reaches Supabase."""
    from app.companion.migration.service import MigrationService
    from app.companion.migration.source_reader import InMemorySourceBackend
    from app.routes import release_b_config

    release_b_config.set_migration_service_for_tests(
        MigrationService(source_backend=InMemorySourceBackend())
    )
    yield
    release_b_config.set_migration_service_for_tests(None)


def test_high1_rollback_preserves_post_cutover_suppression():
    cfg = AgentConfigStore()
    cfg.put_policy(
        ClientPolicy(
            tenant_id="tenant-a",
            allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
            allowed_writer_models=("openai/gpt-6-luna",),
            allowed_engines=("mem0_oss",),
            allowed_presets=("balanced",),
        ),
        ADMIN,
    )
    cfg.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    ns_store = EngineNamespaceStore()
    prev_ns = "legacy_card_agent-1"
    curr_ns = "migration_mig1_agent-1"

    r_sup = MemoryRecord(record_id="r-sup", tenant_id="tenant-a", agent_id="agent-1", client_id="c1", text="Private medical note")
    r_ok = MemoryRecord(record_id="r-ok", tenant_id="tenant-a", agent_id="agent-1", client_id="c1", text="Likes filter coffee")
    for r in (r_sup, r_ok):
        ns_store.put_record(prev_ns, r)
        ns_store.put_record(curr_ns, r)

    ctrl = CutoverController()
    ctrl.register_agent(tenant_id="tenant-a", agent_id="agent-1", engine="mem0_oss", namespace=prev_ns)
    report = verify_migration(
        migration_id="mig1",
        tenant_id="tenant-a",
        agent_id="agent-1",
        source_namespace=prev_ns,
        target_namespace=curr_ns,
        store=ns_store,
        probes=[RetrievalProbe(probe_id="p1", client_id="c1", query="coffee", expected_record_ids=("r-ok",))],
        require_restart_check=False,
    )
    assert report.passed, report.failure_reasons
    ctrl.execute_cutover(
        tenant_id="tenant-a",
        agent_id="agent-1",
        target_engine="mem0_oss",
        report=report,
        approval=CutoverApproval(
            migration_id="mig1",
            tenant_id="tenant-a",
            agent_id="agent-1",
            approved=True,
            approved_by=OWNER_A.user_id,
            actor_role=OWNER_A.role,
            approved_at="2026-12-23T06:00:00+00:00",
        ),
        actor=OWNER_A,
        config_store=cfg,
        rollback_window_hours=24,
        cutover_at="2026-12-23T06:00:00+00:00",
    )

    # Post-cutover: suppress r-sup in curr_ns
    ns_store.put_record(curr_ns, MemoryRecord(**{**r_sup.to_dict(), "suppressed": True, "updated_at": "2026-12-23T06:05:00+00:00"}))

    execute_rollback(
        tenant_id="tenant-a",
        agent_id="agent-1",
        store=ns_store,
        controller=ctrl,
        actor=OWNER_A,
        approved=True,
        config_store=cfg,
        now="2026-12-23T06:10:00+00:00",
    )

    active_ids = {r.record_id for r in ns_store.list_records(prev_ns, "tenant-a", "agent-1", include_excluded=False)}
    assert active_ids == {"r-ok"}
    assert ns_store.get_record(prev_ns, "tenant-a", "agent-1", "r-sup").suppressed is True


def test_high4_byok_workspace_uniqueness_survives_fresh_vault(tmp_path):
    db_file = tmp_path / "cfg.sqlite3"
    store = AgentConfigStore(db_file)
    vault1 = CredentialVault(config_store=store)
    vault1.store_credential(
        tenant_id="tenant-a",
        owner_type="customer_byok",
        provider="openrouter",
        route_id="openrouter",
        plaintext_key="sk-tenant-a-fake-key-1234",
        workspace_tag="ws-shared-conflict",
        isolation_verified=True,
        actor=ADMIN,
    )
    # Simulate restart with a brand new CredentialVault instance reading the same durable store
    vault2 = CredentialVault(config_store=AgentConfigStore(db_file))
    with pytest.raises(CredentialIsolationError):
        vault2.store_credential(
            tenant_id="tenant-b",
            owner_type="customer_byok",
            provider="openrouter",
            route_id="openrouter",
            plaintext_key="sk-tenant-b-fake-key-5678",
            workspace_tag="ws-shared-conflict",
            isolation_verified=True,
            actor=ADMIN,
        )


def test_medium5_7_9_13_routes_and_ledger_guards(monkeypatch, tmp_path):
    # Ledger terminal state immutability on reconcile_actual
    ledger = SpendingLedger(tmp_path / "ledger.sqlite3")
    ledger.configure_budget("tenant-a", daily_limit_pico=10 * UNITS_PER_USD)
    res = ledger.reserve(
        idempotency_key="idem-term-1",
        tenant_id="tenant-a",
        agent_id="a1",
        request_id="req-term-1",
        role="reply",
        provider="openrouter",
        route_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1214",
        funding_source="anril_managed",
        estimated_pico=1000,
    )
    s1 = ledger.settle(res.reservation_id, actual_pico=500, http_status=200, event_id="evt-1")
    assert s1.state == "settled"
    s2 = ledger.reconcile(
        res.reservation_id,
        action="reconcile_actual",
        actor_id="admin-1",
        reason_code="late_overwrite",
        actual_pico=99999,
        event_id="evt-2",
    )
    assert s2.status == "already_settled"
    assert ledger.get_reservation(res.reservation_id).actual_pico == 500

    # Secret pattern rejected inside workspace_tag
    store = AgentConfigStore()
    with pytest.raises(ConfigError, match="workspace_tag"):
        store.register_credential_ref(
            CredentialRef(
                id="bad-ws",
                tenant_id="tenant-a",
                owner_type="customer_byok",
                provider="openrouter",
                route_id="openrouter",
                secret_ref="vault://tenant-a/ok",
                masked_tail="1234",
                workspace_tag="sk-leakedkey1234567890",
            ),
            ADMIN,
        )

    # Production fail-closed when ANRIL_RELEASE_B_CONFIG_DB is unset
    release_b_config.set_config_store_for_tests(None)
    monkeypatch.delenv("ANRIL_RELEASE_B_CONFIG_DB", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(Exception) as excinfo:
        release_b_config.get_config_store()
    assert getattr(excinfo.value, "status_code", None) == 503

    # Strict extra="forbid" & required expected_version & aligned MigrationPreviewReport
    monkeypatch.delenv("ENVIRONMENT")  # synthetic routes below use local test data
    store2 = AgentConfigStore()
    release_b_config.set_config_store_for_tests(store2)
    app = FastAPI()

    async def _fake_tenant():
        return {"tenant_id": "tenant-a", "role": "tenant_owner", "user_id": "owner-a"}

    async def _fake_admin():
        return {"user_id": "admin-1", "role": "system_admin"}

    app.dependency_overrides[release_b_config.require_companions_manage] = _fake_tenant
    app.dependency_overrides[release_b_config.get_system_admin] = _fake_admin
    app.include_router(release_b_config.operator_ai_policy_router, prefix="/api/v1/operator")
    app.include_router(release_b_config.companion_config_router, prefix="/api/v1/companions")
    client = TestClient(app)

    # Missing expected_version on PUT /ai-policy rejected (422)
    assert client.put("/api/v1/operator/clients/tenant-a/ai-policy", json={
        "allowed_reply_models": ["deepseek/deepseek-v4.1-flash-1214"],
        "allowed_writer_models": ["openai/gpt-6-luna"],
        "allowed_engines": ["mem0_oss"],
        "allowed_presets": ["balanced"],
    }).status_code == 422

    # Alert threshold > 100 rejected (422)
    assert client.put("/api/v1/operator/clients/tenant-a/ai-policy", json={
        "expected_version": 0,
        "allowed_reply_models": ["deepseek/deepseek-v4.1-flash-1214"],
        "allowed_writer_models": ["openai/gpt-6-luna"],
        "allowed_engines": ["mem0_oss"],
        "allowed_presets": ["balanced"],
        "alert_thresholds_pct": [80, 150],
    }).status_code == 422

    # Valid policy save succeeds
    assert client.put("/api/v1/operator/clients/tenant-a/ai-policy", json={
        "expected_version": 0,
        "allowed_reply_models": ["deepseek/deepseek-v4.1-flash-1214"],
        "allowed_writer_models": ["openai/gpt-6-luna"],
        "allowed_engines": ["mem0_oss"],
        "allowed_presets": ["balanced"],
        "alert_thresholds_pct": [80, 95, 100],
    }).status_code == 200

    # Extra unknown field injected on POST /config rejected (422)
    fake_row = {"id": "a1", "name": "Maya", "memory_level": 2, "memory_engine": "card", "language": "ta-en"}
    with patch.object(release_b_config.companion_store, "get_companion", new=AsyncMock(return_value=fake_row)):
        assert client.post("/api/v1/companions/a1/config", json={"evil_field": "x"}).status_code == 422
        prev = client.post("/api/v1/companions/a1/config/migration/preview", json={"target_engine": "mem0_oss", "dry_run": True})
        assert prev.status_code == 200
        body = prev.json()
        assert "can_proceed" in body and body["dry_run"] is True and isinstance(body["conflicts"], list)
