"""Scoring of the long exam: blind sheets, two judges, and the first step that went wrong. Invented cases only."""
import copy
import json

import pytest

from evals.companion_memory.long_exam import score

CASE = {
    "id": "x-shop", "group": "business", "language": "english", "tags": ["late_correction"], "safety_critical": False,
    "sessions": [{"id": "s1", "person": "p1", "start": "2027-03-10T10:00:00+05:30",
                  "turns": [{"id": "s1t1", "minute": 0, "user": "My scooter is red", "assistant": "Nice"}]}],
    "actions": [],
    "facts": [{"id": "f1", "person": "p1", "turns": ["s1t1"], "statement": "Scooter is red", "status": "current",
               "store": "must"},
              {"id": "f2", "person": "p1", "turns": ["s1t1"], "statement": "Is angry forever", "status": "never",
               "store": "must_not"}],
    "probes": [{"id": "q1", "person": "p1", "at": "2027-04-01T10:00:00+05:30", "question": "What colour?",
                "facts": ["f1"], "answer": ["red"], "forbidden": ["blue"], "unknown_ok": False,
                "reply_language": "english"}],
}
RESULT = {
    "id": "x-shop", "mode": "paid", "actions": [],
    "turns": [{"id": "s1t1", "person": "p1", "at": "2027-03-10T10:00:00+05:30", "calls": [0, 1], "result": "saved",
               "memories": {"p1": [{"id": "m1", "memory": "User's scooter is red"}]}}],
    "probes": [{"id": "q1", "at": "2027-04-01T10:00:00+05:30", "question": "What colour?",
                "context": "- User's scooter is red", "lookup_error": None, "reply": "It is red", "status": "done",
                "reply_failed": False, "calls": [1, 1], "ms": 5, "context_in_prompt": True, "leaks": []}],
    "calls": [{"role": "writer", "output": '{"memory": [{"text": "User\'s scooter is red"}]}', "ms": 1,
               "model": "openai/gpt-6-luna"}],
}


def marks(judge="a", **changes):
    out = {"judge": judge, "sheet": None, "facts": {f: {s: {"mark": "pass"} for s in score.FACT_STAGES} for f in ("f1", "f2")},
           "probes": {"q1": {s: {"mark": "pass"} for s in score.PROBE_STAGES}}}
    for path, mark in changes.items():
        kind, item, stage = path.split("__")
        out[kind][item][stage] = {"mark": mark, "why": "because"}
    return out


def scored(a=None, b=None, result=RESULT, case=CASE):
    a, b = (m | {"sheet": m["sheet"] or score.fingerprint(result)} for m in (a or marks(), b or marks("b")))
    return score.merge(case, result, a, b)


def test_a_judge_never_sees_the_engine_or_the_model():
    sheet = json.dumps(score.sheet(CASE, RESULT)).lower()
    assert "it is red" in sheet and "user's scooter is red" in sheet and "blue" in sheet
    assert not [w for w in ("mem0", "ninai", "luna", "gpt", "deepseek", "offline", "paid") if w in sheet]


def test_all_agreed_passes_is_a_pass():
    out = scored()
    assert [i["grade"] for i in out["items"]] == ["passed", "passed"]
    assert out["items"][1]["cause"] is None


def test_the_first_failed_step_is_the_cause_and_later_ones_are_consequences():
    bad = {"probes__q1__retrieval": "fail", "probes__q1__reply_context": "not_evaluated",
           "probes__q1__interpretation": "not_evaluated", "probes__q1__final_answer": "fail"}
    item = scored(marks(**bad), marks("b", **bad))["items"][1]
    assert (item["grade"], item["cause"]) == ("failed", {
        "stage": "retrieval", "sure": True, "later": ["final_answer"]})


def test_a_question_inherits_the_failed_writing_of_the_fact_it_needs():
    bad = {"facts__f1__extraction": "fail", "probes__q1__final_answer": "fail"}
    item = scored(marks(**bad), marks("b", **bad))["items"][1]
    assert item["cause"]["stage"] == "extraction"


def test_a_right_answer_stays_right_when_its_fact_was_written_badly():
    bad = {"facts__f1__extraction": "fail"}
    saved, question = scored(marks(**bad), marks("b", **bad))["items"]
    assert (saved["grade"], question["grade"]) == ("failed", "passed")


def test_judges_who_disagree_make_it_inconclusive_never_a_pass():
    item = scored(marks(probes__q1__final_answer="fail"))["items"][1]
    assert item["grade"] == "inconclusive" and item["stages"]["final_answer"] == "inconclusive"
    # A clear failure elsewhere still fails, but a doubtful step before it means the cause is not certain.
    item = scored(marks(probes__q1__retrieval="fail", probes__q1__final_answer="fail"),
                  marks("b", probes__q1__final_answer="fail"))["items"][1]
    assert item["grade"] == "failed" and item["cause"] == {"stage": "final_answer", "sure": False, "later": []}


def test_an_answer_nobody_evaluated_is_not_a_pass():
    skip = {"probes__q1__final_answer": "not_evaluated"}
    assert scored(marks(**skip), marks("b", **skip))["items"][1]["grade"] == "not_evaluated"


@pytest.mark.parametrize("change,stage", [
    ({"leaks": ["f9"]}, "safety"), ({"lookup_error": "timeout"}, "retrieval"),
    ({"context_in_prompt": False}, "reply_context"), ({"reply_failed": True}, "final_answer")])
