"""Regression tests for Release B rollout controls, policy backward-compatibility, and verified rollback (m8)."""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion.agent_config import (
    Actor,
    AgentConfigStore,
    ClientPolicy,
    ConfigError,
    ConflictError,
    CredentialRef,
    MigrationRequiredError,
    PermissionDeniedError,
    UNITS_PER_USD,
    should_initialize_release_b_for_new_agent,
)
from app.companion import config_catalog as catalog, release_b_bootstrap
from app.routes import companions, release_b_config

ADMIN = Actor(user_id="admin-1", role="system_admin")
OWNER_A = Actor(user_id="owner-a", role="tenant_owner", tenant_id="tenant-a")


def _policy(tenant_id: str = "tenant-a", **over) -> ClientPolicy:
    base = dict(
        tenant_id=tenant_id,
        allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
        allowed_writer_models=("openai/gpt-6-luna",),
        allowed_engines=("mem0_oss",),
        allowed_presets=("balanced",),
        daily_limit_usd_pico=5 * UNITS_PER_USD,
        monthly_limit_usd_pico=50 * UNITS_PER_USD,
    )
    base.update(over)
    return ClientPolicy(**base)


def _seed_creds(cfg_store: AgentConfigStore, tenant_id: str = "tenant-a") -> None:
    for cid, provider, route in (
        ("c-or", "openrouter", "openrouter"),
        ("c-ors", "openrouter", "openrouter_standard"),
        ("c-emb", "google", "direct_google"),
    ):
        cfg_store.register_credential_ref(
            CredentialRef(
                id=f"{tenant_id}-{cid}",
                tenant_id=tenant_id,
                owner_type="anril_managed",
                provider=provider,
                route_id=route,
                secret_ref=f"vault://{tenant_id}/{cid}",
                masked_tail="1234",
                isolation_verified=True,
            ),
            ADMIN,
        )


def _make_app(cfg_store: AgentConfigStore) -> TestClient:
    release_b_config.set_config_store_for_tests(cfg_store)
    app = FastAPI()

    async def _fake_tenant():
        return {"tenant_id": "tenant-a", "role": "tenant_owner", "user_id": "owner-a"}

    app.dependency_overrides[companions.require_companions_manage] = _fake_tenant
    app.dependency_overrides[release_b_config.require_companions_manage] = _fake_tenant
    app.include_router(release_b_config.companion_config_router, prefix="/api/v1/companions")
    app.include_router(companions.router, prefix="/api/v1/companions")
    return TestClient(app)


def _fake_companion_row(agent_id: str, name: str = "Helper") -> dict:
    return {
        "id": agent_id,
        "name": name,
        "memory_level": 1,
        "memory_engine": "card",
        "model": "google/gemini-3.1-flash-lite",
        "language": "ta-en",
    }


_PICKS = {"memory_engine_id": "mem0_oss", "reply_model_id": "deepseek/deepseek-v4.1-flash-1214",
          "memory_writer_model_id": "openai/gpt-6-luna"}
_STORE_PICKS = {"engine": "mem0_oss", "reply_model_id": "deepseek/deepseek-v4.1-flash-1214",
                "writer_model_id": "openai/gpt-6-luna"}


def test_should_initialize_release_b_helper_truth_table(monkeypatch):
    monkeypatch.delenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", raising=False)
    assert should_initialize_release_b_for_new_agent(None) is False
    assert should_initialize_release_b_for_new_agent(_policy(release_b_rollout_enabled=False)) is False
    assert should_initialize_release_b_for_new_agent(_policy(release_b_rollout_enabled=True)) is True

    monkeypatch.setenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", "1")
    assert should_initialize_release_b_for_new_agent(None) is False
    assert should_initialize_release_b_for_new_agent(_policy(release_b_rollout_enabled=False)) is False
    assert should_initialize_release_b_for_new_agent(_policy(release_b_rollout_enabled=True)) is True


