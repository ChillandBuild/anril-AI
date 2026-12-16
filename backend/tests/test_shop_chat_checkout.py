"""Part 2, step 5: checkout inside the chat. Order -> Delivery or Pick up -> the address (a saved one, or typed in
one message with the pincode) -> Pay online / Cash on delivery / Pay at the shop. The order goes through the same
order path as the web shop (shop_orders), so prices, GST, stock and the COD clock are the same. In chat the
Cash on delivery / Pay at the shop tap IS the confirmation (Prem, 2026-12-16): no second Confirm / Cancel ask.
Pickup has no delivery charge and no COD charge; Pay at the shop follows the COD on/off and limit."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import deals as deals_service
from app.services import orders, shop_cart, shop_chat, shop_chat_menu, shop_orders
from tests.test_orders import OrdersFake, T

LEAD, PHONE = "lead-priya", "+919840012345"
SETTINGS = {"enabled": True, "banner_url": None, "categories": [], "return_policy": "",
            "delivery_charge_paise": 6000, "free_above_paise": None, "arrives_min_days": 3, "arrives_max_days": 5,
            "cod_enabled": True, "cod_charge_paise": 4000, "cod_max_paise": None,
            "pickup_enabled": False, "pickup_address": "", "accept_first": False, "accept_wait_minutes": 120}
PICKUP = {**SETTINGS, "pickup_enabled": True, "pickup_address": "Meena Books, 3 Gandhi Road, Salem"}
LINK = "https://rzp.io/l/chat1"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db():
    db = OrdersFake()
    db.add("catalog_items", id="geo", tenant_id=T, name="Geometry box", item_type="product", price_paise=8000,
           gst_rate=0, stock_quantity=5, status="ready")
    db.add("leads", id=LEAD, tenant_id=T, phone=PHONE, name="Priya S", deleted_at=None)
    db.add("leads", id="lead-other", tenant_id=T, phone="+919840099999", name="Kumar", deleted_at=None)
    db.rows("shop_carts").append({"tenant_id": T, "lead_id": LEAD, "lines": [{"item_id": "geo", "variant_id": None, "qty": 2}]})
    return db


@pytest.fixture
def env(db):
    async def made(tenant_id, deal_id, **kwargs):
        db.table("deals").update({"stage": "awaiting_payment", "payment_link": LINK}).eq("id", deal_id).execute()
        return {"payment_link": LINK}
    said = []

    def sender(answer):
        async def send(*args, **kwargs):
            said.append(args[1] if len(args) > 1 else kwargs.get("body_text"))
            return answer
        return AsyncMock(side_effect=send)
    sent = {"buttons": sender({"messages": [{"id": "wamid.b"}]}), "list": sender({"messages": [{"id": "wamid.l"}]}),
            "url": sender({"messages": [{"id": "wamid.u"}]}), "text": sender("wamid.t"), "said": said}
    with patch.object(deals_service, "send_payment_link", AsyncMock(side_effect=made)), \
         patch.object(orders, "notify", AsyncMock(return_value={"sent": False})), \
         patch("app.services.shop_cod.ask_confirm", AsyncMock(return_value="buttons")) as ask, \
         patch("app.services.alert_events.shop_order_new", MagicMock()) as alert, \
         patch("app.services.shop_orders.shop_pincode.lookup", return_value={"city": "Coimbatore", "state": "Tamil Nadu"}), \
         patch("app.services.payment_razorpay.online_ready", return_value=True), \
         patch("app.services.meta_cloud.send_interactive_buttons", sent["buttons"]), \
         patch("app.services.meta_cloud.send_list_message", sent["list"]), \
         patch("app.services.meta_cloud.send_cta_url_message", sent["url"]), \
         patch("app.services.ai_reply.send_whatsapp", sent["text"]), \
         patch.object(shop_chat, "_automatic_allowed", return_value=True), \
         patch.object(shop_chat, "_shop_name", return_value="Meena Books"), \
         patch.object(shop_chat_menu.meta_catalog, "connection", return_value=None), \
         patch("app.services.shop_settings.order_mode", return_value="chat"), \
         patch.dict("os.environ", {"FRONTEND_URL": "https://shop.example"}):
        yield {**sent, "ask": ask, "alert": alert}


def say(db, payload="", text="", settings=SETTINGS):
    with patch.object(shop_chat, "get_shop_settings", return_value=dict(settings)), \
         patch.object(shop_orders, "get_shop_settings", return_value=dict(settings)), \
         patch("app.services.shop_settings.get_shop_settings", return_value=dict(settings)):
        return run(shop_chat.handle(db, T, LEAD, PHONE, payload, text, False))


def buttons(env) -> list[tuple[str, str]]:
    return [(b["id"], b["title"]) for b in env["buttons"].call_args.args[2]]


def titles(env) -> list[str]:
    return [t for _, t in buttons(env)]


def last_words(env) -> str:
    return env["said"][-1] if env["said"] else ""


def tap(db, env, title, settings=SETTINGS):
    """Tap the button with this title on the last button message."""
    payload = next(i for i, t in buttons(env) if t == title)
    return say(db, payload, settings=settings)


def deals(db) -> list[dict]:
    return db.rows("deals")


def test_order_with_pickup_on_asks_delivery_or_pick_up(db, env):
    assert say(db, "shop:order", settings=PICKUP) is True
    assert titles(env) == ["Delivery", "Pick up"] and "3 Gandhi Road" in last_words(env)


def test_order_with_pickup_off_asks_for_the_address(db, env):
    say(db, "shop:order")
    assert "pincode" in last_words(env).lower() and not env["buttons"].called


def test_typed_address_then_cash_on_delivery_places_a_confirmed_order_without_a_second_ask(db, env):
    say(db, "shop:order")
    assert say(db, text="14 Race Course Road, Coimbatore 641018") is True
    assert titles(env) == ["Pay online", "Cash on delivery"] and "₹160" in last_words(env)
    tap(db, env, "Cash on delivery")
    [deal] = deals(db)
    assert (deal["shop_payment"], deal["handover"], deal["source"]) == ("cod", "courier", "whatsapp")
    assert deal["cod_confirmed_at"] and deal["ship_to"]["pincode"] == "641018"
    assert deal["ship_to"]["line1"] == "14 Race Course Road, Coimbatore" and deal["ship_to"]["phone"] == "9840012345"
    assert not env["ask"].called and env["alert"].called                  # the tap was the confirm; owner told
    assert shop_cart.get_lines(db, T, LEAD) == [] and "confirmed" in last_words(env)
    names = {i["name"] for i in db.rows("deal_items")}
    assert {"Delivery", shop_orders.COD_CHARGE_LINE} <= names


def test_pick_up_has_no_delivery_or_cod_charge_and_pays_at_the_shop(db, env):
    say(db, "shop:order", settings=PICKUP)
    tap(db, env, "Pick up", settings=PICKUP)
    assert titles(env) == ["Pay online", "Pay at the shop"]
    tap(db, env, "Pay at the shop", settings=PICKUP)
    [deal] = deals(db)
    assert (deal["shop_payment"], deal["handover"]) == ("cod", "pickup") and not deal.get("ship_to")
    assert deal["cod_confirmed_at"] and int(deal["total_paise"]) == 16000
    assert {i["name"] for i in db.rows("deal_items")} == {"Geometry box"}
    assert "pick" in last_words(env).lower()


def test_pay_at_the_shop_follows_cod_being_off(db, env):
    off = {**PICKUP, "cod_enabled": False}
    say(db, "shop:order", settings=off)
    tap(db, env, "Pick up", settings=off)
    assert titles(env) == ["Pay online"]


def test_pay_online_sends_the_payment_link(db, env):
    say(db, "shop:order")
    say(db, text="14 Race Course Road, Coimbatore 641018")
    tap(db, env, "Pay online")
    [deal] = deals(db)
    assert deal["shop_payment"] == "online" and not env["ask"].called
    assert env["url"].call_args.kwargs["button_url"] == LINK and "to pay" in last_words(env)


def test_the_pay_button_tapped_twice_makes_one_order(db, env):
    say(db, "shop:order")
    say(db, text="14 Race Course Road, Coimbatore 641018")
    payload = next(i for i, t in buttons(env) if t == "Cash on delivery")
    say(db, payload)
    say(db, payload)
    assert len(deals(db)) == 1 and "already" in last_words(env)


def test_an_address_without_a_pincode_is_asked_again_and_a_question_goes_to_the_normal_reply(db, env):
    say(db, "shop:order")
    assert say(db, text="14 Race Course Road, Coimbatore") is True
    assert "6-digit pincode" in last_words(env)
    assert say(db, text="do you deliver to Ooty?") is False
    assert deals(db) == []


def test_a_saved_address_is_offered_and_used(db, env):
    db.add("customer_addresses", id="addr-1", tenant_id=T, lead_id=LEAD, name="Priya S", phone="9840012345",
           line1="7 Lake View", line2=None, city="Salem", state="Tamil Nadu", pincode="636001",
           last_used_at="2026-12-01T00:00:00+00:00")
    say(db, "shop:order")
    rows = [r for s in env["list"].call_args.args[3] for r in s["rows"]]
    assert [r["title"] for r in rows] == ["Priya S", "New address"]
    say(db, rows[0]["id"])
    tap(db, env, "Cash on delivery")
    assert deals(db)[0]["ship_to"]["line1"] == "7 Lake View"


def test_another_customers_saved_address_is_refused(db, env):
    db.add("customer_addresses", id="addr-k", tenant_id=T, lead_id="lead-other", name="Kumar", phone="9840099999",
           line1="1 Other St", line2=None, city="Salem", state="Tamil Nadu", pincode="636002",
           last_used_at="2026-12-01T00:00:00+00:00")
    say(db, "shop:order")
    assert say(db, "shop:addr:addr-k") is True
    assert "gone" in last_words(env) and not env["buttons"].called


def test_an_old_pay_button_after_the_checkout_ended_places_nothing(db, env):
    assert say(db, "shop:pay:" + "a" * 32 + ":cod") is True
    assert deals(db) == [] and "Order" in titles(env)


def test_an_empty_cart_cannot_be_ordered(db, env):
    shop_cart.clear(db, T, LEAD)
    say(db, "shop:order")
    assert "empty" in last_words(env).lower() and deals(db) == []


@pytest.mark.parametrize("answer", [{"status": "not_open", "short": []}, RuntimeError("rpc down")])
def test_cod_the_database_did_not_confirm_is_placed_not_confirmed_and_staff_asked_to_call(db, env, answer):
    say(db, "shop:order")
    say(db, text="14 Race Course Road, Coimbatore 641018")
    confirm = MagicMock(side_effect=answer) if isinstance(answer, Exception) else MagicMock(return_value=answer)
    with patch("app.services.shop_cod.confirm", confirm), \
         patch("app.services.alert_events.shop_order_alert", MagicMock()) as staff:
        assert tap(db, env, "Cash on delivery") is not False
    [deal] = deals(db)
    assert not deal.get("cod_confirmed_at")
    words = last_words(env)
    assert "confirmed" not in words and "will confirm" in words
    assert staff.call_count == 1 and "Mark COD confirmed" in staff.call_args.kwargs["text"]


def test_a_long_cart_still_shows_the_total_and_how_to_pay_within_whatsapps_limit(db, env):
    lines = []
    for i in range(30):
        db.add("catalog_items", id=f"pen{i}", tenant_id=T, name=f"Gel pen blue fine tip {i:02d}", item_type="product",
               price_paise=2000, gst_rate=0, stock_quantity=9, status="ready")
        lines.append({"item_id": f"pen{i}", "variant_id": None, "qty": 2})
    db.rows("shop_carts")[0]["lines"] = lines
    say(db, "shop:order")
    say(db, text="14 Race Course Road, Coimbatore 641018")
    words = last_words(env)
    assert len(words) <= 1024 and "How would you like to pay?" in words and "Total: ₹" in words
    assert "Deliver to: 14 Race Course Road" in words and "more" in words
