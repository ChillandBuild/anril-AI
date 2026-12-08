"""Tests for app.companion.packs.reply_flags: the astrologer-card flag and the reply topic."""
import pytest

from app.companion.packs.reply_flags import astrologer_card, reply_topic


def test_card_true_for_handoff_tag():
    assert astrologer_card("anything", "handoff") is True
    assert astrologer_card(None, "handoff") is True


def test_card_true_for_custom_handoff_button_tag():
    assert astrologer_card("Kalyanam eppo?", "talk_btn", "talk_btn") is True
    assert astrologer_card("Kalyanam eppo?", "other", "talk_btn") is False


@pytest.mark.parametrize("question", [
    "real astrologer kitta pesanum",
    "I want a human astrologer",
    "Can I talk to an astrologer?",
    "astrologer kitta pesanum",
    "astrologer-a pakkanum",
    "ஜோதிடர்கிட்ட பேசணும்",
    "நேரடியா ஜோதிடர் கிட்ட கேக்கணும்",
])
def test_card_true_for_human_astrologer_asks(question):
    assert astrologer_card(question, None) is True


@pytest.mark.parametrize("question", [
    "ஒரு பூஜை பண்ணணும்", "Pooja book pannanum", "puja venum", "homam seyyanum", "ஹோமம் பண்ணலாமா",
])
def test_card_true_for_pooja_booking(question):
    assert astrologer_card(question, None) is True


@pytest.mark.parametrize("question", ["இது ரகசிய கேள்வி", "ragasiya question", "rahasiyama kekkanum", "secret question"])
def test_card_true_for_secret_question(question):
    assert astrologer_card(question, None) is True


@pytest.mark.parametrize("question,tag", [
    ("Hi", "greeting"), ("Hi", None), ("Ok", None), ("நன்றி", None), ("Thanks", "thanks"),
    ("Kalyanam eppo?", None), ("அரசு வேலை வாய்ப்பு உண்டா?", None), ("Salary hike kudupangala", None),
    (None, None), ("", None),
])
def test_card_false_for_normal_questions(question, tag):
    assert astrologer_card(question, tag) is False


def test_greeting_tag_is_false_even_with_card_words():
    assert astrologer_card("pooja venum", "greeting") is False
    assert astrologer_card("hi", "greeting", "greeting") is True  # the hand-off tag still wins


@pytest.mark.parametrize("question", [
    "இந்த வரன் பொருத்தமா?", "jathaga porutham paarunga", "are we compatible for marriage",
    "porutham paarkanum", "ஜாதக பொருத்தம் பாருங்க",
])
def test_topic_marriage_matching(question):
    assert reply_topic(question) == "marriage_matching"


@pytest.mark.parametrize("question", ["Kalyanam eppo?", "En kuzhandhai future epdi irukum?"])
def test_topic_not_matching_for_plain_questions(question):
    assert reply_topic(question) != "marriage_matching"
    assert reply_topic(question) is not None


def test_topic_falls_back_to_first_alphabetical_topic():
    assert reply_topic("Kalyanam eppo?") == "marriage"
    assert reply_topic("En kuzhandhai future epdi irukum?") == "children"
    assert reply_topic("En husband velai epdi irkum") == "job"  # job < marriage


def test_topic_none_when_no_topic():
    assert reply_topic("Hi") is None
    assert reply_topic(None) is None
    assert reply_topic("") is None


def test_pooja_as_a_name_is_not_a_pooja_ask():
    assert astrologer_card("En ponnu Pooja ku kalyanam eppo?", None) is False
    assert astrologer_card("pooja pannanum, enna seiyalam?", None) is True
    assert astrologer_card("Can I book a puja for this?", None) is True
