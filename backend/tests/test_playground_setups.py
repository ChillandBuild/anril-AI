"""The Playground "try other models" routes, on the real engine, stores, ledger and HTTP adapters.
Only the network (httpx.MockTransport) and Supabase (FakeSupabase) are fake."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytest.importorskip("mem0")

from app.companion import engine, playground_ids, playground_setups, release_b_bootstrap as boot, store
from app.companion.release_b_engines.contract import Owner
from app.routes import playground_setups as routes
from tests.fake_supabase import FakeSupabase
from tests.test_playground_test_setup_storage import Net
from tests.test_release_b_gateway import ADMIN, OWNER_A
from tests.test_release_b_startup import PICKS, _configure, _start, env  # noqa: F401

DEEP, LUNA = "deepseek/deepseek-v4.1-flash-1214", "openai/gpt-6-luna"
ENGINE = "mem0_oss"
LIVE_SETUP = {"engine": ENGINE, "writer_model_id": LUNA, "reply_model_id": DEEP, "reply_fallback_chain": []}
SWAPPED = {"engine": ENGINE, "writer_model_id": DEEP, "reply_model_id": LUNA, "reply_fallback_chain": []}
SAID = "FACT[Prefers filter coffee without sugar]"


class PgNet(Net):
    """A model in `broken` answers 500; `during_reply` runs while a reply call is out."""
    broken: set = frozenset()
    during_reply = None
    ask_tool = None

    def handler(self, req):
        body = json.loads(req.content)
        if body.get("model") in self.broken:
            self.requests.append({"url": str(req.url), "body": body, "auth": ""})
            return httpx.Response(500, json={"error": {"message": "down"}})
        if self.during_reply and "messages" in body and "## New Messages" not in str(body["messages"][-1].get("content")):
            hook, self.during_reply = self.during_reply, None
            hook()
        if self.ask_tool and body.get("tools"):
            name, self.ask_tool = self.ask_tool, None
            self.requests.append({"url": str(req.url), "body": body, "auth": ""})
            return httpx.Response(200, json={
                "model": body["model"], "provider": "OpenAI",
                "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "call-1", "type": "function", "function": {"name": name, "arguments": "{}"}}]},
                    "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 5, "cost": 0.0001, "is_byok": False}})
        return super().handler(req)


class World:
    def __init__(self, svc, net, db, character):
        self.svc, self.net, self.db, self.cid = svc, net, db, character["id"]
        self.ctx = {"tenant_id": "tenant-a", "user_id": "owner-a", "role": "owner"}
        app = FastAPI()
        app.include_router(routes.router, prefix="/api/v1/companions")
        app.dependency_overrides[routes.require_companions_manage] = lambda: dict(self.ctx)
        self.http = TestClient(app)
        self.base = f"/api/v1/companions/{self.cid}/playground-setups"

    def create(self, mode="single", **setups):
        res = self.http.post(self.base, json={"mode": mode, "setups": setups or {"s": SWAPPED}})
        assert res.status_code == 200, res.text
        return res.json()

    def say(self, session, side, message=SAID, turn=0):
        return self.http.post(f"{self.base}/{session}/sides/{side}/chat", json={"message": message, "turn": turn})

    def activity(self, session, side):
        res = self.http.get(f"{self.base}/{session}/sides/{side}/activity")
        assert res.status_code == 200, res.text
        return res.json()

    def person(self, session, side):
        ext = playground_setups.person_external_id(self.ctx["user_id"], session, side, self.cid)
        return next(r for r in self.db.rows("companion_end_users") if r["external_user_id"] == ext)

    def test_id(self, session, side):
        return playground_ids.test_agent_id(self.cid, session, side)

    def memories(self, agent_id, person_id):
        return [r.text for r in self.svc.engines[ENGINE].list_records(Owner("tenant-a", agent_id, person_id))]

    def learn(self, session, side):
        """Saves the queued memories now instead of waiting for the batch."""
        owner = Owner("tenant-a", self.test_id(session, side), self.person(session, side)["id"])
        return self.svc.service.run_once("w", only=owner)

    def sent(self, start=0):
        """Model ids really sent over the (fake) network: (replies, writers, embeddings)."""
        replies, writers, embeds = [], [], []
        for r in self.net.requests[start:]:
            if ":embedContent" in r["url"]:
                embeds.append(r["body"]["model"])
            elif "## New Messages" in str(r["body"]["messages"][-1].get("content")):
                writers.append(r["body"]["model"])
            else:
                replies.append(r["body"]["model"])
        return replies, writers, embeds


@pytest.fixture
def world(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(boot, "turns_before_chat_cutoff", lambda owner, turns: set())
    monkeypatch.setenv(boot.PILOT_ENV, json.dumps(["tenant-a", "tenant-b"]))
    db = FakeSupabase()
    monkeypatch.setattr(store, "get_supabase", lambda: db)
    net = PgNet()
    svc = _start(net)
    _configure(svc)
    svc.config_store.put_policy(dataclasses.replace(
        svc.config_store.get_policy_internal("tenant-a"), allow_unverified_models=True,
        allowed_reply_models=(DEEP, LUNA), allowed_writer_models=(DEEP, LUNA)), ADMIN)
    character = db.add("companions", id=str(uuid.uuid4()), tenant_id="tenant-a", name="Maya", industry="general",
                       status="live", default_mood="calm", language="en", memory_level=1,
                       knowledge_collection_id=None, sample_lines=[], goals=[], rules=[])
    svc.config_store.create_agent_config("tenant-a", character["id"], OWNER_A, overrides=dict(PICKS))
    return World(svc, net, db, character)


def test_both_other_models_are_the_ones_really_called_and_live_is_untouched(world):
    live = world.svc.config_store.get_agent_config_internal("tenant-a", world.cid)
    made = world.create()
    session = made["session"]["id"]
    res = world.say(session, "s")
    assert res.status_code == 200, res.text
    body = res.json()
    assert set(body) == {"reply", "problem", "turn", "models_used", "latency_ms", "supplied_memories"}
    assert body["reply"] and body["problem"] is None and body["turn"] == 0, body
    assert world.learn(session, "s").status == "stored"
    replies, writers, embeds = world.sent()
    assert replies == [LUNA] and writers == [DEEP] and embeds and set(embeds) == {"models/gemini-embedding-2"}
    person = world.person(session, "s")["id"]
    assert world.memories(world.test_id(session, "s"), person) == ["Prefers filter coffee without sugar"]
    assert world.memories(world.cid, person) == []
    assert world.svc.config_store.get_agent_config_internal("tenant-a", world.cid) == live
    # every charge of the test is under the test id
    assert world.svc.ledger.list_for_agent("tenant-a", world.cid) == []
    rows = world.svc.ledger.list_for_agent("tenant-a", world.test_id(session, "s"))
    assert rows and all(r["agent_id"].startswith("pgt_") for r in rows)
    assert {(r["role"], r["model_id"]) for r in rows} >= {("reply", LUNA), ("writer", DEEP)}


def test_response_keys_match_the_screens(world):
    state = world.http.get(world.base).json()
    assert set(state) == {"character", "live", "sessions"} and state["sessions"] == []
    assert set(state["live"]) == set(LIVE_SETUP) | {"embedding", "config_version", "updated_at"}
    made = world.create()
    assert set(made) == {"session", "estimate"}
    session = made["session"]
    assert set(session) == {"id", "mode", "created_at", "sides"} and session["mode"] == "single"
    side = session["sides"][0]
    assert set(side) == {"side", "setup", "usable", "reasons", "turns", "messages"}
    assert side["setup"] == SWAPPED and side["usable"] and side["turns"] == 0 and side["messages"] == []
    estimate = made["estimate"]
    assert set(estimate) == {"setups", "total_usd", "sides", "assumption", "notices"}
    assert set(estimate["sides"][0]["roles"][0]) == {
        "role", "model", "input_per_million_usd", "output_per_million_usd", "estimated_usd"}
    assert any("starts with no memories" in n for n in estimate["notices"])
    assert any("can pause until" in n for n in estimate["notices"])
    again = world.http.post(f"{world.base}/{session['id']}/estimate", json={}).json()
    assert set(again) == set(estimate)
    world.say(session["id"], "s")
    seen = world.http.get(world.base).json()["sessions"][0]["sides"][0]
    assert seen["turns"] == 1 and [m["role"] for m in seen["messages"]] == ["user", "assistant"]
    assert set(seen["messages"][0]) == {"role", "text", "at"}
    act = world.activity(session["id"], "s")
    assert set(act) == {"side", "memories", "saves", "spend", "total_cost_usd", "total_cost_state", "totals"}
    assert set(act["saves"]) == {"pending", "failed", "completed"} and set(act["totals"]) == {"playground_usd", "live_usd"}
    assert set(act["spend"][0]) == {"role", "model", "calls", "input_tokens", "output_tokens", "cost_usd",
                                    "cost_state", "latency_ms"}
    assert act["saves"]["pending"] == 1 and act["saves"]["completed"] == 0
    assert act["totals"]["live_usd"] == 0 and act["total_cost_usd"] > 0
