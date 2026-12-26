"""A Playground test setup is its own saved row under its own id. Real stores, engine and HTTP adapters;
only the network is fake. Proves the test's models run, and the live agent is not touched."""
from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest

pytest.importorskip("mem0")

from app.companion import release_b_bootstrap as boot
from app.companion.release_b_engines.contract import Owner
from tests.test_release_b_gateway import ADMIN, OWNER_A
from tests.test_release_b_startup import NOW, Network, _configure, _start, env  # noqa: F401

LIVE, TEST = "agent-1", "pgt_0123456789abcdef_a"
PERSON = "person-test-a"


class Net(Network):
    """Also answers a reply call (one with no '## New Messages' part)."""

    def handler(self, req):
        import httpx
        body = json.loads(req.content)
        if "messages" in body and "## New Messages" not in str(body["messages"][-1].get("content")):
            self.requests.append({"url": str(req.url), "body": body, "auth": req.headers.get("authorization", "")})
            return httpx.Response(200, json={
                "model": body["model"], "provider": "OpenAI",
                "choices": [{"message": {"role": "assistant", "content": "Hello there."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 5, "cost": 0.0001, "is_byok": False}})
        return super().handler(req)


def _other(allowed, current):
    return next(m for m in allowed if m != current and not m.startswith(("google/", "anthropic/")))


@pytest.fixture
def world(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(boot, "turns_before_chat_cutoff", lambda owner, turns: set())
    net = Net()
    svc = _start(net)
    _configure(svc)
    svc.config_store.put_policy(dataclasses.replace(
        svc.config_store.get_policy_internal("tenant-a"), allow_unverified_models=True,
        allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214", "openai/gpt-6-luna"),
        allowed_writer_models=("deepseek/deepseek-v4.1-flash-1214", "openai/gpt-6-luna")), ADMIN)
    live = svc.config_store.get_agent_config_internal("tenant-a", LIVE)
    policy = svc.config_store.get_policy_internal("tenant-a")
    data = {k: v for k, v in live.to_dict().items()
            if k not in ("tenant_id", "agent_id", "config_version", "updated_by", "updated_at")}
    data["reply_model_id"] = _other(policy.allowed_reply_models, live.reply_model_id)
    data["writer_model_id"] = _other(policy.allowed_writer_models, live.writer_model_id)
    data["preset_id"] = "custom"
    svc.config_store.create_agent_config("tenant-a", TEST, OWNER_A, overrides=data)
    return svc, net, live


def test_a_saved_test_setup_runs_its_own_models_and_leaves_live_alone(world):
    svc, net, live = world
    eff = svc.config_store.resolve_effective("tenant-a", TEST)
    assert eff.dispatch_allowed, eff.unavailable_reasons
    companion = {"id": LIVE, "tenant_id": "tenant-a", "name": "Maya"}
    said = "FACT[Prefers filter coffee without sugar]"
    turn = svc.runtime.create_turn_session(
        tenant_id="tenant-a", companion=companion, conversation={"id": "conv-test"}, end_user_id=PERSON,
        message=said, observation_at=NOW, timezone_name="Asia/Kolkata", effective=eff)

    asyncio.run(turn.chat([{"role": "system", "content": "Be kind."}, {"role": "user", "content": said}]))
    replies = [r["body"]["model"] for r in net.requests if ":embedContent" not in r["url"]]
    assert replies == [eff.reply_model_id] and eff.reply_model_id != live.reply_model_id

    saved = asyncio.run(turn.record_saved_turn({"id": "m-1"}, {"id": "m-2"}, user_message=said,
                                               assistant_message="Hello there."))
    assert saved.status == "buffered", saved
    asyncio.run(asyncio.sleep(0))
    owner = Owner("tenant-a", TEST, PERSON, "conv-test")
    result = svc.service.run_once("w", only=owner)
    assert result.status == "stored", result
    writers = [r["body"]["model"] for r in net.requests if ":embedContent" not in r["url"]][1:]
    assert writers == [eff.writer_model_id] and eff.writer_model_id != live.writer_model_id

    engine = svc.engines["mem0_oss"]
    assert [r.text for r in engine.list_records(owner)] == ["Prefers filter coffee without sugar"]
    assert list(engine.list_records(Owner("tenant-a", LIVE, PERSON, "conv-test"))) == []
    got = svc.service.retrieve(eff, owner, "How do I take my coffee?", now=NOW, turn_key="t")
    assert "filter coffee" in got.context_text
    assert svc.config_store.get_agent_config_internal("tenant-a", LIVE) == live


def test_a_late_save_after_reset_lands_nowhere(world):
    svc, net, live = world
    eff = svc.config_store.resolve_effective("tenant-a", TEST)
    turn = svc.runtime.create_turn_session(
        tenant_id="tenant-a", companion={"id": LIVE, "tenant_id": "tenant-a"}, conversation={"id": "conv-test"},
        end_user_id=PERSON, message="FACT[Lives in Salem]", observation_at=NOW, effective=eff)
    asyncio.run(turn.record_saved_turn({"id": "m-9"}, None, user_message="FACT[Lives in Salem]",
                                       assistant_message="ok"))
    svc.config_store.delete_agent_config("tenant-a", TEST)
    before = len(net.requests)
    owner = Owner("tenant-a", TEST, PERSON, "conv-test")
    result = svc.service.run_once("w", only=owner)
    assert result.status != "stored", result
    assert len(net.requests) == before, "a reset test still paid for a write"
    assert list(svc.engines["mem0_oss"].list_records(owner)) == []
    assert list(svc.engines["mem0_oss"].list_records(Owner("tenant-a", LIVE, PERSON, "conv-test"))) == []
