"""A coupon code in the shop: the checkout quote shows it, the order carries it, one use per press,
and a cancelled order frees it (docs/plans/offers.md D5)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.services import deals as deals_service
from app.services import coupons, shop_orders
from app.services.shop_settings import ShopError
from tests.test_shop_orders import LEAD, SETTINGS, _deal, _place, db, run, shop_env, T  # noqa: F401

NOW = datetime.now(timezone.utc)


def code(db, **kw):
    data = {"code": "DIWALI10", "kind": "pct", "value": 10, "starts_at": (NOW - timedelta(days=1)).isoformat(),
            "ends_at": (NOW + timedelta(days=2)).isoformat(), **kw}
    return coupons.save_coupon(db, T, data, "u1")


def test_checkout_quote_shows_the_code_and_the_lower_total(db):
    code(db)
    plain = shop_orders.payable(db, T, "lead-priya", dict(SETTINGS), "online")
    got = shop_orders.payable(db, T, "lead-priya", dict(SETTINGS), "online", code="diwali10")
    assert got["coupon"] == {"code": "DIWALI10", "ok": True, "discount_paise": 8990,
                             "message": "DIWALI10 applied: ₹89.90 off"}
    assert got["total_paise"] == plain["total_paise"] - 8990


def test_a_code_that_does_not_work_leaves_the_total_and_says_why(db):
    plain = shop_orders.payable(db, T, "lead-priya", dict(SETTINGS), "online")
    got = shop_orders.payable(db, T, "lead-priya", dict(SETTINGS), "online", code="NOPE")
    assert got["coupon"] == {"code": "NOPE", "ok": False, "discount_paise": 0, "message": "We couldn't find that code"}
    assert got["total_paise"] == plain["total_paise"]


def test_the_order_carries_the_discount_and_counts_one_use(db, shop_env):
    c = code(db)
    _place(db, code="DIWALI10")
    deal = _deal(db)
    assert (deal["discount_paise"], deal["coupon_id"]) == (8990, c["id"])
    [use] = db.rows("coupon_uses")
    assert (use["deal_id"], use["lead_id"], use["discount_paise"]) == (deal["id"], "lead-priya", 8990)
    _place(db, code="DIWALI10")                                    # the same press again
    assert len(db.rows("coupon_uses")) == 1 and len(db.rows("deals")) == 1


def test_a_used_code_stops_the_order_before_anything_is_written(db, shop_env):
    c = code(db)
    coupons.redeem(db, T, c["id"], "lead-priya", "older-deal", 100)
    with pytest.raises(ShopError, match="You've already used DIWALI10"):
        _place(db, code="DIWALI10")
    assert db.rows("deals") == []


def test_losing_the_race_for_the_last_use_takes_the_order_back(db, shop_env, monkeypatch):
    code(db)
    monkeypatch.setattr(coupons, "redeem", lambda *a, **k: "DIWALI10 has run out")
    with pytest.raises(ShopError, match="DIWALI10 has run out"):
        _place(db, code="DIWALI10")
    assert db.rows("deals") == [] and db.rows("deal_items") == []
    assert shop_env["link_calls"] == []                            # no pay link for an order that isn't there


def test_a_cancelled_order_frees_the_code(db, shop_env):
    code(db)
    _place(db, code="DIWALI10")
    deals_service.mark_lost(T, _deal(db)["id"], reason="Customer cancelled", db=db)
    assert db.rows("coupon_uses") == []
