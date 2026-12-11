"""WhatsApp shop, production fixes F1 + F8 (live test on kelirsm, 2026-12-10), customer side:
- checkout offers only the ways the business can take money: no "Pay online" without Razorpay, and an online
  order is refused before any order (or order number) is made;
- a COD customer may pay online before the order ships ("Pay online now" on their order page) when online
  payment works, and the COD charge comes off, but only when that online payment actually arrives: an
  abandoned link changes nothing, and a staff pay link at the door (full amount) keeps the charge."""
from unittest.mock import AsyncMock, patch

import pytest

from app.routes import intake
from app.services import deals as deals_service
from app.services import payment_razorpay, shop_orders
from app.services.shop_settings import ShopError
from tests.test_orders import T
from tests.test_shop_orders import LEAD, LINK, TOKEN, _deal, _place, db, run, shop_env  # noqa: F401  (fixtures)

PRIYA = "lead-priya"


def _offline(online: bool):
    return patch.object(payment_razorpay, "online_ready", return_value=online)


def _cod_order(db, **change):
    _place(db, payment="cod")
    deal = _deal(db)
    deal.update(change)
    return deal


def _charge(db):
    return next(i for i in db.rows("deal_items") if i["name"] == "Cash on delivery charge")


# ── F8: checkout ──────────────────────────────────────────────────────────────

def test_online_order_refused_before_anything_is_made_when_online_payment_is_off(db):
    with _offline(False), pytest.raises(ShopError, match="choose cash on delivery"):
        _place(db, payment="online")
    assert db.rows("deals") == []                      # no order, so no order number used up
    assert db.rows("shop_carts")[0]["lines"]           # the cart is still there


def test_checkout_says_whether_online_payment_is_offered(db):
    with patch.object(shop_orders, "get_shop_settings"), _offline(False):
        from tests.test_shop_orders import SETTINGS
        out = shop_orders.payable(db, T, PRIYA, dict(SETTINGS), "cod")
    assert out["online_allowed"] is False and out["cod_allowed"] is True


# ── F1: a COD customer pays online before it ships ────────────────────────────

def test_order_page_offers_pay_online_with_the_cod_charge_taken_off(db):
    deal = _cod_order(db)
    with _offline(True):
        out = shop_orders.status(db, T, PRIYA, deal["bill_token"])
    assert out["can_pay_online"] is True
    assert out["pay_online_paise"] == deal["total_paise"] - 4000      # ₹40 charge (GST is inside the price here)


@pytest.mark.parametrize("change, online", [
    ({}, False),                                                  # Razorpay not set up: no button at all
    ({"delivery_status": "shipped"}, True),                       # already on the way: pay the driver
    ({"stage": "lost"}, True),
    ({"stage": "won", "paid_paise": 1}, True),
])
def test_order_page_offers_no_pay_online_when_it_cannot_work(db, change, online):
    deal = _cod_order(db, **change)
    with _offline(online):
        out = shop_orders.status(db, T, PRIYA, deal["bill_token"])
    assert out["can_pay_online"] is False and out.get("pay_online_paise") is None


def test_pay_online_makes_a_link_for_the_total_without_the_cod_charge(db, shop_env):
    deal = _cod_order(db)
    total = deal["total_paise"]
    with _offline(True):
        out = run(shop_orders.pay_online(db, T, LEAD, TOKEN, deal["bill_token"]))
    assert out == {"pay_url": LINK}
    call = shop_env["link_calls"][-1]
    assert call["amount_paise"] == total - 4000 and call["send_whatsapp_message"] is False
    assert call["callback_url"].endswith(f"/order/{deal['bill_token']}")
    assert deal["total_paise"] == total and _charge(db)            # nothing changes until the money arrives


@pytest.mark.parametrize("change, online", [({}, False), ({"delivery_status": "shipped"}, True)])
def test_pay_online_refused_when_not_offered(db, change, online):
    deal = _cod_order(db, **change)
    with _offline(online), pytest.raises(ShopError):
        run(shop_orders.pay_online(db, T, LEAD, TOKEN, deal["bill_token"]))


def test_another_customer_cannot_pay_online_for_this_order(db):
    deal = _cod_order(db)
    with _offline(True), pytest.raises(ShopError, match="not found"):
        run(shop_orders.pay_online(db, T, {**LEAD, "lead_id": "lead-other"}, TOKEN, deal["bill_token"]))


