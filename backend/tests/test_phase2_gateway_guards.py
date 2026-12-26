"""Offline provider simulations. All network transports are replaced before dispatch."""
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from evals.companion_memory import phase2_causal_eval as ev


def fail(*args):
    raise TimeoutError("lost confirmation")


def gateway(tmp_path, chat=fail, embed=fail, cap=25):
    return ev.GuardedPhase2Gateway(
        tenant_id="unit", ledger=ev.ResumableLedger(tmp_path / "ledger.json", cap_inr=cap),
        embed_cache=ev.SharedEmbeddingCache(tmp_path / "embeddings.json"),
        chat_transport=chat, embed_transport=embed,
    )


def write(gw):
    return gw.chat(case_id="unit", kind="extract", purpose="test", model=ev.MODEL_ID,
                   messages=[{"role": "user", "content": "இது எதற்காக?"}],
                   temperature=0.1, max_tokens=400)


@pytest.mark.parametrize("value", [None, True, -2, 0, 0.5, "1"])
def test_invalid_embed_usage_blocks(tmp_path, value):
    gw = gateway(tmp_path, embed=lambda *_: ([0.2] * ev.EMBED_DIMS, value))
    with pytest.raises(ev.UnknownBillingError):
        gw.embed("missing")
    row = gw.ledger.rows[-1]
    assert row["state"] == "unknown_billing" and row["units"] == row["reserve_units"] > 0


@pytest.mark.parametrize("value", [None, -1, True, "1", float("nan"), float("inf")])
def test_invalid_chat_cost_blocks(tmp_path, value):
    def bad(*_):
        return {"raw": "{}", "model": ev.MODEL_ID, "provider": ev.PROVIDER_ID,
                "usage": {"prompt_tokens": 124, "completion_tokens": 5, "cost": value}}

    gw = gateway(tmp_path, chat=bad)
    with pytest.raises(ev.UnknownBillingError):
        write(gw)
    assert gw.ledger.rows[-1]["state"] == "unknown_billing"


def test_embed_timeout_preserves_reservation(tmp_path):
    gw = gateway(tmp_path)
    with pytest.raises(TimeoutError):
        gw.embed("after send", kind="query")
    row = gw.ledger.rows[0]
    assert row["state"] == "unknown_billing" and row["units"] == row["reserve_units"] > 0


def test_embedding_cache_single_flight(tmp_path):
    calls = []
    def embed(text, kind):
        calls.append((text, kind))
        return [0.25] * ev.EMBED_DIMS, 6

    gw = gateway(tmp_path, embed=embed)
    with ThreadPoolExecutor(max_workers=4) as pool:
        vectors = list(pool.map(gw.embed, ["shared"] * 8))
    assert len(calls) == 1 and all(v == vectors[0] for v in vectors)


def test_reserve_multilingual_inputs_before_calls(tmp_path):
    from evals.companion_memory.five_way_runner import _gemini_embed_text

    for text in ["தமிழ்👋" * 900, "Sari solren", "123456...", "One?", "“\n\\"]:
        for kind in ("query", "document"):
            bound = ev.embedding_reservation_units(text, kind)
            assert bound >= len(_gemini_embed_text(text, kind).encode()) * 200
        bound = ev.chat_reservation_units([{"role": "user", "content": text}], 700)
        assert bound >= len(text.encode()) * 62.5 + 700 * 250
    gw = gateway(tmp_path, cap=0.00001)
    with pytest.raises(ev.CapExceededError):
        gw.embed("x")
    assert not gw.ledger.rows


def test_exact_provider_and_flex_body(monkeypatch):
    import httpx
    body = {}

    def post(self, url, headers, json):
        body.update(json)
        return httpx.Response(200, json={
            "model": ev.MODEL_ID + "-unapproved", "provider": ev.PROVIDER_ID,
            "usage": {"prompt_tokens": 12, "completion_tokens": 1, "cost": 0.000001},
            "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
        })

    monkeypatch.setattr(httpx.Client, "post", post)
    transport = ev.make_live_openrouter_flex_transport("fixture")
    with pytest.raises(ev.ProviderMismatchError):
        transport([{"role": "user", "content": "hello"}], ev.MODEL_ID, 0.1, 400)
    assert body["service_tier"] == "flex"
    assert body["provider"]["only"] == ["openai/flex"]
    assert body["provider"]["allow_fallbacks"] is False
    assert body["provider"]["max_price"] == {"prompt": 0.05, "completion": 0.25, "request": 0}
    assert body["provider"]["data_collection"] == "deny"
    assert body["reasoning"] == {"effort": "minimal", "exclude": True}
    assert "temperature" not in body


def test_units_round_up():
    usage = {"prompt_tokens": 10, "completion_tokens": 1, "cost": 0.0000010001}
    assert ev._units_from_chat_usage(usage) == 1001


def test_crash_before_embedding_cache_is_durable_holds_charge(tmp_path, monkeypatch):
    gw = gateway(tmp_path, embed=lambda *_: ([0.5] * ev.EMBED_DIMS, 5))
    monkeypatch.setattr(gw.embed_cache, "put", fail)
    with pytest.raises(TimeoutError):
        gw.embed("missing vector")
    assert gw.ledger.rows[-1]["state"] in ("reserved", "unknown_billing")
    with pytest.raises(ev.UnknownBillingError):
        gateway(tmp_path)


@pytest.mark.parametrize("cost", [0, 0.0])
def test_zero_cost_paid_usage(cost):
    with pytest.raises(ev.UnknownBillingError):
        ev._units_from_chat_usage({"prompt_tokens": 2, "completion_tokens": 1, "cost": cost})


def test_malformed_responses_freeze(tmp_path):
    gw = gateway(tmp_path, chat=lambda *_: None)
    with pytest.raises(ev.UnknownBillingError):
        write(gw)
    assert gw.ledger.rows[-1]["state"] == "unknown_billing"
