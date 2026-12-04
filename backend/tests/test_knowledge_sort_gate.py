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


# ─── In front of the sort ───────────────────────────────────────────────────────

SRC = "Consultations start from 29 rupees."  # KEY is its hash


@pytest.fixture
def sorting(env, monkeypatch):
    monkeypatch.setattr(ks, "get_supabase", lambda: env.db)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "aaaaaaaaaaaa")
    return env


def _failing_model(monkeypatch, make_error):
    calls: list[int] = []

    async def _fake(*a, **k):
        calls.append(1)
        raise make_error()

    monkeypatch.setattr(ks, "_llm_json", _fake)
    return calls


def _cut_off(monkeypatch):
    return _failing_model(monkeypatch, lambda: ks.UnreadableResultError(cut_off=True))


async def _sort(doc):
    await ks.sort_document(tenant_id=T, document_id=doc["id"], user_id=None)


def _saved(db, doc) -> dict:
    return next(r for r in db.rows("knowledge_documents") if r["id"] == doc["id"])


def _state(db, doc) -> tuple:
    row = _saved(db, doc)
    return row["status"], row["sort_state"], row["error_message"]


@pytest.mark.asyncio
async def test_second_same_failure_closes_the_gate_and_tells_the_operator(sorting, monkeypatch):
    db = sorting.db
    _cut_off(monkeypatch)
    doc = add_doc(db, name=NAME, source_text=SRC)
    await _sort(doc)
    assert _state(db, doc) == ("failed", "failed", ks.UnreadableResultError.message)
    assert db.rows("incidents") == []
    await _sort(doc)
    assert _state(db, doc) == ("failed", "failed", g.BLOCKED_MESSAGE)
    assert _saved(db, doc)["source_hash"] == KEY
    assert db.rows(g.TABLE)[0]["fail_count"] == 2
    (incident,) = db.rows("incidents")
    assert incident["type"] == "knowledge_sort_blocked"
    assert NAME in incident["detail"]["message"] and "cut off" in incident["detail"]["message"]


@pytest.mark.asyncio
async def test_a_blocked_file_makes_no_model_call(sorting, monkeypatch):
    calls = _cut_off(monkeypatch)
    doc = add_doc(sorting.db, name=NAME, source_text=SRC)
    for _ in range(3):
        await _sort(doc)
    assert len(calls) == 2
    assert _state(sorting.db, doc) == ("failed", "failed", g.BLOCKED_MESSAGE)


@pytest.mark.asyncio
async def test_a_reupload_of_a_blocked_file_makes_no_model_call(sorting, monkeypatch):
    db = sorting.db
    calls = _cut_off(monkeypatch)
    doc = add_doc(db, name=NAME, source_text=SRC)
    await _sort(doc)
    await _sort(doc)
    db.table("knowledge_documents").delete().eq("id", doc["id"]).execute()
    again = add_doc(db, name=NAME, source_text=SRC)
    await _sort(again)
    assert len(calls) == 2
    assert _state(db, again) == ("failed", "failed", g.BLOCKED_MESSAGE)
    assert len(db.rows("incidents")) == 1


@pytest.mark.asyncio
async def test_a_changed_file_gets_fresh_tries(sorting, monkeypatch):
    calls = _cut_off(monkeypatch)
    doc = add_doc(sorting.db, name=NAME, source_text=SRC)
    await _sort(doc)
    await _sort(doc)
    edited = add_doc(sorting.db, name=NAME, source_text=SRC + " Open 9 to 5.")
    await _sort(edited)
    assert len(calls) == 3
    assert _state(sorting.db, edited) == ("failed", "failed", ks.UnreadableResultError.message)


@pytest.mark.asyncio
async def test_a_new_code_version_reopens_the_gate(sorting, monkeypatch):
    calls = _cut_off(monkeypatch)
    doc = add_doc(sorting.db, name=NAME, source_text=SRC)
    await _sort(doc)
    await _sort(doc)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "bbbbbbbbbbbb")
    await _sort(doc)
    assert len(calls) == 3
    assert sorting.db.rows(g.TABLE)[0]["fail_count"] == 1
    assert _state(sorting.db, doc) == ("failed", "failed", ks.UnreadableResultError.message)


