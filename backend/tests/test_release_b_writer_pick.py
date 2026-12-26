"""Engine, memory writer and reply model are always somebody's pick (Prem, 25 Dec 2026).

9 writers, 14 reply models, no default anywhere, no silent swap, no verified/unverified gate. A preset is a
suggestion: the screen may fill the boxes from it, but the server saves only ids that were sent.
Example: a new character in an opted-in business. Nothing picked -> refused before a row is saved, with the
writers that business may use. Picked "GPT-6 Luna" -> saved with exactly that writer.
"""
from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.companion import config_catalog as cat, release_b_bootstrap
from app.companion.agent_config import (
    AgentConfig,
    AgentConfigStore,
    ClientPolicy,
    ConfigError,
    ConflictError,
    PermissionDeniedError,
    default_new_agent_config,
)
from app.companion.gateway.adapters import OpenRouterAdapter
from app.companion.gateway.transports import OpenRouterHTTPTransport
from app.routes import companions
from test_release_b_rollout_controls import ADMIN, OWNER_A, _fake_companion_row, _make_app, _policy, _seed_creds

LUNA = "openai/gpt-6-luna"
FLASH_LITE = "google/gemini-3.5-flash-lite"
DEEPSEEK = "deepseek/deepseek-v4.1-flash-1214"
WRITERS = {
    LUNA, FLASH_LITE, DEEPSEEK, "anthropic/claude-haiku-5.5", "meta/muse-ember-1.1", "meta/muse-glimmer-1.5",
    "qwen/qwen3.8-27b", "thinkingmachines/inkling-2-small", "thinkingmachines/inkling-2-mini",
}
REMOVED = ("anthropic/claude-sonnet-5.5", "anthropic/claude-sonnet-5.6", "google/gemini-3.6-flash",
           "google/gemini-3.8-flash")
PICKS = {"engine": "mem0_oss", "reply_model_id": DEEPSEEK, "writer_model_id": LUNA}   # all three, always sent


def _store(**policy) -> AgentConfigStore:
    store = AgentConfigStore()
    store.put_policy(_policy(**policy), ADMIN)
    _seed_creds(store)
    return store


def _overwrite(store: AgentConfigStore, agent_id: str, **values) -> None:
    """Put a row back the way an older build saved it (past today's checks)."""
    cfg = store.get_agent_config_internal("tenant-a", agent_id).to_dict()
    with store._tx() as conn:
        conn.execute("UPDATE agent_configs SET payload = ? WHERE tenant_id = ? AND agent_id = ?",
                     (json.dumps({**cfg, **values}), "tenant-a", agent_id))


# --- the list -----------------------------------------------------------------------------------------------

def test_exactly_these_nine_models_can_write():
    assert {m.model_id for m in cat.writer_models()} == WRITERS


@pytest.mark.parametrize("model_id", REMOVED)
def test_a_removed_writer_still_replies(model_id):
    entry = cat.get_model(model_id)
    assert entry.can_reply and not entry.can_write


@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_every_writer_can_be_picked_with_no_verified_gate(writer):
    store = _store(allowed_writer_models=tuple(WRITERS))
    saved = store.create_agent_config("tenant-a", "a1", ADMIN, overrides={**PICKS, "writer_model_id": writer})
    assert saved.writer_model_id == writer
    assert not any("unverified" in r for r in store.resolve_effective("tenant-a", "a1").unavailable_reasons)


# --- no default ---------------------------------------------------------------------------------------------

def test_nothing_supplies_a_writer_by_itself():
    assert not any(getattr(m, "default_writer", False) or getattr(m, "default_reply", False)
                   for m in cat.MODEL_CATALOG)
    assert not any(getattr(p, "is_default", False) for p in cat.PRESET_CATALOG)
    assert all(p.writer_model_id in WRITERS for p in cat.PRESET_CATALOG)   # a preset still suggests one
    assert AgentConfig(tenant_id="t", agent_id="a").writer_model_id is None
    assert ClientPolicy(tenant_id="t").allowed_writer_models == ()
    assert default_new_agent_config("t", "a").writer_model_id is None


@pytest.mark.parametrize("missing, message", [
    ("engine", "memory engine"), ("writer_model_id", "memory writer"), ("reply_model_id", "reply model"),
])
@pytest.mark.parametrize("preset", [None] + [p.id for p in cat.PRESET_CATALOG])
def test_an_agent_is_refused_until_all_three_are_picked(preset, missing, message):
    everything = tuple(m.model_id for m in cat.MODEL_CATALOG)
    store = _store(allowed_presets=tuple(p.id for p in cat.PRESET_CATALOG), allowed_reply_models=everything,
                   allowed_writer_models=tuple(WRITERS))
    picks = {**PICKS, **({"preset_id": preset} if preset else {})}
    with pytest.raises(ConfigError, match=message):   # a named preset does not fill the gap on the server
        store.create_agent_config("tenant-a", "a1", ADMIN,
                                  overrides={k: v for k, v in picks.items() if k != missing})
    assert store.get_agent_config_internal("tenant-a", "a1") is None
    saved = store.create_agent_config("tenant-a", "a1", ADMIN, overrides=picks)
    assert (saved.engine, saved.writer_model_id, saved.reply_model_id) == ("mem0_oss", LUNA, DEEPSEEK)


