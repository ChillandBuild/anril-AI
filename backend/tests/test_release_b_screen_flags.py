"""Operator authentication and tenant-specific AI & Memory access on the real app."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.companion import config_catalog, memory_assist, release_b_bootstrap as boot, release_b_runtime
from app.companion.agent_config import Actor, AgentConfigStore, ClientPolicy, CredentialRef
from app.dependencies.system_admin import get_system_admin
from app.dependencies.tenant import get_tenant_and_role
from app.main import app, get_current_user
from app.routes import release_b_config

POLICY = "/api/v1/operator/clients/tenant-a/ai-policy"
ACCESS = "/api/v1/companions/config/access"
CATALOG = "/api/v1/companions/config/catalog"
ADMIN = Actor(user_id="operator", role="system_admin")


@pytest.fixture
def cfg(monkeypatch):
    for flag in (boot.POLICY_UI_FLAG, boot.SETTINGS_UI_FLAG, boot.PILOT_ENV):
        monkeypatch.delenv(flag, raising=False)
    store = AgentConfigStore()
    monkeypatch.setattr(release_b_config, "_store_instance", store)
    yield store
    store.close()


@pytest.fixture
def signed_in(monkeypatch, cfg):
    user = {"user_id": "owner-a", "tenant_id": "tenant-a", "role": "owner"}
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
    monkeypatch.setitem(app.dependency_overrides, get_tenant_and_role, lambda: user)
    return TestClient(app), user


def _operator(monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_system_admin, lambda: {"user_id": ADMIN.user_id})


def _payload(**overrides):
    return {"expected_version": 0, "allowed_reply_models": ["deepseek/deepseek-v4.1-flash-1214"],
            "allowed_writer_models": ["openai/gpt-6-luna"], "allowed_engines": ["mem0_oss"],
            "allowed_presets": ["balanced"], **overrides}


def _seed_rollout_credentials(cfg, omit=None):
    for provider, route in (("openrouter", "openrouter"), ("openrouter", "openrouter_standard"),
                            ("google", "direct_google")):
        if route != omit:
            cfg.register_credential_ref(CredentialRef(
                id=route, tenant_id="tenant-a", provider=provider, route_id=route,
                owner_type="anril_managed", secret_ref=f"vault://tenant-a/{route}", masked_tail="1234",
            ), ADMIN)


def test_unauthenticated_operator_and_settings_calls_require_sign_in(cfg):
    client = TestClient(app)
    for path in (POLICY, ACCESS, CATALOG):
        assert client.get(path).status_code in (401, 403)


def test_operator_can_manage_switches_without_ui_flags(signed_in, monkeypatch):
    client, _ = signed_in
    _operator(monkeypatch)
    before = client.get(POLICY)
    assert before.status_code == 200
    assert before.json()["settings_enabled"] is False
    assert before.json()["runtime_enabled"] is False
    response = client.put(POLICY, json=_payload(settings_enabled=True))
    assert response.status_code == 200
    assert response.json()["settings_enabled"] is True
    assert client.get(ACCESS).json() == {"settings_enabled": True}
    assert client.get(CATALOG).status_code == 200


def test_authenticated_client_cannot_set_operator_policy(signed_in, monkeypatch):
    client, _ = signed_in
    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.maybe_single.return_value.execute.return_value = (
        SimpleNamespace(data=None)
    )
    monkeypatch.setattr("app.dependencies.system_admin.get_supabase", lambda: db)
    assert client.get(POLICY).status_code == 403
    assert client.put(POLICY, json=_payload(settings_enabled=True)).status_code == 403


def test_client_access_is_tenant_specific_and_old_ui_flags_do_not_grant_it(signed_in, cfg, monkeypatch):
    client, user = signed_in
    cfg.put_policy(ClientPolicy(tenant_id="tenant-a", settings_enabled=True), ADMIN)
    assert client.get(ACCESS).json() == {"settings_enabled": True}
    user["tenant_id"] = "tenant-b"
    monkeypatch.setenv(boot.SETTINGS_UI_FLAG, "1")
    assert client.get(ACCESS).json() == {"settings_enabled": False}
    assert client.get(CATALOG).status_code == 404


def test_access_is_false_on_storage_failure(signed_in, monkeypatch):
    client, _ = signed_in

    def unavailable():
        raise HTTPException(status_code=503, detail="Unavailable")

    monkeypatch.setattr(release_b_config, "get_config_store", unavailable)
    assert client.get(ACCESS).json() == {"settings_enabled": False}
    assert client.get(CATALOG).status_code == 404


@pytest.mark.parametrize("method, path", [
    ("GET", "config"), ("PATCH", "config"), ("POST", "config-changes/review"),
    ("POST", "config-changes/apply"), ("GET", "config-history"),
    ("POST", "config-history/entry-1/review"), ("POST", "config-history/entry-1/restore"),
    ("GET", "playground-setups"), ("POST", "playground-setups"),
])
def test_release_b_settings_paths_obey_tenant_setting(signed_in, method, path):
    client, _ = signed_in
    url = f"/api/v1/companions/00000000-0000-0000-0000-000000000001/{path}"
    assert client.request(method, url, json={} if method != "GET" else None).status_code == 404


def test_runtime_activation_requires_services_and_older_writes_keep_switches(signed_in, cfg, monkeypatch):
    client, _ = signed_in
    _operator(monkeypatch)
    monkeypatch.setattr(boot, "services", lambda: None)
    response = client.put(POLICY, json=_payload(runtime_enabled=True))
    assert response.status_code == 409
    assert cfg.get_policy_internal("tenant-a") is None

    monkeypatch.setattr(boot, "services", lambda: object())
    _seed_rollout_credentials(cfg)
    monkeypatch.setenv(config_catalog.EMBED_PRICE_ENV, "0.20")
    response = client.put(POLICY, json=_payload(settings_enabled=True, runtime_enabled=True,
                                                release_b_rollout_enabled=True))
    assert response.status_code == 200
    response = client.put(POLICY, json=_payload(expected_version=1))
    assert response.status_code == 200
    assert response.json()["settings_enabled"] is True
    assert response.json()["runtime_enabled"] is True
    assert response.json()["release_b_rollout_enabled"] is True

    for switch in ("settings_enabled", "runtime_enabled"):
        response = client.put(POLICY, json=_payload(expected_version=2, **{switch: False}))
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "new_character_settings_unavailable"


@pytest.mark.parametrize("field", ["allowed_engines", "allowed_reply_models", "allowed_writer_models"])
def test_rollout_requires_all_three_choices(signed_in, cfg, monkeypatch, field):
    client, _ = signed_in
    _operator(monkeypatch)
    monkeypatch.setattr(boot, "services", lambda: object())
    response = client.put(POLICY, json=_payload(settings_enabled=True, runtime_enabled=True,
                                                release_b_rollout_enabled=True, **{field: []}))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "new_character_choices_required"
    assert cfg.get_policy_internal("tenant-a") is None


@pytest.mark.parametrize("omitted_route, embedding_price, code", [
    ("openrouter", "0.20", "new_character_choices_required"),
    ("openrouter_standard", "0.20", "new_character_choices_required"),
    ("direct_google", "0.20", "new_character_embedding_required"),
    (None, "0.19", "new_character_embedding_required"),
])
def test_rollout_requires_credentials_and_embedding_price(signed_in, cfg, monkeypatch, omitted_route,
                                                          embedding_price, code):
    client, _ = signed_in
    _operator(monkeypatch)
    monkeypatch.setattr(boot, "services", lambda: object())
    monkeypatch.setenv(config_catalog.EMBED_PRICE_ENV, embedding_price)
    _seed_rollout_credentials(cfg, omit=omitted_route)
    response = client.put(POLICY, json=_payload(settings_enabled=True, runtime_enabled=True,
                                                release_b_rollout_enabled=True))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == code
    assert cfg.get_policy_internal("tenant-a") is None


def test_route_changes_cannot_strand_new_characters(signed_in, cfg, monkeypatch):
    client, _ = signed_in
    _operator(monkeypatch)
    monkeypatch.setattr(boot, "services", lambda: object())
    monkeypatch.setenv(config_catalog.EMBED_PRICE_ENV, "0.20")
    _seed_rollout_credentials(cfg)
    assert client.put(POLICY, json=_payload(settings_enabled=True, runtime_enabled=True,
                                            release_b_rollout_enabled=True)).status_code == 200
    response = client.put(POLICY, json=_payload(expected_version=1, provider_routes={"embedding": "google_byok"}))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "new_character_embedding_required"
    assert cfg.get_policy_internal("tenant-a").provider_routes["embedding"] == "direct_google"


def test_rollout_requires_verified_writer_pricing(signed_in, cfg, monkeypatch):
    client, _ = signed_in
    _operator(monkeypatch)
    monkeypatch.setattr(boot, "services", lambda: object())
    monkeypatch.setenv(config_catalog.EMBED_PRICE_ENV, "0.20")
    _seed_rollout_credentials(cfg)
    response = client.put(POLICY, json=_payload(settings_enabled=True, runtime_enabled=True,
                                                release_b_rollout_enabled=True,
                                                allowed_writer_models=["meta/muse-ember-1.1"]))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "new_character_choices_required"


def test_runtime_cannot_be_disabled_with_configured_agents(signed_in, cfg, monkeypatch):
    client, _ = signed_in
    _operator(monkeypatch)
    monkeypatch.setenv(boot.PILOT_ENV, '["tenant-a"]')
    cfg.put_policy(ClientPolicy(tenant_id="tenant-a"), ADMIN)
    with cfg._tx() as conn:
        conn.execute("INSERT INTO agent_configs (tenant_id, agent_id, config_version, payload) VALUES (?, ?, ?, ?)",
                     ("tenant-a", "agent-a", 1, "{}"))

    assert client.get(POLICY).json()["runtime_enabled"] is True
    response = client.put(POLICY, json=_payload(expected_version=1, runtime_enabled=False))
    assert response.status_code == 409
    assert cfg.get_policy_internal("tenant-a").runtime_enabled is None


def test_customer_funding_cannot_be_added_and_existing_funding_is_preserved(signed_in, cfg, monkeypatch):
    client, _ = signed_in
    _operator(monkeypatch)
    funding = {"default_funding_source": "customer_byok", "credit_fallback_enabled": True,
               "credit_fallback_sources": ["customer_byok"]}
    assert client.put(POLICY, json=_payload(**funding)).status_code == 409

    cfg.put_policy(ClientPolicy(tenant_id="tenant-a", **funding), ADMIN)
    response = client.put(POLICY, json=_payload(expected_version=1, settings_enabled=True))
    assert response.status_code == 200
    assert {field: response.json()[field] for field in funding} == funding


@pytest.mark.parametrize("suffix, secret", [
    ("/credentials", {"secret_ref": "vault://tenant-a/openrouter", "masked_tail": "1234"}),
    ("/credentials/key", {"api_key": "fake-provider-key"}),
])
def test_customer_owned_keys_cannot_be_added(signed_in, monkeypatch, suffix, secret):
    client, _ = signed_in
    _operator(monkeypatch)
    response = client.post(POLICY + suffix, json={"owner_type": "customer_byok", "provider": "openrouter",
                                                 "route_id": "openrouter", **secret})
    assert response.status_code == 422


def test_ai_suggestions_cannot_spend_outside_runtime_access(monkeypatch):
    gateway = MagicMock()
    monkeypatch.setattr(release_b_runtime, "get_runtime", lambda: SimpleNamespace(gateway=gateway))
    monkeypatch.setattr(boot, "services", lambda: SimpleNamespace(pilot={"tenant-b"}))
    with pytest.raises(memory_assist.AssistUnavailableError):
        release_b_config._assist_writer_call("tenant-a", "agent-a", "openai/gpt-6-luna", [])
    gateway.dispatch.assert_not_called()
