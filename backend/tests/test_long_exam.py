"""The exam runner itself: its clock, its isolation and its money rules. No exam content is used here."""
import json
import sqlite3
import time
from datetime import datetime, timezone

import pytest

pytest.importorskip("mem0")

from evals.companion_memory import staging_meter
from evals.companion_memory.staging_meter import NoBill
from evals.companion_memory.long_exam import offline, paid, run, runner, sealed

NIGHT = "2027-03-10T01:30:00+05:30"


def turn(tid, user, minute=0):
    return {"id": tid, "minute": minute, "user": user, "assistant": "Okay, noted for you."}


def case(**changes):
    return {"id": "x-test", "group": "business", "language": "english", "timezone": "Asia/Kolkata",
            "people": [{"key": "p1", "tenant": "t1", "profile": "self"}, {"key": "p2", "tenant": "t2", "profile": "self"}],
            "sessions": [{"id": "s1", "person": "p1", "start": NIGHT,
                          "turns": [turn("s1t1", "My red scooter needs new brake pads")]},
                         {"id": "s2", "person": "p2", "start": "2027-03-12T10:00:00+05:30",
                          "turns": [turn("s2t1", "I only drink lemon tea every morning")]}],
            "actions": [],
            "probes": [{"id": "q1", "person": "p1", "at": "2027-04-01T00:10:00+05:30", "question": "What does my scooter need?"},
                       {"id": "q2", "person": "p2", "at": "2027-04-01T00:12:00+05:30", "question": "What does my scooter need?"}]
            } | changes


def play(tmp_path, api=None, **changes):
    return runner.run_case(case(**changes), api or offline.Offline(), tmp_path / "run")


def requests(out, role):
    return [c["request"] for c in out["calls"] if c["role"] == role]


def test_a_changed_exam_is_refused(tmp_path):
    (tmp_path / "sealed").mkdir()
    (tmp_path / "sealed/a.json").write_text('{"id": "a"}')
    line = f"{sealed.digest(tmp_path / 'sealed/a.json')}  a.json\n"
    (tmp_path / "SEAL.sha256").write_text(line)
    seal = sealed.digest(tmp_path / "SEAL.sha256")
    assert sealed.load(tmp_path, seal) == [{"id": "a"}]
    with pytest.raises(RuntimeError):
        sealed.load(tmp_path, "0" * 64)
    (tmp_path / "sealed/b.json").write_text("{}")
    with pytest.raises(RuntimeError):
        sealed.load(tmp_path, seal)


def test_every_step_sees_the_date_of_the_case_and_the_real_clock_comes_back(tmp_path):
    out = play(tmp_path)
    # 01:30 in India on the 10th is still the 9th in UTC: Mem0 gets the person's own day.
    assert "## Observation Date\n2027-03-10\n\n## Current Date\n2027-03-10" in requests(out, "writer")[0][-1]["content"]
    assert "Today is Thursday, 1 April 2027" in requests(out, "reply")[0][0]["content"]
    from app.companion import engine
    import mem0.memory.main as mem0_main
    assert engine.datetime is datetime and mem0_main.datetime is datetime


def test_a_question_only_gets_the_right_persons_memory(tmp_path):
    out = play(tmp_path)
    mine, theirs = out["probes"]
    assert "red scooter" in mine["context"] and mine["context_in_prompt"]
    assert "scooter" not in theirs["context"] and "lemon tea" in theirs["context"]
    assert not mine["leaks"] and not theirs["leaks"]
    assert len(requests(out, "writer")) == 2   # the two scripted turns, never a question


def test_a_question_does_not_see_the_question_before_it(tmp_path):
    probes = [dict(case()["probes"][0], id=i, question=q) for i, q in (("q1", "First thing about zebras?"), ("q2", "Second?"))]
    out = play(tmp_path, probes=probes)
    assert "zebras" not in json.dumps(requests(out, "reply")[-1])


def test_a_leak_is_noticed():
    c = case()
    prompt = [{"role": "system", "content": "Memories:\n- needs pads"},
              {"role": "user", "content": "my red scooter  needs new brake pads"}]
    assert runner.leaks(prompt, "Memories:\n- needs pads", c, "hi") == ["My red scooter needs new brake pads"]
    assert runner.leaks(prompt[:1], "Memories:\n- needs pads", c, "hi") == []


