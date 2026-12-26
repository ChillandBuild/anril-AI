"""The failures the architect reproduced, plus their controls. Written before the fixes."""

import json

import pytest

from app.companion.memory_v3 import evidence
from tests.unified_memory_fakes import claim, message, scope

TAMIL = (
    "ஆனா நான் பிளைன் ஜார் கேட்டதுக்கு முக்கிய காரணம், அந்தப் பெரிய பிராண்டிங் லேபிள் "
    "எல்லாம் என் ஷெல்ஃப்ல ரொம்ப குழப்பமா தெரியுது, பாக்குறதுக்கே நீட்டா இருக்கணும்னு தான்."
)
CAUSE = TAMIL.split("காரணம், ")[1]


def _v3(text, reason):
    item = {"fact": text, "status": "confirmed", "source_message_ids": ["m1"], "reason": reason,
            "reason_evidence_ids": ["m1"], "supersedes": [], "conflicts_with": []}
    turns = [{"id": "m1", "role": "user", "content": text, "ts": "2026-12-22T10:00:00+05:30"}]
    return evidence.validate(json.dumps({"memory": [item]}, ensure_ascii=False), turns, [])[0]


POSITIVE = [
    ("I changed my job because the commute was too long.", "the commute was too long"),
    ("நான் வீடு மாறியதற்கு காரணம் வாடகை அதிகம்.", "வாடகை அதிகம்"),
    ("Rent romba adhigama irundhuchu, athanala shift pannen.", "Rent romba adhigama irundhuchu"),
    (TAMIL, CAUSE),
    ("The reason I changed jobs was the long commute.", "the long commute"),
]
NEGATIVE = [
    ("I moved to Chennai. It was raining that day.", "It was raining that day"),
    ("Maybe I changed jobs because of the commute.", "the commute"),
    ("நான் ஏன் மாறினேன் என்று எனக்குத் தெரியவில்லை.", "எனக்குத் தெரியவில்லை"),
    ("I did not leave because of my manager.", "my manager"),
]


@pytest.mark.parametrize(("text", "reason"), POSITIVE)
def test_explicit_cause_survives_v3(text, reason):
    assert (_v3(text, reason)["reason"] or "").rstrip(".") == reason.rstrip(".")


@pytest.mark.parametrize(("text", "reason"), NEGATIVE)
def test_no_cause_in_v3(text, reason):
    assert _v3(text, reason)["reason"] is None
