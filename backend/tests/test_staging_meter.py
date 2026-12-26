import sqlite3
from unittest.mock import Mock

import pytest

from evals.companion_memory import staging_meter as mod

MESSAGES = [{"role": "user", "content": "JSON please"}]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    body = {"model": mod.WRITER_MODEL, "provider": "OpenAI", "id": "gen-mock",
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.000001, "is_byok": False},
            "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
    post = Mock()
    post.return_value.status_code = 200
    post.return_value.json.return_value = body
    monkeypatch.setattr(mod.httpx, "post", post)
    return mod.Meter(tmp_path / "ledger.db", "dummy"), post, body


def test_calls(setup):
    meter, post, body = setup
    assert meter.chat(MESSAGES, "writer")[0] == "{}"
    assert post.call_args.kwargs["json"]["provider"]["allow_fallbacks"] is False
    body.update(provider="Wafer", model=mod.REPLY_MODEL)
    meter.chat(MESSAGES, "reply")
    body.update(model="google/" + mod.EMBED_MODEL, data=[{"embedding": [2.] + [0.] * 767}])
    assert meter.embed("query", "RETRIEVAL_QUERY")[0] == 1
    with sqlite3.connect(meter.path) as db:
        assert db.execute("SELECT sum(cost_nusd) FROM calls WHERE status='settled'").fetchone() == (3000,)


@pytest.mark.parametrize("cost", [None, True, float("nan"), -1, 0, 1, "oops"])
def test_unknown_or_excessive(setup, cost):
    meter, post, body = setup
    body["usage"]["cost"] = cost
    with pytest.raises((ValueError, RuntimeError)):
        meter.chat(MESSAGES, "writer")
    with pytest.raises(RuntimeError, match="halted"):
        mod.Meter(meter.path, "dummy").embed("test", "RETRIEVAL_DOCUMENT")
    assert post.call_count == 1


def test_shared_limits(setup):
    meter, post, _ = setup
    other = mod.Meter(meter.path, "dummy")
    for _ in range(4):
        meter.chat(MESSAGES, "writer")
    with pytest.raises(RuntimeError, match="exhausted"):
        other.chat(MESSAGES, "writer")
    with pytest.raises(RuntimeError, match="exhausted"):
        other.embed("a" * 100000, "RETRIEVAL_DOCUMENT")
    assert post.call_count == 4


def test_timeout(setup):
    meter, post, _ = setup
    post.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        meter.chat(MESSAGES, "writer")
    with pytest.raises(RuntimeError, match="halted"):
        meter.chat(MESSAGES, "reply")
    assert post.call_count == 1


def test_embedding_receipt(setup, monkeypatch):
    meter, post, body = setup
    body.update(model=None, data=[{"embedding":[1.] * 768}])
    get = Mock()
    get.return_value.status_code = 200
    receipt = {"id":"gen-mock", "model":"wrong", "total_cost":0.000001, "native_tokens_prompt":10,
               "is_byok":False}
    get.return_value.json.return_value = {"data":receipt}
    monkeypatch.setattr(mod.httpx,"get",get)
    with pytest.raises(RuntimeError, match="receipt mismatch"):
        meter.embed("query","RETRIEVAL_QUERY")
    with pytest.raises(RuntimeError, match="receipt mismatch"):
        meter.reconcile_embedding(1)
    receipt["model"] = "google/gemini-embedding-2"
    meter.reconcile_embedding(1)
    with pytest.raises(RuntimeError, match="eligible"):
        meter.reconcile_embedding(1)
    assert len(meter.embed("query","RETRIEVAL_QUERY")) == 768


def test_delayed_receipt(setup, monkeypatch):
    meter, post, body = setup
    body.update(model=None, data=[{"embedding":[1.] * 768}])
    ready = Mock(status_code=200)
    ready.json.return_value = {"data":{"id":"gen-mock", "model":"google/gemini-embedding-2",
        "total_cost":0.000001, "native_tokens_prompt":10, "is_byok":False}}
    get = Mock(side_effect=[Mock(status_code=404), ready])
    monkeypatch.setattr(mod.time,"sleep",lambda _: None)
    monkeypatch.setattr(mod.httpx,"get",get)
    assert len(meter.embed("query","RETRIEVAL_QUERY")) == 768
    assert get.call_count == 2 and post.call_count == 1


def test_comparison_is_shared_and_bounded(setup):
    base, post, body = setup
    meter = mod.Meter(base.path, "dummy", comparison=True)
    assert sum(meter.limits.values()) == 126
    for _ in range(14):
        meter.chat(MESSAGES, "writer")
    with pytest.raises(RuntimeError, match="exhausted"):
        meter.chat(MESSAGES, "writer")
    with pytest.raises(RuntimeError, match="exhausted"):
        meter.embed("a"*100000,"RETRIEVAL_DOCUMENT")
    assert post.call_count == 14


def test_manual_hold_is_counted_and_cannot_be_applied_twice(setup,monkeypatch):
    meter,post,_ = setup
    post.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        meter.chat(MESSAGES,"writer")
    with pytest.raises(RuntimeError):
        meter.hold_unknown(1,1)
    meter.hold_unknown(1,510000)
    with pytest.raises(RuntimeError):
        meter.hold_unknown(1,510000)
    monkeypatch.setattr(mod,"CAP",300000)
    with pytest.raises(RuntimeError,match="exhausted"):
        meter.chat(MESSAGES,"reply")
    assert post.call_count == 1


def test_a_dropped_receipt_lookup_is_asked_again_and_never_pays_twice(setup, monkeypatch):
    meter, post, body = setup
    body.update(model=None, data=[{"embedding": [1.] * 768}])
    ready = Mock(status_code=200)
    ready.json.return_value = {"data": {"id": "gen-mock", "model": "google/gemini-embedding-2",
        "total_cost": 0.000001, "native_tokens_prompt": 10, "is_byok": False}}
    get = Mock(side_effect=[mod.httpx.ConnectTimeout("slow"), ready])
    monkeypatch.setattr(mod.time, "sleep", lambda _: None)
    monkeypatch.setattr(mod.httpx, "get", get)
    assert len(meter.embed("query", "RETRIEVAL_QUERY")) == 768
    assert get.call_count == 2 and post.call_count == 1


def test_a_receipt_that_never_arrives_still_stops(setup, monkeypatch):
    meter, post, body = setup
    body.update(model=None, data=[{"embedding": [1.] * 768}])
    get = Mock(side_effect=mod.httpx.ConnectTimeout("slow"))
    monkeypatch.setattr(mod.time, "sleep", lambda _: None)
    monkeypatch.setattr(mod.httpx, "get", get)
    with pytest.raises(RuntimeError, match="No embedding receipt"):
        meter.embed("query", "RETRIEVAL_QUERY")
    assert get.call_count == 7
    with pytest.raises(RuntimeError, match="halted"):
        meter.embed("query", "RETRIEVAL_QUERY")
    assert post.call_count == 1


def test_an_answer_without_a_bill_says_why_but_never_what_was_said(setup, capsys):
    meter, post, body = setup
    del body["usage"]
    body.update(error={"code": 502, "message": "private words"},
                choices=[{"finish_reason": "error", "message": {"content": "private words"}}])
    with pytest.raises(KeyError):
        meter.chat([{"role": "user", "content": "private words"}], "writer")
    out = capsys.readouterr().out
    assert "502" in out and "OpenAI" in out and "private words" not in out
