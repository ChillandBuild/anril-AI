"""Mem0 in normal chat: the reply never waits for, or fails because of, the memory writer."""
import asyncio
import json
import types

import pytest

pytest.importorskip("mem0")

from app.companion import engine, memory, store
from app.companion.memory_v3 import mem0_host, native_binding
from app.companion.memory_v3.contracts import ProviderUnavailableError, ScopeError
from app.companion.memory_v3.mem0_deliveries import Deliveries
from tests.test_companion_engine import env, reply  # noqa: F401
from tests.test_mem0_native_runtime_3b import _make_fake_llm, _make_real_native_engine

COFFEE = {"filter coffee": ["User likes filter coffee"]}


@pytest.fixture
def host(tmp_path, env, monkeypatch):
    row = next(r for r in env.db.rows("companions") if r["id"] == env.vastu["id"])
    row.update(memory_level=2, privacy_mode="A")
    llm, calls = _make_fake_llm(COFFEE)
    opened = []

    def open_engine():
        opened.append(_make_real_native_engine(tmp_path / "mem0", llm_fn=lambda m: box.llm(m)))
        return opened[-1]

    def make():
        made = mem0_host.Mem0Host(tmp_path, "staging", {"t1": [row["id"]]}, open_engine)
        monkeypatch.setattr(mem0_host, "_host", made)
        return made

    box = types.SimpleNamespace(llm=llm, calls=calls, id=row["id"], row=row, make=make, path=tmp_path)
    box.now = make()
    monkeypatch.setattr(engine, "_provider", lambda *_: pytest.fail("fell back to another memory engine"))
    monkeypatch.setattr(engine, "_schedule_memory", lambda *_: pytest.fail("legacy refresh ran"))
    yield box
    mem0_host._host.close()


def person():
    return asyncio.run(store.find_end_user("t1", "48213"))["id"]


def test_reply_only_queues_then_a_later_reply_recalls(host, env):
    assert reply(host.id, "I like filter coffee").status == "done"
    assert host.calls == [] and host.now.deliveries.counts() == {"queued": 1}
    assert host.now.step() and not host.now.step()
    assert len(host.calls) == 1 and host.now.deliveries.counts() == {"done": 1}
    reply(host.id, "What drink do I like?")
    assert "User likes filter coffee" in str(env.state["llm"][-1]["messages"])


def test_writer_failure_is_parked_once_and_the_person_still_gets_replies(host):
    tries = []

    def broken(_):
        tries.append(1)
        raise RuntimeError("provider down")
    host.llm = broken
    assert reply(host.id, "I like filter coffee").status == "done"
    assert host.now.step() and not host.now.step()
    assert len(tries) == 1 and host.now.deliveries.counts() == {"parked": 1}
    assert reply(host.id, "Hello again").status == "done"


def test_storage_down_leaves_the_turn_waiting_and_replies_without_memory(host, monkeypatch):
    def down():
        raise ConnectionError("no storage")
    monkeypatch.setattr(host.now, "_open", down)
    assert reply(host.id, "I like filter coffee").status == "done"
    with pytest.raises(ConnectionError):
        host.now.step()
    assert host.now.deliveries.counts() == {"queued": 1}


def test_slow_lookup_does_not_hold_the_reply(host, monkeypatch):
    import time
    monkeypatch.setattr(mem0_host, "LOOKUP_SECONDS", 0.1)
    monkeypatch.setattr(host.now, "runtime", lambda: time.sleep(1))
    started = time.monotonic()
    out = asyncio.new_event_loop().run_until_complete(engine.reply(host.id, "t1", "48213", "hi"))
    assert out.status == "done" and time.monotonic() - started < 0.9


def test_unsaved_message_does_not_break_the_reply(host, monkeypatch):
    real = store.save_message

    async def save(tenant, conversation, role, *a, **k):
        return None if role == "user" else await real(tenant, conversation, role, *a, **k)
    monkeypatch.setattr(store, "save_message", save)
    assert reply(host.id, "I like filter coffee").status == "done"
    assert host.now.deliveries.counts() == {}


