"""Review and apply of AI model changes to a live character, its history and restore (logic).

Runs on SQLite and, through release_b_pg_modules, on Postgres (the file names AgentConfigStore)."""

from __future__ import annotations

import dataclasses
import threading

import pytest

from app.companion import config_changes as cc
from app.companion.agent_config import AgentConfigStore, CredentialRef, PermissionDeniedError
from tests.test_release_b_config import ADMIN, MEMBER_A, OWNER_A, PICKS, _base_policy, _register_anril_creds

T, A = "tenant-a", "agent-maya"
OTHER_REPLY = "anthropic/claude-sonnet-5.6"
OTHER_WRITER = "deepseek/deepseek-v4.1-flash-1214"
FALLBACK = "google/gemini-3.8-flash"
CHAR = {"id": A, "name": "Maya", "memory_engine": "mem0_oss"}
META = ("config_version", "updated_by", "updated_at", "preset_id")
REVIEW_KEYS = {"character", "business_name", "base_version", "summary", "rows", "changed", "blockers",
               "can_apply", "memory", "migration_needed", "notes"}
ROW_KEYS = {"field", "label", "current", "proposed", "changed", "current_price", "proposed_price"}
APPLIED_KEYS = {"config_version", "changed", "applied_at", "already_applied"}
ENTRY_KEYS = {"id", "version", "at", "by", "origin", "changed", "config", "is_current", "restorable",
              "not_restorable_reason"}


@pytest.fixture
def store():
    s = AgentConfigStore(":memory:")
    s.put_policy(_base_policy(), ADMIN)
    _register_anril_creds(s)
    s.register_credential_ref(CredentialRef(
        id="abyok", tenant_id=T, owner_type="anril_managed", provider="openrouter", route_id="anthropic_byok",
        secret_ref="vault://tenant-a/abyok", masked_tail="4321", isolation_verified=True), ADMIN)
    s.create_agent_config(T, A, OWNER_A, overrides=dict(PICKS))
    return s


def _state(store):
    return (store.get_agent_config_internal(T, A).to_dict(),
            [r["id"] for r in store.list_audit_events(T, OWNER_A, agent_id=A)])


def _review(store, proposed, actor=OWNER_A, **kw):
    return cc.review(store, actor, T, CHAR, proposed, business_name="Sun Studio", **kw)


def _apply(store, proposed, base=1, actor=OWNER_A, origin="playground", **kw):
    return cc.apply(store, actor, T, CHAR, proposed, base_version=base, origin=origin, **kw)


def _refused(store, proposed, code, **kw):
    before = _state(store)
    with pytest.raises(cc.ChangeRefused) as err:
        _apply(store, proposed, **kw)
    assert err.value.code == code, (err.value.code, err.value.message)
    assert set(err.value.detail()) == {"code", "message"}
    for word in ("Release B", "Mem0", "Aira"):
        assert word not in err.value.message
    assert _state(store) == before
    return err.value


def _policy(store, **overrides):
    store.put_policy(_base_policy(**overrides), ADMIN)


def test_review_shows_the_change_and_saves_nothing(store):
    before = _state(store)
    out = _review(store, {"writer_model_id": OTHER_WRITER})
    assert _state(store) == before
    assert set(out) == REVIEW_KEYS
    assert out["character"] == {"id": A, "name": "Maya"} and out["business_name"] == "Sun Studio"
    assert out["base_version"] == 1 and out["changed"] == ["writer"]
    rows = {r["field"]: r for r in out["rows"]}
    assert list(rows) == ["engine", "writer", "reply", "embedding", "fallback"]
    assert all(set(r) == ROW_KEYS for r in out["rows"])
    assert rows["writer"]["changed"] and rows["writer"]["proposed"]["id"] == OTHER_WRITER
    assert set(rows["writer"]["proposed_price"]) == {"input_per_million_usd", "output_per_million_usd"}
    assert not rows["reply"]["changed"] and rows["embedding"]["proposed"]["name"] == "Unchanged"
    assert rows["embedding"]["current"]["name"] == "Gemini Embedding 2"   # a name, not the raw id
    assert rows["engine"]["current_price"] is None
    assert out["can_apply"] and out["blockers"] == [] and not out["migration_needed"]
    assert set(out["memory"]) == {"compatible", "message"} and out["memory"]["compatible"]
    assert cc.WAITING_SAVES_NOTE in out["notes"]
    assert out["summary"] == ("These changes will affect new conversations in your connected applications. "
                              "Existing customer memories will be preserved.")


