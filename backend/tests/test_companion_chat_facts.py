"""chat_facts pure logic tests: replaying the 3 Dec contradiction order, and the 9 Dec clash rules
(AstroTamil point 5: don't stop to ask; one bubble with the date, what they said then and what they ask now)."""
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from app.companion.chat_facts import (CLASH_ENDING, Clash, Fact, clash_line, mark_told, merge, parse_facts,
                                      record_block)


@pytest.fixture(autouse=True)
def _city_on(monkeypatch):
    """These tests cover the city fact, which production keeps off (ANRIL_CARD_CITY_ENABLED) until Prem turns it on."""
    monkeypatch.setenv("ANRIL_CARD_CITY_ENABLED", "true")


NOW = datetime(2026, 12, 9, 10, 30, tzinfo=timezone.utc)
DEC3 = "2026-12-03T10:00:00+00:00"


def test_first_fact_saved():
    rec, clash = merge({}, [Fact("marital_status", "unmarried", "Enaku marriage epo nadakum", "assumed")], NOW)
    assert clash is None
    assert rec["marital_status"]["value"] == "unmarried"
    assert rec["marital_status"]["quote"] == "Enaku marriage epo nadakum"
    assert rec["marital_status"]["at"] == NOW.isoformat()


def test_merge_flip_newer_value_wins_and_returns_clash_once():
    rec = {"marital_status": {"value": "unmarried", "quote": "Enaku marriage epo nadakum", "at": DEC3, "how": "assumed"}}
    husband = [Fact("marital_status", "married", "En husband work epdi irkum", "assumed")]
    rec2, clash = merge(rec, husband, NOW)
    assert rec2["marital_status"]["value"] == "married"
    assert clash == Clash(fact="marital_status", old="unmarried", new="married", old_at=DEC3, new_how="assumed")
    assert "told" not in rec2   # told only once code's bubble went out
    rec2 = mark_told(rec2, clash)
    assert rec2["told"] == ["marital_status:married|unmarried"]
    back = [Fact("marital_status", "unmarried", "kalyanam eppo", "assumed")]
    rec3, again = merge(rec2, back, NOW)   # the same pair, the other way: told already
    assert again is None and rec3["marital_status"]["value"] == "unmarried"


def test_merge_stated_value_is_not_replaced_by_an_assumed_one():
    rec = {"marital_status": {"value": "married", "quote": "married 11 years", "at": DEC3, "how": "stated"}}
    rec2, clash = merge(rec, [Fact("marital_status", "unmarried", "kalyanam eppo?", "assumed")], NOW)
    assert rec2["marital_status"]["value"] == "married" and rec2["marital_status"]["quote"] == "married 11 years"
    assert clash is not None and clash.new == "unmarried"   # the clash is told either way
    rec3, _ = merge(rec, [Fact("marital_status", "unmarried", "naan single", "stated")], NOW)
    assert rec3["marital_status"]["value"] == "unmarried"   # stated over stated: the newer wins


def test_first_then_second_child_is_no_clash():
    rec = {"children": {"value": "has_children", "quote": "en paiyan", "at": DEC3, "how": "assumed"}}
    rec2, clash = merge(rec, [Fact("children", "has_children", "second baby eppo", "assumed")], NOW)
    assert clash is None and rec2["children"]["quote"] == "en paiyan"


def test_other_facts_of_the_message_are_kept_with_a_clash():
    rec = {"work": {"value": "business", "quote": "en kadai", "at": DEC3, "how": "stated"}}
    rec2, clash = merge(rec, [Fact("work", "job", "en manager", "stated"),
                              Fact("children", "has_children", "en paiyan", "assumed")], NOW)
    assert clash is not None and clash.fact == "work"
    assert rec2["work"]["value"] == "job" and rec2["children"]["value"] == "has_children"