def test_repeat_after_a_restart_is_not_paid_for_twice(host, env):
    reply(host.id, "I like filter coffee")
    host.now.step()
    user, answer = env.db.rows("companion_messages")[-2:]
    host.now.close()
    host.now = host.make()
    conv = {"id": user["conversation_id"], "end_user_id": user["end_user_id"]}
    session = native_binding.for_conversation("t1", host.row, conv)
    asyncio.run(session.record_saved_turn(user, answer))
    assert not host.now.step() and len(host.calls) == 1


def test_turn_cut_off_mid_write_is_parked_not_resent(host):
    reply(host.id, "I like filter coffee")
    assert host.now.deliveries.claim()
    host.now.close()
    host.now = host.make()
    assert host.now.deliveries.interrupted == 1 and not host.now.step() and host.calls == []


def test_forgetting_a_person_wipes_waiting_turns_and_memories(host):
    reply(host.id, "I like filter coffee")
    host.now.step()
    reply(host.id, "zebrafish secret")
    who = person()
    asyncio.run(store.forget_end_user("t1", who))
    assert not host.now.step() and host.now.facts("t1", host.id, who) == []
    raw = b"".join(p.read_bytes() for p in host.path.glob("deliveries-*"))
    assert b"zebrafish" not in raw


def test_reply_that_began_before_forgetting_is_not_remembered(tmp_path):
    clock = [100.0]
    d = Deliveries(tmp_path / "d.sqlite3", clock=lambda: clock[0])
    d.erase("t1", person="p")
    assert d.add("k1", "t1", "a", "p", {}, said_at=99) == "erased"
    assert d.add("k2", "t1", "a", "other", {}, said_at=99) == "queued"
    assert d.add("k3", "t1", "a", "p", {}, said_at=101) == "queued"
    d.close()


def test_owner_sees_and_deletes_one_memory(host):
    reply(host.id, "I like filter coffee")
    host.now.step()
    shown = asyncio.run(memory.list_memory("t1", host.id, "48213"))
    assert [f.text for f in shown] == ["User likes filter coffee"]
    assert asyncio.run(memory.forget_fact("t1", host.id, "48213", shown[0].id))
    assert asyncio.run(memory.list_memory("t1", host.id, "48213")) == []


def test_deleting_a_character_or_tenant_is_scoped(host):
    reply(host.id, "I like filter coffee")
    host.now.step()
    who = person()
    host.now.forget("t2", everything=True)
    host.now.forget("t1", "another-agent")
    assert host.now.facts("t1", host.id, who)
    host.now.forget("t1", host.id)
    assert host.now.facts("t1", host.id, who) == []