def test_review_with_nothing_changed_cannot_apply(store):
    out = _review(store, {"writer_model_id": PICKS["writer_model_id"]})
    assert out["changed"] == [] and not out["can_apply"]


def test_apply_changes_only_what_was_asked(store):
    before = store.get_agent_config_internal(T, A).to_dict()
    out = _apply(store, {"writer_model_id": OTHER_WRITER})
    after = store.get_agent_config_internal(T, A).to_dict()
    assert set(out) == APPLIED_KEYS and not out["already_applied"]
    assert out["config_version"] == 2 and out["changed"] == ["writer"] and out["applied_at"]
    assert {k for k in after if after[k] != before[k]} - set(META) == {"writer_model_id"}
    assert store.list_audit_events(T, OWNER_A, agent_id=A)[0]["action"] == "agent.config_applied_from_playground"


def test_a_stale_version_keeps_the_winners_settings(store):
    _apply(store, {"writer_model_id": OTHER_WRITER})
    err = _refused(store, {"reply_model_id": OTHER_REPLY}, "config_changed")
    assert err.message == "Someone changed these settings while you were reviewing. Review again."


def test_nothing_to_change(store):
    _refused(store, {"writer_model_id": PICKS["writer_model_id"]}, "nothing_to_change")


def test_a_double_click_makes_one_version(store):
    first = _apply(store, {"writer_model_id": OTHER_WRITER})
    state = _state(store)
    again = _apply(store, {"writer_model_id": OTHER_WRITER})
    assert again["already_applied"] and again["config_version"] == first["config_version"] == 2
    assert again["changed"] == ["writer"] and _state(store) == state
    # somebody else asking for the same thing from the old version is not "already applied"
    _refused(store, {"writer_model_id": OTHER_WRITER}, "config_changed", actor=ADMIN)


