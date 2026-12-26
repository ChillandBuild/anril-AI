"""Chat-history retention: old chat rows go, everything else stays, and nothing is deleted until it is switched on."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.companion import release_b_bootstrap as boot
from app.companion.release_b_engines import retention
from app.companion.release_b_engines.retention import delete_old_chat, run_retention
from tests.fake_supabase import FakeSupabase

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
CUTOFF = NOW - timedelta(days=30)


def _at(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat()


def _chat(db, conversation, days, *, tenant="t1", agent="a1", last=None):
    if not any(c["id"] == conversation for c in db.rows("companion_conversations")):
        db.add("companion_conversations", id=conversation, tenant_id=tenant, companion_id=agent,
               end_user_id="p1", last_message_at=_at(last if last is not None else min(days)))
    for d in days:
        db.add("companion_messages", id=f"{conversation}-{d}", tenant_id=tenant, companion_id=agent,
               conversation_id=conversation, end_user_id="p1", role="user", content="hello", created_at=_at(d))


def _ids(db, table):
    return {r["id"] for r in db.rows(table)}


def test_only_this_agents_old_chat_goes():
    db = FakeSupabase()
    _chat(db, "old", [40, 45])
    _chat(db, "mixed", [31, 5])
    _chat(db, "new", [3])
    _chat(db, "other-agent", [90], agent="a2")
    _chat(db, "other-client", [90], tenant="t2")          # same agent id, another client
    assert delete_old_chat(db, "t1", "a1", CUTOFF, now=NOW) == 3
    assert _ids(db, "companion_messages") == {"mixed-5", "new-3", "other-agent-90", "other-client-90"}
    assert _ids(db, "companion_conversations") == {"mixed", "new", "other-agent", "other-client"}
    assert delete_old_chat(db, "t1", "a1", CUTOFF, now=NOW) == 0          # running it again changes nothing


def test_a_conversation_that_still_holds_a_message_is_never_deleted():
    db = FakeSupabase()
    _chat(db, "c", [2], last=60)                 # last_message_at was never moved on
    assert delete_old_chat(db, "t1", "a1", CUTOFF, now=NOW) == 0
    assert _ids(db, "companion_messages") == {"c-2"} and _ids(db, "companion_conversations") == {"c"}


def test_a_long_backlog_is_worked_through_in_batches(monkeypatch):
    monkeypatch.setattr(retention, "CHAT_DELETE_BATCH", 2)
    monkeypatch.setattr(retention, "CHAT_DELETE_MAX_PER_PASS", 4)
    db = FakeSupabase()
    for i in range(3):
        _chat(db, f"c{i}", [40 + i, 50 + i, 60 + i], last=40 + i)
    counts = [delete_old_chat(db, "t1", "a1", CUTOFF, now=NOW) for _ in range(4)]
    assert counts == [4, 4, 1, 0]
    assert not db.rows("companion_messages") and not db.rows("companion_conversations")


@pytest.mark.parametrize("tenant, agent, cutoff", [
    ("", "a1", CUTOFF), ("t1", "", CUTOFF), ("t1", "a1", NOW), ("t1", "a1", CUTOFF.replace(tzinfo=None))])
def test_an_unclear_request_deletes_nothing(tenant, agent, cutoff):
    db = FakeSupabase()
    _chat(db, "old", [40])
    with pytest.raises(ValueError):
        delete_old_chat(db, tenant, agent, cutoff, now=NOW)
    assert _ids(db, "companion_messages") == {"old-40"}


class _Configs:
    """Agent settings: {agent: chat days}. "bad" cannot be read."""

    def __init__(self, days):
        self.days = days

    def list_agent_keys(self):
        return [("t1", a) for a in self.days]

    def get_policy_internal(self, _tenant):
        return None

    def resolve_effective(self, tenant, agent):
        if agent == "bad":
            raise RuntimeError("settings unreadable")
        return SimpleNamespace(tenant_id=tenant, agent_id=agent, retention_memory_days=None,
                               retention_chat_days=self.days[agent])


def _svc(days):
    swept = []
    jobs = SimpleNamespace(owners=lambda: [], expire_older_than=lambda before, tenant=None: swept.append((before, tenant)) or 0)
    return SimpleNamespace(jobs=jobs, config_store=_Configs(days), engines={}, service=SimpleNamespace()), swept


def test_an_agent_with_no_saved_memories_still_has_its_chat_limit_applied():
    svc, _ = _svc({"memory-off": 30, "keeps-all": None})
    calls = []
    report = run_retention(svc, now=NOW, chat_deleter=lambda *a: calls.append(a) or 7)
    assert calls == [("t1", "memory-off", CUTOFF)] and report.chat_rows_removed == 7


def test_one_agents_failure_does_not_stop_the_others_or_the_queue():
    svc, swept = _svc({"bad": 30, "fails": 30, "fine": 20})

    def deleter(_tenant, agent, _cutoff):
        if agent == "fails":
            raise ConnectionError("database away")
        return 2
    report = run_retention(svc, now=NOW, chat_deleter=deleter)
    assert report.chat_rows_removed == 2
    assert report.errors == ["chat:RuntimeError", "chat:ConnectionError"]
    assert swept == [((NOW - timedelta(days=20)).timestamp(), "t1"), ((NOW - timedelta(days=30)).timestamp(), None)]


def test_without_a_deleter_the_waiting_agents_are_named():
    svc, _ = _svc({"a1": 30, "keeps-all": None})
    report = run_retention(svc, now=NOW)
    assert report.chat_history_pending == ["a1"] and report.chat_rows_removed == 0


@pytest.mark.parametrize("production, switch, allowed", [
    (True, "on", True), (True, "", False), (True, "yes", False), (False, "on", False)])
def test_real_chat_is_deleted_only_on_the_server_with_the_switch_on(monkeypatch, production, switch, allowed):
    monkeypatch.setattr(boot, "is_production", lambda: production)
    monkeypatch.setenv("ANRIL_RELEASE_B_CHAT_DELETION", switch)
    assert (boot._chat_deleter() is not None) is allowed
