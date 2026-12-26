"""Tamil certainty markers must match words that hedge, not substrings of ordinary words."""

import json

import pytest

from app.companion.memory_v3.evidence import validate


def only(text, reason=None):
    turns = [{"id": "now", "role": "user", "content": text, "ts": "2025-02-01T10:00:00Z"}]
    item = {"fact": text, "status": "confirmed", "source_message_ids": ["now"],
            "reason": reason, "reason_evidence_ids": ["now"] if reason else []}
    (record,) = validate(json.dumps({"memory": [item]}), turns, [])
    return record


@pytest.mark.parametrize("text,reason", [
    ("எல்லாம் விலை அதிகம் அதனால் நான் கடை மாறினேன்", "எல்லாம் விலை அதிகம்"),
    ("பஸ் தாமதம் என்று தெரியுது அதனால் நான் நடந்தேன்", "பஸ் தாமதம் என்று தெரியுது"),
    ("நான் ஜிம் நிறுத்தினேன் ஏனெனில் நேரமெல்லாம் வேலையில் போகிறது", "நேரமெல்லாம் வேலையில் போகிறது"),
    ("பஸ் வரவில்லை, அதனால் நான் நடந்தேன்", None),
    ("நான் நடந்தேன் ஏன்னா பஸ் வரல", "பஸ் வரல"),
    ("வீட்டில் சத்தம் அதிகம், அதனால் நான் நூலகம் போனேன்", "வீட்டில் சத்தம் அதிகம்"),
])
def test_ordinary_words_do_not_hide_a_stated_reason(text, reason):
    record = only(text, reason)
    assert record["status"] == "confirmed"
    assert record["reason"] == reason


@pytest.mark.parametrize("text", [
    "காரணம் தெரியவில்லை",
    "ஏன் என்று எனக்குத் தெரியாது",
    "எதுக்குன்னு தெரியல",
    "நாளைக்கு அவன் வரலாம்",
    "அடுத்த மாதம் ஊருக்குப் போகலாம்னு இருக்கேன்",
    "அவருக்கு உடம்பு சரியில்லை போல தெரியுது",
    "ஒருவேளை நான் மாறுவேன்",
])
def test_real_hedges_stay_uncertain(text):
    assert only(text)["status"] == "uncertain"


@pytest.mark.parametrize("text,reason", [
    ("மழை பெய்தது அதனால் நான் போகலாம்னு விட்டேன்", "மழை பெய்தது"),
    ("நான் விட்டேன் ஏனெனில் காரணம் தெரியவில்லை", "காரணம் தெரியவில்லை"),
])
def test_hedged_explanations_keep_an_unknown_reason(text, reason):
    assert only(text, reason)["reason"] is None
