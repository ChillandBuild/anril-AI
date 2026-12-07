"""chat_facts pure logic tests: replaying the 3 Dec contradiction order."""
from datetime import datetime, timezone

from app.companion.chat_facts import Conflict, Fact, mark_asked, merge, parse_facts, resolved_from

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