def test_off_by_default_and_refuses_half_a_setup(monkeypatch, tmp_path):
    for name in ("MEM0_HISTORY_ROOT", "MEM0_STORAGE_ENV", "ANRIL_MEM0_NATIVE_AGENTS",
                 "ANRIL_MEM0_NATIVE_RUNTIME_ENABLED", "ANRIL_MEMORY_PILOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(mem0_host, "_host", None)
    assert mem0_host.start(True) is None and mem0_host._host is None
    mem0_host.forget("t1")   # nothing was ever stored
    monkeypatch.setenv("ANRIL_MEM0_NATIVE_AGENTS", json.dumps({"t1": ["a"]}))
    assert mem0_host._agents() == {}   # the list alone does nothing
    monkeypatch.setenv("ANRIL_MEM0_NATIVE_RUNTIME_ENABLED", "1")
    with pytest.raises(ValueError):
        mem0_host.start(True)
    monkeypatch.setenv("ANRIL_MEMORY_PILOT", json.dumps({"t1": {}}))
    with pytest.raises(ValueError, match="two memory engines"):
        mem0_host._agents()
    monkeypatch.setenv("MEM0_HISTORY_ROOT", str(tmp_path))
    with pytest.raises(ProviderUnavailableError):
        mem0_host.forget("t1")


def test_a_later_save_reports_to_the_lab_under_the_same_message(host, monkeypatch):
    from app.companion import memory_lab as lab
    events = []
    monkeypatch.setattr(lab, "_enqueue", events.append)
    for name, value in (("EVENTS", "1"), ("EVENT_KEY", "k" * 32), ("TENANTS", '{"t1":"host=/none"}'),
                        ("CONNECTED_TENANTS", "t1")):
        monkeypatch.setenv("MEMORY_LAB_" + name, value)
    reply(host.id, "I like filter coffee")
    asked = {e["traceId"] for e in events}
    assert len(asked) == 1
    events.clear()
    assert host.now.step()
    assert "native_extraction" in {e["stage"] for e in events}
    assert {e["traceId"] for e in events} == asked
    assert "coffee" not in json.dumps(events)


def test_forgotten_words_do_not_live_on_in_the_next_prompt(host, env):
    reply(host.id, "Please always reply in Tamil because I am from Zebrapatti")
    host.now.step()
    who = person()
    host.now.forget("t1", host.id, who)
    context = host.now.runtime().adapter.build_reply_context(host.now.identity("t1", host.id, who).to_scope(), [])
    assert "Zebrapatti" not in str(context) and not context.active_preferences


def test_an_empty_id_never_wipes_a_whole_client(host):
    reply(host.id, "I like filter coffee")
    host.now.step()
    with pytest.raises(ScopeError):
        mem0_host.forget("t1", "", "")
    assert host.now.facts("t1", host.id, person())
    mem0_host.forget("t1", everything=True)
    assert host.now.facts("t1", host.id, person()) == []


def test_a_second_process_cannot_take_over_a_running_write(tmp_path):
    first = Deliveries(tmp_path / "d.sqlite3")
    first.add("k", "t1", "a", "p", {}, said_at=1)
    first.claim()
    with pytest.raises(RuntimeError, match="Another process"):
        Deliveries(tmp_path / "d.sqlite3")
    assert first.counts() == {"writing": 1}
    first.close()
    again = Deliveries(tmp_path / "d.sqlite3")
    assert again.interrupted == 1
    again.close()


def test_retrying_a_parked_turn_stays_inside_its_client(tmp_path):
    d = Deliveries(tmp_path / "d.sqlite3")
    d.add("k", "t1", "a", "p", {"x": 1}, said_at=1)
    seq = d.claim()[0]
    d.finish(seq, "parked", "TimeoutError")
    assert not d.retry_parked(seq, "t2") and d.retry_parked(seq, "t1")
    d.close()


def test_deleting_one_memory_says_the_chat_may_still_hold_the_words(host, monkeypatch):
    from app.companion import alerts
    told = []

    async def alert(tenant, kind, *_a, **_k):
        told.append((tenant, kind))
    monkeypatch.setattr(alerts, "alert", alert)
    reply(host.id, "I like filter coffee")
    host.now.step()
    shown = asyncio.run(memory.list_memory("t1", host.id, "48213"))
    assert asyncio.run(memory.forget_fact("t1", host.id, "48213", shown[0].id))
    assert ("t1", "companion_memory_delete_incomplete") in told


def test_a_turn_paused_before_a_delete_is_not_saved_after_it(host, env, monkeypatch):
    from app.companion.models import ToolResult
    from tests.test_companion_tools import CHART, GET_CHART, call
    script = [("", [call()]), ("[mood: warm] Ungal lagnam Kumbham.", [])] * 2

    async def with_tools(*_a, **_k):
        return script.pop(0)
    monkeypatch.setattr(engine.ai_reply, "_llm_chat_with_tools", with_tools)

    def finish(turn):
        done = asyncio.run(engine.continue_reply(turn, "t1", [ToolResult(id="call_1", output=CHART)]))
        assert done.status == "done"
    paused = reply(host.id, "I like filter coffee", tools=[GET_CHART])
    assert paused.status == "tool_call"
    host.now.forget("t1", host.id, person())   # the owner clears the memory while the app fetches the chart
    finish(paused.turn_id)
    assert not host.now.step() and host.calls == [] and host.now.facts("t1", host.id, person()) == []
    finish(reply(host.id, "I like filter coffee", tools=[GET_CHART]).turn_id)   # said after the delete: kept
    assert host.now.step() and host.now.facts("t1", host.id, person())


def test_operator_sees_and_clears_what_is_stuck(host, monkeypatch):
    from fastapi.testclient import TestClient
    from app.dependencies.system_admin import get_system_admin
    from app.main import app
    from app.routes import operator
    logged = []
    monkeypatch.setattr(operator, "get_supabase", lambda: None)
    monkeypatch.setattr(operator, "_require_tenant", lambda *_: None)
    monkeypatch.setattr(operator, "record_audit_event", lambda _db, **row: logged.append(row["action"]))
    host.llm = lambda _: (_ for _ in ()).throw(RuntimeError("provider down"))
    reply(host.id, "I like filter coffee")
    host.now.step()
    client = TestClient(app)
    base = "/api/v1/operator/clients/{}/memory"
    assert client.get(base.format("t1") + "/stuck").status_code in (401, 403)
    app.dependency_overrides[get_system_admin] = lambda: {"user_id": "admin-1"}
    try:
        (turn,) = client.get(base.format("t1") + "/stuck").json()["turns"]
        assert "coffee" not in str(turn) and client.get(base.format("t2") + "/stuck").json()["turns"] == []
        assert client.post(base.format("t2") + f"/turns/{turn['seq']}/retry").status_code == 404
        assert client.post(base.format("t1") + f"/turns/{turn['seq']}/retry").status_code == 200
        assert logged == ["operator.memory_turn_retried"]
        monkeypatch.setattr(mem0_host, "_host", None)
        assert client.get(base.format("t1") + "/stuck").status_code == 409
    finally:
        app.dependency_overrides.pop(get_system_admin)
        monkeypatch.setattr(mem0_host, "_host", host.now)


def test_a_failed_lab_delete_is_not_reported_as_done(host, monkeypatch):
    from app.companion import memory_lab as lab
    reply(host.id, "I like filter coffee")
    monkeypatch.setenv("MEMORY_LAB_TENANTS", json.dumps({"t1": "host=/nowhere dbname=x"}))
    monkeypatch.setenv("MEMORY_LAB_EVENT_KEY", "k" * 32)
    with pytest.raises(lab.ErasureFailed):
        asyncio.run(store.forget_end_user("t1", person()))
    monkeypatch.delenv("MEMORY_LAB_TENANTS")
    asyncio.run(store.forget_end_user("t1", person()))   # trying again finishes the job


def writer_dates(call):
    text = call[-1]["content"] if isinstance(call, list) else str(call)
    return [text.split(f"## {name} Date\n")[1][:10] for name in ("Observation", "Current")]


@pytest.mark.parametrize("zone, day", [("Asia/Kolkata", "2026-11-03"), ("America/Toronto", "2026-11-02"), (None, "2026-11-03")])
def test_mem0_gets_the_day_it_was_for_the_person_when_they_spoke(host, monkeypatch, zone, day):
    """2 Nov 20:00 UTC is 01:30 on the 3rd in India. It is saved weeks later, and still counts as that day."""
    from datetime import datetime, timezone
    seen = []
    write = host.llm
    host.llm = lambda messages: seen.append(messages) or write(messages)

    class Then(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 2, 20, 0, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(engine, "datetime", Then)
    asyncio.run(engine.reply(host.id, "t1", "48213", "I like filter coffee, viva is tomorrow", timezone_name=zone))
    assert host.now.step()
    assert writer_dates(seen[0]) == [day, day]


def test_a_day_does_not_stick_to_the_next_save(host):
    """A row queued before days were kept has none: Mem0 then uses its own clock."""
    from datetime import datetime, timezone
    from app.companion.memory_v3 import mem0_native
    seen, write = [], host.llm
    host.llm = lambda messages: seen.append(messages) or write(messages)
    identity = host.now.identity("t1", host.id, "p1", "c1")
    with mem0_native.said_on("2020-01-05"):
        host.now.runtime().ingest_messages(identity, [{"role": "user", "content": "one"}], message_id="m1")
    host.now.runtime().ingest_messages(identity, [{"role": "user", "content": "two"}], message_id="m2")
    assert writer_dates(seen[0])[0] == "2020-01-05"
    assert writer_dates(seen[1])[0] == datetime.now(timezone.utc).date().isoformat()


def test_an_agent_on_this_host_gets_no_new_rules_and_no_labels(host):
    """The newer memory system adds writer rules and labels in the same process. This host's agents stay as they were."""
    from app.companion.memory_v3 import mem0_native
    seen, write = [], host.llm
    host.llm = lambda messages: seen.append(messages) or write(messages)
    with mem0_native.said_on("2026-11-02"):
        host.now.runtime().ingest_messages(host.now.identity("t1", host.id, "p1", "c1"),
                                           [{"role": "user", "content": "one"}], message_id="m1")
    assert seen and "Custom Instructions" not in json.dumps(seen[0])


def test_a_turn_paused_past_midnight_keeps_the_day_the_person_spoke(host, monkeypatch):
    from datetime import datetime, timezone
    from app.companion.models import ToolResult
    from tests.test_companion_tools import CHART, GET_CHART, call
    clock = {"at": datetime(2026, 11, 2, 18, 29, tzinfo=timezone.utc)}   # 23:59 on the 2nd in India

    class Then(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["at"].astimezone(tz)

    async def with_tools(*_a, **_k):
        return rounds.pop(0)

    rounds = [("", [call()]), ("[mood: calm] Noted!", [])]
    monkeypatch.setattr(engine, "datetime", Then)
    monkeypatch.setattr(engine.ai_reply, "_llm_chat_with_tools", with_tools)
    paused = reply(host.id, "I like filter coffee", tools=[GET_CHART])
    clock["at"] = datetime(2026, 11, 2, 18, 32, tzinfo=timezone.utc)
    done = asyncio.run(engine.continue_reply(paused.turn_id, "t1", [ToolResult(id="call_1", output=CHART)]))
    assert done.status == "done"
    db = host.now.deliveries._db
    assert json.loads(db.execute("SELECT payload FROM deliveries").fetchone()[0])["said_on"] == "2026-11-02"


def test_a_parked_save_retried_later_keeps_its_day(host):
    seen, write = [], host.llm

    def flaky(messages):
        seen.append(messages)
        if len(seen) == 1:
            raise TimeoutError
        return write(messages)

    host.llm = flaky
    base = {"conversation_id": "c1", "tenant_id": "t1", "companion_id": host.id, "end_user_id": "p1"}
    session = mem0_host.select("t1", host.row, {"id": "c1", "end_user_id": "p1"})
    asyncio.run(session.record_saved_turn(
        dict(base, id="m1", role="user", content="viva is tomorrow"),
        dict(base, id="m2", role="assistant", content="All the best"), said_at=1, said_on="2026-11-03"))
    d = host.now.deliveries
    assert host.now.step() and d.counts() == {"parked": 1}
    assert d.retry_parked(1, "t1") and host.now.step()
    assert [writer_dates(m) for m in seen] == [["2026-11-03"] * 2] * 2
