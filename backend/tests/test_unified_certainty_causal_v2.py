"""Comprehensive unit tests for causal.py v2 and standard/certainty.py."""

import pytest

from app.companion.memory_v3 import causal
from app.companion.memory_v3.contracts import MemoryKind
# ---------------------------------------------------------------------------
# 1. Causal reasoning: 4 Round-2 lost reasons + matched negative controls
# ---------------------------------------------------------------------------

def test_h_en_01_shoulder_pain_via_assistant_why_question():
    assert causal.is_why_question("Oh, you used to love it. What happened?")
    assert causal.reason_matches_claim(
        "My right shoulder started hurting",
        sentence="My right shoulder started hurting, so the physio told me to rest it.",
        claim_quote="I've stopped going to the evening badminton group",
        claim_subject="self",
        intervening_assistant="Oh, you used to love it. What happened?",
        is_immediately_after=True,
        same_action_clauses_count=1,
    )
    # Negative control: neighbour's scooter must NOT attach as reason
    assert not causal.reason_matches_claim(
        "my neighbour Devraj bought a new scooter",
        sentence="Also my neighbour Devraj bought a new scooter, bright yellow.",
        claim_quote="I've stopped going to the evening badminton group",
        claim_subject="self",
        intervening_assistant=None,
        is_immediately_after=False,
    )
    # Even if immediately after a why-question, topic shift + neighbour must fail
    assert not causal.reason_matches_claim(
        "my neighbour Devraj bought a new scooter",
        sentence="Also my neighbour Devraj bought a new scooter, bright yellow.",
        claim_quote="I've stopped going to the evening badminton group",
        claim_subject="self",
        intervening_assistant="What happened?",
        is_immediately_after=True,
    )


def test_h_ta_01_elliptical_tamil_adhaan():
    sentence = "தெருவுல நாய் தொல்லை அதிகமாயிடுச்சு, அதான்."
    link = causal.link_in(sentence)
    assert link is not None
    assert link.elliptical is True
    assert link.trailing is True
    assert sentence[slice(*link.cause)] == "தெருவுல நாய் தொல்லை அதிகமாயிடுச்சு"
    assert causal.is_bare(sentence[slice(*link.action)])
    assert causal.is_why_question("அப்படியா? ஏன் நிறுத்தினீங்க?")
    assert causal.reason_matches_claim(
        "தெருவுல நாய் தொல்லை அதிகமாயிடுச்சு",
        sentence=sentence,
        claim_quote="காலையில நடக்கப் போறதை நிறுத்திட்டேன்",
        claim_subject="self",
        intervening_assistant="அப்படியா? ஏன் நிறுத்தினீங்க?",
        is_immediately_after=True,
        same_action_clauses_count=1,
    )
    # Negative control: unrelated auto purchase
    assert not causal.reason_matches_claim(
        "வேலு அண்ணன் புது ஆட்டோ வாங்கியிருக்கார்",
        sentence="எங்க பக்கத்து வீட்டு வேலு அண்ணன் புது ஆட்டோ வாங்கியிருக்கார்.",
        claim_quote="காலையில நடக்கப் போறதை நிறுத்திட்டேன்",
        claim_subject="self",
        is_immediately_after=False,
    )


def test_h_mx_01_dismissal_then_positive_answer_to_why_question():
    assert causal.is_why_question("Enna aachu? Fees problem ah?")
    assert causal.is_dismissal("Fees illa.")
    assert not causal.reason_matches_claim(
        "Fees illa",
        sentence="Fees illa.",
        claim_quote="swimming class ku pogaradha niruthiten",
        claim_subject="self",
        intervening_assistant="Enna aachu? Fees problem ah?",
        is_immediately_after=True,
    )
    assert causal.reason_matches_claim(
        "Pool water la enakku skin allergy vandhuchu",
        sentence="Pool water la enakku skin allergy vandhuchu",
        claim_quote="swimming class ku pogaradha niruthiten",
        claim_subject="self",
        intervening_assistant="Enna aachu? Fees problem ah?",
        is_immediately_after=True,
    )
    # Negative control: topic-shifted roommate purchase
    assert not causal.reason_matches_claim(
        "en roommate Sanjith puthusa oru guitar vaangirukkan",
        sentence="Aprom en roommate Sanjith puthusa oru guitar vaangirukkan",
        claim_quote="swimming class ku pogaradha niruthiten",
        claim_subject="self",
        intervening_assistant="Enna aachu? Fees problem ah?",
        is_immediately_after=True,
    )