def test_forgetting_a_person_drops_the_request_itself_and_leaves_the_other_person(tmp_path):
    sessions = case()["sessions"] + [{"id": "s3", "person": "p1", "start": "2027-03-20T10:00:00+05:30", "turns": [
        turn("s3t1", "Delete everything about my scooter"), turn("s3t2", "Are you open on Sunday", 2)]}]
    out = play(tmp_path, sessions=sessions, actions=[
        {"type": "forget_person", "person": "p1", "at": "2027-03-20T10:00:00+05:30", "fact": None}])
    assert out["actions"][0]["left"] == 0 and len(out["actions"][0]["memories"]["p2"]) == 1
    assert [t["result"] for t in out["turns"]] == ["saved", "saved", "dropped_by_forget", "saved"]
    assert "scooter" not in out["probes"][0]["context"]


def test_a_broken_writer_is_recorded_and_the_case_goes_on(tmp_path):
    class Broken(offline.Offline):
        def chat(self, messages, role):
            if role == "writer":
                raise ValueError("bad answer")
            return super().chat(messages, role)
    out = play(tmp_path, Broken())
    assert [t["result"] for t in out["turns"]] == ["parked", "parked"] and len(out["probes"]) == 2


def meter(tmp_path, monkeypatch, answers, **options):
    class Response:
        status_code = 200

        def __init__(self, body):
            self.json = lambda: body

    def post(*_a, **_k):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)
    monkeypatch.setattr(staging_meter.httpx, "post", post)
    return paid.ExamMeter(tmp_path / "ledger.sqlite", "key", **{"cap": 10**9, "limits": dict(writer=9, reply=9, embed=9)} | options)


def answer(text='{"memory": []}', provider="OpenAI", finish="stop"):
    return {"id": "g", "model": "openai/gpt-6-luna", "provider": provider,
            "usage": {"prompt_tokens": 5, "completion_tokens": 5, "cost": 0.0001, "is_byok": False},
            "choices": [{"finish_reason": finish, "message": {"content": text}}]}


ASK = [{"role": "user", "content": "hi"}]


def test_a_paid_but_unusable_answer_is_charged_and_does_not_stop_the_exam(tmp_path, monkeypatch):
    m = meter(tmp_path, monkeypatch, [answer(finish="length"), answer()])
    with pytest.raises(paid.UnusableAnswer):
        m.chat(ASK, "writer")
    assert not m.halted() and m.chat(ASK, "writer")[0]
    assert sqlite3.connect(m.path).execute("SELECT status, cost_nusd FROM calls").fetchall() == [("settled", 100000)] * 2


def test_a_wrong_route_stops_the_exam(tmp_path, monkeypatch):
    m = meter(tmp_path, monkeypatch, [answer(provider="Other")], unknown_allowed=5)
    with pytest.raises(ValueError):
        m.chat(ASK, "writer")
    assert m.halted()


def test_unclear_charges_are_held_in_full_up_to_the_approved_number(tmp_path, monkeypatch):
    m = meter(tmp_path, monkeypatch, [TimeoutError(), TimeoutError()], unknown_allowed=1)
    with pytest.raises(TimeoutError):
        m.chat(ASK, "writer")
    assert not m.halted()
    with pytest.raises(TimeoutError):
        m.chat(ASK, "writer")
    assert m.halted()
    rows = sqlite3.connect(m.path).execute("SELECT status, cost_nusd, reserved_nusd > 0 FROM calls").fetchall()
    assert rows == [("held", None, 1), ("failed", None, 1)]


def no_bill(code=502):
    return {"id": "lost", "model": "openai/gpt-6-luna", "provider": "OpenAI", "choices": [
        {"finish_reason": "error", "error": {"code": code, "message": "upstream gave up"}, "message": {"content": ""}}]}


def ledger(m, columns="role, status"):
    return sqlite3.connect(m.path).execute(f"SELECT {columns} FROM calls ORDER BY id").fetchall()


