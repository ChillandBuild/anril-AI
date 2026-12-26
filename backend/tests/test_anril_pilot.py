"""Offline vertical tests using real storage and fake provider transports."""

import asyncio
import json

import pytest

from app.companion import engine, store
from app.companion.memory_v3 import pilot
from tests import test_companion_engine as companion

env = companion.env
reply = companion.reply


class Fake:
    def __init__(self):
        self.replies = []
        self.writes = []

    def write(self, messages):
        data = json.loads(messages[-1]["content"])
        self.writes.append(data)
        current = data["current"]
        return json.dumps(
            {
                "memory": [
                    {
                        "fact": current["content"],
                        "status": "confirmed",
                        "source_message_ids": [current["id"]],
                        "reason": "an unsupported guess",
                        "reason_evidence_ids": [current["id"]],
                    }
                ]
            }
        )

    def reply(self, messages):
        self.replies.append(messages)
        return "[mood: warm] Understood, thanks."

    def embed(self, text, kind):
        return [1.0] + [0.0] * 767


@pytest.fixture
def active(tmp_path, env, monkeypatch):
    env.vastu = env.db.rows("companions")[1]
    env.vastu.update(memory_level=2, status="live", privacy_mode="A")
    person = asyncio.run(store.find_or_create_end_user("t1", "48213", None, None))
    fake = Fake()
    spec = {"t1": {"daily_cap_inr": 5, "agents": {env.vastu["id"]: [person["id"]]}}}
    service = pilot.Pilot(tmp_path, spec, lambda *_: fake)
    monkeypatch.setattr(pilot, "_service", service)
    return service, person["id"], fake


def test_actual_engine_round_trip(active, env):
    service, uid, fake = active
    agent = env.vastu["id"]
    result = reply(agent, "I prefer quiet cafes.")
    assert result.text == "Understood, thanks."
    assert not fake.writes and not env.state["llm"]
    assert service.drain("t1")
    assert not service.drain("t1")
    assert len(fake.writes) == 1
    records = asyncio.run(pilot.visible_records("t1", agent, uid))
    assert records[0]["reason_status"] == "unknown"
    assert not asyncio.run(pilot.visible_records("t2", agent, uid))
    reply(agent, "Where do I like to read?")
    context = fake.replies[-1][0]["content"]
    assert "quiet cafes" in context and "an unsupported guess" not in context
    assert asyncio.run(engine.forget_person("t1", "48213"))
    assert not asyncio.run(pilot.visible_records("t1", agent, uid))
    assert not service.drain("t1")


def test_routing_and_kill_switch(active, env, tmp_path):
    service, uid, fake = active
    assert pilot.select("t1", env.vastu, uid)
    assert not pilot.select("t1", env.vastu, "different")
    assert not pilot.select("t2", env.vastu, uid)
    assert not pilot.select("t1", dict(env.vastu, memory_level=1), uid)
    reply(env.vastu["id"], "Hello", use_memory=False)
    assert not fake.replies
    (tmp_path / "STOP").touch()
    assert not pilot.select("t1", env.vastu, uid)
    assert not service.drain("t1")


def test_privacy_and_masking(active, env):
    service, uid, fake = active
    env.vastu.update(privacy_mode="B")
    reply(env.vastu["id"], "My OTP is 123456")
    service.drain("t1")
    assert "123456" not in str(fake.writes)
    reply(env.vastu["id"], "My favourite fruit is guava.")
    service.drain("t1")
    assert not asyncio.run(pilot.visible_records("t1", env.vastu["id"], uid))
    assert asyncio.run(pilot.export_user("t1", uid))
    asyncio.run(pilot.forget_agent("t1", env.vastu["id"]))
    assert not asyncio.run(pilot.export_user("t1", uid))


def test_erase_before_first_lookup(active, env):
    _service, uid, _fake = active
    session = pilot.select("t1", env.vastu, uid)
    asyncio.run(pilot.forget_user("t1", uid))
    assert not asyncio.run(session.current())


def test_erasure_during_generation(active, env):
    service, uid, fake = active

    def erase(messages):
        service.storage("t1").forget_user("t1", uid)
        return "An obsolete answer"

    fake.reply = erase
    result = reply(env.vastu["id"], "Can you remind me?")
    assert "obsolete" not in result.text
    assert not env.db.rows("companion_messages")


def test_old_jobs_skip_selected_pairs(active, env):
    from app.companion import memory_sweep

    _, uid, _ = active
    assert asyncio.run(memory_sweep.run_claimed(env.vastu, uid, 20, None)) == "busy"


def test_legacy_unflagged_openrouter_is_secret(env, monkeypatch):
    from app.config_dynamic import SECRET_SETTING_KEYS
    from app.routes import app_settings

    monkeypatch.setattr(app_settings, "get_supabase", lambda: env.db)
    key = "openrouter_api_key"
    secret = "synthetic-private-credential"
    env.db.add(
        "app_settings",
        tenant_id="t1",
        key=key,
        is_secret=False,
        value=secret,
        updated_at=None,
    )
    result = asyncio.run(app_settings.list_settings({"tenant_id": "t1"}))
    assert secret not in str(result)
    assert key in SECRET_SETTING_KEYS


def test_reply_masks_secrets(active, env):
    _, _, fake = active
    reply(env.vastu["id"], "My OTP is 123456")
    assert "123456" not in str(fake.replies)