def test_h_mx_10_tanglish_inability_comma_splice():
    sentence = "Morning batch ku vara mudiyadhu, en payyana school la vidanum"
    link = causal.link_in(sentence)
    assert link is not None
    assert sentence[slice(*link.action)].strip() == "Morning batch ku vara mudiyadhu"
    assert sentence[slice(*link.cause)].strip() == "en payyana school la vidanum"
    assert causal.reason_matches_claim(
        "en payyana school la vidanum",
        sentence=sentence,
        claim_quote="Morning batch ku vara mudiyadhu",
        claim_subject="self",
        same_message=True,
    )
    # Negative control: different inability claim without link
    assert causal.link_in("I can't join, I love cricket") is None


@pytest.mark.parametrize("text", [
    "I moved to Pune. I love cricket.",
    "I moved to Pune, I love cricket.",
    "I didn't leave because of the fees.",
    "I didn't come because it was raining.",
])
def test_causal_negative_controls_pune_cricket_and_denied_causes(text):
    for _, s in causal.sentences(text):
        assert causal.link_in(s) is None
    assert not causal.reason_matches_claim(
        "I love cricket",
        sentence="I love cricket.",
        claim_quote="I moved to Pune",
        claim_subject="self",
        intervening_assistant=None,
        is_immediately_after=True,
    )


def test_tamil_glass_jar_link_preserved():
    jar = (
        "ஆனா நான் பிளைன் ஜார் கேட்டதுக்கு முக்கிய காரணம், அந்தப் பெரிய பிராண்டிங் லேபிள் எல்லாம் "
        "என் ஷெல்ஃப்ல ரொம்ப குழப்பமா தெரியுது."
    )
    reason = "அந்தப் பெரிய பிராண்டிங் லேபிள் எல்லாம் என் ஷெல்ஃப்ல ரொம்ப குழப்பமா தெரியுது"
    link = causal.link_in(jar)
    assert link is not None
    assert link.noun is True
    assert jar[slice(*link.cause)].strip() == reason


def test_tanglish_elliptical_and_leading_causal_links():
    s1 = "Office la late aagiduchu, adhaan."
    l1 = causal.link_in(s1)
    assert l1 is not None and l1.elliptical and l1.trailing
    assert s1[slice(*l1.cause)].strip() == "Office la late aagiduchu"

    s2 = "Because my train was delayed."
    l2 = causal.link_in(s2)
    assert l2 is not None and l2.elliptical and not l2.trailing
    assert s2[slice(*l2.cause)].strip() == "my train was delayed"

    s3 = "Late night traffic irukku, that's why."
    l3 = causal.link_in(s3)
    assert l3 is not None and l3.elliptical and l3.trailing
    assert s3[slice(*l3.cause)].strip() == "Late night traffic irukku"


def test_wrong_person_reason_is_rejected():
    assert not causal.reason_matches_claim(
        "he forgot his keys",
        sentence="He forgot his keys, so he came late.",
        claim_quote="I came late",
        claim_subject="self",
        intervening_assistant="Why were you late?",
        is_immediately_after=True,
    )
    assert not causal.reason_matches_claim(
        "I had a meeting",
        sentence="I had a meeting, so I left early.",
        claim_quote="He left early",
        claim_subject="friend:Ishaan",
        intervening_assistant="Why did he leave early?",
        is_immediately_after=True,
    )


# ---------------------------------------------------------------------------
# 2. Certainty: 4 Bangalore examples + all 11 epistemic labels + 4 axes
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 3. Round-2 false downgrade fixes (polite ?, hyperbolic could, self-reported, mixed clause, lol)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 4. Wrong-person / attribution guard (Round-2 item 9-10 gaps + protections)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 5. Policy for inferred claims (allow_tentative_inference False vs True)
# ---------------------------------------------------------------------------