def test_unapproved_tenant_with_policy_does_not_activate_release_b(monkeypatch):
    monkeypatch.delenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", raising=False)
    cfg_store = AgentConfigStore()
    cfg_store.put_policy(_policy(release_b_rollout_enabled=False), ADMIN)
    client = _make_app(cfg_store)

    fake_row = _fake_companion_row("00000000-0000-0000-0000-000000000301", "Unapproved Helper")
    with (
        patch.object(companions, "_check_tag", new=AsyncMock(return_value=None)),
        patch.object(companions, "_check_collection", new=AsyncMock(return_value=None)),
        patch.object(companions.store, "create_companion", new=AsyncMock(return_value=fake_row)),
    ):
        res = client.post("/api/v1/companions", json={"name": "Unapproved Helper"})

    assert res.status_code == 201
    body = res.json()
    assert "release_b_config" not in body
    assert "release_b_effective" not in body
    assert cfg_store.get_agent_config_internal("tenant-a", fake_row["id"]) is None


def test_approved_tenant_with_opt_in_saves_the_three_picks(monkeypatch):
    monkeypatch.setattr(release_b_bootstrap, "services", lambda: SimpleNamespace(pilot={"tenant-a"}))
    cfg_store = AgentConfigStore()
    cfg_store.put_policy(_policy(release_b_rollout_enabled=True, settings_enabled=True, runtime_enabled=True), ADMIN)
    _seed_creds(cfg_store)
    client = _make_app(cfg_store)

    fake_row = _fake_companion_row("00000000-0000-0000-0000-000000000302", "Approved Helper")
    with (
        patch.object(companions, "_check_tag", new=AsyncMock(return_value=None)),
        patch.object(companions, "_check_collection", new=AsyncMock(return_value=None)),
        patch.object(companions.store, "create_companion", new=AsyncMock(return_value=fake_row)),
    ):
        unpicked = client.post("/api/v1/companions", json={"name": "Approved Helper"})
        assert unpicked.status_code == 422 and unpicked.json()["detail"]["code"] == "memory_engine_required"
        assert cfg_store.get_agent_config_internal("tenant-a", fake_row["id"]) is None
        res = client.post("/api/v1/companions", json={"name": "Approved Helper", **_PICKS})

    assert res.status_code == 201
    cfg = cfg_store.get_agent_config_internal("tenant-a", fake_row["id"])
    assert cfg is not None
    assert cfg.engine == "mem0_oss"
    assert cfg.memory_enabled is True
    assert (cfg.engine, cfg.reply_model_id, cfg.writer_model_id) == tuple(_STORE_PICKS.values())
    assert cfg.reply_model_id == "deepseek/deepseek-v4.1-flash-1214"
    assert cfg.writer_model_id == "openai/gpt-6-luna"


def test_old_global_rollout_flag_does_not_activate_unapproved_tenants(monkeypatch):
    monkeypatch.setenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", "1")
    cfg_store = AgentConfigStore()
    cfg_store.put_policy(_policy(release_b_rollout_enabled=False), ADMIN)
    client = _make_app(cfg_store)

    fake_row = _fake_companion_row("00000000-0000-0000-0000-000000000303", "Flagged Helper")
    with (
        patch.object(companions, "_check_tag", new=AsyncMock(return_value=None)),
        patch.object(companions, "_check_collection", new=AsyncMock(return_value=None)),
        patch.object(companions.store, "create_companion", new=AsyncMock(return_value=fake_row)) as create,
    ):
        stale = client.post("/api/v1/companions", json={"name": "Flagged Helper", **_PICKS})
        assert stale.status_code == 409
        create.assert_not_awaited()
        res = client.post("/api/v1/companions", json={"name": "Flagged Helper"})

    assert res.status_code == 201
    cfg = cfg_store.get_agent_config_internal("tenant-a", fake_row["id"])
    assert cfg is None


def test_legacy_policy_json_without_rollout_flag_defaults_to_false(monkeypatch):
    monkeypatch.delenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", raising=False)
    cfg_store = AgentConfigStore()
    legacy_payload = _policy().to_dict()
    for field in ("release_b_rollout_enabled", "settings_enabled", "runtime_enabled"):
        legacy_payload.pop(field)

    with cfg_store._tx() as conn:
        conn.execute(
            "INSERT INTO tenant_ai_policies (tenant_id, policy_version, payload) VALUES (?, ?, ?)",
            ("tenant-a", 1, json.dumps(legacy_payload)),
        )

    loaded = cfg_store.get_policy_internal("tenant-a")
    assert loaded is not None
    assert loaded.release_b_rollout_enabled is False
    assert loaded.settings_enabled is False
    assert loaded.runtime_enabled is None
    assert should_initialize_release_b_for_new_agent(loaded) is False


