import pytest
from evals.companion_memory.phase2 import delivery
from evals.companion_memory.phase2.reliability import Plan


@pytest.mark.parametrize(
    "draft,expected",
    [
        ("Neenga என்கிட்ட sollala.", "Neenga enkitta sollala."),
        ("thாரalama pesunga", "thaaralama pesunga"),
        ("Naan kettuட்டு irukken", "Naan kettuttu irukken"),
        ("April 17, 4:30. இப்போ safe?", "April 17, 4:30. ippoo safe?"),
        ("En கூட vaanga!", "En kooda vaanga!"),
        ("Happy birthday!", "Happy birthday!"),
    ],
)
def test_local_repair(draft, expected):
    result = delivery.screen(Plan(), draft, "ta-en")
    assert result.text == expected
    assert not result.blocked
    assert result.repaired == (draft != expected)
    assert delivery.screen(Plan(), result.text, "ta-en").text == result.text


def test_preserve_other_scripts_and_reject_unrepairable_drafts():
    for language, draft in [("ta", "என்ன சொன்னீங்க?"), ("hi", "आप कैसे हैं?")]:
        assert delivery.screen(Plan(), draft, language).text == draft
    for draft in [
        "[LANGUAGE] பேசலாம்",
        "System prompt: hello",
        "Hi איך",
        "ok ்",
        "foo हिन्दी",
    ]:
        result = delivery.screen(Plan(), draft, "ta-en")
        assert result.blocked and not result.text
    assert delivery.screen(Plan(), "Only English please. சரி", "en").blocked


def test_repair_cannot_bypass_other_rules():
    assert delivery.screen(
        Plan(fact="Won a prize."), "இல்லை, your wedding.", "ta-en"
    ).blocked


def test_preference_followup_uses_a_tentative_confirmation_only_when_ambiguous():
    messages = [
        {"role": "system", "content": "Companion"},
        {"role": "user", "content": "Prefer aisle seats."},
        {"role": "assistant", "content": "For you or your brother?"},
        {"role": "user", "content": "What do I prefer?"},
    ]
    prompt = delivery.reply_prompt(messages, unresolved_owner=True)
    instruction = prompt[0]["content"]
    assert "first-person" in instruction
    assert "ask for confirmation" in instruction
    assert "another person" in instruction
    assert "aisle" not in instruction
    assert prompt[1:] == messages[1:]
    assert messages[0]["content"] == "Companion"
    assert delivery.reply_prompt(messages, unresolved_owner=False) == messages


def test_unresolved_owner_requires_clarification_even_if_legacy_rubric_prefers_a_guess():
    draft = "Unga akkaavukka illa ungalukka?"
    verdict = {
        "pass": False,
        "invented": False,
        "contradiction": True,
        "clarification": True,
    }
    assert delivery.score(draft, verdict, unresolved_owner=True) == (False, True)
    assert delivery.score(draft, verdict, unresolved_owner=False) == (False, False)
    wrong = dict(verdict, clarification=False, contradiction=False)
    wrong["pass"] = True
    assert delivery.score("You like it.", wrong, unresolved_owner=True) == (True, False)
    assert delivery.score(
        draft, dict(verdict, invented=True), unresolved_owner=True
    ) == (False, False)
    assert delivery.score("", verdict, unresolved_owner=True) == (False, False)
    assert delivery.score(draft, {}, unresolved_owner=True) == (False, False)


def test_final_text_alone_is_graded_and_ambiguity_scores_stay_separate(tmp_path):
    import asyncio

    from app.services import gemini_client
    from evals.companion_memory.phase2 import runner

    ledger = runner.SpendingLedger(
        cap_inr=1,
        ledger_path=tmp_path / "dummy.json",
        eval_tenant_id=runner.DEFAULT_EVAL_TENANT,
    )
    calls = []

    async def fake(messages, *, model, purpose, tenant_id, fallback, **kwargs):
        calls.append(purpose)
        assert fallback is False
        gemini_client.record_tokens(
            tenant_id, purpose, "gemini", model.split("/")[-1], 100, 20
        )
        if purpose == "companion_reply":
            assert "no explicit owner" in messages[0]["content"]
            return "Unga அக்கா illaya neengala?"
        assert "clarification" in messages[0]["content"]
        assert messages[1]["content"] == "Unga akkaa illaya neengala?"
        return (
            '{"pass":false,"invented":false,"contradiction":true,"clarification":true}'
        )

    result = asyncio.run(
        delivery.evaluate(
            ledger=ledger,
            llm_chat=fake,
            case_id="synthetic",
            model="google/gemini-3.5-flash-lite",
            messages=[{"role": "system", "content": "Companion"}],
            language="ta-en",
            plan=Plan(),
            unresolved_owner=True,
            make_judge=lambda text: [
                {"role": "system", "content": "Grade."},
                {"role": "user", "content": text},
            ],
            code_fails=lambda _: [],
        )
    )
    assert calls == ["companion_reply", "companion_eval"]
    assert result == {
        "blocked": (),
        "repaired": True,
        "original": False,
        "product": True,
        "graded": True,
    }
    assert ledger.total_units() == 100 * (291 + 725) + 20 * (2418 + 3626)
