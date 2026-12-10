"""WhatsApp shop, step 1 (Task 6): placing an order from the shop page. The order goes through the real
orders.create_bill (on the orders fake), so it is a normal Anril order with its delivery and COD charge lines;
one press makes one order; short stock, an empty cart or a bad pincode stop it before anything is written;
the street of a saved address is filled in on the server; nothing reaches another customer's order."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import deals as deals_service
from app.services import orders, shop_orders
from app.services.shop_settings import ShopError
from tests.test_orders import OrdersFake, T

TOKEN = "tok-" + "y" * 28
LEAD = {"tenant_id": T, "lead_id": "lead-priya", "name": "Priya S", "phone": "+919840012345"}
SETTINGS = {"enabled": True, "banner_url": None, "categories": [], "return_policy": "",
            "delivery_charge_paise": 6000, "free_above_paise": 99900, "arrives_min_days": 3, "arrives_max_days": 5,
            "cod_enabled": True, "cod_charge_paise": 4000, "cod_max_paise": 300000}
ADDRESS = {"name": "Priya S", "phone": "98400 12345", "line1": "14 Race Course Road", "line2": "",
           "city": "Coimbatore", "state": "Tamil Nadu", "pincode": "641018"}
LINK = "https://rzp.io/l/shop1"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db():
    db = OrdersFake()
    db.add("catalog_items", id="kurti", tenant_id=T, name="Red cotton kurti", item_type="product", price_paise=89900,
           gst_rate=5, stock_quantity=None, status="ready")
    db.add("catalog_item_variants", id="kurti-l", tenant_id=T, catalog_item_id="kurti", size="L", colour="Red",
           stock_quantity=1, price_paise=None, sort_order=0)
    db.add("leads", id="lead-priya", tenant_id=T, phone="+919840012345", name="Priya S", deleted_at=None)
    db.add("leads", id="lead-other", tenant_id=T, phone="+919840099999", name="Kumar", deleted_at=None)
    db.rows("shop_carts").append({"tenant_id": T, "lead_id": "lead-priya",
                                  "lines": [{"item_id": "kurti", "variant_id": "kurti-l", "qty": 1}]})
    return db


@pytest.fixture(autouse=True)
def shop_env(db):
    async def made(tenant_id, deal_id, **kwargs):
        made.calls.append(kwargs)
        db.table("deals").update({"stage": "awaiting_payment", "payment_link": LINK}).eq("id", deal_id).execute()
        return {"payment_link": LINK}
    made.calls = []
    with patch.object(shop_orders, "get_shop_settings", return_value=dict(SETTINGS)), \
         patch.object(deals_service, "send_payment_link", AsyncMock(side_effect=made)), \
         patch.object(orders, "notify", AsyncMock(return_value={"sent": False})) as notify, \
         patch("app.services.shop_cod.ask_confirm", AsyncMock(return_value="buttons")) as ask, \
         patch("app.services.shop_orders.shop_pincode.lookup", return_value=None), \
         patch("app.services.payment_razorpay.online_ready", return_value=True), \
         patch.dict("os.environ", {"FRONTEND_URL": "https://shop.example"}):
        yield {"link_calls": made.calls, "notify": notify, "ask": ask}


def _place(db, **body):
    data = {"client_ref": "ref-shop-0001", "payment": "online", "address": dict(ADDRESS)}
    data.update(body)
    return run(shop_orders.place(db, T, LEAD, TOKEN, data))


def _deal(db):
    return db.rows("deals")[-1]


def test_place_online_creates_shop_order_with_delivery_line(db, shop_env):
    out = _place(db)
    deal = _deal(db)
    assert out == {"bill_token": deal["bill_token"], "pay_url": LINK, "payment": "online"}
    assert (deal["source"], deal["channel"], deal["shop_payment"], deal["handover"]) == ("whatsapp", "online", "online", "courier")
    assert deal["lead_id"] == "lead-priya" and deal["send_invoice_on_paid"] is True
    lines = {i["name"]: i for i in db.rows("deal_items")}
    assert lines["Delivery"]["unit_price_paise"] == 6000          # ₹899 is under the ₹999 free-delivery amount
    assert lines["Red cotton kurti"]["variant_id"] == "kurti-l"
    assert "Cash on delivery charge" not in lines
    assert deal["ship_to"]["line1"] == "14 Race Course Road" and deal["ship_to"]["phone"] == "9840012345"
    shop_env["notify"].assert_not_awaited()                     # the customer is on the page: no bill message
    assert db.rows("shop_carts")[0]["lines"] == []


def test_callback_url_points_to_order_page(db, shop_env):
    _place(db)
    deal = _deal(db)
    assert shop_env["link_calls"][0]["callback_url"] == f"https://shop.example/shop/{TOKEN}/order/{deal['bill_token']}"


def test_place_online_twice_same_ref_makes_one_order(db, shop_env):
    first = _place(db)
    second = _place(db)                                         # the cart is empty now: the same press is answered
    assert first == second and len(db.rows("deals")) == 1
    assert len(shop_env["link_calls"]) == 1


def test_another_customers_ref_is_refused(db):
    _place(db)
    with pytest.raises(ShopError):
        run(shop_orders.place(db, T, {**LEAD, "lead_id": "lead-other"}, TOKEN,
                              {"client_ref": "ref-shop-0001", "payment": "online", "address": dict(ADDRESS)}))


def test_place_rejects_short_stock(db):
    db.rows("shop_carts")[0]["lines"][0]["qty"] = 2
    with pytest.raises(ShopError) as e:
        _place(db)
    assert str(e.value) == "Only 1 left of Red cotton kurti (L / Red). Change the quantity to continue."
    assert db.rows("deals") == []


def test_place_rejects_empty_cart(db):
    db.rows("shop_carts")[0]["lines"] = []
    with pytest.raises(ShopError) as e:
        _place(db)
    assert str(e.value) == "Your cart is empty."
    assert db.rows("deals") == []


def test_place_rejects_bad_pincode(db):
    with pytest.raises(ShopError) as e:
        _place(db, address={**ADDRESS, "pincode": "041018"})
    assert str(e.value) == "Add a 6-digit pincode."
    assert db.rows("deals") == []


def test_saved_address_fills_street_server_side(db):
    db.rows("customer_addresses").append({"id": "addr-1", "tenant_id": T, "lead_id": "lead-priya", "name": "Priya S",
                                          "phone": "9840012345", "line1": "7 Saved Street", "line2": None,
                                          "city": "Coimbatore", "state": "Tamil Nadu", "pincode": "641018",
                                          "last_used_at": "2026-11-01T00:00:00+00:00"})
    _place(db, address={"saved_id": "addr-1"})
    assert _deal(db)["ship_to"]["line1"] == "7 Saved Street"


def test_other_customers_saved_address_is_refused(db):
    db.rows("customer_addresses").append({"id": "addr-x", "tenant_id": T, "lead_id": "lead-other", "name": "Kumar",
                                          "line1": "Elsewhere", "pincode": "600001"})
    with pytest.raises(ShopError):
        _place(db, address={"saved_id": "addr-x"})
    assert db.rows("deals") == []


def test_new_address_is_saved_for_next_time(db):
    _place(db)
    saved = db.rows("customer_addresses")
    assert len(saved) == 1 and saved[0]["lead_id"] == "lead-priya" and saved[0]["pincode"] == "641018"


def test_cart_kept_when_link_fails(db):
    from app.services.payment_razorpay import RazorpayKeysRejected
    with patch.object(deals_service, "send_payment_link", AsyncMock(side_effect=RazorpayKeysRejected("401"))):
        with pytest.raises(ShopError):
            _place(db)
    assert db.rows("deals") == []
    assert db.rows("shop_carts")[0]["lines"] == [{"item_id": "kurti", "variant_id": "kurti-l", "qty": 1}]


def test_place_cod_makes_unpaid_order_and_asks_to_confirm(db, shop_env):
    out = _place(db, payment="cod")
    deal = _deal(db)
    assert out["pay_url"] is None and out["payment"] == "cod"
    assert (deal["shop_payment"], deal["stage"], deal.get("payment_link")) == ("cod", "awaiting_payment", None)
    assert deal["cod_confirm_by"] and not deal.get("cod_confirmed_at")
    assert "Cash on delivery charge" in {i["name"] for i in db.rows("deal_items")}
    shop_env["ask"].assert_awaited_once()
    assert shop_env["link_calls"] == []


def test_cod_over_limit_is_refused(db):
    db.rows("catalog_item_variants")[0]["stock_quantity"] = 10
    db.rows("shop_carts")[0]["lines"][0]["qty"] = 4               # ₹3,596 + charges is over the ₹3,000 COD limit
    with pytest.raises(ShopError):
        _place(db, payment="cod")
    assert db.rows("deals") == []


def test_status_of_own_order(db):
    _place(db)
    deal = _deal(db)
    out = shop_orders.status(db, T, "lead-priya", deal["bill_token"])
    assert out["state"] == "waiting" and out["payment"] == "online"
    assert out["items"] == [{"name": "Red cotton kurti", "qty": 1}]


def test_status_of_other_leads_bill_404(db):
    _place(db)
    assert shop_orders.status(db, T, "lead-other", _deal(db)["bill_token"]) is None


def test_payable_matches_bill_total(db):
    out = shop_orders.payable(db, T, "lead-priya", dict(SETTINGS), "online")
    _place(db)
    assert out["total_paise"] == _deal(db)["total_paise"]


def test_create_bill_defaults_unchanged(db):
    with patch("app.services.inbound_lead.create_inbound_lead", return_value="lead-priya"):
        out = run(orders.create_bill(db, T, {"mode": "now", "phone": "9840012345", "method": "cash", "bill_type": "gst",
                                             "items": [{"catalog_item_id": "kurti", "variant_id": "kurti-l", "qty": 1}]}))
    deal = next(d for d in db.rows("deals") if d["id"] == out["order"]["id"])
    assert (deal["source"], deal["channel"], deal.get("shop_payment"), deal.get("ship_to")) == ("walk_in", "store", None, None)


# ── review fixes (Task 6, round 1) ─────────────────────────────────────────────

def _gst(include: bool, charges: bool):
    """Patch the shop's GST setup everywhere it is read (create_bill imports at call time)."""
    return [patch("app.services.business_details.prices_include_gst", return_value=include),
            patch("app.services.business_details.charges_gst", return_value=charges),
            patch.object(shop_orders, "prices_include_gst", return_value=include),
            patch.object(shop_orders, "charges_gst", return_value=charges)]