@pytest.mark.asyncio
async def test_the_gate_reopens_after_an_hour(sorting, monkeypatch):
    db = sorting.db
    calls = _cut_off(monkeypatch)
    doc = add_doc(db, name=NAME, source_text=SRC)
    await _sort(doc)
    await _sort(doc)
    db.rows(g.TABLE)[0]["last_failed_at"] = (datetime.now(timezone.utc) - timedelta(minutes=61)).isoformat()
    await _sort(doc)
    assert len(calls) == 3
    assert db.rows(g.TABLE)[0]["fail_count"] == 3  # one more failure closes it again
    assert _state(db, doc) == ("failed", "failed", g.BLOCKED_MESSAGE)
    assert len(db.rows("incidents")) == 1  # still one alert that day
    await _sort(doc)
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_success_forgets_earlier_failures(sorting, monkeypatch):
    _cut_off(monkeypatch)
    doc = add_doc(sorting.db, name=NAME, source_text=SRC)
    await _sort(doc)
    assert len(sorting.db.rows(g.TABLE)) == 1
    fake_model(monkeypatch, labels=lambda sid, text: ("FACT", []))
    await _sort(doc)
    assert _state(sorting.db, doc) == ("review_pending", "review", None)
    assert sorting.db.rows(g.TABLE) == []


@pytest.mark.asyncio
async def test_a_client_fixable_failure_is_never_counted(sorting, monkeypatch):
    calls = _failing_model(monkeypatch, lambda: ks.SortError(ks.NO_MODEL_MESSAGE))
    doc = add_doc(sorting.db, name=NAME, source_text=SRC)
    for _ in range(3):
        await _sort(doc)
    assert len(calls) == 3
    assert _state(sorting.db, doc) == ("failed", "failed", ks.NO_MODEL_MESSAGE)
    assert sorting.db.rows(g.TABLE) == [] and sorting.db.rows("incidents") == []


@pytest.mark.asyncio
async def test_an_unexpected_error_is_counted_by_its_class(sorting, monkeypatch):
    _failing_model(monkeypatch, lambda: ValueError("boom"))
    doc = add_doc(sorting.db, name=NAME, source_text=SRC)
    await _sort(doc)
    assert _state(sorting.db, doc) == ("failed", "failed", ks.SortError.message)
    await _sort(doc)
    assert _state(sorting.db, doc) == ("failed", "failed", g.BLOCKED_MESSAGE)
    assert "an internal error (ValueError)" in sorting.db.rows("incidents")[0]["detail"]["message"]


@pytest.mark.asyncio
async def test_a_different_failure_starts_the_count_again(sorting, monkeypatch):
    doc = add_doc(sorting.db, name=NAME, source_text=SRC)
    _cut_off(monkeypatch)
    await _sort(doc)
    _failing_model(monkeypatch, lambda: ValueError("boom"))
    await _sort(doc)
    assert sorting.db.rows(g.TABLE)[0]["fail_count"] == 1
    assert _state(sorting.db, doc) == ("failed", "failed", ks.SortError.message)


@pytest.mark.asyncio
async def test_a_blocked_live_file_stays_live(sorting, monkeypatch):
    _cut_off(monkeypatch)
    doc = add_doc(sorting.db, name=NAME, status="indexed", source_text=SRC)
    for _ in range(3):
        await _sort(doc)
    assert _state(sorting.db, doc) == ("indexed", "failed", g.BLOCKED_MESSAGE)


@pytest.mark.asyncio
async def test_empty_text_is_never_gated(sorting, monkeypatch):
    _failing_model(monkeypatch, lambda: ValueError("boom"))
    monkeypatch.setattr(ks, "run_sort", ks._llm_json)  # whatever an empty file does, it fails every time
    doc = add_doc(sorting.db, name=NAME, source_text="")
    for _ in range(3):
        await _sort(doc)
    assert sorting.db.rows(g.TABLE) == [] and sorting.db.rows("incidents") == []
    assert _state(sorting.db, doc) == ("failed", "failed", ks.SortError.message)
    assert _saved(sorting.db, doc).get("source_hash") is None