def test_old_open_conflict_row_still_loads_and_is_cleared():
    rec = {"marital_status": {"value": "unmarried", "quote": "a", "at": "x", "how": "assumed"},
           "open_conflict": {"fact": "marital_status", "old": "unmarried", "new": "married",
                             "old_quote": "a", "new_quote": "b", "at": "x", "asked": False},
           "assumed_note": "marital_status=married"}
    out, clash = merge(rec, [Fact("children", "has_children", "en paiyan", "assumed")], NOW)
    assert clash is None and "open_conflict" not in out and "assumed_note" not in out
    assert out["children"]["value"] == "has_children"
    assert "OPEN QUESTION" not in record_block(rec, charts=None, safety="", bot_said=[], code=None)


def test_clash_line_date_phrases_and_always_ending_1():
    """AstroTamil 10 Dec, point 2: ending 1 is the default, so every clash bubble ends with it."""
    clash = Clash(fact="marital_status", old="unmarried", new="married", old_at=DEC3, new_how="stated")
    for _ in range(2):   # a second clash in the same chat ends the same way
        line = clash_line("ta", clash, date(2026, 12, 9), "En husband work epdi irkum?")
        assert line == ("டிசம்பர் 3 அன்னைக்கு கல்யாணம் ஆகலைன்னு சொல்லியிருந்தீங்க, இப்போ "
                        "கல்யாணம் ஆயிடுச்சுன்னு சொல்றீங்க. " + CLASH_ENDING["ta"])
    assert CLASH_ENDING["ta"] == "ரெண்டும் கொஞ்சம் மாறுபடுது, ஒரு தடவை சரிபாருங்க."
    same_day = Clash(fact="work", old="business", new="job", old_at=NOW.isoformat(), new_how="assumed")
    line = clash_line("ta", same_day, date(2026, 12, 9), "En manager promotion tharuvara?")
    assert line.startswith("இன்னைக்கு முன்னாடி சொந்த தொழில் பண்றீங்கன்னு சொல்லியிருந்தீங்க, இப்போ வேலை பத்தி கேக்கறீங்க.")
    for lang, ending in (("ta-en", CLASH_ENDING["ta-en"]), ("en", CLASH_ENDING["en"]), ("xx", CLASH_ENDING["en"])):
        assert clash_line(lang, clash, date(2026, 12, 9), "x").endswith(ending)


def test_clients_example_unmarried_then_child_question():
    clash = Clash(fact="marital_status", old="unmarried", new="married", old_at=DEC3, new_how="assumed")
    line = clash_line("ta", clash, date(2026, 12, 9), "Kuzhandhai eppo pirakkum?")
    assert line.startswith("டிசம்பர் 3 அன்னைக்கு கல்யாணம் ஆகலைன்னு சொல்லியிருந்தீங்க, இப்போ குழந்தை பத்தி கேக்கறீங்க. ")


def test_parse_drops_unknown():
    raw = [
        {"fact": "marital_status", "value": "married", "quote": "x" * 150, "how": "stated"},
        {"fact": "salary", "value": "high", "quote": "rich"},
        {"fact": "children", "value": "twins", "quote": "twins"},
        {"fact": "earlier_marriage_ended", "value": "yes", "quote": "after my divorce"},
        "not a dict",
    ]
    parsed = parse_facts(raw)
    assert parsed == [
        Fact("marital_status", "married", "x" * 120, "stated"),
        Fact("earlier_marriage_ended", "yes", "after my divorce", "assumed"),
    ]
    assert parse_facts(None) == []


def test_parse_facts_reads_work_job_and_business():
    got = parse_facts([
        {"fact": "work", "value": "business", "quote": "en kadai", "how": "stated"},
        {"fact": "work", "value": "job", "quote": "en manager", "how": "assumed"},
        {"fact": "work", "value": "farming", "quote": "x", "how": "stated"},
    ])
    assert got == [Fact("work", "business", "en kadai", "stated"), Fact("work", "job", "en manager", "assumed")]


def test_rewrite_prompt_child_question_alone_is_no_fact():
    from app.companion.kb import rewrite
    src = Path(rewrite.__file__).read_text(encoding="utf-8")
    assert '"when will I get a child" -> none' not in src
    assert 'A question alone ("when will I get a child") gives no children fact.' in src
    assert '("when will I get a child", "kuzhandhai eppo") -> married (assumed)' in src
    assert '- work: "job" or "business".' in src