@pytest.mark.parametrize("include,charges", [(True, True), (False, True), (False, False)])
def test_payable_matches_bill_total_for_every_gst_setup(db, include, charges):
    patches = _gst(include, charges)
    for p in patches:
        p.start()
    try:
        shown = shop_orders.payable(db, T, "lead-priya", dict(SETTINGS), "online")["total_paise"]
        _place(db)
        assert shown == _deal(db)["total_paise"]
    finally:
        for p in patches:
            p.stop()


def test_cod_limit_checks_the_real_bill_total(db):
    # ₹2,697 of kurtis is under a ₹2,800 COD limit on shop prices, but 5% GST on top (₹2,832) takes the bill over it.
    db.rows("catalog_item_variants")[0]["stock_quantity"] = 10
    db.rows("shop_carts")[0]["lines"][0]["qty"] = 3
    settings = {**SETTINGS, "cod_charge_paise": 0, "free_above_paise": 0, "cod_max_paise": 280000}
    patches = _gst(False, True)
    for p in patches:
        p.start()
    try:
        with patch.object(shop_orders, "get_shop_settings", return_value=settings):
            assert shop_orders.payable(db, T, "lead-priya", settings, "online")["cod_allowed"] is False
            with pytest.raises(ShopError):
                _place(db, payment="cod")
    finally:
        for p in patches:
            p.stop()
    assert db.rows("deals") == []


