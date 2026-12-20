"""A code the customer types in the chat: the AI passes it to send_quote, the code checks it against sale
prices, the order carries it, and the quote shows the money off (docs/plans/offers.md D5)."""
import asyncio

import pytest

from app.services import coupons, deal_actions, deals
from app.services.coupons import CouponCheck
from tests.fake_supabase import FakeSupabase
from tests.test_deal_actions import CATALOG, LEAD, TENANT, Shop, call, run_shop

COUPON = {"id": "c1", "code": "DIWALI10"}


def test_a_good_code_reaches_the_order_and_the_quote(monkeypatch):
    shop = Shop(monkeypatch)
    seen = {}

    def check(db, tenant_id, code, lead_id, lines, now=None):
        seen.update(code=code, lead=lead_id, lines=lines)
        return CouponCheck(True, 49980, "DIWALI10 applied: ₹499.80 off", COUPON)

    monkeypatch.setattr(coupons, "check", check)
    out = run_shop([call("send_quote", item_ids=["sku-runner"], quantities=[2], coupon_code="diwali10")])
    assert seen == {"code": "diwali10", "lead": LEAD,
                    "lines": [{"catalog_item_id": "sku-runner", "qty": 2, "unit_price_paise": 249900}]}
    assert (shop.created[0]["discount_paise"], shop.created[0]["coupon_id"]) == (49980, "c1")
    assert "DIWALI10: −₹499.80" in out.quote_text


def test_the_code_is_checked_on_the_sale_price(monkeypatch):
    Shop(monkeypatch)
    seen = {}
    monkeypatch.setattr(coupons, "check", lambda db, t, code, lead, lines, now=None:
                        seen.setdefault("lines", lines) and CouponCheck(False, 0, "x", None))
    on_sale = {**CATALOG["sku-runner"], "sales": {"sku-runner": {"id": "s", "name": "Diwali", "pct": 20,
                                                                 "ends_at": "2099-01-01T00:00:00+00:00"}}}
    ctx = deal_actions.DealContext(config={}, db=object(), lead_id=LEAD, tenant_id=TENANT, phone="+91",
                                   catalog={**CATALOG, "sku-runner": on_sale})
    asyncio.run(deal_actions.apply_tool_calls([call("send_quote", item_ids=["sku-runner"], coupon_code="X1X")], ctx))
    assert seen["lines"][0]["unit_price_paise"] == 199920


def test_a_bad_code_is_refused_with_the_reason(monkeypatch):
    shop = Shop(monkeypatch)
    monkeypatch.setattr(coupons, "check", lambda *a, **k: CouponCheck(False, 0, "DIWALI10 has ended", None))
    out = run_shop([call("send_quote", item_ids=["sku-runner"], coupon_code="DIWALI10")])
    assert not shop.created and out.refusals == ("send_quote refused: DIWALI10 has ended. Tell the customer.",)


def test_no_bargain_on_top_of_a_code(monkeypatch):
    shop = Shop(monkeypatch)
    out = run_shop([call("send_quote", item_ids=["sku-runner"], coupon_code="DIWALI10", discount_pct=5)])
    assert not shop.created
    assert out.refusals == ("send_quote refused: no extra discount with a coupon code. Quote without discount_pct.",)


def test_an_open_quote_without_the_code_is_not_reused_for_the_code(monkeypatch):
    existing = [{"id": "d9", "stage": "awaiting_payment", "payment_link": "https://rzp.io/l/old", "coupon_id": None,
                 "total_paise": 499800, "link_expires_at": "2099-01-01T00:00:00+00:00",
                 "items": [{"catalog_item_id": "sku-runner", "qty": 2, "name": "Runner X", "line_total_paise": 499800}]}]
    shop = Shop(monkeypatch, existing=existing)
    monkeypatch.setattr(coupons, "check", lambda *a, **k: CouponCheck(True, 100, "ok", COUPON))
    out = run_shop([call("send_quote", item_ids=["sku-runner"], quantities=[2], coupon_code="DIWALI10")])
    assert shop.created and "l/old" not in out.quote_text