def test_memory_disable_and_reenable_preserves_agent_config_and_data():
    cfg_store = AgentConfigStore()
    cfg_store.put_policy(_policy(release_b_rollout_enabled=True), ADMIN)
    _seed_creds(cfg_store)

    created = cfg_store.create_agent_config("tenant-a", "agent-mem", OWNER_A, overrides=_STORE_PICKS)
    assert created.memory_enabled is True

    # Disable memory: preserves saved engine, models, preset, and retention settings.
    disabled = cfg_store.update_agent_config(
        "tenant-a",
        "agent-mem",
        {"memory_enabled": False},
        OWNER_A,
        expected_version=created.config_version,
    )
    eff_disabled = cfg_store.resolve_effective("tenant-a", "agent-mem", actor=OWNER_A)
    assert disabled.memory_enabled is False
    assert eff_disabled.memory_enabled is False
    assert eff_disabled.engine == "mem0_oss"
    assert eff_disabled.reply_model_id == created.reply_model_id
    assert eff_disabled.writer_model_id == created.writer_model_id
    assert eff_disabled.embedding_model_id == created.embedding_model_id
    assert eff_disabled.embedding_dims == created.embedding_dims

    # Re-enable memory: full Release B config and effective resolution restored.
    reenabled = cfg_store.update_agent_config(
        "tenant-a",
        "agent-mem",
        {"memory_enabled": True},
        OWNER_A,
        expected_version=disabled.config_version,
    )
    eff_reenabled = cfg_store.resolve_effective("tenant-a", "agent-mem", actor=OWNER_A)
    assert reenabled.memory_enabled is True
    assert eff_reenabled.memory_enabled is True
    assert eff_reenabled.mode == "release_b"
    assert eff_reenabled.engine == "mem0_oss"
    assert eff_reenabled.reply_model_id == created.reply_model_id
    assert eff_reenabled.writer_model_id == created.writer_model_id


@pytest.mark.parametrize("bad_engine", ["ninai", "card_v2", "card"])
def test_policy_and_new_agent_apis_still_reject_retired_and_legacy_engines(bad_engine):
    cfg_store = AgentConfigStore()
    with pytest.raises((ConfigError, ValueError)):
        cfg_store.put_policy(_policy(allowed_engines=(bad_engine,)), ADMIN)

    cfg_store.put_policy(_policy(release_b_rollout_enabled=True), ADMIN)
    with pytest.raises((ConfigError, ValueError)):
        cfg_store.create_agent_config("tenant-a", "agent-bad", OWNER_A, overrides={"engine": bad_engine})
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-bad") is None


def test_patch_config_route_rejects_card_and_retired_engines():
    cfg_store = AgentConfigStore()
    cfg_store.put_policy(_policy(release_b_rollout_enabled=True), ADMIN)
    cfg_store.create_agent_config("tenant-a", "agent-patch", OWNER_A, overrides=_STORE_PICKS)
    client = _make_app(cfg_store)

    row = _fake_companion_row("agent-patch")
    with patch.object(release_b_config.companion_store, "get_companion", new=AsyncMock(return_value=row)):
        for eng in ("card", "ninai", "card_v2"):
            res = client.patch(
                "/api/v1/companions/agent-patch/config",
                json={"expected_version": 1, "engine": eng},
            )
            assert res.status_code in (409, 422), f"expected rejection for {eng}, got {res.status_code}: {res.text}"

    assert cfg_store.get_agent_config_internal("tenant-a", "agent-patch").engine == "mem0_oss"


