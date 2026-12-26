"""HTTP routes for reviewing, applying, listing and restoring a character's AI models."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion import release_b_runtime
from app.companion.agent_config import AgentConfigStore, CredentialRef
from app.routes import config_changes as routes
from app.routes import release_b_config
from tests.test_release_b_config import ADMIN, OWNER_A, PICKS, _base_policy, _register_anril_creds

T, A = "tenant-a", "agent-maya"
OTHER_WRITER = "deepseek/deepseek-v4.1-flash-1214"
BASE = f"/api/v1/companions/{A}"
BODY = {"proposed": {"writer_model_id": OTHER_WRITER}, "base_version": 1, "origin": "playground"}


class FakeRuntime:
    def __init__(self, store):
        self.config_store, self.blocked = store, ()

    def owns_agent(self, tenant_id, companion):
        return self.config_store.get_agent_config_internal(tenant_id, str(companion["id"])) is not None

    def resolve_effective(self, tenant_id, companion, **kw):
        return self.config_store.resolve_effective(
            tenant_id, str(companion["id"]), actor=OWNER_A, legacy_companion=companion)

    def spending_block(self, tenant_id):
        return self.blocked


@pytest.fixture
def env(monkeypatch):
    store = AgentConfigStore(":memory:")
    store.put_policy(_base_policy(), ADMIN)
    _register_anril_creds(store)
    store.register_credential_ref(CredentialRef(
        id="abyok", tenant_id=T, owner_type="anril_managed", provider="openrouter", route_id="anthropic_byok",
        secret_ref="vault://tenant-a/abyok", masked_tail="4321", isolation_verified=True), ADMIN)
    store.create_agent_config(T, A, OWNER_A, overrides=dict(PICKS))
    release_b_config.set_config_store_for_tests(store)
    runtime = FakeRuntime(store)
    monkeypatch.setattr(release_b_runtime, "get_runtime", lambda: runtime)
    monkeypatch.setattr(release_b_runtime, "_PILOT", None)

    async def get_companion(tenant_id, companion_id):
        if tenant_id == T and companion_id == A:
            return {"id": A, "name": "Maya", "memory_engine": "mem0_oss"}
        return None

    monkeypatch.setattr(routes.companion_store, "get_companion", get_companion)
    monkeypatch.setattr(routes, "_business_name", lambda tenant_id: "Sun Studio")
    monkeypatch.setattr(routes, "_user_names", lambda ids: {"owner-a": "Asha"})
    app = FastAPI()
    app.include_router(routes.router, prefix="/api/v1/companions")
    ctx = {"tenant_id": T, "role": "owner", "user_id": "owner-a"}
    app.dependency_overrides[release_b_config.require_companions_manage] = lambda: ctx
    yield TestClient(app), ctx, store, runtime
    release_b_config.set_config_store_for_tests(None)


def test_review_apply_history_restore(env):
    client, _, store, _ = env
    r = client.post(f"{BASE}/config-changes/review", json={"proposed": BODY["proposed"]})
    assert r.status_code == 200, r.text
    assert r.json()["can_apply"] and r.json()["business_name"] == "Sun Studio"
    r = client.post(f"{BASE}/config-changes/apply", json=BODY)
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"config_version", "changed", "applied_at", "already_applied"}
    assert client.post(f"{BASE}/config-changes/apply", json=BODY).json()["already_applied"]
    history = client.get(f"{BASE}/config-history?limit=10").json()
    assert set(history) == {"character", "can_restore", "entries"} and history["can_restore"]
    assert history["entries"][0]["by"]["name"] == "Asha"
    first = history["entries"][-1]["id"]
    r = client.post(f"{BASE}/config-history/{first}/review", json={})
    assert r.status_code == 200 and r.json()["changed"] == ["writer"], r.text
    r = client.post(f"{BASE}/config-history/{first}/restore", json={"base_version": 2})
    assert r.status_code == 200 and r.json()["config_version"] == 3, r.text


def test_refusals_carry_a_code_and_a_message(env):
    client, _, store, runtime = env
    r = client.post(f"{BASE}/config-changes/apply", json={**BODY, "base_version": 7})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "config_changed"
    runtime.blocked = ("budget_limit_reached",)
    r = client.post(f"{BASE}/config-changes/apply", json=BODY)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "spending_block"
    assert set(r.json()["detail"]) == {"code", "message"}
    r = client.post(f"{BASE}/config-history/999999/restore", json={"base_version": 1})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found"
    assert store.get_agent_config_internal(T, A).config_version == 1


def test_a_stopped_memory_service_is_refused(env, monkeypatch):
    client, _, store, _ = env
    monkeypatch.setattr(release_b_runtime, "get_runtime", lambda: None)
    monkeypatch.setattr(release_b_runtime, "_saved_config_exists", lambda *a: True)
    r = client.post(f"{BASE}/config-changes/apply", json=BODY)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "memory_unavailable", r.text
    assert store.get_agent_config_internal(T, A).config_version == 1


def test_fields_that_are_not_models_are_rejected(env):
    client, *_ = env
    bad = {**BODY, "proposed": {"language": "en"}}
    assert client.post(f"{BASE}/config-changes/apply", json=bad).status_code == 422
    assert client.post(f"{BASE}/config-changes/apply", json={**BODY, "origin": "restore"}).status_code == 422


@pytest.mark.parametrize("method, path, body", [
    ("post", "config-changes/review", {"proposed": {}}),
    ("post", "config-changes/apply", BODY),
    ("get", "config-history", None),
    ("post", "config-history/1/review", {}),
    ("post", "config-history/1/restore", {"base_version": 1}),
])
def test_another_clients_character_is_not_found(env, method, path, body):
    client, ctx, *_ = env
    ctx["tenant_id"] = "tenant-b"
    kw = {"json": body} if body is not None else {}
    assert getattr(client, method)(f"{BASE}/{path}", **kw).status_code == 404


def test_a_member_may_view_but_not_change(env):
    client, ctx, store, _ = env
    ctx.update(role="agent", user_id="member-a")
    assert client.post(f"{BASE}/config-changes/apply", json=BODY).status_code == 403
    assert client.post(f"{BASE}/config-history/1/restore", json={"base_version": 1}).status_code == 403
    r = client.get(f"{BASE}/config-history")
    assert r.status_code == 200 and r.json()["can_restore"] is False
    assert not any(e["restorable"] for e in r.json()["entries"])
    assert store.get_agent_config_internal(T, A).config_version == 1


def test_every_route_needs_the_permission():
    for route in routes.router.routes:
        calls = [d.call for d in route.dependant.dependencies]
        assert release_b_config.require_companions_manage in calls, route.path


def test_an_unavailable_store_is_said_plainly(env, monkeypatch):
    client, *_ = env

    def boom():
        raise routes.HTTPException(status_code=503, detail="Release B storage is not set up here")

    monkeypatch.setattr(release_b_config, "get_config_store", boom)
    r = client.get(f"{BASE}/config-history")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "unavailable"
    assert "Release B" not in r.text


def test_anril_staff_are_never_named_to_a_client(env, monkeypatch):
    client, _, store, _ = env
    looked_up = []

    def names(ids):
        looked_up.extend(ids)
        return {i: "staff@example.test" for i in ids}

    monkeypatch.setattr(routes, "_user_names", names)
    store.update_agent_config(T, A, {"language": "en"}, ADMIN, expected_version=1)
    r = client.get(f"{BASE}/config-history")
    assert r.json()["entries"][0]["by"] == {"id": None, "name": "Anril"}
    assert ADMIN.user_id not in looked_up and ADMIN.user_id not in r.text


@pytest.mark.parametrize("broken, proposed", [
    ("writer", {"writer_model_id": OTHER_WRITER}),
    ("reply", {"reply_model_id": "anthropic/claude-sonnet-5.6"}),
])
def test_a_broken_live_setup_can_be_repaired(env, monkeypatch, broken, proposed):
    client, _, store, _ = env
    if broken == "writer":
        catalog = routes.config_changes.catalog
        monkeypatch.setattr(catalog, "RETIRED_WRITERS",
                            frozenset({*catalog.RETIRED_WRITERS, PICKS["writer_model_id"]}))
    else:
        store.put_policy(_base_policy(allowed_reply_models=(proposed["reply_model_id"],)), ADMIN)
    r = client.post(f"{BASE}/config-changes/apply", json={**BODY, "proposed": proposed})
    assert r.status_code == 200, r.text
