"""The two setups of the exam: who is called, what it costs, and receipts that are checked afterwards."""
import json
import sqlite3
from unittest.mock import Mock

import pytest

pytest.importorskip("mem0")

from evals.companion_memory import staging_meter
from evals.companion_memory.long_exam import offline, paid, run, runner, sealed
from evals.companion_memory.staging_meter import NoBill
from tests.test_long_exam import ASK, case

TALK = [{"role": "system", "content": "Keep notes"}, {"role": "user", "content": "hi"}]


def claude(text='{"memory": []}', model="claude-haiku-5-5", stop="end_turn", **usage):
    return 200, {"id": "msg_1", "type": "message", "model": model, "stop_reason": stop,
                 "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": text}],
                 "usage": {"input_tokens": 10, "output_tokens": 20, "cache_creation_input_tokens": 0,
                           "cache_read_input_tokens": 0} | usage}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """meter(setup) sharing one ledger, the answers still to come, and every request that was sent."""
    answers, sent = [], []

    def post(url, json, headers, **_):
        sent.append((url, json, headers))
        status, body = answers.pop(0)
        return Mock(status_code=status, json=lambda: body)
    monkeypatch.setattr(staging_meter.httpx, "post", post)
    monkeypatch.setattr(staging_meter.time, "sleep", lambda _: None)

    def meter(setup, **options):
        return paid.ExamMeter(tmp_path / "ledger.sqlite", "router-key", setup=setup, claude_key="claude-key",
                              **{"cap": 10**9, "limits": dict(writer=9, reply=9, embed=9)} | options)
    return meter, answers, sent


def ledger(m, what="status, cost_nusd"):
    return sqlite3.connect(m.path).execute(f"SELECT {what} FROM calls ORDER BY id").fetchall()


def test_haiku_goes_straight_to_anthropic_and_every_kind_of_token_is_priced(world):
    meter, answers, sent = world
    answers.append(claude(cache_creation_input_tokens=1000, cache_read_input_tokens=2000))
    m = meter("haiku")
    text, usage = m.chat(TALK, "writer")
    (url, body, headers), = sent
    assert url == "https://api.anthropic.com/v1/messages" and headers["x-api-key"] == "claude-key"
    assert "router-key" not in json.dumps([url, body, headers])
    assert body["system"] == [{"type": "text", "text": "Keep notes", "cache_control": {"type": "ephemeral"}}]
    assert body["messages"] == TALK[1:] and body["thinking"] == {"type": "disabled"}
    assert not {"provider", "usage", "temperature", "reasoning"} & set(body)
    # 10 new, 1000 written to the cache, 2000 read from it, 20 out
    assert ledger(m, "status, cost_nusd, prompt_tokens, completion_tokens, model") == [
        ("settled", 10 * 100 + 1000 * 125 + 2000 * 10 + 20 * 500, 3010, 20, "claude-haiku-5-5")]
    assert text == '{"memory": []}' and usage["cache_read_input_tokens"] == 2000


def test_sonnet_replies_without_the_apps_temperature_and_with_room_to_think(world):
    meter, answers, sent = world
    answers.append(claude("Brake pads.", "claude-sonnet-5-6"))
    m = meter("sonnet")
    assert m.chat(TALK, "reply", temperature=0.4)[0] == "Brake pads."
    body = sent[0][1]
    assert "temperature" not in body and "thinking" not in body and body["output_config"] == {"effort": "low"}
    assert body["max_tokens"] >= 1700 and ledger(m) == [("settled", 10 * 2000 + 20 * 10000)]
    with pytest.raises(KeyError):   # Sonnet writes no memories in this exam
        m.chat(TALK, "writer")


