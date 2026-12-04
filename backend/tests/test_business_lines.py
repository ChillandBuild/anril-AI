"""Businesses on one number: scope rules, package filter, text match (services/business_lines.py)."""
import pytest

from app.services import business_lines as bl
from tests.fake_supabase import FakeSupabase

T, OTHER = "t1", "t2"


@pytest.fixture
def enabled(monkeypatch):
    state = {"business_lines_enabled": "true"}
    monkeypatch.setattr(bl.config_dynamic, "get_setting",
                        lambda key, fallback=None, tenant_id=None: state.get(key, fallback))
    return state


def _line(db, name, tenant=T, **kw):
    return db.add("business_lines", tenant_id=tenant, name=name, active=kw.pop("active", True), **kw)


def test_inactive_with_one_line(enabled):
    db = FakeSupabase()
    _line(db, "Consultation")
    _line(db, "Old", active=False)
    assert bl.is_active(db, T) is False
    scope = bl.LineScope(False, None, None)
    assert bl.allows(scope, "x") is True


def test_active_needs_setting_and_two_lines(enabled):
    db = FakeSupabase()
    _line(db, "A")
    _line(db, "B")
    assert bl.is_active(db, T) is True
    enabled["business_lines_enabled"] = "false"
    assert bl.is_active(db, T) is False


def test_active_lines_ordered_and_tenant_scoped(enabled):
    db = FakeSupabase()
    _line(db, "Zed", position=0)
    _line(db, "Beta", position=1)
    _line(db, "Alpha", position=1)
    _line(db, "Gone", position=0, active=False)
    _line(db, "Other", tenant=OTHER)
    assert [r["name"] for r in bl.active_lines(db, T)] == ["Zed", "Alpha", "Beta"]


def test_allows_shared_and_own():
    scope = bl.LineScope(True, "A", {"id": "A"})
    assert bl.allows(scope, None) is True
    assert bl.allows(scope, "A") is True
    assert bl.allows(scope, "B") is False


def test_unpicked_sees_shared_only():
    scope = bl.LineScope(True, None, None)
    assert bl.allows(scope, None) is True
    assert bl.allows(scope, "A") is False


def test_scope_for_lead(enabled):
    db = FakeSupabase()
    a = _line(db, "A")
    _line(db, "B")
    old = _line(db, "Old", active=False)
    foreign = _line(db, "F", tenant=OTHER)
    picked = db.add("leads", tenant_id=T, business_line_id=a["id"])
    unpicked = db.add("leads", tenant_id=T, business_line_id=None)
    archived = db.add("leads", tenant_id=T, business_line_id=old["id"])
    crossed = db.add("leads", tenant_id=T, business_line_id=foreign["id"])
    s = bl.scope_for_lead(db, T, picked["id"])
    assert (s.active, s.line_id, s.line["name"]) == (True, a["id"], "A")
    for lead in (unpicked, archived, crossed):
        s = bl.scope_for_lead(db, T, lead["id"])
        assert (s.active, s.line_id, s.line) == (True, None, None)
    enabled["business_lines_enabled"] = "false"
    s = bl.scope_for_lead(db, T, picked["id"])
    assert s.active is False and bl.allows(s, "anything") is True


def test_scope_for_unknown_lead(enabled):
    db = FakeSupabase()
    _line(db, "A")
    _line(db, "B")
    assert bl.scope_for_lead(db, T, "nope") == bl.LineScope(True, None, None)


def test_filter_packages():
    pk = [{"id": 1}, {"id": 2, "business_line_id": None}, {"id": 3, "business_line_id": "A"},
          {"id": 4, "business_line_id": "B"}]
    got = bl.filter_packages(pk, bl.LineScope(True, "A", {"id": "A"}))
    assert [p["id"] for p in got] == [1, 2, 3]
    assert [p["id"] for p in bl.filter_packages(pk, bl.LineScope(True, None, None))] == [1, 2]
    assert bl.filter_packages(pk, bl.LineScope(False, None, None)) == pk


def test_match_by_text():
    lines = [{"id": "c", "name": "Consultation"}, {"id": "b", "name": "Astro books"}]
    assert bl.match_by_text(lines, "astro books price?")["id"] == "b"
    assert bl.match_by_text(lines, "hi") is None
    assert bl.match_by_text(lines, "consultation or astro books") is None


def test_match_by_text_whole_words_only():
    lines = [{"id": "c", "name": "Consult"}, {"id": "b", "name": "Books"}]
    assert bl.match_by_text(lines, "consultation please") is None
    assert bl.match_by_text(lines, "BOOKS!")["id"] == "b"


def test_set_lead_line(enabled):
    db = FakeSupabase()
    a = _line(db, "A")
    lead = db.add("leads", tenant_id=T, business_line_id=None)
    bl.set_lead_line(db, T, lead["id"], a["id"])
    assert db.rows("leads")[0]["business_line_id"] == a["id"]
    bl.set_lead_line(db, T, lead["id"], None)
    assert db.rows("leads")[0]["business_line_id"] is None


def test_set_lead_line_rejects_other_tenant(enabled):
    db = FakeSupabase()
    foreign = _line(db, "F", tenant=OTHER)
    lead = db.add("leads", tenant_id=T, business_line_id=None)
    with pytest.raises(ValueError):
        bl.set_lead_line(db, T, lead["id"], foreign["id"])
    assert db.rows("leads")[0]["business_line_id"] is None


def test_set_lead_line_rejects_archived_line(enabled):
    db = FakeSupabase()
    old = _line(db, "Old", active=False)
    lead = db.add("leads", tenant_id=T, business_line_id=None)
    with pytest.raises(ValueError):
        bl.set_lead_line(db, T, lead["id"], old["id"])
    assert db.rows("leads")[0]["business_line_id"] is None


def test_limits():
    assert (bl.MAX_LINES, bl.MAX_ASKS) == (10, 2)


def test_match_by_text_tamil_marks_are_word_characters():
    lines = [{"id": "k", "name": "கட"}, {"id": "x", "name": "Other"}]
    assert bl.match_by_text(lines, "கடை வேண்டும்") is None
    assert bl.match_by_text(lines, "கட வேண்டும்")["id"] == "k"


def test_match_by_text_longest_nested_name_wins():
    lines = [{"id": "a", "name": "Astro"}, {"id": "b", "name": "Astro books"}]
    assert bl.match_by_text(lines, "astro books price")["id"] == "b"
    assert bl.match_by_text(lines, "astro price")["id"] == "a"
    # unrelated hits stay ambiguous even when a nested pair is also present
    lines.append({"id": "c", "name": "Consultation"})
    assert bl.match_by_text(lines, "astro books or consultation") is None


def test_match_by_text_any_whitespace_between_words():
    lines = [{"id": "b", "name": "Astro books"}, {"id": "c", "name": "Consultation"}]
    assert bl.match_by_text(lines, "astro  books?")["id"] == "b"
    assert bl.match_by_text(lines, "astro\nbooks")["id"] == "b"
    assert bl.match_by_text(lines, "astro\t books")["id"] == "b"


def test_match_by_text_equal_names_stay_ambiguous():
    lines = [{"id": "a", "name": "Astro"}, {"id": "b", "name": "astro"}]
    assert bl.match_by_text(lines, "astro") is None


def test_match_by_text_underscore_is_a_word_character():
    lines = [{"id": "a", "name": "Astro"}, {"id": "c", "name": "Consultation"}]
    assert bl.match_by_text(lines, "astro_books") is None
    assert bl.match_by_text(lines, "astro books")["id"] == "a"
