"""Production with the 24 Dec reply changes switched off (the default) behaves like origin/main 40c4f3f4.

ANRIL_REPLY_CLOCK_ENABLED off: a card character's prompt carries main's one-line [TODAY] block, not the
minute-by-minute clock (that block sits before the whole main resource). Mem0 / Release B characters keep
the clock either way. ANRIL_CARD_CITY_ENABLED off: the rewrite prompt is main's, byte for byte, and a city
is neither read from the model nor shown in CHAT RECORD (city entries already saved are left alone).
"""
import hashlib
from datetime import date, datetime, timezone

import pytest

from app.companion import chat_facts, engine, prompt
from app.companion.kb import rewrite

# sha256 of REWRITE_PROMPT on origin/main 40c4f3f4 (3,899 characters).
MAIN_REWRITE_SHA = "1d44e1b332025359e9e00ea711e5ded4ed2feb400b4599423a3461d77b81b8e1"
NOW = datetime(2026, 12, 26, 9, 5, tzinfo=timezone.utc)
TODAY = date(2026, 12, 26)
SAVED = {"marital_status": {"value": "married", "quote": "my husband", "at": "2026-12-20T10:00:00+00:00",
                            "how": "stated"},
         "city": {"value": "Theni", "quote": "Naan Theni la irukken", "at": "2026-12-24T10:00:00+00:00",
                  "how": "stated"}}
CITY_ITEM = {"fact": "city", "value": "Theni", "quote": "Naan Theni la irukken", "how": "stated",
             "who": "self", "when": "now", "town": "Theni"}


@pytest.fixture
def switches_off(monkeypatch):
    monkeypatch.delenv("ANRIL_REPLY_CLOCK_ENABLED", raising=False)
    monkeypatch.delenv("ANRIL_CARD_CITY_ENABLED", raising=False)


@pytest.fixture
def switches_on(monkeypatch):
    monkeypatch.setenv("ANRIL_REPLY_CLOCK_ENABLED", "true")
    monkeypatch.setenv("ANRIL_CARD_CITY_ENABLED", "true")


def _system(messages):
    return messages[0]["content"]


def test_rewrite_prompt_is_mains_when_off(switches_off):
    text = _system(rewrite.build_rewrite_messages("Naan Theni la irukken", []))
    assert hashlib.sha256(text.encode()).hexdigest() == MAIN_REWRITE_SHA


def test_rewrite_prompt_asks_for_city_when_on(switches_on):
    text = _system(rewrite.build_rewrite_messages("Naan Theni la irukken", []))
    assert "only these five:" in text and "- city:" in text


def test_city_is_not_read_or_shown_when_off(switches_off):
    assert [f.name for f in chat_facts.parse_facts([CITY_ITEM])] == []
    block = chat_facts.record_block(SAVED, charts=None, safety="", bot_said=[], code=None, clash=False)
    assert "married" in block and "Theni" not in block


def test_city_is_read_and_shown_when_on(switches_on):
    assert [f.name for f in chat_facts.parse_facts([CITY_ITEM])] == ["city"]
    block = chat_facts.record_block(SAVED, charts=None, safety="", bot_said=[], code=None, clash=False)
    assert "Theni" in block


def test_card_character_gets_mains_date_line_when_off(switches_off):
    assert engine._clock_block(NOW, "Asia/Kolkata", TODAY, new_memory=False) == prompt.today_block(TODAY)


def test_card_character_gets_the_clock_when_on(switches_on):
    block = engine._clock_block(NOW, "Asia/Kolkata", TODAY, new_memory=False)
    assert "Local time is" in block


def test_new_memory_character_keeps_the_clock_when_off(switches_off):
    assert "Local time is" in engine._clock_block(NOW, "Asia/Kolkata", TODAY, new_memory=True)


def test_a_stateless_reply_keeps_the_live_clock_only_for_new_memory(switches_off):
    """The "Without memory" reply has no conversation to bind, so the character's memory_engine decides: a Mem0
    character keeps its live clock even with ANRIL_REPLY_CLOCK_ENABLED off; a card character gets main's line."""
    assert engine._new_memory_engine({"memory_engine": "mem0_oss"}) is True
    assert engine._new_memory_engine({"memory_engine": "card"}) is False
    assert engine._new_memory_engine({}) is False