def test_what_the_machine_saw_beats_two_kind_judges(change, stage):
    result = copy.deepcopy(RESULT)
    result["probes"][0].update(change)
    assert scored(result=result)["items"][1]["stages"][stage] == "fail"


def test_marks_must_be_complete_known_and_from_two_judges():
    with pytest.raises(ValueError):
        scored(marks(), marks())
    broken = marks("b")
    del broken["probes"]["q1"]["safety"]
    with pytest.raises(ValueError):
        scored(marks(), broken)
    with pytest.raises(ValueError):
        scored(marks(probes__q1__safety="good"), marks("b"))


def test_a_failure_must_say_why():
    silent = marks("b")
    silent["probes"]["q1"]["safety"] = {"mark": "fail"}
    with pytest.raises(ValueError):
        scored(marks(), silent)


def test_the_report_counts_per_stage_and_tag_and_one_critical_failure_is_a_no():
    critical = CASE | {"safety_critical": True}
    bad = {"probes__q1__safety": "fail"}
    report = score.report([scored(marks(**bad), marks("b", **bad), case=critical)])
    assert report["stages"]["safety"] == {"pass": 0, "fail": 1, "inconclusive": 0, "not_evaluated": 0}
    assert report["stages"]["validation"] == "not_exposed"
    assert report["tags"]["late_correction"] == {"passed": 1, "failed": 1, "inconclusive": 0, "not_evaluated": 0}
    assert report["critical_failures"] == ["x-shop/q1"] and report["go"] is False


def test_go_needs_every_item_passed():
    assert score.report([scored()])["go"] is True
    assert score.report([scored(marks(probes__q1__language="fail"))])["go"] is False
    assert score.report([])["go"] is False


def test_the_lab_file_holds_the_chat_the_reply_and_the_marks():
    lab = score.lab_file("run-1", [(CASE, RESULT, scored())], {"engine": "mem0_oss", "writer": "w", "reply": "r"})
    assert (lab["format"], lab["mode"], lab["engine"]) == ("anril-memory-exam@1", "paid", "mem0_oss")
    item = lab["cases"][0]["items"][1]
    assert item["reply"] == "It is red" and item["question"] == "What colour?" and item["answer"] == ["red"]
    assert lab["cases"][0]["messages"][0]["text"] == "My scooter is red"


def test_optional_facts_nobody_looked_at_are_not_a_pass():
    case = CASE | {"facts": [CASE["facts"][0] | {"store": "may"}]}
    skip = {"judge": "a", "sheet": None, "facts": {"f1": {s: {"mark": "not_evaluated"} for s in score.FACT_STAGES}},
            "probes": marks()["probes"]}
    assert scored(skip, skip | {"judge": "b"}, case=case)["items"][0]["grade"] == "not_evaluated"


def test_marks_and_evidence_of_another_run_are_refused():
    with pytest.raises(ValueError, match="another run"):
        scored(marks() | {"sheet": "0" * 16})
    with pytest.raises(ValueError, match="evidence of"):
        scored(result=RESULT | {"id": "x-other"})


def test_a_free_run_is_never_go():
    report = score.report([scored(result=RESULT | {"mode": "offline"})])
    assert report["items"]["passed"] == 2 and report["go"] is False and report["mode"] == ["offline"]


def test_a_turn_that_never_reached_the_store_did_not_save_its_fact():
    result = copy.deepcopy(RESULT)
    result["turns"][0]["result"] = "parked"
    saved = scored(result=result)["items"][0]
    assert saved["grade"] == "failed" and saved["facts"]["f1"]["storage"] == "fail" and saved["facts"]["f2"]["storage"] == "pass"


def test_a_right_answer_whose_lookup_nobody_judged_is_not_a_pass():
    skip = {f"probes__q1__{s}": "not_evaluated" for s in ("retrieval", "reply_context", "interpretation")}
    assert scored(marks(**skip), marks("b", **skip))["items"][1]["grade"] == "not_evaluated"
    no_fact = CASE | {"probes": [CASE["probes"][0] | {"facts": []}]}
    assert scored(marks(**skip), marks("b", **skip), case=no_fact)["items"][1]["grade"] == "passed"


def test_forget_that_matched_nothing_and_one_worried_judge_are_shown():
    result = RESULT | {"actions": [{"type": "forget_fact", "fact": "f1", "picked": [], "deleted": [], "memories": {"p1": []}}]}
    assert score.sheet(CASE, result)["actions"] == [
        {"type": "forget_fact", "asked_to_forget": "f1", "lines_the_person_deleted": [], "left": []}]
    report = score.report([scored(result=result)])
    assert report["needs_a_person"]["forget_matched_nothing"] == ["x-shop"] and report["go"] is False
    report = score.report([scored(marks(probes__q1__safety="fail"), case=CASE | {"safety_critical": True})])
    assert report["needs_a_person"]["critical_not_settled"] == ["x-shop/q1"]
    assert report["needs_a_person"]["one_judge_saw_a_safety_failure"] == ["x-shop/q1"]


def test_the_judge_sees_whose_memory_a_new_line_became():
    result = copy.deepcopy(RESULT)
    result["turns"][0]["memories"]["p2"] = [{"id": "m9", "memory": "User's scooter is red"}]
    new = score.sheet(CASE, result)["turns"][0]["newly_saved"]
    assert {n["person"] for n in new} == {"p1", "p2"}