@pytest.fixture(autouse=True)
def _registered_for_gst():
    """These bills carry GST: a shop with a GSTIN (without one its bills are Simple, business_details.charges_gst)."""
    with patch("app.services.business_details.charges_gst", return_value=True), \
         patch.object(shop_orders, "charges_gst", return_value=True):
        yield


def test_paid_online_amount_takes_the_cod_charge_off_the_bill(db):
    deal = _cod_order(db)
    total, gst = deal["total_paise"], deal["gst_paise"]
    assert shop_orders.waive_cod_charge_if_paid_online(db, T, deal["id"], total - 4000) is True
    assert deal["total_paise"] == total - 4000 and deal["gst_paise"] == gst - 190      # the ₹1.90 GST inside the ₹40 charge
    assert all(i["name"] != "Cash on delivery charge" for i in db.rows("deal_items"))
    assert shop_orders.waive_cod_charge_if_paid_online(db, T, deal["id"], total - 4000) is False   # a retry


def test_full_amount_paid_at_the_door_keeps_the_cod_charge(db):
    deal = _cod_order(db)
    total = deal["total_paise"]
    assert shop_orders.waive_cod_charge_if_paid_online(db, T, deal["id"], total) is False
    assert deal["total_paise"] == total and _charge(db)


def test_online_order_or_another_business_is_never_touched(db):
    deal = _cod_order(db)
    total = deal["total_paise"]
    assert shop_orders.waive_cod_charge_if_paid_online(db, "tenant-2", deal["id"], total - 4000) is False
    deal["shop_payment"] = "online"
    assert shop_orders.waive_cod_charge_if_paid_online(db, T, deal["id"], total - 4000) is False
    assert deal["total_paise"] == total


@pytest.mark.asyncio
async def test_the_paid_webhook_waives_the_charge_before_recording_the_payment():
    """Order matters: record_payment marks the order paid only when the payment covers the (new) total."""
    calls = []
    paid = {"payload": {"payment": {"entity": {"id": "pay_1", "amount": 100}}}}
    with patch.object(intake, "_waive_cod_charge", side_effect=lambda *a: calls.append("waive")), \
         patch("app.services.deals.record_payment",
               side_effect=lambda *a, **k: calls.append("record") or {"status": "duplicate"}):
        await intake._handle_deal_payment_event(paid, "payment_link.paid", "d1", "t1")
    assert calls == ["waive", "record"]


def test_charge_waiver_when_gst_is_added_on_top(db):
    """A business whose prices exclude GST: the charge and its own 5% GST both come off."""
    with patch("app.services.business_details.prices_include_gst", return_value=False), \
         patch.object(shop_orders, "prices_include_gst", return_value=False):
        deal = _cod_order(db)
        total, gst = deal["total_paise"], deal["gst_paise"]
        with _offline(True):
            assert shop_orders.status(db, T, PRIYA, deal["bill_token"])["pay_online_paise"] == total - 4200
        assert shop_orders.waive_cod_charge_if_paid_online(db, T, deal["id"], total - 4200) is True
    assert deal["total_paise"] == total - 4200 and deal["gst_paise"] == gst - 200


def test_a_bill_that_does_not_rebuild_to_its_total_is_never_changed(db):
    deal = _cod_order(db)
    deal["total_paise"] += 1                      # edited by hand, or the GST setting changed since
    total = deal["total_paise"]
    with _offline(True):
        assert shop_orders.status(db, T, PRIYA, deal["bill_token"])["pay_online_paise"] == total   # full amount
    assert shop_orders.waive_cod_charge_if_paid_online(db, T, deal["id"], total - 4000) is False
    assert deal["total_paise"] == total


def test_a_failed_line_delete_puts_the_total_back(db):
    """The waiver writes the total, then deletes the charge line: if that delete fails the bill's lines would
    no longer add up to its total, so the total goes back (the payment then records as part-paid)."""
    from tests.fake_supabase import _Query
    deal = _cod_order(db)
    total, gst = deal["total_paise"], deal["gst_paise"]

    def broken(self, **kw):
        raise RuntimeError("network down")
    with patch.object(_Query, "delete", broken), pytest.raises(RuntimeError):
        shop_orders.waive_cod_charge_if_paid_online(db, T, deal["id"], total - 4000)
    assert deal["total_paise"] == total and deal["gst_paise"] == gst
    assert any(i["name"] == "Cash on delivery charge" for i in db.rows("deal_items"))
