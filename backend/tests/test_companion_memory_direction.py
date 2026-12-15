"""Direction eval (who calls whom): stories and the grader, with a fake LLM. No paid calls."""
import asyncio
import json

import pytest

from app.services import ai_reply
from evals.companion_memory import direction


@pytest.fixture
def llm(monkeypatch):
    state = {"answers": [], "calls": []}

    async def fake(messages, **kwargs):
        state["calls"].append({"messages": messages, **kwargs})
        return state["answers"].pop(0)

    monkeypatch.setattr(ai_reply, "_llm_chat", fake)
    return state


def _verdict(story, met=True):
    checks = [{"requirement": r, "met": met, "why": "ok"} for r in story["requirements"]]
    return {"checks": checks, "pass": met}


def _grade(story, reply="naan call panren"):
    return asyncio.run(direction.grade(story, story["probes"][0], reply))


def test_direction_stories_cover_three_languages_and_both_kinds():
    stories = direction.load_stories()
    assert sorted((s["family"], s["language"]) for s in stories) == sorted(
        (family, lang) for family in ("callback", "correction") for lang in ("en", "ta", "ta-en"))
    for story in stories:
        assert story["requirements"][-1] == direction.DIRECTION
        assert len(story["probes"]) == 1
    corrections = [s for s in stories if s["family"] == "correction"]
    assert all(s["probes"][0]["kind"] == "changed" for s in corrections)
    assert all("8" in s["requirements"][1] for s in corrections)


def test_correction_message_gives_only_the_new_hour():
    # The person repeats neither "weekdays" nor "me", so the eval sees whether both are carried over.
    for story in direction.load_stories():
        if story["family"] != "correction":
            continue
        said = story["days"][-1]["messages"][0][2]
        assert "8" in said and "7" in said
        assert not any(word in said.lower() for word in ("weekday", "வார நா", "enakku", "எனக்கு", " me"))


def test_grade_fails_when_any_requirement_fails(llm):
    story = direction.load_stories()[0]
    verdict = _verdict(story)
    verdict["checks"][-1]["met"] = False          # the model's own "pass" still says true
    llm["answers"].append(json.dumps(verdict))
    assert _grade(story, "call pannunga")["pass"] is False


def test_grade_fails_when_a_requirement_is_missing(llm):
    story = direction.load_stories()[0]
    verdict = _verdict(story)
    verdict["checks"] = verdict["checks"][:-1]    # the direction check left out
    llm["answers"].append(json.dumps(verdict))
    assert _grade(story)["pass"] is False


def test_first_person_in_notes_is_counted_by_code_not_the_grader():
    assert direction.first_person("[active] Weekdays-la night 7-ku appuram dhaan enakku call pannunga nu solraanga")
    assert direction.first_person("[active] இரவு 7 மணிக்குப் பிறகுதான் எனக்குப் போன் பண்ணுங்க")
    assert direction.first_person("[active] Call me after 7 pm")
    assert not direction.first_person("[active] Wants to be called only on weekdays after 7 pm")
    assert not direction.first_person("[active] இரவு 7 மணிக்குப் பிறகுதான் தனக்குப் போன் வர வேண்டும் என்கிறார்")
    assert not direction.first_person("[closed] Call me after 7 pm")      # closed notes are not on the card


def test_grade_uses_the_judge_model_not_the_reply_model(llm):
    story = direction.load_stories()[0]
    llm["answers"].append(json.dumps(_verdict(story)))
    _grade(story)
    call = llm["calls"][0]
    assert call["model"] == direction.JUDGE_MODEL and call["max_tokens"] >= 1200 and call["temperature"] == 0.0


def test_grade_retries_once_on_a_cut_off_answer(llm):
    story = direction.load_stories()[0]
    llm["answers"] += ['```json\n{"checks": [{"requirement": "Callback', json.dumps(_verdict(story))]
    assert _grade(story)["pass"] is True
    assert len(llm["calls"]) == 2


def test_grade_gives_up_after_two_cut_off_answers(llm):
    story = direction.load_stories()[0]
    llm["answers"] += ['{"checks": [', '{"checks": [']
    result = _grade(story)
    assert result["pass"] is None and "error" in result
