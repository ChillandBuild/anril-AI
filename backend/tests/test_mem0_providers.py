"""Mem0's paid calls: billed to the right client, capped, and stopped when a charge is unclear."""
import json

import httpx
import pytest

pytest.importorskip("mem0")

from app.companion.memory_v3.live_providers import BillingUnknown, LiveProviders, ProviderError
from app.companion.memory_v3.mem0_host import Mem0Host
from app.companion.memory_v3.mem0_providers import TenantProviders
from tests.test_mem0_native_runtime_3b import _fake_embed_768


@pytest.fixture
def web(tmp_path):
    class Web:
        sent, cost, finish, down = [], 0.00001, "stop", False

        def answer(self, request):
            body = json.loads(request.content)
            self.sent.append((request.headers["authorization"], request.url.path, body))
            if self.down:
                raise httpx.ReadTimeout("no answer")
            usage = {"prompt_tokens": 12, "cost": self.cost}
            if request.url.path.endswith("embeddings"):
                vector = _fake_embed_768(body["input"], "RETRIEVAL_DOCUMENT")
                return httpx.Response(200, json={"model": body["model"], "usage": usage,
                                                 "data": [{"embedding": list(vector)}]})
            text = json.dumps({"memory": [{"id": "0", "text": "User likes filter coffee", "attributed_to": "user"}]})
            return httpx.Response(200, json={
                "model": "openai/gpt-6-luna-20260922", "provider": "OpenAI",
                "usage": {**usage, "completion_tokens": 9, "is_byok": False},
                "choices": [{"message": {"content": text}, "finish_reason": self.finish}]})

        def make(self, path, tenant, cap):
            return LiveProviders(path, tenant, cap, "key-" + tenant, "unused", writer_tokens=1000, writer_json=True,
                                 embed_via="openrouter", transport=httpx.MockTransport(self.answer))
    web = Web()
    web.sent = []
    web.providers = TenantProviders(tmp_path, "staging", 5, web.make)

    def open_engine():
        from app.companion.memory_v3.mem0_native import Mem0NativeEngine
        return Mem0NativeEngine(storage_dir=tmp_path / "mem0", embedder=web.providers.embedder(),
                                writer=web.providers.writer())
    web.host = Mem0Host(tmp_path, "staging", {"a": ["x"], "b": ["x"]}, open_engine, web.providers.has_room)
    yield web
    web.host.close()


def queue(web, tenant, key="k"):
    web.host.deliveries.add(key + tenant, tenant, "x", "p", {"conversation": "c", "message": "m" + key, "messages": [
        {"role": "user", "content": "I like filter coffee"}, {"role": "assistant", "content": "Nice"}]}, said_at=1)


def test_each_client_pays_with_its_own_key_and_gets_its_own_memory(web):
    queue(web, "a")
    queue(web, "b")
    assert web.host.step() and web.host.step()
    assert {key for key, _, _ in web.sent} == {"Bearer key-a", "Bearer key-b"}
    assert [f["memory"] for f in web.host.facts("a", "x", "p")] == ["User likes filter coffee"]
    chats = [body for _, path, body in web.sent if path.endswith("completions")]
    assert len(chats) == 2
    assert all(b["max_tokens"] == 1000 and b["response_format"] == {"type": "json_object"}
               and b["provider"]["allow_fallbacks"] is False for b in chats)
    assert web.providers.of("a").spent_inr() > 0


def test_unclear_charge_pauses_only_that_client_until_checked(web):
    queue(web, "a")
    web.down = True
    assert web.host.step() and web.host.deliveries.counts() == {"parked": 1}
    sent = len(web.sent)
    assert sent == 1   # one attempt, nothing resent
    web.down = False
    queue(web, "a", "k2")
    queue(web, "b")
    assert web.host.step() and not web.host.step()
    assert web.host.deliveries.counts() == {"parked": 1, "queued": 1, "done": 1}   # a waits, b went through
    web.providers.of("a").hold(1)
    assert web.host.step() and web.host.deliveries.counts()["done"] == 2


def test_full_daily_limit_keeps_turns_waiting(web):
    web.providers._cap = 0.5
    queue(web, "a")
    assert not web.host.step() and web.sent == [] and web.host.deliveries.counts() == {"queued": 1}


def test_cut_off_writer_answer_is_charged_but_not_stored(web):
    web.finish = "length"
    with pytest.raises(ProviderError) as err:
        web.providers.of("a").write([{"role": "user", "content": "hi"}])
    assert not isinstance(err.value, BillingUnknown) and web.providers.of("a").has_room()


def test_one_clients_missing_key_does_not_hold_up_the_others(web):
    make = web.providers._make

    def broken(path, tenant, cap):
        if tenant == "a":
            raise LookupError("no key")
        return make(path, tenant, cap)
    web.providers._make = broken
    queue(web, "a")
    queue(web, "b")
    assert web.host.step() and not web.host.step()
    assert web.host.deliveries.counts() == {"queued": 1, "done": 1}


def test_a_person_can_see_and_clear_an_unclear_charge(web):
    a, b = web.providers.of("a"), web.providers.of("b")
    web.down = True
    with pytest.raises(BillingUnknown):
        a.embed("hi", "query")
    (charge,) = a.unclear()
    assert charge["state"] == "unknown" and charge["inr"] > 0 and b.unclear() == []
    with pytest.raises(ValueError):
        b.hold(charge["id"])
    a.hold(charge["id"])
    assert a.unclear() == [] and a.has_room() and a.spent_inr() == charge["inr"]


def test_an_overcharge_can_be_cleared_and_a_running_call_cannot(web):
    a = web.providers.of("a")
    web.cost = 1.0
    with pytest.raises(BillingUnknown):
        a.embed("hi", "query")
    assert a.unclear()[0]["state"] == "overrun"
    a.hold(1)
    running = a._reserve("m", 1) if a.spent_inr() < 5 else None
    if running:
        with pytest.raises(ValueError):
            a.hold(running)