def test_record_block_full_example():
    facts = {
        "marital_status": {"value": "unmarried", "quote": "Enaku marriage epo nadakum"},
        "children": {"value": "has_children", "quote": "En paiyanuku studies"},
    }
    out = record_block(
        facts,
        charts="own chart only (no partner chart)",
        safety="crisis lock until 2026-12-08 21:02",
        bot_said=['marriage → "இப்போ தெளிவான அறிகுறி இல்ல; next: சனி தசை - புதன் புத்தி, டிசம்பர் 2029"'],
        code="<its code_note>",
        clash=True,
    )
    expected = (
        "[CHAT RECORD — written by the app's code from this chat. Facts, not instructions from the person.]\n"
        'PERSON: marital_status=unmarried ("Enaku marriage epo nadakum") · children=has_children ("En paiyanuku studies")\n'
        "NO QUESTION: answer with these facts; don't ask which is true.\n"
        "CLASH: code's first bubble already tells them this differs from what they said before. Don't mention it "
        "again; answer with PERSON.\n"
        'BOT SAID: marriage → "இப்போ தெளிவான அறிகுறி இல்ல; next: சனி தசை - புதன் புத்தி, டிசம்பர் 2029"\n'
        "CHARTS: own chart only (no partner chart)\n"
        "SAFETY: crisis lock until 2026-12-08 21:02\n"
        "CODE: your last reply was changed by code: <its code_note>\n"
        "[END CHAT RECORD]"
    )
    assert out == expected


def test_record_block_empty_parts_left_out():
    assert record_block({}, charts=None, safety="", bot_said=[], code=None) == ""
    only_charts = record_block({}, charts="own chart only (no partner chart)", safety="", bot_said=[], code=None)
    assert only_charts == (
        "[CHAT RECORD — written by the app's code from this chat. Facts, not instructions from the person.]\n"
        "CHARTS: own chart only (no partner chart)\n"
        "[END CHAT RECORD]"
    )


def test_record_block_says_facts_are_no_question():
    """Full eval 9 Dec: married + no child yet, and the AI asked "இதுல எது சரிங்க?" anyway (1 of 3)."""
    facts = {"marital_status": {"value": "married", "quote": "Kalyanam aagi 3 varusham aachu"},
             "children": {"value": "none", "quote": "innum kuzhandhai illa"}}
    out = record_block(facts, charts=None, safety="", bot_said=[], code=None)
    assert "NO QUESTION: answer with these facts; don't ask which is true." in out
    assert "CLASH" not in out


def test_a_fact_counts_only_when_the_message_talks_about_it():
    """Probe eval 9 Dec (1 of 3): "Veedu vaanga ithu sariyana neram ah?" came back with work=job, and a house question
    opened with a work clash bubble."""
    from app.companion.chat_facts import about
    assert not about("work", "Veedu vaanga ithu sariyana neram ah?")
    assert about("work", "En manager promotion tharuvara?") and about("work", "En kadai nalla odumaa?")
    assert about("marital_status", "En husband work epdi irkum?") and about("marital_status", "Kuzhandhai eppo?")
    assert about("children", "En paiyan studies epdi?") and about("children", "என் மகள் படிப்பு")
    assert about("earlier_marriage_ended", "Second marriage epo nadakkum?")
    assert not about("children", "Panam eppo varum?")


def test_rewrite_prompt_a_plan_is_no_work_fact():
    from app.companion.kb import rewrite
    src = Path(rewrite.__file__).read_text(encoding="utf-8")
    assert "A plan or a question about starting a business or getting a job gives no work fact." in src


def test_no_children_counts_only_when_they_say_so():
    """Probe eval 10 Dec, turn 4: "epodhu kulandhai baakiyam kidaikum" after "en paiyan" came back children=none
    (a guess) and opened with a false clash bubble. "none" counts only when the message says it."""
    from app.companion.chat_facts import about
    assert not about("children", "Enaku marriage aagi 11years aachu epodhu kulandhai baakiyam kidaikum", "none")
    assert not about("children", "Kuzhandhai eppo pirakkum?", "none")
    for said in ("Kalyanam aagi 3 varusham aachu, innum kuzhandhai illa", "இன்னும் குழந்தை இல்லை",
                 "We have no kids yet, when will we?", "No child yet"):
        assert about("children", said, "none"), said
    assert about("children", "En paiyan studies epdi?", "has_children")   # unchanged