@pytest.mark.parametrize("second, winners", [(OTHER_WRITER, 2), ("anthropic/claude-haiku-5.5", 1)])
def test_two_applies_at_once_make_one_version(store, second, winners):
    gate, results = threading.Barrier(2), []

    def wait():
        gate.wait(timeout=10)
        return ()

    def run(writer):
        try:
            results.append(_apply(store, {"writer_model_id": writer}, spend_block=wait))
        except cc.ChangeRefused as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=run, args=(w,)) for w in (OTHER_WRITER, second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len([r for r in results if isinstance(r, dict)]) == winners, results
    assert all(r == "config_changed" for r in results if not isinstance(r, dict))
    assert store.get_agent_config_internal(T, A).config_version == 2


def _drop_key(store, route):
    for cred in store.list_credential_refs_internal(T):
        if cred.route_id == route:
            store.revoke_credential_ref(T, cred.id, ADMIN)


def _catalogue(monkeypatch, **changes):
    monkeypatch.setitem(cc.catalog._MODELS_BY_ID, OTHER_REPLY,
                        dataclasses.replace(cc.catalog.get_model(OTHER_REPLY), **changes))


@pytest.mark.parametrize("break_it, code", [
    (lambda s, m: m.delitem(cc.catalog._MODELS_BY_ID, OTHER_REPLY), "model_unavailable"),
    (lambda s, m: _catalogue(m, verification_status="blocked"), "model_blocked"),
    (lambda s, m: _catalogue(m, lifecycle_status="disabled"), "model_unavailable"),
    (lambda s, m: _policy(s, allowed_reply_models=(PICKS["reply_model_id"],)), "model_not_allowed"),
    (lambda s, m: _drop_key(s, "anthropic_byok"), "missing_key"),
])
def test_a_model_that_stopped_working_after_review_is_refused(store, monkeypatch, break_it, code):
    assert _review(store, {"reply_model_id": OTHER_REPLY})["can_apply"]
    break_it(store, monkeypatch)
    out = _review(store, {"reply_model_id": OTHER_REPLY})
    assert not out["can_apply"] and code in [b["code"] for b in out["blockers"]]
    _refused(store, {"reply_model_id": OTHER_REPLY}, code)


def test_a_spending_block_is_refused(store):
    block = lambda: ("budget_limit_reached",)  # noqa: E731
    out = _review(store, {"writer_model_id": OTHER_WRITER}, spend_block=block)
    assert not out["can_apply"] and out["blockers"][0]["code"] == "spending_block"
    _refused(store, {"writer_model_id": OTHER_WRITER}, "spending_block", spend_block=block)


def test_a_fallback_needs_the_clients_permission(store):
    _policy(store, allow_fallbacks=False)
    _refused(store, {"reply_fallback_chain": [FALLBACK]}, "fallback_not_allowed")


def test_a_backup_model_can_be_set_and_cleared(store):
    assert _apply(store, {"reply_fallback_chain": [FALLBACK]})["changed"] == ["fallback"]
    assert store.get_agent_config_internal(T, A).reply_fallback_chain == (FALLBACK,)
    _apply(store, {"reply_fallback_chain": []}, base=2)
    assert store.get_agent_config_internal(T, A).reply_fallback_chain == ()


def test_an_engine_change_is_never_made_here(store):
    out = _review(store, {"engine": "card"})
    assert out["migration_needed"] and not out["can_apply"] and not out["memory"]["compatible"]
    assert [b["code"] for b in out["blockers"]] == ["migration_required"]
    _refused(store, {"engine": "card", "writer_model_id": OTHER_WRITER}, "migration_required")


def test_a_character_on_the_old_memory_is_refused(store):
    old = {"id": "agent-old", "name": "Old", "memory_engine": "card"}
    out = cc.review(store, OWNER_A, T, old, {"writer_model_id": OTHER_WRITER}, business_name=None)
    assert set(out) == REVIEW_KEYS
    assert not out["can_apply"] and out["blockers"][0]["code"] == "not_applicable"
    with pytest.raises(cc.ChangeRefused) as err:
        cc.apply(store, OWNER_A, T, old, {"writer_model_id": OTHER_WRITER}, base_version=1, origin="settings")
    assert err.value.code == "not_applicable"
    assert store.get_agent_config_internal(T, "agent-old") is None


def test_someone_who_may_not_edit_is_refused(store):
    with pytest.raises(PermissionDeniedError):
        _apply(store, {"writer_model_id": OTHER_WRITER}, actor=MEMBER_A)
    assert cc.history(store, MEMBER_A, T, CHAR)["can_restore"] is False


def test_a_failed_save_leaves_the_old_settings(store, monkeypatch):
    before = _state(store)

    def boom(*a, **k):
        raise RuntimeError("disk")

    monkeypatch.setattr(store, "_audit", boom)
    with pytest.raises(RuntimeError):
        _apply(store, {"writer_model_id": OTHER_WRITER})
    assert _state(store) == before


# --- history and restore ----------------------------------------------------


def _entries(store, actor=OWNER_A, **kw):
    return cc.history(store, actor, T, CHAR, **kw)["entries"]


def test_history_is_newest_first_with_plain_labels(store):
    _apply(store, {"writer_model_id": OTHER_WRITER})
    _apply(store, {"reply_model_id": FALLBACK}, base=2, origin="settings")
    store.create_agent_config(T, "pgt_setup1", OWNER_A, overrides=dict(PICKS))
    with pytest.raises(Exception):      # a stale save writes a rejected row: it must not be listed
        store.update_agent_config(T, A, {"language": "en"}, OWNER_A, expected_version=1)
    out = cc.history(store, OWNER_A, T, CHAR, names={OWNER_A.user_id: "Asha"})
    assert set(out) == {"character", "can_restore", "entries"} and out["can_restore"]
    assert out["character"] == {"id": A, "name": "Maya"}
    entries = out["entries"]
    assert all(set(e) == ENTRY_KEYS and isinstance(e["id"], str) for e in entries)
    assert [e["version"] for e in entries] == [3, 2, 1]
    assert [e["origin"] for e in entries] == ["Character settings", "Playground", "Created"]
    assert [e["is_current"] for e in entries] == [True, False, False]
    assert entries[0]["by"] == {"id": "owner-a", "name": "Asha"}
    assert entries[1]["changed"] == [{"field": "writer", "label": "Memory writer",
                                      "from": cc.model_name(PICKS["writer_model_id"]),
                                      "to": cc.model_name(OTHER_WRITER)}]
    config = entries[1]["config"]
    assert set(config) == {"engine", "writer", "reply", "fallback"} and config["fallback"] == []
    assert config["writer"] == {"id": OTHER_WRITER, "name": cc.model_name(OTHER_WRITER)}
    assert config["engine"]["id"] == "mem0_oss"
    assert not entries[0]["restorable"] and entries[2]["restorable"]
    text = str(out)
    for secret in ("vault://", "secret", "pgt_", "Mem0 OSS", "payload", "Release B"):
        assert secret not in text
    assert len(_entries(store, limit=1)) == 1


def test_another_settings_change_is_listed_without_its_values(store):
    store.update_agent_config(T, A, {"language": "en"}, OWNER_A, expected_version=1)
    newest = _entries(store)[0]
    assert newest["changed"] == [{"field": "other", "label": "Other settings", "from": None, "to": None}]


def test_restore_makes_a_new_version_and_touches_nothing_else(store):
    _apply(store, {"writer_model_id": OTHER_WRITER})
    store.update_agent_config(T, A, {"language": "en"}, OWNER_A, expected_version=2)
    first = _entries(store)[-1]["id"]
    trail = _state(store)[1]
    out = cc.review_entry(store, OWNER_A, T, CHAR, first, business_name="x")
    assert set(out) == REVIEW_KEYS and out["changed"] == ["writer"] and out["can_apply"]
    assert any("Language" in n for n in out["notes"])
    done = cc.restore(store, OWNER_A, T, CHAR, first, base_version=3)
    saved, rows = _state(store)
    assert set(done) == APPLIED_KEYS
    assert done["config_version"] == 4 and saved["writer_model_id"] == PICKS["writer_model_id"]
    assert saved["language"] == "en" and rows[1:] == trail
    newest = _entries(store)[0]
    assert newest["origin"] == "Restored" and newest["is_current"]
    again = cc.restore(store, OWNER_A, T, CHAR, first, base_version=3)
    assert again["already_applied"] and _state(store)[0]["config_version"] == 4


def test_restore_refuses_an_unavailable_model(store):
    _apply(store, {"writer_model_id": OTHER_WRITER})
    _policy(store, allowed_writer_models=(OTHER_WRITER,))
    first = _entries(store)[-1]
    assert not first["restorable"] and cc.model_name(PICKS["writer_model_id"]) in first["not_restorable_reason"]
    before = _state(store)
    with pytest.raises(cc.ChangeRefused) as err:
        cc.restore(store, OWNER_A, T, CHAR, first["id"], base_version=2)
    assert err.value.code == "model_not_allowed" and _state(store) == before


def test_restore_refuses_another_characters_entry(store):
    store.create_agent_config(T, "agent-two", OWNER_A, overrides=dict(PICKS))
    theirs = str(store.list_audit_events(T, OWNER_A, agent_id="agent-two")[0]["id"])
    for entry_id in (theirs, "nonsense"):
        with pytest.raises(cc.EntryNotFound):
            cc.review_entry(store, OWNER_A, T, CHAR, entry_id, business_name="x")
        with pytest.raises(cc.EntryNotFound):
            cc.restore(store, OWNER_A, T, CHAR, entry_id, base_version=1)
    assert store.get_agent_config_internal(T, A).config_version == 1


def test_restore_refuses_after_the_memory_system_changed(store):
    store.update_agent_config(T, A, {"engine": "card"}, ADMIN, expected_version=1, allow_engine_switch=True,
                              allow_legacy_rollback=True)
    entries = _entries(store)
    assert entries[0]["origin"] == "Memory move" and not entries[1]["restorable"]
    before = _state(store)
    with pytest.raises(cc.ChangeRefused) as err:
        cc.restore(store, OWNER_A, T, CHAR, entries[1]["id"], base_version=2)
    assert err.value.code == "not_applicable" and _state(store) == before


# --- repairing a broken live setup, wording, history scope ------------------


def _retire(monkeypatch, model_id):
    monkeypatch.setattr(cc.catalog, "RETIRED_WRITERS", frozenset({*cc.catalog.RETIRED_WRITERS, model_id}))


def test_a_retired_writer_can_be_replaced(store, monkeypatch):
    _retire(monkeypatch, PICKS["writer_model_id"])
    assert _apply(store, {"writer_model_id": OTHER_WRITER})["config_version"] == 2


def test_a_reply_model_no_longer_allowed_can_be_replaced(store):
    _policy(store, allowed_reply_models=(OTHER_REPLY,))
    assert _apply(store, {"reply_model_id": OTHER_REPLY})["config_version"] == 2


@pytest.mark.parametrize("break_it", [
    lambda s, m: _retire(m, PICKS["writer_model_id"]),
    lambda s, m: _policy(s, allowed_writer_models=(OTHER_WRITER,)),
])
def test_an_unusable_saved_writer_is_named_when_only_the_reply_changes(store, monkeypatch, break_it):
    break_it(store, monkeypatch)
    with pytest.raises(cc.ChangeRefused) as err:
        _apply(store, {"reply_model_id": OTHER_REPLY})
    assert "memory writer" in err.value.message.lower()
    assert cc.model_name(PICKS["writer_model_id"]) in err.value.message


def test_rows_use_the_agreed_labels_and_engine_names(store):
    out = _review(store, {"writer_model_id": OTHER_WRITER})
    assert [r["label"] for r in out["rows"]] == [
        "Memory engine", "Memory writer", "Reply model", "Embedding (fixed)", "Fallback"]
    assert out["rows"][0]["current"]["name"] == "Mem0 Native"
    assert cc.engine_name("card") == "Memory Card"
    _policy(store, allow_fallbacks=False)
    message = _refused(store, {"reply_fallback_chain": [FALLBACK]}, "fallback_not_allowed").message
    assert "allback" in message and "ackup" not in message


def test_history_lists_only_this_characters_saved_versions(store):
    for other in ("agent-two", "pgt_setup1"):
        store.create_agent_config(T, other, OWNER_A, overrides=dict(PICKS))
        store.update_agent_config(T, other, {"language": "en"}, OWNER_A, expected_version=1)
    _apply(store, {"writer_model_id": OTHER_WRITER})
    with pytest.raises(Exception):
        store.update_agent_config(T, A, {"language": "en"}, OWNER_A, expected_version=1)
    mine = {str(r["id"]) for r in store.list_audit_events(T, OWNER_A, agent_id=A)
            if r["action"] != "agent.config_update_rejected_stale_version"}
    assert {e["id"] for e in _entries(store)} == mine and len(mine) == 2
    assert [e["version"] for e in _entries(store, limit=2)] == [2, 1]