def test_luna_uses_the_normal_service(world):
    meter, answers, sent = world
    answers.append((200, {"id": "g", "model": "openai/gpt-6-luna", "provider": "OpenAI",
                          "usage": {"prompt_tokens": 5, "completion_tokens": 5, "cost": 0.0001, "is_byok": False},
                          "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}))
    meter("luna").chat(ASK, "writer")
    url, body, headers = sent[0]
    assert "openrouter.ai" in url and "claude-key" not in json.dumps(headers)
    assert body["provider"]["only"] == ["openai"] and body["service_tier"] == "default"


@pytest.mark.parametrize("status", [429, 529])
def test_a_busy_claude_gets_the_same_second_try_for_a_save(world, status):
    meter, answers, _ = world
    answers += [(status, {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}), claude()]
    m = meter("haiku", unknown_allowed=3)
    assert m.chat(TALK, "writer")[1]["resent_after"]["errors"][0]["code"] == status
    assert [s for s, _ in ledger(m)] == ["held", "settled"]
    answers.append((status, {}))
    with pytest.raises(NoBill):
        m.chat(TALK, "reply")


@pytest.mark.parametrize("setup, status", [("haiku", 400), ("haiku", 401), ("luna", 402)])
def test_a_request_the_provider_calls_wrong_stops_the_exam_at_once(world, setup, status):
    meter, answers, sent = world
    answers.append((status, {"error": {"message": "wrong"}}))
    m = meter(setup, unknown_allowed=5)
    with pytest.raises(RuntimeError):
        m.chat(TALK, "writer")
    assert m.halted() and len(sent) == 1


@pytest.mark.parametrize("text, ok", [('```json\n{"memory": []}\n```', True), ('Here:\n{"memory": []}', True),
                                      ("nothing to save", False), ("[]", False)])
def test_a_save_is_accepted_exactly_when_mem0_can_read_it(world, text, ok):
    meter, answers, _ = world
    answers.append(claude(text))
    m = meter("haiku")
    if ok:
        assert m.chat(TALK, "writer")[0] == text
    else:
        with pytest.raises(paid.UnusableAnswer):
            m.chat(TALK, "writer")
    assert not m.halted()


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
def test_a_cut_off_or_refused_answer_is_charged_and_not_used(world, stop):
    meter, answers, _ = world
    answers.append(claude(stop=stop))
    m = meter("haiku")
    with pytest.raises(paid.UnusableAnswer):
        m.chat(TALK, "writer")
    assert ledger(m)[0][0] == "settled" and not m.halted()


def test_another_claude_model_stops_the_exam(world):
    meter, answers, _ = world
    answers.append(claude(model="claude-opus-5-6"))
    m = meter("haiku")
    with pytest.raises(RuntimeError, match="Wrong model"):
        m.chat(TALK, "writer")
    assert m.halted()


def test_both_setups_share_one_cap(world):
    meter, answers, sent = world
    answers.append(claude())
    meter("haiku", cap=3_000_000).chat(TALK, "writer")
    spent = ledger(meter("haiku"))[0][1]
    with pytest.raises(RuntimeError, match="exhausted"):
        meter("luna", cap=spent + 1).chat(TALK, "writer")
    assert len(sent) == 1
    rows = sqlite3.connect(meter("luna").path).execute("SELECT call_id, setup FROM made_by").fetchall()
    assert rows == [(1, "haiku")]


def embedding(name):
    return 200, {"id": name, "model": None, "data": [{"embedding": [1.0] * 768}],
                 "usage": {"prompt_tokens": 10, "cost": 0.000001, "is_byok": False}}


def receipts(monkeypatch, **changes):
    def get(url, params, **_):
        data = {"id": params["id"], "model": "google/gemini-embedding-2", "total_cost": 0.000001,
                "native_tokens_prompt": 10, "is_byok": False} | changes
        return Mock(status_code=200, json=lambda: {"data": data})
    get = Mock(side_effect=get)
    monkeypatch.setattr(staging_meter.httpx, "get", get)
    return get


def test_a_search_does_not_wait_for_its_receipt_but_the_receipt_is_checked(world, monkeypatch):
    meter, answers, _ = world
    get, m = receipts(monkeypatch), meter("luna")
    answers += [embedding("a"), embedding("b")]
    m.embed("one", "RETRIEVAL_QUERY"), m.embed("two", "RETRIEVAL_QUERY")
    assert get.call_count == 0 and m.waiting() == 2 and not m.halted()
    assert ledger(m) == [("settled", 1000)] * 2   # already counted against the cap
    meter("luna").confirm()   # also by a later start on the same ledger
    assert get.call_count == 2 and m.waiting() == 0 and not m.halted()


def test_a_receipt_that_does_not_match_stops_the_exam(world, monkeypatch):
    meter, answers, _ = world
    receipts(monkeypatch, total_cost=0.5)
    answers += [embedding("a"), embedding("b")]
    m = meter("luna", unknown_allowed=5)
    m.embed("one", "RETRIEVAL_QUERY")
    with pytest.raises(RuntimeError, match="receipt"):
        m.confirm()
    assert m.halted() and m.waiting() == 1 and ledger(m) == [("failed", 1000)]
    with pytest.raises(RuntimeError, match="halted"):
        m.embed("two", "RETRIEVAL_QUERY")


class Named(offline.Offline):
    """The free stand-in, with replies that say who answered."""
    def __init__(self, name):
        self.name, self.asked = name, []

    def chat(self, messages, role, **options):
        self.asked.append(role)
        return (self.name, {}) if role == "reply" else super().chat(messages, role)


def test_other_replies_on_the_same_memories_send_only_the_replies(tmp_path):
    first = runner.run_case(case(), Named("haiku"), tmp_path / "a")
    vectors = json.loads((tmp_path / "a/vectors.json").read_text())
    assert len(vectors) == sum(c["role"] == "embed" for c in first["calls"])
    live = Named("sonnet")
    again = runner.run_case(case(), paid.Replay(live, first, vectors), tmp_path / "b")
    assert live.asked == ["reply", "reply"]
    assert [p["reply"] for p in again["probes"]] == ["sonnet"] * 2
    assert [p["context"] for p in again["probes"]] == [p["context"] for p in first["probes"]]


def test_a_replay_that_drifts_stops_before_paying(tmp_path):
    first = runner.run_case(case(), Named("haiku"), tmp_path / "a")
    vectors = json.loads((tmp_path / "a/vectors.json").read_text())
    for call in first["calls"]:
        if call["role"] == "reply":
            call["request"][0]["content"] += " changed"
    live = Named("sonnet")
    with pytest.raises(runner.Stop):
        runner.run_case(case(), paid.Replay(live, first, vectors), tmp_path / "b")
    assert live.asked == []


def test_a_lost_save_is_lost_again_in_the_replay(tmp_path):
    class Lossy(Named):
        def chat(self, messages, role, **options):
            if role == "writer" and self.asked.count("writer") == 0:
                self.asked.append(role)
                raise ValueError("lost")
            return super().chat(messages, role, **options)
    first = runner.run_case(case(), Lossy("haiku"), tmp_path / "a")
    again = runner.run_case(case(), paid.Replay(Named("sonnet"), first,
                            json.loads((tmp_path / "a/vectors.json").read_text())), tmp_path / "b")
    assert [t["result"] for t in again["turns"]] == [t["result"] for t in first["turns"]] == ["parked", "saved"]


def test_a_paid_run_names_its_setup_and_keeps_one_ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(sealed, "load", lambda _: [])
    (tmp_path / "SEAL.sha256").write_text("x")
    monkeypatch.setenv("OPENROUTER_API_KEY", "a")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "b")
    ask = ["--exam", str(tmp_path), "--paid", "--cap-inr", "40", "--ledger", str(tmp_path / "one.sqlite")]
    run.main([*ask, "--out", str(tmp_path / "A"), "--setup", "luna"])
    run.main([*ask, "--out", str(tmp_path / "B"), "--setup", "haiku"])
    a, b = (json.loads((tmp_path / x / "run.json").read_text()) for x in "AB")
    assert (a["writer"], b["writer"], b["reply"]) == ("openai/gpt-6-luna", "claude-haiku-5-5", "claude-haiku-5-5")
    assert a["ledger"] == b["ledger"] and not (tmp_path / "A/ledger.sqlite").exists()
    with pytest.raises(SystemExit, match="setup"):
        run.main([*ask, "--out", str(tmp_path / "A"), "--setup", "haiku"])
    with pytest.raises(SystemExit, match="replay"):
        run.main([*ask, "--out", str(tmp_path / "C"), "--setup", "sonnet"])