def test_naming_a_preset_later_never_changes_the_picked_models():
    store = _store(allowed_presets=("balanced", "economy"), allowed_writer_models=(LUNA, DEEPSEEK))
    store.create_agent_config("tenant-a", "a1", ADMIN, overrides=PICKS)
    updated = store.update_agent_config("tenant-a", "a1", {"preset_id": "economy"}, OWNER_A, expected_version=1)
    assert (updated.writer_model_id, updated.reply_model_id) == (LUNA, DEEPSEEK)


def test_a_saved_writer_cannot_be_cleared():
    store = _store()
    store.create_agent_config("tenant-a", "a1", ADMIN, overrides=PICKS)
    with pytest.raises(ConfigError, match="memory writer"):
        store.update_agent_config("tenant-a", "a1", {"writer_model_id": None}, OWNER_A, expected_version=1)
    assert store.get_agent_config_internal("tenant-a", "a1").writer_model_id == LUNA


# --- a saved agent whose writer left the list ----------------------------------------------------------------

@pytest.mark.parametrize("stored, reason", [
    ("anthropic/claude-sonnet-5.5", "writer_model_retired:anthropic/claude-sonnet-5.5"),
    (None, "writer_model_not_chosen"),
])
def test_a_stored_writer_that_cannot_write_is_reported_not_swapped(stored, reason):
    store = _store(allowed_writer_models=(LUNA, "anthropic/claude-sonnet-5.5"))
    store.create_agent_config("tenant-a", "a1", ADMIN, overrides=PICKS)
    _overwrite(store, "a1", writer_model_id=stored)
    effective = store.resolve_effective("tenant-a", "a1")
    assert effective.writer_model_id == stored
    assert reason in effective.unavailable_reasons
    assert effective.mode == "configuration_required"
    with pytest.raises(ConfigError):
        store.update_agent_config("tenant-a", "a1", {"language": "ta"}, OWNER_A, expected_version=1)
    fixed = store.update_agent_config("tenant-a", "a1", {"writer_model_id": LUNA}, OWNER_A, expected_version=1)
    assert fixed.writer_model_id == LUNA
    assert store.resolve_effective("tenant-a", "a1").mode == "release_b"


@pytest.mark.parametrize("stored", ["anthropic/claude-sonnet-5.5", None])
def test_going_back_to_card_is_never_stuck_on_the_writer(stored):
    store = _store()
    store.create_agent_config("tenant-a", "a1", ADMIN, overrides=PICKS)
    _overwrite(store, "a1", writer_model_id=stored)
    back = store.update_agent_config("tenant-a", "a1", {"engine": "card"}, ADMIN, expected_version=1,
                                     allow_engine_switch=True, allow_legacy_rollback=True)
    assert (back.engine, back.writer_model_id) == ("card", stored)


# --- migration ----------------------------------------------------------------------------------------------

def test_staging_a_migration_needs_the_picked_writer():
    store = _store(allowed_writer_models=(LUNA, DEEPSEEK))
    common = dict(reply_model_id=DEEPSEEK, memory_enabled=True)
    with pytest.raises(ConfigError, match="memory writer"):
        store.stage_migration_destination("tenant-a", "a1", ADMIN, writer_model_id=None, **common)
    with pytest.raises(PermissionDeniedError):
        store.stage_migration_destination("tenant-a", "a1", ADMIN, writer_model_id=FLASH_LITE, **common)
    assert store.get_agent_config_internal("tenant-a", "a1") is None
    staged = store.stage_migration_destination("tenant-a", "a1", ADMIN, writer_model_id=DEEPSEEK, **common)
    assert (staged.engine, staged.writer_model_id) == ("card", DEEPSEEK)
    assert store.stage_migration_destination("tenant-a", "a1", ADMIN, writer_model_id=DEEPSEEK, **common) == staged
    with pytest.raises(ConflictError):   # a different pick is never quietly ignored
        store.stage_migration_destination("tenant-a", "a1", ADMIN, writer_model_id=LUNA, **common)
    assert store.get_agent_config_internal("tenant-a", "a1").writer_model_id == DEEPSEEK


# --- creating a character -------------------------------------------------------------------------------------