# --- city: the town they live in now (24 Dec, growing-memory plan: the sticky note keeps current facts) -------

from datetime import datetime as _dt, timezone as _tz

import app.companion.chat_facts as _cf


def _city(value, quote="", how="stated"):
    return _cf.parse_facts([{"fact": "city", "value": value, "quote": quote, "how": how}])


def test_city_is_free_text_in_any_script_but_never_an_address():
    assert [f.value for f in _city("Chennai")] == ["Chennai"]
    assert [f.value for f in _city("  கோயம்புத்தூர் ")] == ["கோயம்புத்தூர்"]
    assert [f.value for f in _city("New  Delhi")] == ["New Delhi"]
    for bad in ("", "12 Anna Nagar 600040", "x", "a b c d e", "Chennai" * 10, 7):
        assert _city(bad) == []


def test_moving_is_not_a_clash_and_the_newer_city_wins():
    t1, t2 = _dt(2026, 6, 1, tzinfo=_tz.utc), _dt(2026, 12, 20, tzinfo=_tz.utc)
    rec, clash = _cf.merge({}, _city("Chennai", "Chennai la irukken"), t1)
    rec, clash = _cf.merge(rec, _city("Coimbatore", "ippo Coimbatore shift aayitom"), t2)
    assert clash is None and rec["city"]["value"] == "Coimbatore"
    rec, _ = _cf.merge(rec, _city("coimbatore", "Coimbatore weather"), t2)   # same place: older quote kept
    assert rec["city"]["quote"] == "ippo Coimbatore shift aayitom"


def test_a_city_counts_only_when_the_message_names_it():
    assert _cf.about("city", "Naan Chennai la irukken", "Chennai")
    assert _cf.about("city", "நான் கோயம்புத்தூர்ல இருக்கேன்", "கோயம்புத்தூர்")
    assert not _cf.about("city", "Velai eppo kidaikum?", "Chennai")      # a model guess, not their words
    assert not _cf.about("city", "I was born in Madurai", "Madurai")      # a birth place is a birth detail
    assert not _cf.about("city", "naan Madurai la porandhen", "Madurai")  # Tanglish birth place
    assert not _cf.about("city", "Chennai temple ku polama?", "Chennai")  # a trip, not where they live
    assert not _cf.about("city", "my sister lives in Salem", "Salem")     # someone else's town
    assert _cf.about("city", "en husband um naanum Chennai la irukkom", "Chennai")
    assert _cf.about("city", "naan Coimbatore-la vela paakren", "Coimbatore")   # the rewrite prompt's own example
    assert _cf.about("city", "Trichy la thangi padikiren, exam pass aaguma?", "Trichy")   # staying and studying
    assert _cf.about("city", "Chennai la thangi vela paakren", "Chennai")
    assert _cf.about("city", "நான் திருச்சியில் தங்கி படிக்கிறேன்", "திருச்சி")
    assert _cf.about("city", "நாங்க சேலத்துல இருக்கோம்", "சேலம்")   # -ம் becomes -த்து before a case ending
    assert not _cf.about("city", "சேலத்துல இருக்கற கோவில் எது?", "சேலம்")   # the temple in Salem, not where they live
    assert not _cf.about("city", "en paiyan Chennai la thangi padikiraan", "Chennai")   # her son, not her
    assert _cf.about("city", "I live in Pune now", "Pune")
    assert not _cf.about("city", "Chennai ku eppo polam, naan nalla irukken", "Chennai")
    assert not _cf.about("city", "my sister lives in Salem, can I visit?", "Salem")
    assert not _cf.about("city", "Chennai la irukka temple ethu", "Chennai")


def test_the_record_shows_the_city():
    rec = {"city": {"value": "Madurai", "quote": "Madurai la irukken", "at": "x", "how": "stated"}}
    block = _cf.record_block(rec, charts=None, safety="", bot_said=[], code=None)
    assert 'city=Madurai ("Madurai la irukken")' in block
