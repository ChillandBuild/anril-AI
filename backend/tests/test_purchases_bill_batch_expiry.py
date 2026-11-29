"""The supplier bill photo also reads batch + expiry, but only for items that track batches, and a
misread expiry becomes empty rather than a guessed date."""
import pytest

from app.services import purchases
from tests.fake_supabase import FakeSupabase

T = "aaaaaaaa-0000-0000-0000-000000000001"
ITEM = "cccccccc-0000-0000-0000-000000000001"


@pytest.mark.parametrize("raw", ["10/28", "Oct-28", "2028-10", "OCT 2028", "10/2028", "Oct 2028", "OCT/28"])
def test_normalise_expiry_month_year_forms(raw):
    assert purchases.normalise_expiry(raw) == "2028-10-31"


def test_normalise_expiry_leap_feb():
    assert purchases.normalise_expiry("02/28") == "2028-02-29"


def test_normalise_expiry_full_date_kept():
    assert purchases.normalise_expiry("2028-10-15") == "2028-10-15"


@pytest.mark.parametrize("raw", ["13/28", "abc", "", None, "2028-02-30"])
def test_normalise_expiry_rejects_nonsense(raw):
    assert purchases.normalise_expiry(raw) is None


def _db(tracks):
    db = FakeSupabase()
    db.add("catalog_items", id=ITEM, tenant_id=T, name="Paracetamol 500", gst_rate=12, tracks_batches=tracks)
    return db


LINE = {"name": "Paracetamol 500", "qty": 10, "unit_cost": 30, "batch_no": " PC2311 ", "expiry": "Oct-28"}


def test_match_lines_keeps_batch_for_tracked_item():
    out = purchases.match_lines(_db(True), T, [dict(LINE)])
    assert out[0]["batch_no"] == "PC2311" and out[0]["expiry"] == "2028-10-31"


def test_match_lines_drops_batch_for_untracked_item():
    out = purchases.match_lines(_db(False), T, [dict(LINE)])
    assert out[0]["batch_no"] is None and out[0]["expiry"] is None


def test_match_lines_long_batch_is_dropped():
    out = purchases.match_lines(_db(True), T, [{**LINE, "batch_no": "X" * 41}])
    assert out[0]["batch_no"] is None