def test_a_code_used_up_a_moment_ago_is_refused_and_no_order_is_left(monkeypatch):
    db = FakeSupabase()
    db.add("catalog_items", id="g", tenant_id="t1", name="Gown", price_paise=100000, gst_rate=None)
    monkeypatch.setattr(deals, "_next_deal_number", lambda db, t: 7)
    monkeypatch.setattr(deals, "_charges_gst", lambda t, db: False)
    monkeypatch.setattr(deals, "_deal_total", lambda t, lines, db: sum(li["line_total_paise"] for li in lines))
    monkeypatch.setattr(coupons, "redeem", lambda *a, **k: "DIWALI10 has run out")
    with pytest.raises(deals.DealError, match="DIWALI10 has run out"):
        asyncio.run(deals.create_deal("t1", "L1", [{"catalog_item_id": "g", "qty": 1}], "whatsapp", "awaiting_payment",
                                      discount_paise=10000, coupon_id="c1", db=db))
    assert db.rows("deals") == [] and db.rows("deal_items") == []


def test_a_deal_total_takes_the_discount_before_gst(monkeypatch):
    """₹1,000 @5% + ₹500 @12%, ₹150 off, prices exclude GST: (900 + 45) + (450 + 54) = ₹1,449."""
    monkeypatch.setattr("app.services.business_details.prices_include_gst", lambda t, db: False)
    monkeypatch.setattr("app.services.business_details.charges_gst", lambda t, db: True)
    lines = [{"unit_price_paise": 100000, "qty": 1, "gst_rate": 5, "line_total_paise": 100000},
             {"unit_price_paise": 50000, "qty": 1, "gst_rate": 12, "line_total_paise": 50000}]
    assert deals.discounted_total("t1", lines, 15000, None) == 144900
    assert deals.discounted_total("t1", lines, 0, None) == deals._deal_total("t1", lines, None)


_CODE_QUOTE = [{"id": "d9", "stage": "awaiting_payment", "payment_link": "https://rzp.io/l/old", "coupon_id": "c1",
                "discount_paise": 49980, "total_paise": 449820, "link_expires_at": "2099-01-01T00:00:00+00:00",
                "items": [{"catalog_item_id": "sku-runner", "qty": 2, "name": "Runner X", "line_total_paise": 499800}]}]


def test_asking_again_resends_the_open_code_quote_without_rechecking_the_code(monkeypatch):
    shop = Shop(monkeypatch, existing=_CODE_QUOTE)
    monkeypatch.setattr(coupons, "find", lambda db, t, code: COUPON)
    # Its use is already counted: a fresh check would say "You've already used DIWALI10".
    monkeypatch.setattr(coupons, "check", lambda *a, **k: CouponCheck(False, 0, "You've already used DIWALI10", COUPON))
    out = run_shop([call("send_quote", item_ids=["sku-runner"], quantities=[2], coupon_code="DIWALI10")])
    assert not shop.created and not out.refusals
    assert "l/old" in out.quote_text and "DIWALI10: −₹499.80" in out.quote_text


def test_an_unknown_code_never_resends_an_open_quote_without_one(monkeypatch):
    existing = [{**_CODE_QUOTE[0], "coupon_id": None, "discount_paise": 0, "total_paise": 499800}]
    shop = Shop(monkeypatch, existing=existing)
    monkeypatch.setattr(coupons, "find", lambda db, t, code: None)
    monkeypatch.setattr(coupons, "check", lambda *a, **k: CouponCheck(False, 0, "That code doesn't work", None))
    out = run_shop([call("send_quote", item_ids=["sku-runner"], quantities=[2], coupon_code="NOPE1")])
    assert not shop.created and out.refusals == ("send_quote refused: That code doesn't work. Tell the customer.",)
