"""Sales: one % off on picked items, start to end (docs/plans/offers.md D2)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.services import sales
from tests.fake_supabase import FakeSupabase

T = "t1"
NOW = datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc)


@pytest.fixture
def db():
    d = FakeSupabase()
    for i, name in (("i1", "Silk saree"), ("i2", "Cotton kurti")):
        d.add("catalog_items", id=i, tenant_id=T, name=name, price_paise=100000)
    d.add("catalog_items", id="x1", tenant_id="t2", name="Theirs", price_paise=100)
    return d


@pytest.fixture(autouse=True)
def _clock():
    with patch.object(sales, "utcnow", return_value=NOW):
        yield


def data(**kw):
    return {"name": "Diwali", "pct": 20, "item_ids": ["i1"], "starts_at": NOW.isoformat(),
            "ends_at": (NOW + timedelta(days=3)).isoformat(), **kw}


def test_save_and_list_a_sale(db):
    out = sales.save_sale(db, T, data(), "u1")
    assert out["sale"]["pct"] == 20 and out["clashes"] == []
    [row] = sales.list_sales(db, T)
    assert row["name"] == "Diwali" and row["live"] is True


@pytest.mark.parametrize("bad,msg", [
    ({"pct": 0}, "Pick a % from 1 to 90"), ({"pct": 95}, "Pick a % from 1 to 90"),
    ({"name": " "}, "Give the sale a name"), ({"item_ids": []}, "Pick at least one item"),
    ({"ends_at": NOW.isoformat()}, "The end must be after the start"),
    ({"item_ids": ["x1"]}, "Pick items from your own catalogue"),
    ({"starts_at": "soon"}, "Pick a start and an end"),
])
def test_bad_sales_are_refused(db, bad, msg):
    with pytest.raises(sales.SaleError, match=msg):
        sales.save_sale(db, T, data(**bad), "u1")


def test_an_item_in_two_overlapping_sales_is_refused(db):
    sales.save_sale(db, T, data(), "u1")
    with pytest.raises(sales.SaleError, match="Silk saree is already in Diwali till"):
        sales.save_sale(db, T, data(name="Pongal", item_ids=["i1", "i2"],
                                    starts_at=(NOW + timedelta(days=1)).isoformat(),
                                    ends_at=(NOW + timedelta(days=5)).isoformat()), "u1")
    later = sales.save_sale(db, T, data(name="Pongal", starts_at=(NOW + timedelta(days=3)).isoformat(),
                                        ends_at=(NOW + timedelta(days=5)).isoformat()), "u1")
    assert later["sale"]["name"] == "Pongal"                     # back to back is fine


def test_editing_a_sale_does_not_clash_with_itself(db):
    s = sales.save_sale(db, T, data(), "u1")["sale"]
    out = sales.save_sale(db, T, data(pct=30), "u1", sale_id=s["id"])
    assert out["sale"]["pct"] == 30 and len(db.rows("sales")) == 1


def test_an_item_with_its_own_batch_percent_is_flagged(db):
    db.add("stock_batches", tenant_id=T, catalog_item_id="i1", variant_id=None, quantity=5, discount_pct=30,
           status="active", expiry_date=None, sell_first=False, created_at="2026-12-01T00:00:00+00:00")
    out = sales.save_sale(db, T, data(), "u1")
    assert out["clashes"] == [{"item_id": "i1", "name": "Silk saree", "batch_pct": 30}]
    assert sales.list_sales(db, T)[0]["clashes"] == out["clashes"]


def test_delete_a_sale_only_in_this_business(db):
    s = sales.save_sale(db, T, data(), "u1")["sale"]
    assert sales.delete_sale(db, "t2", s["id"]) is False
    assert sales.delete_sale(db, T, s["id"]) is True and db.rows("sales") == []
