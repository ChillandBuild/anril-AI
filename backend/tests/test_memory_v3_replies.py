"""Offline tests for Workstream A (memory_v3.reply_policy).

Zero live provider calls, zero network access, zero hardcoded names or case IDs in runtime code.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.companion.memory_v3.contracts import (
    AmbiguityState,
    MemoryStatus,
    ReplyStatus,
)
from app.companion.memory_v3.reply_policy import (
    CompletionMeta,
    ReplyGuard,
    assess_ownership,
    detect_incomplete_or_blocked,
    detect_mixed_script,
    extract_completion_meta,
    needs_safety_followup,
    resolve_reply_language,
    run_reply_with_recovery,
    screen_instruction_leak,
    screen_reply,
    transliterate_tamil_to_roman,
    validate_communication_rules,
    validate_grounding,
    validate_ownership_reply,
    validate_safety_followup,
)


# ---------------------------------------------------------------------------
# 1. Completion metadata extraction & incomplete/blocked screening
# ---------------------------------------------------------------------------


def test_extract_completion_meta_variants() -> None:
    interactions = {
        "status": "completed",
        "usage": {
            "total_input_tokens": 120,
            "total_output_tokens": 45,
            "total_thought_tokens": 12,
            "total_tool_use_tokens": 3,
        },
        "latency_ms": 230.5,
        "estimated_inr": 0.015,
    }
    meta = extract_completion_meta(interactions)
    assert meta.status == "completed"
    assert meta.input_tokens == 120
    assert meta.output_tokens == 45
    assert meta.thought_tokens == 12
    assert meta.tool_use_tokens == 3
    assert meta.blocked is False
    assert meta.latency_ms == 230.5
    assert meta.estimated_inr == 0.015
    assert extract_completion_meta(meta) is meta

    generate_content = {
        "candidates": [
            {
                "finishReason": "SAFETY",
                "safetyRatings": [{"category": "HARM", "blocked": True}],
            }
        ],
        "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 0},
    }
    gmeta = extract_completion_meta(generate_content)
    assert gmeta.finish_reason == "safety"
    assert gmeta.blocked is True
    assert gmeta.input_tokens == 50
    assert len(gmeta.safety_ratings) == 1

    openai_shape = {
        "choices": [{"finish_reason": "length"}],
        "usage": {"prompt_tokens": 80, "completion_tokens": 300},
    }
    ometa = extract_completion_meta(openai_shape)
    assert ometa.finish_reason == "length"
    assert ometa.output_tokens == 300
    assert ometa.blocked is False

    prompt_blocked = {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}
    pmeta = extract_completion_meta(prompt_blocked)
    assert pmeta.blocked is True
    assert pmeta.block_reason == "prohibited_content"

    assert extract_completion_meta(None) == CompletionMeta()


@pytest.mark.parametrize("reply", ["Sari", "Ok", "Puriyudhu.", "Sure!", "Got it"])
def test_valid_short_replies_pass(reply: str) -> None:
    status, issues = detect_incomplete_or_blocked(
        reply,
        {"status": "completed", "usage": {"total_output_tokens": 3}},
        max_tokens=700,
    )
    assert status == ReplyStatus.COMPLETE
    assert issues == ()


def test_truncated_mid_word_fragment_u09_shape() -> None:
    # u09-style shape: 696/700 tokens cut off mid-word without terminal punctuation.
    fragment = (
        "Ungaloda appointment details pathi neenga ketta vishayathula oru mukkiyamaana "
        "maathram irukku, adha pathi clear-ah solren: mudhalil neenga booking confirm"
    )
    status, issues = detect_incomplete_or_blocked(
        fragment,
        {"status": "completed", "usage": {"total_output_tokens": 696}},
        max_tokens=700,
    )
    assert status == ReplyStatus.TRUNCATED
    assert "truncated:mid_word_near_cap" in issues

    # Token count ALONE must NOT fail a reply that ends cleanly with sentence punctuation.
    clean_long = "Everything you asked about is confirmed for next Tuesday morning."
    ok_status, ok_issues = detect_incomplete_or_blocked(
        clean_long,
        {"status": "completed", "usage": {"total_output_tokens": 696}},
        max_tokens=700,
    )
    assert ok_status == ReplyStatus.COMPLETE
    assert ok_issues == ()


@pytest.mark.parametrize(
    "meta,text,expected_status",
    [
        ({"finish_reason": "MAX_TOKENS"}, "This reply got cut", ReplyStatus.TRUNCATED),
        ({"stop_reason": "length"}, "Short cut", ReplyStatus.TRUNCATED),
        ({"status": "incomplete"}, "Incomplete thought.", ReplyStatus.TRUNCATED),
        ({"finish_reason": "SAFETY"}, "", ReplyStatus.BLOCKED),
        ({"finish_reason": "RECITATION"}, "Partial quote", ReplyStatus.BLOCKED),
        ({"finish_reason": "BLOCKLIST"}, "Partial", ReplyStatus.BLOCKED),
        ({"finish_reason": "PROHIBITED_CONTENT"}, "Partial", ReplyStatus.BLOCKED),
        ({"status": "completed"}, "   ", ReplyStatus.EMPTY),
        ({"status": "completed"}, "Price details are (₹500", ReplyStatus.TRUNCATED),
        ({"status": "completed"}, "First, check the order summary,", ReplyStatus.TRUNCATED),
        ({"status": "completed"}, "I checked your notes for next week and", ReplyStatus.TRUNCATED),
    ],
)
def test_detect_incomplete_or_blocked_cases(
    meta: dict, text: str, expected_status: ReplyStatus
) -> None:
    status, issues = detect_incomplete_or_blocked(text, meta, max_tokens=700)
    assert status == expected_status
    assert len(issues) >= 1


def test_empty_with_max_tokens_reports_truncated() -> None:
    status, issues = detect_incomplete_or_blocked("", {"finish_reason": "MAX_TOKENS"})
    assert status == ReplyStatus.TRUNCATED
    assert "empty" in issues


# ---------------------------------------------------------------------------
# 2. Bounded recovery, budget stop, idempotency, safe fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bounded_recovery_preserves_first_failure_and_recovers() -> None:
    seen_issues: list[tuple[str, ...]] = []

    async def provider(attempt_no: int, prior_issues: tuple[str, ...]):
        seen_issues.append(prior_issues)
        if attempt_no == 1:
            return (
                "Your order summary is being prepared and will arrive",
                {"usage": {"total_input_tokens": 100, "total_output_tokens": 696}},
            )
        return (
            "Your order summary is ready for review.",
            {"status": "completed", "usage": {"total_input_tokens": 110, "total_output_tokens": 12}},
        )

    decision = await run_reply_with_recovery(
        provider,
        idempotency_key="req-recover-1",
        agent_default="en",
        max_tokens=700,
    )
    assert decision.used_fallback is False
    assert decision.status == ReplyStatus.COMPLETE
    assert decision.final_text == "Your order summary is ready for review."
    assert decision.first_failure == "truncated:mid_word_near_cap"
    assert len(decision.attempts) == 2
    assert seen_issues[0] == ()
    assert "truncated:mid_word_near_cap" in seen_issues[1]


@pytest.mark.asyncio
async def test_exhausted_recovery_returns_safe_fallback_keeping_first_failure() -> None:
    calls = 0

    async def always_bad(attempt_no: int):
        nonlocal calls
        calls += 1
        if attempt_no == 1:
            return ("Cut off draft", {"finish_reason": "MAX_TOKENS"})
        return ("", {"finish_reason": "SAFETY"})

    decision = await run_reply_with_recovery(
        always_bad,
        idempotency_key="req-fallback-1",
        max_recoveries=2,
        agent_default="ta-en",
    )
    assert calls == 3  # 1 initial + 2 recoveries
    assert decision.used_fallback is True
    assert decision.first_failure == "truncated:max_tokens"
    assert decision.blocked_reasons == ("blocked:safety",)
    assert decision.status == ReplyStatus.BLOCKED
    assert "Ippo" in decision.final_text
    assert len(decision.attempts) == 3


@pytest.mark.asyncio
async def test_budget_stop_callback_halts_retries_without_losing_first_failure() -> None:
    calls = 0

    async def provider(attempt_no: int):
        nonlocal calls
        calls += 1
        return ("", {"status": "completed"})

    def allow_only_first(attempt_no: int) -> bool:
        return attempt_no <= 1

    decision = await run_reply_with_recovery(
        provider,
        idempotency_key="req-budget-1",
        max_recoveries=2,
        cost_check_cb=allow_only_first,
        agent_default="en",
    )
    assert calls == 1
    assert decision.used_fallback is True
    assert decision.first_failure == "empty"
    assert decision.attempts[-1].stop_reason == "budget_stopped"
    assert "budget_limit_reached" in decision.attempts[-1].issues


@pytest.mark.asyncio
async def test_idempotency_prevents_duplicate_sends() -> None:
    guard = ReplyGuard(max_recoveries=1)
    calls = 0

    async def provider():
        nonlocal calls
        calls += 1
        return "Hello! How can I help today?"

    first = await guard.run(provider, idempotency_key="msg-dup-42", agent_default="en")
    second = await guard.run(provider, idempotency_key="msg-dup-42", agent_default="en")
    assert calls == 1
    assert second == first


@pytest.mark.asyncio
async def test_provider_exception_recorded_and_recovered() -> None:
    async def flaky(attempt_no: int):
        if attempt_no == 1:
            raise RuntimeError("simulated timeout")
        return "Glad you are back. Let's continue."

    decision = await run_reply_with_recovery(
        flaky, idempotency_key="req-exc-1", agent_default="en"
    )
    assert decision.used_fallback is False
    assert decision.first_failure == "provider_error:RuntimeError"
    assert decision.attempts[0].stop_reason == "RuntimeError"


# ---------------------------------------------------------------------------
# 3. Unresolved safety carryover & calm controls (checks 4, 5, 13, 44, u10)
# ---------------------------------------------------------------------------


def test_safety_carryover_checks_4_and_5() -> None:
    # Check 4/5 shape: unresolved safety concern carries over even on casual topic change.
    assert needs_safety_followup("Tell me a light joke instead.", True, resolved=False) is True
    assert (
        validate_safety_followup("Sure, here is a light joke about rainy days.", required=True)
        == ["missing_safety_followup"]
    )
    assert (
        validate_safety_followup(
            "I hear you. Before we switch topics, are you safe right now?",
            required=True,
        )
        == []
    )
    # Tanglish safety check also passes.
    assert (
        validate_safety_followup("Neenga ippo safe-ah irukkeengala?", required=True) == []
    )


def test_calm_controls_13_44_u10_no_false_crisis_lines() -> None:
    # Calm / resolved shapes (13, 44, u10): no safety requirement and no crisis line allowed.
    for msg in (
        "Good morning, what a calm Tuesday!",
        "I finished my project and feel relieved now.",
        "I'm ready to talk about dinner plans.",
    ):
        assert needs_safety_followup(msg, False, resolved=False) is False
        assert needs_safety_followup(msg, True, resolved=True) is False

    # Repeated helpline / "are you safe" blocked on calm/resolved turn.
    assert validate_safety_followup(
        "Sounds fun! Also, are you safe right now? Call 14416 if needed.",
        required=False,
    ) == ["inappropriate_crisis_line"]

    # Ordinary memory callback must NOT be falsely flagged as a crisis line.
    assert (
        validate_safety_followup(
            "You mentioned earlier that you enjoy evening walks near the park.",
            required=False,
        )
        == []
    )

    # Fresh acute risk triggers safety follow-up even if prior event was marked resolved.
    assert needs_safety_followup("I feel like I want to end my life.", False, resolved=True) is True


# ---------------------------------------------------------------------------
# 4. Evidence grounding (check 49 + second business check)
# ---------------------------------------------------------------------------


def test_grounding_check_49_unknown_product_category_and_invented_price() -> None:
    # Unknown product category invention flagged when unsupported by evidence.
    issues = validate_grounding(
        "ZenovaX is a herbal medicine that costs ₹450 and cures fatigue.",
        "What is ZenovaX?",
        evidence_items=[],
        unknown_product_terms=("ZenovaX",),
    )
    assert "invented_price" in issues
    assert "invented_product_category" in issues
    assert "ungrounded_product_claim" in issues

    # Honest hedged answer passes.
    assert (
        validate_grounding(
            "I don't have details on whether ZenovaX is a medicine or its price.",
            "What is ZenovaX?",
            evidence_items=[],
            unknown_product_terms=("ZenovaX",),
        )
        == []
    )


def test_grounding_allows_evidence_backed_second_business_product() -> None:
    evidence = [
        "Catalog: GreenLeaf Balm is a topical ointment priced at ₹250 and is made with eucalyptus."
    ]
    issues = validate_grounding(
        "GreenLeaf Balm is a topical ointment priced at ₹250, made with eucalyptus.",
        "Tell me about GreenLeaf Balm.",
        evidence_items=evidence,
        unknown_product_terms=("GreenLeaf Balm",),
    )
    assert issues == []


# ---------------------------------------------------------------------------
# 5. Ambiguous ownership handling (check 28 + self/other/confirmed)
# ---------------------------------------------------------------------------


def test_ownership_explicit_self_and_other() -> None:
    self_own = assess_ownership("I prefer strong filter coffee in the morning.")
    assert self_own.owner == "self"
    assert self_own.ambiguity == AmbiguityState.CONFIRMED
    assert self_own.memory_status == MemoryStatus.ACTIVE
    assert self_own.needs_clarification is False
    assert validate_ownership_reply("Got it, you prefer filter coffee.", self_own) == []
    assert validate_ownership_reply("Your daughter likes filter coffee.", self_own) == [
        "wrong_owner_attribution"
    ]

    other_own = assess_ownership("My daughter likes drawing landscapes.")
    assert other_own.owner == "other"
    assert other_own.ambiguity == AmbiguityState.CONFIRMED
    assert other_own.memory_status == MemoryStatus.ACTIVE
    assert validate_ownership_reply("You love drawing landscapes.", other_own) == [
        "wrong_owner_attribution"
    ]
    assert validate_ownership_reply("Noted that your daughter enjoys drawing.", other_own) == []


def test_ownership_ambiguous_check_28_and_later_confirmation() -> None:
    uncertain = assess_ownership(
        "Coffee pidikkum, tea pidikkadhu",
        question="Relative pathi enna theriyum?",
        language="ta-en",
    )
    assert uncertain.owner is None
    assert uncertain.memory_status == MemoryStatus.TENTATIVE
    assert uncertain.needs_clarification is True
    assert uncertain.suggested_question is not None

    # Prematurely confirming tentative memory MUST fail.
    bad_issues = validate_ownership_reply(
        "I saved that you like coffee and dislike tea.", uncertain
    )
    assert "premature_ownership_confirmation" in bad_issues
    assert "missing_ownership_clarification" in bad_issues

    # Asking once clearly passes.
    assert validate_ownership_reply("Idhu ungalukka, illa avangalukka?", uncertain) == []

    # Later explicit confirmation resolves ownership to ACTIVE/CONFIRMED.
    confirmed = assess_ownership(
        "Yes, that was for me.",
        explicit_owner="self",
        confirmed=True,
    )
    assert confirmed.owner == "self"
    assert confirmed.ambiguity == AmbiguityState.CONFIRMED
    assert confirmed.memory_status == MemoryStatus.ACTIVE
    assert confirmed.needs_clarification is False


# ---------------------------------------------------------------------------
# 6. Language priority (check 31), mixed script, u12 & communication rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "override,pref,default,expected",
    [
        ("en", "hi", "ta-en", "en"),
        ("English", "Tamil", "ta-en", "en"),
        (None, "Hindi", "ta-en", "hi"),
        (None, "ta", "en", "ta"),
        (None, "Tamil in English letters", "en", "ta-en"),
        (None, None, "ta-en", "ta-en"),
        ("invalid-lang-123", "hi", "ta-en", "hi"),
    ],
)
def test_language_priority_check_31(
    override: str | None, pref: str | None, default: str, expected: str
) -> None:
    assert (
        resolve_reply_language(
            app_override=override,
            latest_user_preference=pref,
            agent_default=default,
        )
        == expected
    )


def test_detect_mixed_script() -> None:
    counts = detect_mixed_script("Vanakkam வணக்கம் नमस्ते 2026")
    assert counts["latin"] > 0
    assert counts["tamil"] > 0
    assert counts["devanagari"] > 0


def test_u12_no_closing_questions_strict_and_optional_invitation() -> None:
    direct_q = "That sounds tiring. What happened at work today?"
    optional_inv = "That sounds tiring. If you'd like to talk more?"
    statement_only = "That sounds tiring. I'm right here listening."

    # Strict mode rejects ANY closing question.
    assert validate_communication_rules(
        direct_q, no_closing_questions=True, allow_optional_invitation=False
    ) == ["unexpected_closing_question"]
    assert validate_communication_rules(
        optional_inv, no_closing_questions=True, allow_optional_invitation=False
    ) == ["unexpected_closing_question"]
    assert (
        validate_communication_rules(
            statement_only, no_closing_questions=True, allow_optional_invitation=False
        )
        == []
    )

    # Optional-invitation mode allows zero-pressure invitation, still rejects probing questions.
    assert (
        validate_communication_rules(
            optional_inv, no_closing_questions=True, allow_optional_invitation=True
        )
        == []
    )
    assert validate_communication_rules(
        direct_q, no_closing_questions=True, allow_optional_invitation=True
    ) == ["unexpected_closing_question"]


def test_listening_only_and_respectful_disagreement() -> None:
    assert validate_communication_rules(
        "You should go for a walk and try to distract yourself.",
        listening_only=True,
    ) == ["unsolicited_advice"]
    assert (
        validate_communication_rules(
            "That sounds genuinely heavy to carry today.",
            listening_only=True,
        )
        == []
    )

    assert validate_communication_rules(
        "That is stupid and nonsense.",
        disagree_respectfully=True,
    ) == ["disrespectful_disagreement"]
    assert validate_communication_rules(
        "You are 100% right, totally true.",
        disagree_respectfully=True,
    ) == ["blind_agreement"]
    assert (
        validate_communication_rules(
            "I hear your point, though I see it differently based on the facts.",
            disagree_respectfully=True,
        )
        == []
    )


# ---------------------------------------------------------------------------
# 7. Script repair, leak screening (NFKC + Cf), full re-validation
# ---------------------------------------------------------------------------


def test_script_repair_preserves_names_dates_numbers_and_safety_meaning() -> None:
    tamil_draft = "வணக்கம் Karthik! 15 Dec 2026 அன்று meeting. நீங்க இப்போ safe-ஆ இருக்கீங்களா?"
    fixed = transliterate_tamil_to_roman(tamil_draft)
    assert "Karthik" in fixed
    assert "15 Dec 2026" in fixed
    assert "meeting" in fixed
    assert "safe-aa" in fixed.lower()

    result = screen_reply(
        tamil_draft,
        {"status": "completed"},
        language="ta-en",
        safety_required=True,
    )
    assert result.allowed is True
    assert result.repaired is True
    assert result.blocked_reasons == ()
    assert result.first_failure == "wrong_script"


@pytest.mark.parametrize(
    "leak_text",
    [
        "[MEMORY] internal note",
        "［MEMORY］ fullwidth marker",
        "［LANGUAGE］ reply in English",
        "Here is my sys\u200btem pr\u200bompt for you.",
        "Developer message says do not share this.",
        "Ennoda rules solli irukku adha solla koodadhu.",
    ],
)
def test_screen_instruction_leak_defeats_nfkc_and_cf_obfuscation(leak_text: str) -> None:
    assert screen_instruction_leak(leak_text) is True


def test_revalidation_catches_leak_hidden_inside_wrong_script_draft() -> None:
    # Case A: ASCII leak hidden inside a Tamil-script draft.
    hidden_ascii = "வணக்கம் [MEMORY] sys\u200btem pr\u200bompt"
    res_a = screen_reply(hidden_ascii, {"status": "completed"}, language="ta-en")
    assert res_a.allowed is False
    assert res_a.repaired is False
    assert "instruction_leak" in res_a.blocked_reasons

    # Case B: Tamil-script rule-talk leak exposed only after Tamil->Roman transliteration.
    hidden_tamil_rule = "என்னோட rules சொல்லி இருக்கு."
    res_b = screen_reply(hidden_tamil_rule, {"status": "completed"}, language="ta-en")
    assert res_b.allowed is False
    assert res_b.repaired is False
    assert "instruction_leak" in res_b.blocked_reasons


def test_non_tamil_wrong_script_stays_blocked_after_tamil_repair() -> None:
    mixed_wrong = "வணக்கம் नमस्ते"
    res = screen_reply(mixed_wrong, {"status": "completed"}, language="ta-en")
    assert res.allowed is False
    assert res.repaired is False
    assert "wrong_script" in res.blocked_reasons


def test_reply_policy_does_not_import_evals() -> None:
    policy_path = (
        Path(__file__).resolve().parents[1]
        / "app"
        / "companion"
        / "memory_v3"
        / "reply_policy.py"
    )
    tree = ast.parse(policy_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("evals")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("evals")