def test_a_save_without_a_bill_is_sent_once_more_and_the_first_stays_held(tmp_path, monkeypatch):
    m = meter(tmp_path, monkeypatch, [no_bill(), answer()], unknown_allowed=5)
    text, usage = m.chat(ASK, "writer")
    assert text == '{"memory": []}' and usage["resent_after"]["errors"][0]["code"] == 502
    assert not m.halted() and ledger(m) == [("writer", "held"), ("writer", "settled")]
    (call, why), = sqlite3.connect(m.path).execute("SELECT call_id, why FROM no_bill").fetchall()
    assert call == 1 and "upstream gave up" in why


def test_a_save_without_a_bill_twice_is_a_lost_save_and_never_sent_a_third_time(tmp_path, monkeypatch):
    m = meter(tmp_path, monkeypatch, [no_bill(), no_bill(), answer()], unknown_allowed=5)
    with pytest.raises(NoBill):
        m.chat(ASK, "writer")
    assert not m.halted() and ledger(m) == [("writer", "held")] * 2
    assert sqlite3.connect(m.path).execute("SELECT call_id FROM no_bill").fetchall() == [(1,), (2,)]


def test_no_second_try_without_room_for_another_unclear_bill(tmp_path, monkeypatch):
    m = meter(tmp_path, monkeypatch, [no_bill(), answer()])
    with pytest.raises(NoBill):
        m.chat(ASK, "writer")
    assert m.halted() and ledger(m) == [("writer", "failed")]


@pytest.mark.parametrize("role, first", [("writer", TimeoutError()), ("reply", no_bill())])
def test_only_a_save_that_came_back_without_a_bill_is_sent_again(tmp_path, monkeypatch, role, first):
    m = meter(tmp_path, monkeypatch, [first, answer()], unknown_allowed=5)
    with pytest.raises((TimeoutError, NoBill)):
        m.chat(ASK, role)
    assert ledger(m) == [(role, "held")]


def test_the_cap_stops_the_whole_case(tmp_path, monkeypatch):
    m = meter(tmp_path, monkeypatch, [], cap=1)
    monkeypatch.setattr(m, "embed", offline.Offline.embed)
    with pytest.raises(runner.Stop):
        play(tmp_path, m)


def test_paid_needs_an_approved_amount(tmp_path, monkeypatch):
    monkeypatch.setattr(sealed, "load", lambda _: [])
    with pytest.raises(SystemExit):
        run.main(["--exam", str(tmp_path), "--out", str(tmp_path / "out"), "--paid"])


def test_estimate_prices_each_role_from_real_request_sizes():
    from evals.companion_memory.long_exam.run import estimate, size
    call = {"role": "writer", "request": {"m": "x" * 45_000}}
    got = estimate([{"calls": [call, dict(call, role="embed")]}])
    writer = got["roles"]["writer"]
    assert writer["calls"] == 1 and writer["input_tokens"] == round(size(call) / 4.5)
    assert writer["inr_no_discount"] == pytest.approx((size(call) / 4.5 * 0.05 + 418 * 0.25) / 1e6 * 100, abs=0.001)
    assert got["roles"]["reply"] == {"calls": 0, "input_tokens": 0, "inr": 0, "inr_no_discount": 0}
    assert 0 < got["inr"] <= got["inr_no_discount"]


def test_a_slow_answer_or_lookup_is_never_sent_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(runner.engine, "HEDGE_AFTER_SECONDS", 0.05)
    monkeypatch.setattr(runner.mem0_host, "LOOKUP_SECONDS", 0.05)
    monkeypatch.setattr(runner, "PRODUCT_LOOKUP_SECONDS", 0.05)

    class Slow(offline.Offline):
        def chat(self, messages, role, **options):
            time.sleep(0.2 if role == "reply" else 0)
            return super().chat(messages, role, **options)

        def embed(self, text, task):
            time.sleep(0.1)
            return offline.Offline.embed(text, task)
    out = play(tmp_path, Slow())
    assert len(requests(out, "reply")) == 2 and "red scooter" in out["probes"][0]["context"]
    assert out["probes"][0]["lookup_too_slow"] and not out["probes"][0]["lookup_error"]


