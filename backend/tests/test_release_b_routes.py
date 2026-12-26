"""Integration tests for Release B FastAPI routes, RBAC, isolation, 409 conflicts, and secret guards."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion.agent_config import Actor, AgentConfigStore, ClientPolicy, UNITS_PER_USD
from app.routes import companions, release_b_config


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


def _make_app(
    *,
    tenant_id: str = "tenant-a",
    role: str = "tenant_owner",
    user_id: str = "user-a",
    is_admin: bool = False,
) -> tuple[TestClient, AgentConfigStore]:
    store = AgentConfigStore()
    release_b_config.set_config_store_for_tests(store)

    app = FastAPI()

    async def _fake_tenant():
        return {"tenant_id": tenant_id, "role": role, "user_id": user_id}

    async def _fake_admin():
        if not is_admin:
            from fastapi import HTTPException
            raise HTTPException(status_code=403, detail="Admin only")
        return {"user_id": "sys-admin", "role": "system_admin"}

    app.dependency_overrides[release_b_config.require_companions_manage] = _fake_tenant
    app.dependency_overrides[companions.require_companions_manage] = _fake_tenant
    app.dependency_overrides[release_b_config.get_system_admin] = _fake_admin

    app.include_router(release_b_config.operator_ai_policy_router, prefix="/api/v1/operator")
    app.include_router(release_b_config.companion_config_router, prefix="/api/v1/companions")
    app.include_router(companions.router, prefix="/api/v1/companions")
    return TestClient(app), store


def test_operator_routes_require_admin_and_mask_credentials():
    client, _store = _make_app(is_admin=False)
    assert client.get("/api/v1/operator/ai-policy/catalog").status_code == 403
    assert client.put("/api/v1/operator/clients/tenant-a/ai-policy", json={
        "allowed_reply_models": ["deepseek/deepseek-v4.1-flash-1214"],
        "allowed_writer_models": ["openai/gpt-6-luna"],
        "allowed_engines": ["mem0_oss"],
        "allowed_presets": ["balanced"],
    }).status_code == 403

    admin_client, _store2 = _make_app(is_admin=True)
    cat_res = admin_client.get("/api/v1/operator/ai-policy/catalog")
    assert cat_res.status_code == 200
    assert len(cat_res.json()["models"]) == 14
    assert sum(1 for m in cat_res.json()["models"] if m["can_write"]) == 9

    # Raw secret rejected
    bad_cred = admin_client.post("/api/v1/operator/clients/tenant-a/ai-policy/credentials", json={
        "owner_type": "customer_byok",
        "provider": "openrouter",
        "route_id": "openrouter",
        "secret_ref": "sk-plaintextsecret12345678",
        "masked_tail": "5678",
    })
    assert bad_cred.status_code == 422

    # Vault reference saved & masked only
    good_cred = admin_client.post("/api/v1/operator/clients/tenant-a/ai-policy/credentials", json={
        "owner_type": "customer_byok",
        "provider": "openrouter",
        "route_id": "openrouter",
        "secret_ref": "vault://tenant-a/or",
        "masked_tail": "5678",
        "workspace_tag": "ws-tenant-a",
        "isolation_verified": True,
    })
    assert good_cred.status_code == 201
    body = good_cred.json()
    assert body["masked_tail"] == "...5678"
    assert "secret_ref" not in body


def test_customer_catalog_config_conflict_and_legacy_pinning():
    client, store = _make_app(tenant_id="tenant-a", role="tenant_owner", is_admin=True)
    admin = Actor(user_id="sys-admin", role="system_admin")
    store.put_policy(
        ClientPolicy(
            tenant_id="tenant-a",
            allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214", "google/gemini-3.8-flash"),
            allowed_writer_models=("openai/gpt-6-luna",),
            allowed_engines=("mem0_oss",),
            allow_unverified_models=True,   # this test is about conflicts, not the verification gate
            allowed_presets=("balanced",),
            daily_limit_usd_pico=5 * UNITS_PER_USD,
        ),
        admin,
    )

    # Filtered catalog contains ONLY authorised models
    cat_res = client.get("/api/v1/companions/config/catalog")
    assert cat_res.status_code == 200
    assert {m["model_id"] for m in cat_res.json()["models"]} == {
        "deepseek/deepseek-v4.1-flash-1214",
        "openai/gpt-6-luna",
        "google/gemini-3.8-flash",
    }

    fake_row = {
        "id": "00000000-0000-0000-0000-000000000001",
        "name": "Maya",
        "memory_level": 2,
        "memory_engine": "card",
        "model": "google/gemini-3.1-flash-lite",
        "language": "ta-en",
    }
    with patch.object(release_b_config.companion_store, "get_companion", new=AsyncMock(return_value=fake_row)), \
         patch.object(companions.store, "get_companion", new=AsyncMock(return_value=fake_row)):
        # Before creating Release B config: legacy_pinned!
        eff_res = client.get(f"/api/v1/companions/{fake_row['id']}/config")
        assert eff_res.status_code == 200
        assert eff_res.json()["config"] is None
        assert eff_res.json()["effective"]["mode"] == "legacy_pinned"

        # Migration preview is non-mutating
        prev_res = client.post(
            f"/api/v1/companions/{fake_row['id']}/config/migration/preview",
            json={"target_engine": "mem0_oss", "dry_run": True},
        )
        assert prev_res.status_code == 200
        assert prev_res.json()["mutated"] is False
        assert prev_res.json()["retrieval_verified"] is False

        # A legacy agent cannot be configured directly
        blocked = client.post(f"/api/v1/companions/{fake_row['id']}/config", json={})
        assert blocked.status_code == 409   # a legacy agent must migrate first

        # An agent no longer on a legacy engine may be configured directly.
        fake_row["memory_engine"] = "mem0_oss"
        # Nothing is pre-chosen: an empty body is refused, and the three picks are saved as sent.
        empty = client.post(f"/api/v1/companions/{fake_row['id']}/config", json={})
        assert empty.status_code == 422 and "memory engine" in empty.json()["detail"]
        created = client.post(f"/api/v1/companions/{fake_row['id']}/config", json={
            "preset_id": "balanced", "engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
            "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"})
        assert created.status_code == 201
        assert created.json()["config"]["preset_id"] == "balanced"
        assert created.json()["config"]["engine"] == "mem0_oss"
        assert created.json()["config"]["config_version"] == 1

        # Patch with right version succeeds & switches preset to custom
        patched = client.patch(
            f"/api/v1/companions/{fake_row['id']}/config",
            json={"expected_version": 1, "reply_model_id": "google/gemini-3.8-flash"},
        )
        assert patched.status_code == 200
        assert patched.json()["config"]["config_version"] == 2
        assert patched.json()["config"]["preset_id"] == "custom"

        # Stale version returns 409
        stale = client.patch(
            f"/api/v1/companions/{fake_row['id']}/config",
            json={"expected_version": 1, "memory_enabled": False},
        )
        assert stale.status_code == 409

        # Direct engine switch via PATCH /config returns 409 requiring migration
        switch_cfg = client.patch(
            f"/api/v1/companions/{fake_row['id']}/config",
            json={"expected_version": 2, "engine": "card"},
        )
        assert switch_cfg.status_code == 409

        # A retired engine is not accepted at all
        for gone in ("ninai", "card_v2"):
            refused = client.patch(
                f"/api/v1/companions/{fake_row['id']}/config",
                json={"expected_version": 2, "engine": gone},
            )
            assert refused.status_code == 422

        # Direct engine switch via legacy PATCH /companions/{id} ALSO returns 409
        switch_legacy = client.patch(
            f"/api/v1/companions/{fake_row['id']}",
            json={"memory_engine": "card_v2"},
        )
        assert switch_legacy.status_code == 422


@pytest.mark.parametrize("getter, reset", [
    ("get_config_store", "set_config_store_for_tests"),
    ("get_migration_service", "set_migration_service_for_tests"),
])
def test_render_refuses_temporary_memory_stores(monkeypatch, getter, reset):
    """Render sets RENDER=true and neither ENVIRONMENT nor ANRIL_ENV; a restart would drop saved settings."""
    from fastapi import HTTPException

    for name in ("ENVIRONMENT", "ANRIL_ENV", "ANRIL_RELEASE_B_CONFIG_DB", "ANRIL_RELEASE_B_MIGRATION_DB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RENDER", "true")
    getattr(release_b_config, reset)(None)
    with pytest.raises(HTTPException) as refused:
        getattr(release_b_config, getter)()
    assert refused.value.status_code == 503


@pytest.mark.parametrize("url_agent, status, rolled_back", [("agent-a", 200, 1), ("agent-b", 404, 0)])
def test_rollback_only_runs_for_the_agent_that_owns_the_migration(monkeypatch, url_agent, status, rolled_back):
    calls = []

    class _Service:
        def get_report(self, tenant_id, agent_id, *, actor, migration_id=None):
            return {"status": "cutover" if agent_id == "agent-a" else "none"}

        def rollback(self, migration_id, **_kwargs):
            calls.append(migration_id)
            return type("Result", (), {"to_dict": lambda self: {"ok": True}})()

    async def _row(tenant_id, agent_id):
        return {"id": agent_id}

    client, _store = _make_app()
    monkeypatch.setattr(release_b_config.companion_store, "get_companion", _row)
    release_b_config.set_migration_service_for_tests(_Service())
    response = client.post(f"/api/v1/companions/{url_agent}/config/migration/rollback",
                           json={"migration_id": "mig-of-agent-a", "approved": True})
    assert response.status_code == status
    assert len(calls) == rolled_back


@pytest.mark.parametrize("defaults, status, saved", [("", 201, 1), ("true", 503, 0)])
def test_render_without_release_b_database_keeps_character_create_working(monkeypatch, defaults, status, saved):
    """Release B off: create works as before. Required but unavailable: refuse before writing a row."""
    for name in ("ENVIRONMENT", "ANRIL_ENV", "ANRIL_RELEASE_B_CONFIG_DB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", defaults)
    created = []

    async def _ok(*_args):
        return None

    async def _create(tenant_id, payload):
        created.append(payload)
        return {"id": "agent-new", "name": payload.name}

    client, _store = _make_app()
    monkeypatch.setenv("RENDER", "true")
    release_b_config.set_config_store_for_tests(None)
    monkeypatch.setattr(companions, "_check_tag", _ok)
    monkeypatch.setattr(companions, "_check_collection", _ok)
    monkeypatch.setattr(companions.store, "create_companion", _create)
    response = client.post("/api/v1/companions", json={"name": "Meera"})
    assert response.status_code == status, response.text
    assert len(created) == saved


def test_render_without_release_b_database_keeps_engine_switch_working(monkeypatch):
    for name in ("ENVIRONMENT", "ANRIL_ENV", "ANRIL_RELEASE_B_CONFIG_DB"):
        monkeypatch.delenv(name, raising=False)
    client, _store = _make_app()
    monkeypatch.setenv("RENDER", "true")
    release_b_config.set_config_store_for_tests(None)
    assert companions._release_b_config_store() is None


def test_rehearse_refuses_a_migration_of_another_character(monkeypatch):
    calls = []

    class _Service:
        def get_report(self, tenant_id, agent_id, *, actor, migration_id=None):
            return {"status": "none"}

        def rehearse_rollback(self, migration_id, **_kwargs):
            calls.append(migration_id)

    async def _row(tenant_id, agent_id):
        return {"id": agent_id}

    client, _store = _make_app()
    monkeypatch.setattr(release_b_config.companion_store, "get_companion", _row)
    release_b_config.set_migration_service_for_tests(_Service())
    response = client.post("/api/v1/companions/agent-b/config/migration/rollback/rehearse",
                           json={"migration_id": "mig-of-agent-a"})
    assert response.status_code == 404
    assert not calls


def test_operator_cannot_allow_sharing_that_the_running_engines_do_not_do():
    client, store = _make_app(is_admin=True)
    body = {"expected_version": 0, "allowed_reply_models": ["deepseek/deepseek-v4.1-flash-1214"],
            "allowed_writer_models": ["openai/gpt-6-luna"], "allowed_engines": ["mem0_oss"],
            "allowed_presets": ["balanced"]}
    assert client.put("/api/v1/operator/clients/tenant-a/ai-policy", json=body).status_code == 200   # control
    r = client.put("/api/v1/operator/clients/tenant-a/ai-policy",
                   json={**body, "expected_version": 1, "allow_sharing": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "sharing_not_available"
    assert store.get_policy_internal("tenant-a").allow_sharing is False


def test_an_agent_cannot_turn_on_sharing_even_under_an_old_policy_that_allows_it():
    from app.routes.release_b_config import _refuse_sharing
    from fastapi import HTTPException
    _refuse_sharing(None)
    _refuse_sharing(False)
    with pytest.raises(HTTPException) as e:
        _refuse_sharing(True)
    assert e.value.status_code == 409 and e.value.detail["code"] == "sharing_not_available"

@pytest.mark.parametrize("status, expected_code, expected_outcome", [
    ("blocked", 503, None),
    ("stored", 200, "saved"),
    ("idle", 200, "nothing_new"),
    ("failed", 502, None),
    ("uncertain", 502, None),
])
def test_playground_save_now_reports_release_b_status(status, expected_code, expected_outcome):
    client, _ = _make_app()
    memory = type("Memory", (), {})()
    memory.save_now = AsyncMock(return_value=status)
    memory.list = AsyncMock(return_value=[{"text": "private memory"}])
    pair = ({"id": "agent"}, {"id": "person"})
    with patch.object(companions, "_test_pair", AsyncMock(return_value=pair)), \
         patch.object(companions, "_release_b_memory", return_value=memory):
        response = client.post("/api/v1/companions/00000000-0000-0000-0000-000000000001/test-people/owner-test:u1/save-memory")
    assert response.status_code == expected_code
    if expected_outcome:
        assert response.json() == {"outcome": expected_outcome, "facts": 1}
    else:
        assert "private memory" not in response.text
        memory.list.assert_not_awaited()
    if status == "blocked":
        assert "try again" in response.json()["detail"].lower()
