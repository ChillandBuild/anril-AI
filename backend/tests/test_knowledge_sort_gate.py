"""The sort gate: a file whose sort fails the same way twice in a row stops calling the AI and the
operator is told (kelirsm, 3 Dec 2026: 24 presses of "Sort again" on a file that could never sort)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.services import knowledge_sort as ks
from app.services import knowledge_sort_gate as g
from fake_supabase import FakeSupabase
from knowledge_sort_helpers import T, add_doc, env, fake_model  # noqa: F401  (env is a fixture)

T2 = "tenant-2"
NAME = "Kelir_Knowledge_Base_v1.9_03-12-26.docx"
NOW = datetime(2026, 12, 3, 11, 0, tzinfo=timezone.utc)
KEY = g.source_hash("Consultations start from 29 rupees.")


def _gate(count=2, version="abc", minutes_ago=1, kind="answer_cut_off"):
    return {"fail_count": count, "code_version": version, "fail_kind": kind,
            "last_failed_at": (NOW - timedelta(minutes=minutes_ago)).isoformat()}


class _BrokenDb:
    def table(self, name):
        raise RuntimeError('relation "knowledge_sort_failures" does not exist')


def _fail(db, tenant=T, key=KEY, kind="answer_cut_off", name=NAME) -> int:
    return g.record_failure(db, tenant, key, kind=kind, document_name=name, gate=g.load(db, tenant, key))


# ─── The rule ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("gate, closed", [
    (None, False),
    (_gate(count=1), False),
    (_gate(), True),
    (_gate(version="old"), False),
    (_gate(minutes_ago=61), False),
    (_gate(count=5, minutes_ago=59), True),
    ({"fail_count": 2, "code_version": "abc", "last_failed_at": "not a date"}, False),
])
def test_is_closed(gate, closed):
    assert g.is_closed(gate, now=NOW, version="abc") is closed


def test_source_hash_ignores_nothing_but_emptiness():
    assert g.source_hash("Price 29") == g.source_hash("Price 29") != g.source_hash("Price 30")
    assert len(g.source_hash("Price 29")) == 64
    assert g.source_hash("") is None and g.source_hash("  \n") is None and g.source_hash(None) is None


def test_code_version(monkeypatch):
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    assert g.code_version() == "dev"
    monkeypatch.setenv("RENDER_GIT_COMMIT", "d92144a3" + "0" * 32)
    assert g.code_version() == "d92144a30000"


def test_cause_text():
    assert g.cause_text("answer_cut_off") == "the AI's answer was cut off"
    assert g.cause_text("answer_unreadable") == "the AI's answer could not be read"
    assert g.cause_text("internal:ValueError") == "an internal error (ValueError)"


# ─── Its memory ─────────────────────────────────────────────────────────────────

def test_failures_count_up_only_for_the_same_kind_and_version(monkeypatch):
    monkeypatch.setenv("RENDER_GIT_COMMIT", "aaaaaaaaaaaa")
    db = FakeSupabase()
    assert _fail(db) == 1
    assert _fail(db) == 2
    assert g.is_closed(g.load(db, T, KEY))
    assert _fail(db, kind="internal:ValueError") == 1  # a different failure starts over
    assert _fail(db, kind="internal:ValueError") == 2
    monkeypatch.setenv("RENDER_GIT_COMMIT", "bbbbbbbbbbbb")
    assert not g.is_closed(g.load(db, T, KEY))  # a deploy reopens it
    assert _fail(db, kind="internal:ValueError") == 1  # and its first failure counts from 1
    assert len(db.rows(g.TABLE)) == 1
    assert db.rows(g.TABLE)[0]["document_name"] == NAME


def test_clear_forgets_the_file():
    db = FakeSupabase()
    _fail(db)
    g.clear(db, T, KEY)
    assert g.load(db, T, KEY) is None


def test_gate_is_per_client():
    db = FakeSupabase()
    _fail(db)
    _fail(db)
    assert g.is_closed(g.load(db, T, KEY))
    assert g.load(db, T2, KEY) is None
    assert _fail(db, tenant=T2) == 1
    g.clear(db, T2, KEY)
    assert g.is_closed(g.load(db, T, KEY))


def test_alert_is_written_once_per_file_per_day():
    db = FakeSupabase()
    for _ in range(2):
        g.alert_operator(db, T, KEY, document_name=NAME, kind="answer_cut_off", count=2)
    rows = db.rows("incidents")
    assert len(rows) == 1
    assert (rows[0]["tenant_id"], rows[0]["type"]) == (T, "knowledge_sort_blocked")
    assert rows[0]["detail"]["message"] == (
        f'"{NAME}" failed to sort 2 times in a row: the AI\'s answer was cut off. '
        "Sort again is paused for 1 hour or until the next deploy."
    )
    other = g.source_hash("A different file.")
    g.alert_operator(db, T, other, document_name="other.pdf", kind="internal:ValueError", count=2)
    assert len(db.rows("incidents")) == 2
    # A day later the same file may alert again.
    rows[0]["created_at"] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    g.alert_operator(db, T, KEY, document_name=NAME, kind="answer_cut_off", count=3)
    assert len(db.rows("incidents")) == 3


def test_blocked_document_ids():
    db = FakeSupabase()
    once = g.source_hash("Failed once.")
    blocked = add_doc(db, sort_state="failed", source_hash=KEY)
    add_doc(db, sort_state="failed", source_hash=once)
    add_doc(db, sort_state="review", source_hash=KEY)  # same text, but this row is not failed
    add_doc(db, sort_state="failed")  # failed before it had a hash
    add_doc(db, tenant_id=T2, sort_state="failed", source_hash=KEY)
    _fail(db)
    _fail(db)
    _fail(db, key=once)
    assert g.blocked_document_ids(db, T) == {blocked["id"]}
    assert g.blocked_document_ids(db, T2) == set()


def test_a_broken_database_gives_empty_answers():
    db = _BrokenDb()
    assert g.load(db, T, KEY) is None
    assert g.record_failure(db, T, KEY, kind="answer_cut_off", document_name=NAME, gate=None) == 0
    assert g.blocked_document_ids(db, T) == set()
    g.clear(db, T, KEY)
    g.alert_operator(db, T, KEY, document_name=NAME, kind="answer_cut_off", count=2)