def test_provider_outage_never_falls_through_to_other_models(active, env):
    def unavailable(messages):
        raise RuntimeError("offline")

    service, _uid, fake = active
    fake.reply = unavailable
    result = reply(env.vastu["id"], "Something")
    assert result.text == engine.fallback_line("en")
    assert not env.state["llm"] and not service.drain("t1")


@pytest.mark.parametrize("mode,visible", [("A", True), ("B", False)])
def test_delayed_reason_visibility(active, env, mode, visible):
    service, uid, fake = active
    agent = env.vastu["id"]
    env.vastu["privacy_mode"] = mode
    reply(agent, "I prefer quiet cafes")
    assert service.drain("t1")
    env.vastu["privacy_mode"] = "A"

    def delayed(messages):
        data = json.loads(messages[-1]["content"])
        source = data["history"][0]
        return json.dumps(
            {
                "memory": [
                    {
                        "fact": source["content"],
                        "status": "confirmed",
                        "source_message_ids": [source["id"]],
                        "reason": "I read there",
                        "reason_evidence_ids": [data["current"]["id"]],
                    }
                ]
            }
        )

    fake.write = delayed
    reply(agent, "I prefer quiet cafes because I read there")
    assert service.drain("t1")
    (entry,) = asyncio.run(pilot.export_user("t1", uid))
    assert entry["reason"] == "I read there"
    assert bool(asyncio.run(pilot.visible_records("t1", agent, uid))) is visible


def test_tenant_erasure_while_queued(active, env):
    service, uid, _fake = active
    reply(env.vastu["id"], "I live near a river.")
    service.drain("t1")
    reply(env.vastu["id"], "Another message.")
    session = pilot.select("t1", env.vastu, uid)
    pilot.forget_tenant("t1")
    assert not asyncio.run(session.current())
    assert not service.drain("t1")
    assert not asyncio.run(pilot.export_user("t1", uid))


@pytest.mark.parametrize("change", [None, "privacy_mode", "chart_guard"])
def test_tools_stay_on_pilot(active, env, monkeypatch, change):
    from app.companion.models import ToolResult
    from tests.test_companion_tools import GET_CHART

    service, _uid, fake = active

    def generate(messages, tools):
        if messages[-1]["role"] == "tool":
            return "[mood: calm] Thanks for sharing.", []
        return "", [
            {"id": "c1", "function": {"name": GET_CHART.name, "arguments": "{}"}}
        ]

    fake.reply_with_tools = generate
    result = reply(env.vastu["id"], "Show my chart", tools=[GET_CHART])
    assert result.status == "tool_call"
    if change:
        env.vastu[change] = "B" if change == "privacy_mode" else not env.vastu.get(change)
        with pytest.raises(engine.TurnExpired):
            asyncio.run(engine.continue_reply(
                result.turn_id, "t1", [ToolResult(id="c1", output={"rasi": "test"})]
            ))
        assert not service.drain("t1")
        return
    final = asyncio.run(
        engine.continue_reply(
            result.turn_id, "t1", [ToolResult(id="c1", output={"rasi": "test"})]
        )
    )
    assert final.status == "done" and "Thanks" in final.text
    assert not env.state["llm"]
    assert service.drain("t1") and "rasi" not in str(fake.writes)

def test_scheduler_off_and_rollback_leave_erase_access(tmp_path,monkeypatch):
    monkeypatch.setattr(pilot, "_service", None)
    monkeypatch.setenv("ANRIL_MEMORY_DIR",str(tmp_path))
    monkeypatch.setenv("ANRIL_MEMORY_PILOT", json.dumps({"t":{"daily_cap_inr":1,"agents":{"a":["u"]}}}))
    assert pilot.start(False) is None
    assert not pilot.owns_pair("t","a","u")
    async def cycle():
        task = pilot.start(True)
        assert pilot.owns_pair("t","a","u")
        await pilot.stop(task)
    asyncio.run(cycle())
    assert not pilot.owns_pair("t","a","u")


def test_script_filter_and_birth_redaction(active,env):
    service, _, fake = active
    env.vastu.update(language="ta-en", chart_guard=True)
    session = pilot.select("t1",env.vastu,active[1])
    fake.reply=lambda messages: "ஹலோ there"
    with pytest.raises(pilot.PermanentWriteError):
        asyncio.run(session.chat([{"role":"user","content":"Hi"}]))
    row=pilot._turn({"id":"1","role":"user","content":"I was born on 19 Nov 2003 at 10:30 AM in Madurai. I love cats."},True)
    assert not row or "2003" not in row["content"]


def test_bad_writer_response_parked_once(active, env):
    import sqlite3

    service, _, fake = active
    fake.write = lambda messages: "malformed"
    reply(env.vastu["id"], "I prefer quiet cafes.")
    with pytest.raises(pilot.PermanentWriteError):
        service.drain("t1")
    with sqlite3.connect(service.directory("t1") / "memory.sqlite3") as db:
        assert db.execute("SELECT state FROM inbox").fetchone() == ("parked",)


def test_pending_tool_state_masks_secret(active, env):
    from tests.test_companion_tools import GET_CHART

    _, _, fake = active
    fake.reply_with_tools = lambda *_: ("", [
        {"id": "c1", "function": {"name": GET_CHART.name, "arguments": "{}"}}
    ])
    result = reply(env.vastu["id"], "Show my chart. My OTP is 482913", tools=[GET_CHART])
    assert result.status == "tool_call"
    pending = env.db.rows("companion_pending_turns")[0]
    assert "482913" not in json.dumps(pending, default=str)

