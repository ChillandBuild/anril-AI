"""One price for an item everywhere: shop, chat, bills (docs/plans/offers.md D1)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.services import pricing
from tests.fake_supabase import FakeSupabase

T = "t1"
NOW = datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc)


@pytest.fixture
def db():
    return FakeSupabase()


def sale(db, items, pct=20, starts=-1, ends=48, tenant=T, **kw):
    return db.add("sales", **{"tenant_id": tenant, "name": "Diwali", "pct": pct, "item_ids": list(items),
                              "enabled": True, "starts_at": (NOW + timedelta(hours=starts)).isoformat(),
                              "ends_at": (NOW + timedelta(hours=ends)).isoformat(), **kw})


def test_a_live_sale_takes_its_percent_off():
    p = pricing.price_of(100000, sale={"id": "s", "pct": 20})
    assert (p.base_paise, p.now_paise, p.pct, p.clash) == (100000, 80000, 20, False)


def test_no_offer_keeps_the_price():
    p = pricing.price_of(100000)
    assert (p.now_paise, p.pct, p.sale) == (100000, 0, None)


def test_sale_and_batch_percent_never_stack_the_bigger_wins_and_it_is_flagged():
    p = pricing.price_of(100000, sale={"id": "s", "pct": 20}, batch_pct=30)
    assert (p.now_paise, p.pct, p.sale, p.clash) == (70000, 30, None, True)
    q = pricing.price_of(100000, sale={"id": "s", "pct": 40}, batch_pct=30)
    assert (q.now_paise, q.pct, q.sale["id"], q.clash) == (60000, 40, "s", True)


def test_live_sales_only_counts_enabled_sales_running_now(db):
    s = sale(db, ["i1"])
    sale(db, ["i2"], starts=2)                    # not started
    sale(db, ["i3"], starts=-48, ends=-1)         # ended
    sale(db, ["i4"], enabled=False)
    sale(db, ["i5"], tenant="t2")
    assert set(pricing.live_sales(db, T, NOW)) == {"i1"} and pricing.live_sales(db, T, NOW)["i1"]["id"] == s["id"]


def test_variant_price_is_the_base(db):
    sale(db, ["i1"])
    offers = pricing.offers_for(db, T, ["i1"], NOW)
    p = offers.price({"id": "i1", "price_paise": 100000}, {"id": "v1", "price_paise": 150000})
    assert (p.base_paise, p.now_paise) == (150000, 120000)


def test_batch_percent_counts_only_for_items_that_track_batches(db):
    db.add("stock_batches", tenant_id=T, catalog_item_id="i1", variant_id=None, quantity=5, discount_pct=10,
           status="active", expiry_date=None, sell_first=False, created_at="2026-12-01T00:00:00+00:00")
    offers = pricing.offers_for(db, T, ["i1"], NOW)
    assert offers.price({"id": "i1", "price_paise": 1000, "tracks_batches": True}).now_paise == 900
    assert offers.price({"id": "i1", "price_paise": 1000}).now_paise == 1000