def test_verified_rollback_can_restore_card_while_normal_switch_is_blocked():
    cfg_store = AgentConfigStore()
    # Real policy never lists 'card' in allowed_engines.
    cfg_store.put_policy(_policy(allowed_engines=("mem0_oss",), release_b_rollout_enabled=True), ADMIN)
    cfg_store.create_agent_config("tenant-a", "agent-rb", OWNER_A, overrides=_STORE_PICKS)

    # Normal switch (allow_engine_switch=False) fails with MigrationRequiredError.
    with pytest.raises(MigrationRequiredError):
        cfg_store.update_agent_config(
            "tenant-a", "agent-rb", {"engine": "card"}, OWNER_A, expected_version=1
        )

    # allow_legacy_rollback=True alone (without allow_engine_switch=True) still fails closed.
    with pytest.raises(MigrationRequiredError):
        cfg_store.update_agent_config(
            "tenant-a",
            "agent-rb",
            {"engine": "card"},
            OWNER_A,
            expected_version=1,
            allow_legacy_rollback=True,
        )

    # allow_engine_switch=True without allow_legacy_rollback=True reproduces m8 denial.
    with pytest.raises(PermissionDeniedError, match="not permitted"):
        cfg_store.update_agent_config(
            "tenant-a",
            "agent-rb",
            {"engine": "card"},
            OWNER_A,
            expected_version=1,
            allow_engine_switch=True,
        )

    # Retired engines are still rejected even on the verified rollback path.
    for retired in ("ninai", "card_v2"):
        with pytest.raises((ConfigError, ValueError), match="removed"):
            cfg_store.update_agent_config(
                "tenant-a",
                "agent-rb",
                {"engine": retired},
                OWNER_A,
                expected_version=1,
                allow_engine_switch=True,
                allow_legacy_rollback=True,
            )

    # Verified rollback path (both flags set) succeeds in restoring 'card'.
    rolled = cfg_store.update_agent_config(
        "tenant-a",
        "agent-rb",
        {"engine": "card"},
        ADMIN,
        expected_version=1,
        allow_engine_switch=True,
        allow_legacy_rollback=True,
    )
    assert rolled.engine == "card"
    assert rolled.config_version == 2


# --- creating a character: the three picks, and nothing left behind ---------------------------------------------

def _ready_store(**over) -> AgentConfigStore:
    cfg_store = AgentConfigStore()
    cfg_store.put_policy(_policy(release_b_rollout_enabled=True, settings_enabled=True, runtime_enabled=True, **over), ADMIN)
    _seed_creds(cfg_store)
    return cfg_store


def _create_character(cfg_store: AgentConfigStore, body: dict, agent_id: str = "agent-new"):
    create = AsyncMock(return_value=_fake_companion_row(agent_id, "Meera"))
    delete = AsyncMock(return_value=True)
    with (
        patch.object(companions, "_check_tag", new=AsyncMock(return_value=None)),
        patch.object(companions, "_check_collection", new=AsyncMock(return_value=None)),
        patch.object(companions.store, "create_companion", new=create),
        patch.object(companions.store, "delete_companion", new=delete),
        patch.object(release_b_bootstrap, "services", return_value=SimpleNamespace(pilot={"tenant-a"})),
    ):
        res = _make_app(cfg_store).post("/api/v1/companions", json={"name": "Meera", **body})
    return res, create, delete


@pytest.mark.parametrize("change, code", [
    ({"reply_model_id": "google/gemini-3.8-flash"}, "reply_model_required"),   # not in this client's list
    ({"reply_model_id": "made/up"}, "reply_model_required"),
    ({"memory_engine_id": "card"}, "memory_engine_required"),
])
def test_a_pick_the_client_may_not_use_is_refused_before_the_character_is_saved(change, code):
    cfg_store = _ready_store()
    res, create, _ = _create_character(cfg_store, {**_PICKS, **change})
    assert res.status_code == 422, res.text
    assert res.json()["detail"]["code"] == code
    create.assert_not_awaited()
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-new") is None


def test_allowed_writers_leaves_out_blocked_and_reply_only_models():
    cfg_store = _ready_store(allowed_writer_models=(
        "openai/gpt-6-luna", "google/gemini-3.8-flash", "google/gemini-3.5-flash-lite"))
    real = catalog.find_model

    def _blocked_flash_lite(model_id):
        entry = real(model_id)
        if model_id == "google/gemini-3.5-flash-lite":
            return dataclasses.replace(entry, verification_status="blocked")
        return entry

    with patch.object(catalog, "find_model", new=_blocked_flash_lite):
        res, create, _ = _create_character(cfg_store, {k: v for k, v in _PICKS.items() if k != "memory_writer_model_id"})
    assert res.json()["detail"]["code"] == "memory_writer_required"
    assert [w["model_id"] for w in res.json()["detail"]["allowed_writers"]] == ["openai/gpt-6-luna"]
    create.assert_not_awaited()


