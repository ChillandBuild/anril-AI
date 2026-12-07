"""The fake database must order timestamps the way Postgres does: by the moment, not the text.
Text order put a 00:12 India-time payment (18:42 the day before in UTC) outside "today"."""
import pytest

from tests.fake_supabase import FakeSupabase

PAID = "2026-12-07T18:42:00+00:00"  # 00:12 on 8 December in India
DAY_STARTS = "2026-12-08T00:00:00+05:30"
DAY_ENDS = "2026-12-09T00:00:00+05:30"


def _query(**row):
    db = FakeSupabase()
    db.rows("t").append({"id": "r", **row})
    return db.table("t").select("*")


def _found(query) -> bool:
    return [r["id"] for r in query.execute().data] == ["r"]


@pytest.mark.parametrize("method,bound,found", [
    ("gte", DAY_STARTS, True),
    ("gt", DAY_STARTS, True),
    ("lt", DAY_STARTS, False),
    ("lte", DAY_STARTS, False),
    ("lt", DAY_ENDS, True),
    ("gte", DAY_ENDS, False),
])
def test_times_in_different_zones_compare_as_moments(method, bound, found):
    assert _found(getattr(_query(at=PAID), method)("at", bound)) is found


@pytest.mark.parametrize("op,found", [("gte", True), ("lt", False), ("lte", False)])
def test_or_filters_compare_times_the_same_way(op, found):
    assert _found(_query(at=PAID).or_(f"at.{op}.{DAY_STARTS}")) is found


def test_dates_numbers_and_text_compare_as_before():
    assert _found(_query(day="2026-12-07").gte("day", "2026-12-07"))
    assert _found(_query(n=9).lt("n", 10))
    assert _found(_query(name="b").gt("name", "a"))
    assert _found(_query(at=PAID).gte("at", "2026-12-07"))  # a bare date has no time zone: text order
    assert not _found(_query(at=None).lt("at", DAY_ENDS))
