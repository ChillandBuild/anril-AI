"""Matched offline integration smoke test; fake outputs do not measure quality."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app.companion import engine, release_b_bootstrap

from app.companion.release_b_engines.contract import Exchange, Owner
from tests.test_release_b_startup import NOW, Network, _configure, _start, env


@pytest.mark.parametrize("memory_engine", ["mem0_oss"])
def test_matched_offline_reply_save_and_retrieve(env, monkeypatch, memory_engine):
    network = Network()
    service = _start(network)
    _configure(service, memory_engine)
    effective = service.config_store.resolve_effective("tenant-a", "agent-1")
    assert effective.engine == memory_engine
    assert effective.writer_mode == "single"
    assert effective.writer_model_id == "openai/gpt-6-luna"
    assert effective.reply_model_id == "deepseek/deepseek-v4.1-flash-1214"
    owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
    exchange = Exchange("msg-1", "FACT[Prefers filter coffee without sugar]", "Noted.", NOW,
                        "Asia/Kolkata", "2026-12-23")
    decision = SimpleNamespace(small_talk_decision=None, selected_reply_model_id=None, classifier_model_calls=0)
    response = service.runtime.dispatch_reply(
        tenant_id="tenant-a", companion={"id": "agent-1"}, end_user_id="user-1",
        message=exchange.user_text, prompt=[{"role": "user", "content": exchange.user_text}],
        effective=effective, decision=decision, idempotency_key="reply-1", conversation_id="conv-1")
    assert response.result is not None
    assert service.service.record(effective, owner, exchange, flush_now=True) == "queued"
    result = service.service.run_once("worker")
    assert result.status == "stored", result
    retrieved = service.service.retrieve(effective, owner, "How do I take my coffee?", now=NOW, turn_key="t1")
    assert "filter coffee" in retrieved.context_text
    models = [r["body"]["model"] for r in network.requests]
    assert "deepseek/deepseek-v4.1-flash-1214" in models
    assert "openai/gpt-6-luna" in models
    assert any("embedding" in model.lower() for model in models)
    for request in network.requests:
        model = request["body"]["model"]
        expected = {"deepseek/deepseek-v4.1-flash-1214": (0.15, 0.60),
                    "openai/gpt-6-luna": (0.10, 0.50)}.get(model)
        if "embedding" in model:
            assert request["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-2:embedContent"
            assert "provider" not in request["body"]
            assert request["auth"] == "google-direct-test-only-5678"
        if expected:
            caps = request["body"]["provider"]["max_price"]
            assert (caps["prompt"], caps["completion"]) == expected


@pytest.mark.parametrize("memory_engine", ["mem0_oss"])
def test_matched_actual_reply(env, monkeypatch, memory_engine):
    from tests.test_release_b_runtime_e2e import FakeCompanionStore, _make_companion

    class ReplyNetwork(Network):
        def handler(self, req):
            body = json.loads(req.content)
            if body.get("model") == "deepseek/deepseek-v4.1-flash-1214":
                self.requests.append({"url": str(req.url), "body": body, "auth": req.headers.get("authorization", "")})
                return httpx.Response(200, json={
                    "model": body["model"], "provider": "DeepSeek",
                    "choices": [{"message": {"role": "assistant", "content": "Noted."}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 12, "cost": 0.0002, "is_byok": False},
                })
            return super().handler(req)
    monkeypatch.setenv(release_b_bootstrap.PILOT_ENV, '["tenant-a"]')
    network = ReplyNetwork()
    service = _start(network)
    _configure(service, memory_engine)
    fake_store = FakeCompanionStore([_make_companion("tenant-a", "agent-1", "Agent")])
    fake_store.install(monkeypatch)
    result = asyncio.run(engine.reply("agent-1", "tenant-a", "user-1", "Remember this: FACT[Prefers filter coffee without sugar]"))
    assert result.status == "done"
    assert any(r["body"]["model"] == "deepseek/deepseek-v4.1-flash-1214" for r in network.requests)

    assert fake_store.people[("tenant-a", "user-1")]["id"] == "usr-1"
    saved = service.service.run_once("worker")
    assert saved.status == "stored", saved
    fake_store.messages.clear()
    before = len(network.requests)
    result = asyncio.run(engine.reply("agent-1", "tenant-a", "user-1", "How do I take my coffee?"))
    assert result.status == "done"
    replies = [r for r in network.requests[before:] if r["body"]["model"] == "deepseek/deepseek-v4.1-flash-1214"]
    assert len(replies) == 1
    assert all(r["body"]["model"] in {
        "deepseek/deepseek-v4.1-flash-1214", "openai/gpt-6-luna", "models/gemini-embedding-2"
    } for r in network.requests)
    assert service.ledger.summary("tenant-a")["unresolved_exposure_pico"] == 0
    assert "filter coffee" in json.dumps(replies[0]["body"]["messages"]).lower()