def test_retry_while_link_is_being_made_says_wait(db):
    db.rows("deals").append({"id": "d-mid", "tenant_id": T, "lead_id": "lead-priya", "client_ref": "ref-shop-0001",
                             "stage": "quoted", "shop_payment": "online", "payment_link": None, "bill_token": "bt-mid"})
    with pytest.raises(ShopError) as e:
        _place(db)
    assert str(e.value) == shop_orders.IN_PROGRESS


def test_cod_retry_asks_to_confirm_once(db, shop_env):
    _place(db, payment="cod")
    _place(db, payment="cod")
    assert shop_env["ask"].await_count == 1
    assert len(db.rows("customer_addresses")) == 1


def test_cod_retry_finishes_an_order_whose_first_press_failed(db, shop_env):
    with patch.object(shop_orders.shop_cart, "clear", side_effect=RuntimeError("db blip")):
        with pytest.raises(RuntimeError):
            _place(db, payment="cod")
    # the order already has its clock (same insert); it just hasn't been asked yet
    assert shop_env["ask"].await_count == 0 and _deal(db)["cod_confirm_by"] and not _deal(db).get("cod_asked_at")
    _place(db, payment="cod")
    assert shop_env["ask"].await_count == 1 and _deal(db)["cod_asked_at"]
    assert db.rows("shop_carts")[0]["lines"] == []


def test_phone_with_leading_zero_and_long_city_are_cleaned(db):
    _place(db, address={**ADDRESS, "phone": "09840012345", "city": "C" * 200})
    ship = _deal(db)["ship_to"]
    assert ship["phone"] == "9840012345" and len(ship["city"]) == 80


