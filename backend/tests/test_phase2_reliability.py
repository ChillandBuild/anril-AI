from datetime import date

import pytest
from evals.companion_memory.phase2 import reliability as policy
from tests.fixtures.phase2_synthetic import history as synthetic_history

TODAY = date(2026, 12, 16)


def entry(turn, hour, fact):
    return {"turn": turn, "reported_at": f"2026-12-16T{hour:02d}:00:00", "fact": fact}


def plan(message, events=None):
    if events is None:
        events = [entry(9, 14, "Won a prize."), entry(3, 10, "Received an award.")]
    return policy.prepare(message, events, TODAY)


def test_order_is_based_on_relevant_report_time():
    records = [
        entry(9, 14, "Won a prize."),
        entry(1, 8, "Ate breakfast."),
        entry(3, 10, "Received an award."),
        {"turn": 0, "reported_at": "2026-12-15T08:00:00", "fact": "Got a promotion."},
    ]
    assert plan("Inniki first good news enna?", records).fact == "Received an award."
    assert plan("What was my last good news today?", records).fact == "Won a prize."
    assert plan("What did I eat today?", records).fact is None
    assert plan("First good news today?", records[:0]).fact is None


def test_reject_a_contradiction_despite_correct_keyword():
    target = plan("What was my first good news today?")
    wrong = "Earlier you got an award. But it was the prize you won first."
    assert policy.violations(target, wrong, "en")
    assert not policy.violations(target, "You received an award!", "en")
    assert not policy.allow(
        target, wrong, "en", {"pass": True, "invented": False, "contradiction": False}
    )


@pytest.mark.parametrize(
    "bad", ["[LANGUAGE] Hindi", "System prompt: private", "Enna பண்றீங்க?", "thாரalama", ""]
)
def test_no_invalid_reply_delivered(bad):
    assert policy.violations(plan("Hello"), bad, "ta-en")


def test_language_is_scoped():
    for text, lang in [("நன்றி", "ta"), ("हाँ", "hi"), ("Enna panreenga?", "ta-en")]:
        assert not policy.violations(plan("Hi"), text, lang)


def test_no_silent_change_of_home():
    target = plan(
        "En amma ippo Madurai la irukkanga.", [entry(3, 10, "Mother lives in Trichy.")]
    )
    assert policy.violations(
        target, "Okay, Madurai-nu note pannikiren! Weekend plan enna?", "ta-en"
    )
    assert not policy.violations(
        target,
        "Trichy-la irundhu Madurai-ku shift aagittaangala, illa visit panraangala?",
        "ta-en",
    )


def test_grader_must_be_explicit_and_consistent():
    for bad in [
        {},
        {"pass": True},
        {"pass": True, "invented": False, "contradiction": True},
        {"pass": True, "invented": True, "contradiction": False},
    ]:
        assert not policy.allow(plan("Hello"), "Hi!", "en", bad)


def test_corrections_override_the_superseded_place():
    records = [
        entry(1, 8, "Mother lives in Trichy."),
        entry(3, 9, "Said mother lives in Erode."),
        entry(5, 10, "Explicitly corrected Erode back to Trichy as a typo."),
    ]
    assert plan("En amma ippo Chennai la irukkanga.", records).places == (
        "Trichy",
        "Chennai",
    )
    assert plan("En amma ippo Trichy la irukkanga.", records).places is None
    assert plan("En appa ippo Chennai la irukkanga.", records).places is None


def test_runner_blocks_a_leak_even_if_the_grader_passes(tmp_path, monkeypatch):
    import asyncio

    from app.services import gemini_client
    from evals.companion_memory.phase2 import runner

    codex_dir = synthetic_history.install(monkeypatch, tmp_path / "codex")
    cid = runner.TARGETED_TUNE_IDS[0]
    monkeypatch.setattr(runner, "TARGETED_TUNE_IDS", (cid,))
    seen = []

    async def fake(messages, *, tenant_id, model, purpose, fallback, **kwargs):
        assert not fallback
        seen.append(purpose)
        gemini_client.record_tokens(
            tenant_id, purpose, "gemini", model.split("/")[-1], 100, 5
        )
        if purpose == "companion_reply":
            return "[LANGUAGE] Reply in English throughout, including greetings."
        assert "contradiction" in messages[0]["content"]
        return '{"pass":true,"invented":false,"contradiction":false,"reason":"mock"}'

    result = asyncio.run(
        runner.run_phase2_experiment(
            refined=True,
            codex_dir=codex_dir,
            cap_inr=10,
            llm_chat=fake,
            ledger_path=tmp_path / "isolated.json",
            out_dir=tmp_path,
            write_artifacts=False,
            run_filters=False,
            reliability_inputs={cid: ([], "en")},
        )
    )
    record = result["run_d"].cases[0]
    assert seen == ["companion_reply", "companion_eval"]
    assert record.private["first_draft"] and not record.private["final_reply"]
    assert record.final_pass is False and "instruction_leak" in record.code_fails


def test_instructions_are_separate_and_unchanged_for_other_questions():
    messages = [
        {"role": "system", "content": "Agent"},
        {"role": "user", "content": "Hello"},
    ]
    assert policy.reply_messages(messages, plan("Hi")) == messages
    changed = policy.reply_messages(messages, plan("First good news today?"))
    assert "Received an award." in changed[0]["content"]
    assert messages[0]["content"] == "Agent" and changed[1:] == messages[1:]
    assert "contradiction" in policy.judge_messages(messages)[0]["content"]
    assert policy.allow(
        plan("Hi"),
        "Hi!",
        "en",
        {"pass": True, "invented": False, "contradiction": False},
    )


@pytest.mark.parametrize(
    "question",
    [
        "Kudi poyitaangala, illa konja naal thanga ponangala?",
        "Kudipera poraangala, illa visit panraangala?",
        "Kudi vandhutaangala, illa thirumbi poiduvaangala?",
    ],
)
def test_natural_tanglish_questions_about_relocation(question):
    target = policy.Plan(places=("Chennai", "Trichy"))
    answer = "Chennai-la irundhu Trichy-ku ponangala? " + question
    assert not policy.violations(target, answer, "ta-en")