def test_the_apps_own_temperature_reaches_the_paid_request(tmp_path, monkeypatch):
    sent = []

    class Spy(offline.Offline):
        def chat(self, messages, role, **options):
            sent.append((role, options))
            return super().chat(messages, role)
    play(tmp_path, Spy())
    assert {o.get("temperature") for r, o in sent if r == "reply"} == {runner.engine.LLM_TEMPERATURE}
    m = meter(tmp_path, monkeypatch, [])
    monkeypatch.setattr(m, "_call", lambda role, body, bound, parse: body)
    assert m.chat(ASK, "reply", temperature=0.5)["temperature"] == 0.5 and "temperature" not in m.chat(ASK, "writer")


def test_a_stop_the_app_swallowed_still_stops_the_exam():
    recorder = runner.Recorder(offline.Offline())
    try:
        recorder.stop("Another memory engine was asked")
    except runner.Stop:
        pass
    with pytest.raises(runner.Stop):
        recorder.check()


def test_a_folder_made_another_way_is_never_continued(tmp_path, monkeypatch):
    (tmp_path / "SEAL.sha256").write_text("x")
    monkeypatch.setattr(sealed, "load", lambda _: [])
    ask = ["--exam", str(tmp_path), "--out", str(tmp_path / "out")]
    run.main(ask)
    run.main(ask)
    made = json.loads((tmp_path / "out/run.json").read_text())
    (tmp_path / "out/run.json").write_text(json.dumps(made | {"code": "older"}))
    with pytest.raises(SystemExit, match="code"):
        run.main(ask)


def test_a_lost_answer_costs_one_turn_or_stops_the_run_but_is_never_sent_again(tmp_path, monkeypatch):
    """The whole path on the real spending rules: run.main, the ledger and the app, with only the network faked."""
    free, writers = offline.Offline(), []

    class Response:
        status_code = 200

        def __init__(self, body):
            self.json = lambda: body

    def post(url, json, **_):
        usage = {"prompt_tokens": 5, "completion_tokens": 5, "cost": 0.000001, "is_byok": False}
        if url.endswith("embeddings"):
            return Response({"id": "g", "model": json["model"], "usage": usage,
                             "data": [{"embedding": free.embed(json["input"], "RETRIEVAL_DOCUMENT")}]})
        role = "writer" if "luna" in json["model"] else "reply"
        if role == "writer":
            writers.append(json["messages"])
            if len(writers) == 3:   # the first turn of the second conversation
                raise TimeoutError
        text = free.chat(json["messages"], role)[0]
        return Response({"id": "g", "model": json["model"], "provider": {"writer": "OpenAI", "reply": "Wafer"}[role], "usage": usage,
                         "choices": [{"finish_reason": "stop", "message": {"content": text}}]})
    monkeypatch.setattr(staging_meter.httpx, "post", post)
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")
    monkeypatch.setattr(sealed, "load", lambda _: [case(id="a"), case(id="b")])
    (tmp_path / "SEAL.sha256").write_text("x")

    def go(name, allowed, *more):
        run.main(["--exam", str(tmp_path), "--out", str(tmp_path / name), "--paid", "--cap-inr", "30",
                  "--unknown-allowed", str(allowed), *more])

    def ledger(name):
        return sqlite3.connect(tmp_path / name / "ledger.sqlite").execute(
            "SELECT status, COUNT(*) FROM calls WHERE role='writer' GROUP BY 1 ORDER BY 1").fetchall()

    with pytest.raises(SystemExit, match="Stopped in b"):
        go("none", 0)
    assert (tmp_path / "none/a.json").exists() and not (tmp_path / "none/b.json").exists()
    assert ledger("none") == [("failed", 1), ("settled", 2)]
    with pytest.raises(SystemExit, match="cut off half way"):
        go("none", 0)
    with pytest.raises(SystemExit, match="unknown_allowed"):
        go("none", 5)
    assert len(writers) == 3   # neither attempt sent anything

    writers.clear()
    go("some", 1, "--only", "a")   # a first small part, then the rest in the same folder and ledger
    go("some", 1)
    b = json.loads((tmp_path / "some/b.json").read_text())
    assert [t["result"] for t in b["turns"]] == ["parked", "saved"] and len(b["probes"]) == 2
    assert ledger("some") == [("held", 1), ("settled", 3)] and len(writers) == 4
