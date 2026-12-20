"""Coupon codes: rules, the discount, one use per customer, the uses cap (docs/plans/offers.md D3)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.services import coupons
from tests.fake_supabase import FakeSupabase

T = "t1"
NOW = datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc)
SAREE, KURTI = "i-saree", "i-kurti"


@pytest.fixture
def db():
    d = FakeSupabase()
    d.add("catalog_items", id=SAREE, tenant_id=T, name="Silk saree", price_paise=100000)
    d.add("catalog_items", id=KURTI, tenant_id=T, name="Cotton kurti", price_paise=50000)
    d.add("catalog_items", id="x", tenant_id="t2", name="Theirs", price_paise=100)
    return d


@pytest.fixture(autouse=True)
def _clock():
    with patch.object(coupons, "utcnow", return_value=NOW):
        yield


def make(db, **kw):
    data = {"code": "diwali10", "kind": "pct", "value": 10, "starts_at": (NOW - timedelta(days=1)).isoformat(),
            "ends_at": (NOW + timedelta(days=3)).isoformat(), **kw}
    return coupons.save_coupon(db, T, data, "u1")


def lines(*pairs):
    return [{"catalog_item_id": i, "qty": q, "unit_price_paise": p} for i, q, p in pairs]


def test_codes_are_stored_upper_case_and_typed_any_case(db):
    c = make(db)
    assert c["code"] == "DIWALI10"
    got = coupons.check(db, T, " diwali10 ", "L1", lines((SAREE, 2, 100000)))
    assert got.ok and got.discount_paise == 20000 and got.coupon["id"] == c["id"]


def test_flat_off_never_beats_what_it_applies_to(db):
    make(db, kind="flat", value=15000, item_ids=[KURTI])
    got = coupons.check(db, T, "DIWALI10", "L1", lines((KURTI, 1, 10000), (SAREE, 1, 100000)))
    assert got.discount_paise == 10000


def test_minimum_order_says_how_much_more(db):
    make(db, min_order_paise=99900)
    got = coupons.check(db, T, "DIWALI10", "L1", lines((KURTI, 1, 80000)))
    assert not got.ok and got.message == "Add ₹199 more to use DIWALI10"


def test_only_some_items(db):
    make(db, item_ids=[SAREE])
    got = coupons.check(db, T, "DIWALI10", "L1", lines((SAREE, 1, 100000), (KURTI, 1, 50000)))
    assert got.discount_paise == 10000
    got = coupons.check(db, T, "DIWALI10", "L1", lines((KURTI, 1, 50000)))
    assert got.message == "DIWALI10 doesn't apply to these items"


def test_sale_then_coupon_on_top(db):
    make(db)
    got = coupons.check(db, T, "DIWALI10", "L1", lines((SAREE, 1, 80000)))   # 20% sale on ₹1,000
    assert got.discount_paise == 8000                                         # pays ₹720


def test_ended_not_started_switched_off_and_unknown(db):
    make(db, ends_at=(NOW - timedelta(minutes=1)).isoformat(), starts_at=(NOW - timedelta(days=2)).isoformat())
    assert coupons.check(db, T, "DIWALI10", "L1", lines((SAREE, 1, 1000))).message == "DIWALI10 has ended"
    make(db, code="SOON", starts_at="2026-12-28T04:00:00+00:00", ends_at="2026-12-30T04:00:00+00:00")
    assert coupons.check(db, T, "SOON", "L1", lines((SAREE, 1, 1000))).message == "SOON starts on Mon 28 Dec"
    make(db, code="OFF", enabled=False)
    assert coupons.check(db, T, "OFF", "L1", lines((SAREE, 1, 1000))).message == "We couldn't find that code"
    assert coupons.check(db, T, "NOPE", "L1", lines((SAREE, 1, 1000))).message == "We couldn't find that code"
    assert coupons.check(db, T, "x!", "L1", lines((SAREE, 1, 1000))).message == "We couldn't find that code"


def test_another_business_code_is_not_found(db):
    make(db)
    assert coupons.check(db, "t2", "DIWALI10", "L1", lines(("x", 1, 1000))).message == "We couldn't find that code"


def test_once_per_customer(db):
    c = make(db)
    assert coupons.redeem(db, T, c["id"], "L1", "d1", 1000) is None
    assert coupons.check(db, T, "DIWALI10", "L1", lines((SAREE, 1, 1000))).message == "You've already used DIWALI10"
    assert coupons.redeem(db, T, c["id"], "L1", "d2", 1000) == "You've already used DIWALI10"   # racing order
    assert coupons.check(db, T, "DIWALI10", "L2", lines((SAREE, 1, 1000))).ok


def test_many_uses_per_customer_when_allowed(db):
    c = make(db, once_per_customer=False)
    assert coupons.redeem(db, T, c["id"], "L1", "d1", 1000) is None
    assert coupons.redeem(db, T, c["id"], "L1", "d2", 1000) is None


def test_uses_cap(db):
    c = make(db, max_uses=1)
    assert coupons.redeem(db, T, c["id"], "L1", "d1", 1000) is None
    assert coupons.check(db, T, "DIWALI10", "L2", lines((SAREE, 1, 1000))).message == "DIWALI10 has run out"
    assert coupons.redeem(db, T, c["id"], "L2", "d2", 1000) == "DIWALI10 has run out"


def test_a_cancelled_order_frees_the_code(db):
    c = make(db)
    coupons.redeem(db, T, c["id"], "L1", "d1", 1000)
    coupons.release(db, T, "d1")
    assert coupons.check(db, T, "DIWALI10", "L1", lines((SAREE, 1, 1000))).ok


@pytest.mark.parametrize("bad,msg", [
    ({"code": "ab"}, "A code is 3 to 20 letters or numbers"), ({"code": "DI-WALI"}, "A code is 3 to 20 letters or numbers"),
    ({"kind": "pct", "value": 95}, "Pick a % from 1 to 90"), ({"kind": "flat", "value": 0}, "Pick how many rupees off"),
    ({"kind": "half"}, "Pick % off or ₹ off"), ({"max_uses": 0}, "Uses must be 1 or more, or left empty"),
    ({"min_order_paise": -1}, "The minimum order can't be below ₹0"),
    ({"item_ids": ["x"]}, "Pick items from your own catalogue"),
    ({"ends_at": (NOW - timedelta(days=2)).isoformat()}, "The end must be after the start"),
])
def test_bad_codes_are_refused(db, bad, msg):
    with pytest.raises(coupons.CouponError, match=msg):
        make(db, **bad)


def test_the_same_code_twice_is_refused(db):
    make(db)
    with pytest.raises(coupons.CouponError, match="You already have the code DIWALI10"):
        make(db, code="Diwali10")


def test_list_counts_uses_and_sends_and_a_used_code_is_switched_off_not_deleted(db):
    c = make(db)
    coupons.redeem(db, T, c["id"], "L1", "d1", 1000)
    db.add("coupon_sends", tenant_id=T, coupon_id=c["id"], lead_id="L2", broadcast_id="b1")
    [row] = coupons.list_coupons(db, T)
    assert (row["uses"], row["sent"], row["live"]) == (1, 1, True)
    with pytest.raises(coupons.CouponError, match="DIWALI10 has been used. Switch it off instead"):
        coupons.delete_coupon(db, T, c["id"])
    fresh = make(db, code="NEW")
    assert coupons.delete_coupon(db, T, fresh["id"]) is True