BODY = {"name": "Meera", "memory_engine_id": "mem0_oss", "reply_model_id": DEEPSEEK, "memory_writer_model_id": LUNA}


def _post(store: AgentConfigStore, body: dict):
    row = _fake_companion_row("00000000-0000-0000-0000-000000000401", body["name"])
    create = AsyncMock(return_value=row)
    with (patch.object(companions, "_check_tag", new=AsyncMock(return_value=None)),
          patch.object(companions, "_check_collection", new=AsyncMock(return_value=None)),
          patch.object(release_b_bootstrap, "services", return_value=SimpleNamespace(pilot={"tenant-a"})),
          patch.object(companions.store, "create_companion", new=create)):
        return _make_app(store).post("/api/v1/companions", json=body), create, row["id"]


@pytest.mark.parametrize("picked, code", [
    ({}, "memory_writer_required"),
    ({"memory_writer_model_id": None}, "memory_writer_required"),
    ({"memory_writer_model_id": ""}, "memory_writer_required"),
    ({"memory_writer_model_id": DEEPSEEK}, "memory_writer_not_allowed"),
    ({"memory_writer_model_id": "anthropic/claude-sonnet-5.5"}, "memory_writer_not_allowed"),
    ({"memory_writer_model_id": "made/up"}, "memory_writer_not_allowed"),
])
def test_a_new_character_without_an_allowed_writer_is_refused_before_anything_is_saved(monkeypatch, picked, code):
    monkeypatch.delenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", raising=False)
    store = _store(release_b_rollout_enabled=True, settings_enabled=True,
                   allowed_writer_models=(LUNA, FLASH_LITE, "anthropic/claude-sonnet-5.5"))
    body = {k: v for k, v in BODY.items() if k != "memory_writer_model_id"}
    response, create, agent_id = _post(store, {**body, **picked})
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code
    assert "memory writer" in detail["message"]
    assert [w["model_id"] for w in detail["allowed_writers"]] == [LUNA, FLASH_LITE]
    assert [w["display_name"] for w in detail["allowed_writers"]] == [
        cat.get_model(LUNA).display_name, cat.get_model(FLASH_LITE).display_name]
    create.assert_not_awaited()
    assert store.get_agent_config_internal("tenant-a", agent_id) is None


@pytest.mark.parametrize("writer", [LUNA, FLASH_LITE])
def test_a_new_character_is_saved_with_exactly_the_picked_writer(monkeypatch, writer):
    monkeypatch.delenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", raising=False)
    store = _store(release_b_rollout_enabled=True, settings_enabled=True, allowed_writer_models=(LUNA, FLASH_LITE))
    response, create, agent_id = _post(store, {**BODY, "memory_writer_model_id": writer})
    assert response.status_code == 201, response.text
    assert store.get_agent_config_internal("tenant-a", agent_id).writer_model_id == writer
    assert "memory_writer_model_id" not in create.await_args.args[1].model_dump()   # never sent to the companions table


@pytest.mark.parametrize("field, code", [
    ("memory_engine_id", "memory_engine_required"), ("reply_model_id", "reply_model_required"),
])
def test_a_new_character_without_an_engine_or_reply_model_is_refused(monkeypatch, field, code):
    monkeypatch.delenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", raising=False)
    store = _store(release_b_rollout_enabled=True, settings_enabled=True)
    response, create, _ = _post(store, {k: v for k, v in BODY.items() if k != field})
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == code
    create.assert_not_awaited()


def test_a_card_character_still_needs_no_writer(monkeypatch):
    monkeypatch.delenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", raising=False)
    store = _store(release_b_rollout_enabled=False)
    response, create, agent_id = _post(store, {"name": "Meera"})
    assert response.status_code == 201, response.text
    create.assert_awaited_once()
    assert store.get_agent_config_internal("tenant-a", agent_id) is None


# --- Luna's thinking ------------------------------------------------------------------------------------------

def _wire(model_id: str, role: str, payload: dict | None = None) -> dict:
    route = "openrouter_standard" if model_id == LUNA else "openrouter"
    request = OpenRouterAdapter(route_id=route).build_request(
        model_id=model_id, role=role, payload=payload or {"messages": [{"role": "user", "content": "hi"}]},
        api_key="k", expected_funding_source="anril_managed")
    return OpenRouterHTTPTransport()._build_wire_body(request)[1]


def test_luna_writes_with_minimal_thinking_on_the_body_that_is_sent():
    assert _wire(LUNA, "writer")["reasoning"] == {"effort": "minimal", "exclude": True}


def test_minimal_thinking_is_only_for_luna_as_the_writer():
    assert "reasoning" not in _wire(LUNA, "reply")
    assert "reasoning" not in _wire(DEEPSEEK, "writer")