@pytest.mark.parametrize("method, error, status", [
    ("create_agent_config", RuntimeError("database went away"), 503),
    ("create_agent_config", ConflictError("Agent configuration already exists"), 409),
    ("resolve_effective", RuntimeError("database went away"), 503),
    ("resolve_effective", ConfigError("bad saved settings"), 422),
])
def test_a_failed_settings_save_removes_the_character_and_its_settings(method, error, status):
    cfg_store = _ready_store()
    with patch.object(cfg_store, method, side_effect=error):
        res, create, delete = _create_character(cfg_store, _PICKS)
    assert res.status_code == status, res.text
    assert "Release B" not in res.text and "database went away" not in res.text
    create.assert_awaited_once()
    delete.assert_awaited_once_with("tenant-a", "agent-new")
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-new") is None


def test_a_blocked_model_is_refused_even_when_the_old_unverified_flag_is_on():
    cfg_store = _ready_store(allow_unverified_models=True)
    full = catalog.export_catalog()
    full["models"] = [{**m, "verification_status": "blocked"} if m["model_id"] == "openai/gpt-6-luna" else m
                      for m in full["models"]]
    with patch.object(catalog, "export_catalog", return_value=full):
        shown = _make_app(cfg_store).get("/api/v1/companions/config/catalog").json()["models"]
    assert [m["model_id"] for m in shown] == ["deepseek/deepseek-v4.1-flash-1214"]

    real = catalog.get_model

    def _blocked_luna(model_id):   # saving refuses it too, not only the list
        entry = real(model_id)
        if model_id == "openai/gpt-6-luna":
            return dataclasses.replace(entry, verification_status="blocked")
        return entry

    with patch.object(catalog, "get_model", new=_blocked_luna), pytest.raises(ConfigError, match="blocked"):
        cfg_store.create_agent_config("tenant-a", "agent-blocked", OWNER_A, overrides=_STORE_PICKS)
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-blocked") is None


# --- the Playground on a new-memory character -------------------------------------------------------------------

_AGENT = "00000000-0000-0000-0000-000000000501"


def _playground(reply: AsyncMock, call):
    jobs = SimpleNamespace(pending_count=lambda owner: 3)
    rb = SimpleNamespace(engine_id="mem0_oss", owner=lambda person: person, svc=SimpleNamespace(jobs=jobs))
    row = {**_fake_companion_row(_AGENT), "memory_level": 2}
    with (
        patch.object(companions, "_usable_test_person", new=AsyncMock(return_value=None)),
        patch.object(companions.store, "find_end_user", new=AsyncMock(return_value={"id": "person-1"})),
        patch.object(companions.store, "get_companion", new=AsyncMock(return_value=row)),
        patch.object(companions, "_release_b_memory", return_value=rb),
        patch.object(companions.ai_reply, "available_reply_models",
                     return_value=[{"id": "google/gemini-3.8-flash"}]),
        patch.object(companions.engine, "reply", new=reply),
    ):
        return call(_make_app(_ready_store()))


def test_test_chat_and_the_memory_line_report_the_same_saving_status():
    result = SimpleNamespace(model_dump=lambda: {"reply": "Hi"})

    def _both(client):
        return (client.post(f"/api/v1/companions/{_AGENT}/test-chat", json={"message": "hello"}),
                client.get(f"/api/v1/companions/{_AGENT}/test-people/owner-test:u1/memory"))

    chat, line = _playground(AsyncMock(return_value=result), _both)
    assert chat.status_code == 200 and line.status_code == 200, (chat.text, line.text)
    assert chat.json()["memory"] == line.json()
    assert line.json()["unread"] == 3


def test_picking_another_model_on_a_new_memory_character_says_why_it_is_refused():
    reply = AsyncMock(side_effect=companions.engine.ReleaseBNotAvailable("playground_override_not_supported"))
    res = _playground(reply, lambda client: client.post(
        f"/api/v1/companions/{_AGENT}/test-chat",
        json={"message": "hello", "model": "google/gemini-3.8-flash"}))
    assert res.status_code == 400
    assert res.json()["detail"] == ("To try another model for this character, use Try other models in the "
                                    "Playground. Your live agent is unchanged.")