def test_shop_order_gets_no_false_advance_note(db):
    with patch("app.services.order_quotes.advance_rule", return_value={"kind": "percent", "value": 50}), \
         patch("app.services.order_quotes.order_advance", return_value=44950):
        _place(db)
    assert not _deal(db).get("advance_note")


# ── review fixes (Task 6, round 2) ─────────────────────────────────────────────

def test_double_tap_mid_finish_asks_to_confirm_once(db, shop_env):
    """Press 2 lands after create_bill but before press 1 claimed the ask: still one ask."""
    _place(db, payment="cod")
    deal = _deal(db)
    deal["cod_asked_at"] = None                        # as if press 1 had not reached _finish_cod yet
    run(shop_orders._finish_cod(db, T, LEAD, deal))     # press 2 finishes it
    run(shop_orders._finish_cod(db, T, LEAD, dict(deal, cod_asked_at=None)))   # press 1 arrives late
    assert shop_env["ask"].await_count == 2           # 1 from the first place() + 1 from the claim; the late one skipped


def test_expired_link_retry_answers_without_a_pay_link(db):
    first = _place(db)
    _deal(db)["payment_link"] = None                   # expire_deal_link cleared it; the order still waits
    again = _place(db)
    assert again == {**first, "pay_url": None}


# ── production fixes F3 + F9 (live test on kelirsm, 2026-12-10) ─────────────────

def _hours_left(deal):
    from datetime import datetime, timezone
    return (datetime.fromisoformat(deal["cod_confirm_by"]) - datetime.now(timezone.utc)).total_seconds() / 3600


def test_cod_order_has_its_clock_from_the_moment_it_is_made(db):
    """No COD order can exist without a clock: it is written in the same insert as the order."""
    with patch.object(shop_orders, "_finish_cod", AsyncMock()):      # as if the server died right after
        _place(db, payment="cod")
    deal = _deal(db)
    assert 1.9 < _hours_left(deal) <= 2 and not deal.get("cod_asked_at")


def test_ask_is_claimed_by_cod_asked_at_and_sent_once(db, shop_env):
    _place(db, payment="cod")
    deal = _deal(db)
    assert deal["cod_asked_at"] and deal["cod_confirm_via"] == "whatsapp"
    run(shop_orders._finish_cod(db, T, LEAD, dict(deal)))            # a late second press
    assert shop_env["ask"].await_count == 1


def test_no_message_possible_gives_staff_a_day_and_page_says_we_will_call(db, shop_env):
    shop_env["ask"].return_value = "staff_alerted"
    _place(db, payment="cod")
    deal = _deal(db)
    assert deal["cod_confirm_via"] == "call" and 23.9 < _hours_left(deal) <= 24
    assert shop_orders.status(db, T, "lead-priya", deal["bill_token"])["state"] == "cod_call_confirm"


def test_ask_crash_still_leaves_an_order_staff_can_confirm(db, shop_env):
    shop_env["ask"].side_effect = RuntimeError("meta down")
    with patch("app.services.alert_events.shop_order_alert", return_value=1) as alert:
        _place(db, payment="cod")
    deal = _deal(db)
    assert deal["cod_confirm_via"] == "call" and 23.9 < _hours_left(deal) <= 24
    assert alert.call_args.kwargs["title"] == "Call to confirm a COD order"
    from app.services import shop_cod
    assert shop_cod.staff_confirm(db, T, deal["id"])["status"] == "confirmed"


def test_whatsapp_ask_keeps_the_wait_for_whatsapp_page(db, shop_env):
    _place(db, payment="cod")
    assert shop_orders.status(db, T, "lead-priya", _deal(db)["bill_token"])["state"] == "cod_waiting_confirm"


def test_a_real_checkout_cod_order_is_cancelled_by_the_timeout_job(db, shop_env):
    """End to end on the row create_bill really writes (it starts at delivery_status "working"): the job must
    still cancel it once its clock runs out, and leave it alone once staff mark it packed."""
    from datetime import datetime, timedelta, timezone
    from app.services import shop_cod
    _place(db, payment="cod")
    deal = _deal(db)
    later = datetime.fromisoformat(deal["cod_confirm_by"]) + timedelta(minutes=1)
    with patch("app.services.deals.mark_lost", return_value={"deal": {}}) as lost, \
         patch.object(shop_cod, "tell", AsyncMock(return_value=True)):
        deal["delivery_status"] = "ready"
        assert run(shop_cod.cancel_unconfirmed(now=later, db=db)) == 0
        deal["delivery_status"] = "working"
        assert run(shop_cod.cancel_unconfirmed(now=later, db=db)) == 1
    assert lost.call_args.args[1] == deal["id"]
