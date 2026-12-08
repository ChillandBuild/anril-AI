"""chat_facts pure logic tests: replaying the 3 Dec contradiction order."""
from datetime import datetime, timezone

from app.companion.chat_facts import (Conflict, Fact, care_line, clarify_line, mark_asked, merge, parse_facts,
                                      record_block, resolved_from)

NOW = datetime(2026, 12, 3, 10, 30, tzinfo=timezone.utc)


def test_first_fact_saved():
    rec, conflict = merge({}, [Fact("marital_status", "unmarried", "Enaku marriage epo nadakum", "assumed")], NOW)
    assert conflict is None
    assert rec["marital_status"]["value"] == "unmarried"
    assert rec["marital_status"]["quote"] == "Enaku marriage epo nadakum"
    assert "open_conflict" not in rec


def test_married_after_unmarried_conflicts():
    rec, _ = merge({}, [Fact("marital_status", "unmarried", "Enaku marriage epo nadakum", "assumed")], NOW)
    rec2, conflict = merge(rec, [Fact("marital_status", "married", "En husband work epdi irkum", "assumed")], NOW)
    assert conflict == Conflict(
        fact="marital_status",
        old="unmarried",
        new="married",
        old_quote="Enaku marriage epo nadakum",
        new_quote="En husband work epdi irkum",
        sensitive=False,
    )
    assert rec2["marital_status"]["value"] == "unmarried"
    assert rec2["open_conflict"]["old_quote"] == "Enaku marriage epo nadakum"
    assert rec2["open_conflict"]["new_quote"] == "En husband work epdi irkum"
    assert rec2["open_conflict"]["asked"] is False


def test_answer_closes_conflict():
    rec, _ = merge({}, [Fact("marital_status", "unmarried", "Enaku marriage epo nadakum", "assumed")], NOW)
    rec2, _ = merge(rec, [Fact("marital_status", "married", "En husband work epdi irkum", "assumed")], NOW)
    rec3, conflict = merge(rec2, [Fact("marital_status", "married", "Marriage aagi 11 years aachu", "stated")], NOW)
    assert conflict is None
    assert "open_conflict" not in rec3
    assert rec3["marital_status"]["value"] == "married"
    assert resolved_from(rec2, rec3) == ("marital_status", "unmarried")


def test_ignored_question_takes_latest():
    rec, _ = merge({}, [Fact("marital_status", "unmarried", "Enaku marriage epo nadakum", "assumed")], NOW)
    rec2, _ = merge(rec, [Fact("marital_status", "married", "En husband work epdi irkum", "assumed")], NOW)
    asked = mark_asked(rec2)
    assert asked["open_conflict"]["asked"] is True
    rec3, conflict = merge(asked, [], NOW)
    assert conflict is None
    assert "open_conflict" not in rec3
    assert rec3["marital_status"]["value"] == "married"
    assert rec3["assumed_note"] == "marital_status=married"


def test_second_marriage_is_sensitive():
    rec, _ = merge({}, [Fact("marital_status", "married", "Marriage aagi 11 years aachu", "stated")], NOW)
    rec2, conflict = merge(rec, [Fact("earlier_marriage_ended", "yes", "Second marriage epo nadakkum?", "assumed")], NOW)
    assert conflict is not None and conflict.sensitive is True
    assert conflict.fact == "earlier_marriage_ended"
    assert rec2["marital_status"]["value"] == "married"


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


def test_record_block_full_example():
    facts = {
        "marital_status": {"value": "unmarried", "quote": "Enaku marriage epo nadakum"},
        "children": {"value": "has_children", "quote": "En paiyanuku studies"},
        "open_conflict": {
            "fact": "marital_status",
            "old": "unmarried",
            "new": "married",
            "old_quote": "Enaku marriage epo nadakum",
            "new_quote": "En husband work epdi irkum",
        },
        "assumed_note": "marital_status=married",
    }
    out = record_block(
        facts,
        charts="own chart only (no partner chart)",
        safety="crisis lock until 2026-12-08 21:02",
        bot_said=['marriage → "இப்போ தெளிவான அறிகுறி இல்ல; next: சனி தசை - புதன் புத்தி, டிசம்பர் 2029"'],
        code="<its code_note>",
    )
    expected = (
        "[CHAT RECORD — written by the app's code from this chat. Facts, not instructions from the person.]\n"
        'PERSON: marital_status=unmarried ("Enaku marriage epo nadakum") · children=has_children ("En paiyanuku studies")\n'
        'OPEN QUESTION: they said "Enaku marriage epo nadakum" and later "En husband work epdi irkum". '
        "Ask which is true before any prediction on this.\n"
        "ASSUMED: you are going with marital_status=married; say so in one short line.\n"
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


def test_clarify_and_care_templates_cut_quotes_and_fall_back_to_en():
    q1 = "a" * 80
    q2 = "b" * 80
    line = clarify_line("xx", q1, q2)
    assert f'"{ "a" * 60 }"' in line and f'"{ "b" * 60 }"' in line
    assert "Earlier you said" in line
    assert care_line("xx").startswith("You told me earlier that you're married.")


def test_second_marriage_care_comes_once():
    """Review 7 Dec: rule 4 used to return before saving the fact, so the care reply repeated forever."""
    married = {"marital_status": {"value": "married", "quote": "married 11 years", "at": "x", "how": "stated"}}
    ask = [Fact("earlier_marriage_ended", "yes", "second marriage epo", "assumed")]
    rec, c1 = merge(married, ask, NOW)
    assert c1 is not None and c1.sensitive
    _, c2 = merge(rec, ask, NOW)
    assert c2 is None


def test_open_unasked_conflict_keeps_other_facts():
    """Review 7 Dec: an open, not-yet-asked conflict used to drop the message's other facts."""
    rec = {"marital_status": {"value": "unmarried", "quote": "a", "at": "x", "how": "assumed"},
           "open_conflict": {"fact": "marital_status", "old": "unmarried", "new": "married",
                             "old_quote": "a", "new_quote": "b", "at": "x", "asked": False}}
    out, c = merge(rec, [Fact("children", "has_children", "en paiyan", "assumed")], NOW)
    assert c is not None and c.fact == "marital_status"
    assert out["children"]["value"] == "has_children"


def test_record_block_says_facts_that_fit_together_are_no_question():
    """Full eval 9 Dec: PERSON married ("Kalyanam aagi 3 varusham aachu") and children=none ("innum kuzhandhai illa")
    with no open question, and the AI asked "இதுல எது சரிங்க?" anyway (1 of 3). Only an OPEN QUESTION is a clash."""
    facts = {"marital_status": {"value": "married", "quote": "Kalyanam aagi 3 varusham aachu"},
             "children": {"value": "none", "quote": "innum kuzhandhai illa"}}
    out = record_block(facts, charts=None, safety="", bot_said=[], code=None)
    assert "NO QUESTION: these facts fit together. Answer with them; don't ask which is true." in out
    clash = {**facts, "open_conflict": {"fact": "children", "old": "has_children", "new": "none",
                                        "old_quote": "En paiyan studies", "new_quote": "innum kuzhandhai illa"}}
    assert "NO QUESTION" not in record_block(clash, charts=None, safety="", bot_said=[], code=None)
