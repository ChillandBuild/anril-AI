"""Trying a settings change without saving it, and the label that says where a saved change came from."""

from __future__ import annotations

import pytest

from app.companion.agent_config import AgentConfigStore, ConfigError, ConflictError, MigrationRequiredError, \
    PermissionDeniedError
from tests.test_release_b_config import ADMIN, MEMBER_A, OWNER_A, OWNER_B, PICKS, _base_policy, _register_anril_creds

T, A = "tenant-a", "agent-maya"
OTHER_REPLY = "anthropic/claude-sonnet-5.6"
OTHER_WRITER = "deepseek/deepseek-v4.1-flash-1214"


@pytest.fixture
def store():
    s = AgentConfigStore(":memory:")
    s.put_policy(_base_policy(), ADMIN)
    _register_anril_creds(s)
    s.create_agent_config(T, A, OWNER_A, overrides=dict(PICKS))
    return s


def _rows(store):
    return store.list_audit_events(T, OWNER_A, agent_id=A)


def test_a_preview_shows_the_result_and_saves_nothing(store):
    before, trail = store.get_agent_config_internal(T, A).to_dict(), len(_rows(store))
    candidate, eff = store.preview_agent_config_update(T, A, {"writer_model_id": OTHER_WRITER}, OWNER_A,
                                                       expected_version=1)
    assert (candidate.writer_model_id, candidate.config_version) == (OTHER_WRITER, 2)
    assert eff.writer_model_id == OTHER_WRITER and eff.config_version == 2
    assert store.get_agent_config_internal(T, A).to_dict() == before
    assert len(_rows(store)) == trail


def test_a_preview_names_a_model_whose_key_is_missing(store):
    _, eff = store.preview_agent_config_update(T, A, {"reply_model_id": OTHER_REPLY}, OWNER_A, expected_version=1)
    assert not eff.dispatch_allowed
    assert any("missing_credential" in r for r in eff.unavailable_reasons)


@pytest.mark.parametrize("patch, actor, version, error", [
    ({"reply_model_id": "google/gemini-3.6-flash"}, OWNER_A, 1, PermissionDeniedError),
    ({"writer_model_id": OTHER_WRITER}, OWNER_A, 7, ConflictError),
    ({"writer_model_id": OTHER_WRITER}, OWNER_B, 1, PermissionDeniedError),
    ({"writer_model_id": OTHER_WRITER}, MEMBER_A, 1, PermissionDeniedError),
    ({"engine": "card"}, OWNER_A, 1, MigrationRequiredError),
])
def test_a_preview_refuses_what_a_save_refuses(store, patch, actor, version, error):
    with pytest.raises(error):
        store.preview_agent_config_update(T, A, patch, actor, expected_version=version)
    with pytest.raises(error):
        store.update_agent_config(T, A, patch, actor, expected_version=version)
    assert store.get_agent_config_internal(T, A).config_version == 1


@pytest.mark.parametrize("origin, action", [
    ("settings", "agent.config_updated"),
    ("playground", "agent.config_applied_from_playground"),
    ("restore", "agent.config_restored"),
])
def test_the_trail_says_where_a_change_came_from(store, origin, action):
    saved = store.update_agent_config(T, A, {"writer_model_id": OTHER_WRITER}, OWNER_A, expected_version=1,
                                      origin=origin)
    row = _rows(store)[0]
    assert row["action"] == action
    assert row["after_redacted"] == saved.to_dict()          # nothing lost: a restore can read it back
    assert row["before_redacted"]["writer_model_id"] == PICKS["writer_model_id"]


def test_an_unknown_origin_is_refused(store):
    with pytest.raises(ConfigError):
        store.update_agent_config(T, A, {"writer_model_id": OTHER_WRITER}, OWNER_A, expected_version=1, origin="x")