@pytest.mark.asyncio
async def test_a_broken_gate_never_breaks_a_sort(sorting, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("gate is down")

    for name in ("load", "record_failure", "clear", "alert_operator", "is_closed"):
        monkeypatch.setattr(g, name, broken)
    _cut_off(monkeypatch)
    doc = add_doc(sorting.db, name=NAME, source_text=SRC)
    await _sort(doc)
    await _sort(doc)
    assert _state(sorting.db, doc) == ("failed", "failed", ks.UnreadableResultError.message)
    fake_model(monkeypatch, labels=lambda sid, text: ("FACT", []))
    await _sort(doc)
    assert _state(sorting.db, doc) == ("review_pending", "review", None)


@pytest.mark.asyncio
async def test_prepare_resort_refuses_a_blocked_file(sorting, monkeypatch):
    _cut_off(monkeypatch)
    doc = add_doc(sorting.db, name=NAME, source_text=SRC)
    await _sort(doc)
    ks.prepare_resort(sorting.db, T, doc["id"])  # one failure: a re-sort is still allowed
    await _sort(doc)
    with pytest.raises(ks.SortError) as e:
        ks.prepare_resort(sorting.db, T, doc["id"])
    assert str(e.value) == g.BLOCKED_MESSAGE
    assert _state(sorting.db, doc) == ("failed", "failed", g.BLOCKED_MESSAGE)


class _NoHashColumn:
    """The database before migration 367: knowledge_documents has no source_hash column."""

    def __init__(self, db):
        self._db = db

    def table(self, name):
        if name == g.TABLE:
            raise RuntimeError('relation "knowledge_sort_failures" does not exist')
        query = self._db.table(name)
        real_update = query.update

        def update(payload):
            if "source_hash" in payload:
                raise RuntimeError('column "source_hash" does not exist')
            return real_update(payload)

        query.update = update
        return query

    def __getattr__(self, name):
        return getattr(self._db, name)


@pytest.mark.asyncio
async def test_sorting_works_before_the_migration_is_applied(env, monkeypatch):
    monkeypatch.setattr(ks, "get_supabase", lambda: _NoHashColumn(env.db))
    _cut_off(monkeypatch)
    doc = add_doc(env.db, name=NAME, source_text=SRC)
    await _sort(doc)
    await _sort(doc)
    assert _state(env.db, doc) == ("failed", "failed", ks.UnreadableResultError.message)
    fake_model(monkeypatch, labels=lambda sid, text: ("FACT", []))
    await _sort(doc)
    assert _state(env.db, doc) == ("review_pending", "review", None)


# ─── What the client's file list says ───────────────────────────────────────────

@pytest.fixture
def listing(sorting, monkeypatch):
    from app.routes import knowledge as routes

    monkeypatch.setattr(routes, "get_supabase", lambda: sorting.db)
    monkeypatch.setattr(routes, "get_setting", lambda key, fallback=None, tenant_id=None: None)
    return routes


@pytest.mark.asyncio
async def test_documents_list_marks_a_blocked_file(sorting, listing, monkeypatch):
    _cut_off(monkeypatch)
    blocked = add_doc(sorting.db, name=NAME, source_text=SRC)
    await _sort(blocked)
    await _sort(blocked)
    once = add_doc(sorting.db, name="once.txt", source_text="Fails once.")
    await _sort(once)
    live = add_doc(sorting.db, name="live.txt", status="indexed")
    rows = {r["id"]: r for r in (await listing.list_documents(tenant_id=T))["data"]}
    assert rows[blocked["id"]]["sort_blocked"] is True
    assert rows[blocked["id"]]["error_message"] == g.BLOCKED_MESSAGE
    assert rows[once["id"]]["sort_blocked"] is False
    assert rows[live["id"]]["sort_blocked"] is False


@pytest.mark.asyncio
async def test_documents_list_skips_the_gate_when_nothing_failed(sorting, listing, monkeypatch):
    def never(*a, **k):
        raise AssertionError("the gate was asked although no file has failed")

    monkeypatch.setattr(g, "blocked_document_ids", never)
    add_doc(sorting.db, name="live.txt", status="indexed")
    rows = (await listing.list_documents(tenant_id=T))["data"]
    assert [r["sort_blocked"] for r in rows] == [False]


# ─── The alert is for the operator, not the client ──────────────────────────────

@pytest.mark.asyncio
async def test_the_client_incident_feed_never_shows_the_operator_alert(monkeypatch):
    """GET /api/v1/incidents feeds the client's Numbers page. The gate's alert names an exception
    class and talks about deploys: operator words."""
    from app.routes import incidents as feed

    db = FakeSupabase()
    monkeypatch.setattr(feed, "get_supabase", lambda: db)
    g.alert_operator(db, T, KEY, document_name=NAME, kind="internal:KeyError", count=2)
    db.add("incidents", tenant_id=T, type="quality_red", detail={"message": "Quality dropped"})
    rows = (await feed.list_incidents(limit=50, offset=0, ctx={"tenant_id": T}))["data"]
    assert [r["type"] for r in rows] == ["quality_red"]
