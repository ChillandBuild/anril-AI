"""A Release B (Mem0) agent replies like a Card V1 agent: only the memory engine differs.

Drives the real engine.reply / continue_reply; only the network and LLM boundaries are faked."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest

from app.companion import chip_repeats, engine, memory_embed, store
from app.companion.gateway import AdapterRawResponse
from app.companion.kb.types import KbResult, Passage
from app.companion.models import AppTool, ToolResult
from app.services import ai_reply
from tests.test_release_b_runtime_e2e import (  # noqa: F401  (rb_env is a fixture)
    ADMIN, FakeCompanionStore, _make_companion, _seed_policy_and_creds, _test_only_prices, rb_env,
)

REAL_SHARED_REWRITE = engine._shared_rewrite   # conftest switches it off for every test file

PASSAGE = Passage(id="c1", document_id="d1", document_title="Main resource", tier=1, heading_path="Seventh House",
                  text="Guru in the 7th house brings partnership.", page_from=12, page_to=12, score=3)


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


@pytest.fixture
def parity(rb_env, monkeypatch):
    state = {"kb": [], "embed": [], "seen": [], "pending": {}}

    async def fake_kb(tenant_id, collection_id, message, history=None, *, companion_id=None, rewrite=None, **kw):
        state["kb"].append({"tenant_id": tenant_id, "collection_id": collection_id, "rewrite": rewrite, "opts": kw})
        return KbResult(topic="Marriage", passages=(PASSAGE,))

    async def fake_embed(texts, kind, tenant_id, model=None, retries=True):
        state["embed"].append(tenant_id)
        return [None for _ in texts]

    async def nothing(*a, **k):
        return []

    monkeypatch.setattr(store, "asked_questions", nothing)

    async def create_pending_turn(tenant_id, companion_id, conversation_id, st, tools, round_no):
        state["pending"]["turn-1"] = {"companion_id": companion_id, "conversation_id": conversation_id,
                                      "messages": json.loads(json.dumps(st)), "tools": tools, "round": round_no}
        return "turn-1"

    async def take_pending_turn(tenant_id, turn_id):
        return state["pending"].pop(turn_id, None)

    monkeypatch.setattr(engine.kb_search, "search", fake_kb)
    monkeypatch.setattr(engine.kb_learning, "schedule_log", lambda *a: None)
    monkeypatch.setattr(memory_embed, "embed", fake_embed)
    monkeypatch.setattr(chip_repeats, "_PENDING", {})
    for name in ("shown_chips", "seed_chips", "save_chips"):
        monkeypatch.setattr(store, name, nothing)
    monkeypatch.setattr(store, "create_pending_turn", create_pending_turn)
    monkeypatch.setattr(store, "take_pending_turn", take_pending_turn)

    def agent(agent_id="jothidar", overrides=None, **fields):
        cfg = rb_env["cfg_store"]
        _test_only_prices(monkeypatch, "google/gemini-3.8-flash")
        _seed_policy_and_creds(cfg, "t-jothidar", vault=rb_env["vault"], allow_unverified_models=True)
        cfg.create_agent_config("t-jothidar", agent_id, ADMIN, language="ta-en", overrides={**PICKS, **(overrides or {})})
        companion = dict(_make_companion("t-jothidar", agent_id, "Jothidar AI"), **fields)
        fake = FakeCompanionStore([companion])
        fake.install(monkeypatch)

        async def get_conversation(tenant_id, conversation_id):
            return dict(fake.conversations[conversation_id])

        monkeypatch.setattr(store, "get_conversation", get_conversation)
        return fake

    return dict(rb_env, state=state, agent=agent)


def _say(message="En velai eppo kidaikkum?", **kw):
    return asyncio.run(engine.reply("jothidar", "t-jothidar", "u-1", message, **kw))


def _reply_bodies(env):
    return [c["body"] for c in env["transport"].calls if c["role"] in ("reply", "tools")]


def test_knowledge_is_searched_with_the_rewrite_and_reaches_the_reply_model(parity, monkeypatch):
    monkeypatch.setattr(engine, "_shared_rewrite", REAL_SHARED_REWRITE)
    parity["agent"](knowledge_collection_id="col-astro", full_main_resource=True)
    _say()
    search = parity["state"]["kb"][0]
    assert (search["collection_id"], search["tenant_id"]) == ("col-astro", "t-jothidar")
    assert search["opts"] == {"full_main": True}
    assert search["rewrite"] is not None
    assert "Guru in the 7th house" in _reply_bodies(parity)[0]["messages"][0]["content"]
    rewrites = [c for c in parity["legacy_llm_calls"] if c["purpose"] == "companion_kb_rewrite"]
    assert [c["tenant_id"] for c in rewrites] == ["t-jothidar"]   # the legacy token meter's own path


@pytest.mark.parametrize("working_step, cap", [(True, 3000), (False, 700)])
def test_output_cap_is_the_legacy_one_and_the_reservation_uses_it(parity, monkeypatch, working_step, cap):
    from app.companion.release_b_engines import provider_calls
    bounds, real = [], provider_calls.reservation_bound_pico

    def spy(model, **kw):
        if kw.get("role") == "reply":
            bounds.append(kw["max_output_tokens"])
        return real(model, **kw)

    monkeypatch.setattr(provider_calls, "reservation_bound_pico", spy)
    parity["agent"](working_step=working_step)
    _say()
    assert _reply_bodies(parity)[0]["max_tokens"] == cap
    assert bounds and set(bounds) == {cap}   # every reservation is sized from the cap sent


def test_a_google_reply_model_gets_the_legacy_temperature(parity):
    parity["agent"](overrides={"reply_model_id": "google/gemini-3.8-flash"})
    _say()
    assert _reply_bodies(parity)[0]["temperature"] == 0.5


def test_a_when_question_about_the_chart_gets_the_prediction_temperature(parity):
    parity["agent"](overrides={"reply_model_id": "google/gemini-3.8-flash"}, chart_guard=True)
    _say("When will I get a job?")
    assert _reply_bodies(parity)[0]["temperature"] == 0.2


def test_chips_are_ranked_as_for_legacy(parity):
    parity["agent"]()
    r = _say(reply_format=engine.ReplyFormat())
    assert r.status == "done" and r.chips
    assert parity["state"]["embed"] and set(parity["state"]["embed"]) == {"t-jothidar"}
    seeds = [c for c in parity["legacy_llm_calls"] if c["purpose"] == "companion_chip_seed"]
    assert all(c["tenant_id"] == "t-jothidar" for c in seeds)


def test_error_chips_read_the_persons_own_chips(parity, monkeypatch):
    parity["agent"]()

    async def find_end_user(tenant_id, external_user_id):
        return {"id": "usr-1"}

    async def shown(tenant_id, companion_id, end_user_id, limit):
        parity["state"]["seen"].append(end_user_id)
        return []

    monkeypatch.setattr(store, "find_end_user", find_end_user)
    monkeypatch.setattr(store, "shown_chips", shown)
    chips = asyncio.run(engine.error_chips("t-jothidar", "jothidar", "u-1", "hello", "en"))
    assert chips and parity["state"]["seen"] == ["usr-1"]


def test_a_resumed_tool_turn_keeps_when_and_where_the_person_spoke(parity, monkeypatch):
    fake = parity["agent"](overrides={"reply_model_id": "google/gemini-3.8-flash"})
    original_person = fake.find_or_create_end_user

    async def abroad(*a, **k):
        return dict(await original_person(*a, **k), timezone="America/New_York")

    monkeypatch.setattr(store, "find_or_create_end_user", abroad)
    real_call = type(parity["transport"]).__call__
    asked = []

    def tool_then_text(self, req):
        if req.role == "tools" and not asked:
            asked.append(1)
            return AdapterRawResponse(http_status=200, payer_owner_type=req.expected_funding_source, payload={
                "model": req.model_id,
                "tool_calls": [{"id": "call-1", "type": "function",
                                "function": {"name": "order_status", "arguments": "{}"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0001, "is_byok": False}})
        return real_call(self, req)

    monkeypatch.setattr(type(parity["transport"]), "__call__", tool_then_text)
    runtime, recorded = parity["runtime"], []
    record = runtime.record_and_schedule_exchange
    monkeypatch.setattr(runtime, "record_and_schedule_exchange",
                        lambda **kw: recorded.append(kw) or record(**kw))

    before = datetime.now(timezone.utc)
    tool = AppTool(name="order_status", description="Order status", parameters={"type": "object", "properties": {}})
    paused = _say("Naalaikku enna?", tools=[tool])
    after_pause = datetime.now(timezone.utc)
    assert paused.status == "tool_call"

    done = asyncio.run(engine.continue_reply(
        paused.turn_id, "t-jothidar", [ToolResult(id="call-1", output="shipped")]))
    assert done.status == "done"
    assert before <= recorded[0]["observation_at"] <= after_pause
    assert recorded[0]["timezone_name"] == "America/New_York"
    rounds = [c["body"] for c in parity["transport"].calls if c["role"] == "tools"]
    assert rounds and {b.get("temperature") for b in rounds} == {0.4}   # what legacy tool rounds send


def test_the_live_trace_logs_the_model_that_actually_answered(parity, monkeypatch):
    traced = []
    monkeypatch.setattr(engine.trace, "schedule", lambda *a, **kw: traced.append(kw))
    monkeypatch.setattr(engine.app_data_log, "schedule", lambda *a: None)
    parity["agent"]()
    _say()
    assert traced[0]["model"] == _reply_bodies_model(parity) == "deepseek/deepseek-v4.1-flash-1214"


def _reply_bodies_model(env):
    return [c["model_id"] for c in env["transport"].calls if c["role"] == "reply"][0]


def test_tamil_reply_language_reaches_the_model_exactly_as_on_legacy(parity, monkeypatch):
    seen = []
    build = engine.build_messages
    monkeypatch.setattr(engine, "build_messages", lambda companion, *a, **kw: seen.append(
        (companion.get("language"), companion.get("reply_language"), companion.get("reply_language_code")))
        or build(companion, *a, **kw))
    parity["agent"]()
    _say("வேலை எப்போ?", reply_language="ta")
    expected = engine.with_reply_language(_make_companion("t-jothidar", "jothidar", "Jothidar AI"), "ta")
    assert seen[0] == (expected.get("language"), expected.get("reply_language"), expected.get("reply_language_code"))
    system = _reply_bodies(parity)[0]["messages"][0]["content"]
    assert expected.get("reply_language") and expected["reply_language"] in system
