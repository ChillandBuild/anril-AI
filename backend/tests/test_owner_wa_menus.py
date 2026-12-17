"""Menus mode: the owner runs the business with taps, a typed number or their own words, and the AI is never
called. The Anril admin picks Menus or AI per business; nothing set means Menus."""
import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from owner_wa_kit import OTHER, OWNER, SHOP, add, connect, customer, item, picks, running, send_in, tap, text, world
from app.owner_wa import actions, menus


@pytest.fixture(autouse=True)
def no_catalogue_page_reads():
    with patch("app.routes.catalog.item_detail", AsyncMock(return_value={})):
        yield


def titles(phone) -> list[str]:
    return [r["title"] for r in phone.last["rows"]]


def price(db, name) -> int:
    return next(r for r in db.rows("catalog_items") if r["name"] == name)["price_paise"]


def restaurant(mode="menus"):
    db = world(mode=mode)
    connect(db)
    for name, rupees in (("Parotta", 2000), ("Egg Parotta", 3000), ("Kothu Parotta", 6000), ("Chicken Biryani", 18000)):
        item(db, name, rupees)
    return db


async def open_menu(db, phone, *path: str) -> None:
    """Type anything to get the main menu, then tap down the path."""
    await send_in(db, text("hi"))
    for title in path:
        await send_in(db, tap(phone.button(title)))


def order(db, name="Kumar", number=46, **more) -> dict:
    lead = customer(db, name)
    return add(db, "deals", **{"id": str(uuid.uuid4()), "tenant_id": SHOP, "deal_number": number, "order_code": f"AST-{1000 + number}",
                               "stage": "won", "lead_id": lead["id"], "total_paise": 22000, "paid_paise": 22000,
                               "handover": "pickup", "delivery_status": "working", "shop_payment": "online", **more})


# ── the switch ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["menus", None, "banana"])
async def test_on_menus_a_typed_sentence_gets_the_menu_and_never_reaches_the_ai(mode):
    db = restaurant(mode)
    with running(db) as phone:
        await send_in(db, text("parotta now 25"))
        assert {"Stock & prices", "Chats", "Reports"} <= set(titles(phone))
        phone.ai.assert_not_awaited()
        phone.chat.assert_not_awaited()
    assert price(db, "Parotta") == 2000


@pytest.mark.asyncio
async def test_on_ai_a_typed_sentence_still_goes_to_the_ai():
    db = restaurant("ai")
    with running(db, picks(("set_price", {"item": "parotta", "rupees": 25}))) as phone:
        await send_in(db, text("parotta now 25"))
        assert "Parotta: ₹20 → ₹25" in phone.last["text"]
        assert phone.ai.await_count == 1


@pytest.mark.asyncio
async def test_help_on_menus_is_the_menu():
    db = restaurant()
    with running(db) as phone:
        await send_in(db, text("help"))
        assert "Stock & prices" in titles(phone)
        phone.ai.assert_not_awaited()


@pytest.mark.asyncio
async def test_menu_taps_work_for_a_business_on_ai_too():
    db = restaurant("ai")
    with running(db) as phone:
        await send_in(db, tap("ow:m:home"))
        assert "Stock & prices" in titles(phone)
        phone.ai.assert_not_awaited()


# ── Taps + AI: a business on AI can use the menu too ─────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["menu", "Menu", "மெனு"])
async def test_on_ai_typing_menu_opens_the_tap_menu(word):
    db = restaurant("ai")
    with running(db) as phone:
        await send_in(db, text(word))
        assert {"Stock & prices", "Chats", "Reports"} <= set(titles(phone))
        phone.ai.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_ai_help_gives_the_examples_and_a_menu_button():
    db = restaurant("ai")
    with running(db) as phone:
        await send_in(db, text("help"))
        assert phone.last["text"].startswith("You can type things like")
        await send_in(db, tap(phone.button("Menu")))
        assert "Stock & prices" in titles(phone)
        phone.ai.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_ai_words_typed_inside_a_menu_step_stay_in_the_menu():
    db = restaurant("ai")
    with running(db) as phone:
        await send_in(db, text("menu"))
        for title in ("Stock & prices", "Change a price"):
            await send_in(db, tap(phone.button(title)))
        await send_in(db, text("egg parotta"))
        await send_in(db, text("35"))
        assert "Egg Parotta: ₹30 → ₹35" in phone.last["text"]
        phone.ai.assert_not_awaited()


# ── changing something with taps ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_price_by_taps_and_one_typed_number_then_yes_and_undo():
    db = restaurant()
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Change a price")
        assert "Parotta" in titles(phone) and "Chicken Biryani" in titles(phone)
        await send_in(db, tap(phone.button("Parotta")))
        assert "Parotta" in phone.last["text"] and "25" in phone.last["text"]       # "type the rupees, e.g. 25"
        await send_in(db, text("₹25"))
        assert "Parotta: ₹20 → ₹25" in phone.last["text"] and price(db, "Parotta") == 2000
        await send_in(db, tap(phone.button("Yes")))
        assert price(db, "Parotta") == 2500
        await send_in(db, tap(phone.button("Undo")))
        assert price(db, "Parotta") == 2000
        phone.ai.assert_not_awaited()
        phone.chat.assert_not_awaited()


@pytest.mark.asyncio
async def test_typing_part_of_a_name_finds_the_items_without_ai():
    db = restaurant()
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Change a price")
        await send_in(db, text("par"))
        assert sorted(titles(phone)) == ["Egg Parotta", "Kothu Parotta", "Parotta"]
        await send_in(db, tap(phone.button("Kothu Parotta")))
        await send_in(db, text("65"))
        assert "Kothu Parotta: ₹60 → ₹65" in phone.last["text"]
        phone.ai.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_name_with_one_match_skips_the_list():
    db = restaurant()
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Change a price")
        await send_in(db, text("biryani"))
        assert "Chicken Biryani" in phone.last["text"] and not phone.last["rows"]
        await send_in(db, text("190"))
        assert "Chicken Biryani: ₹180 → ₹190" in phone.last["text"]


@pytest.mark.asyncio
async def test_a_long_list_shows_nine_and_more():
    db = world(mode="menus")
    connect(db)
    for n in range(12):
        item(db, f"Sweet {n:02d}", 1000)
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Change a price")
        assert len(phone.last["rows"]) == 10 and titles(phone)[-1] == "More"
        await send_in(db, tap(phone.button("More")))
        assert titles(phone) == ["Sweet 09", "Sweet 10", "Sweet 11"]


@pytest.mark.asyncio
async def test_a_long_name_is_cut_in_the_title_and_whole_in_the_second_line():
    db = world(mode="menus")
    connect(db)
    item(db, "Hyderabadi Mutton Dum Biryani Family Pack", 65000)
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Change a price")
        row = phone.last["rows"][0]
        assert len(row["title"]) <= 24 and row["description"].startswith("Hyderabadi Mutton Dum Biryani Family Pack")


@pytest.mark.asyncio
async def test_another_businesss_item_tapped_is_not_found():
    db = restaurant()
    theirs = item(db, "Secret Halwa", 5000, tenant=OTHER)
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Change a price")
        await send_in(db, tap(f"ow:m:v:id:{theirs['id']}"))
        assert "can't find" in phone.last["text"]
        await send_in(db, text("40"))
        assert not any(r["kind"] == "buttons" and "Yes" in str(r["buttons"]) for r in phone.seen)
    assert theirs["price_paise"] == 5000


@pytest.mark.asyncio
async def test_a_word_instead_of_a_number_leaves_the_flow():
    db = restaurant()
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Change a price")
        await send_in(db, tap(phone.button("Parotta")))
        await send_in(db, text("undo"))
        assert phone.last["text"] == "There is nothing to undo."
        await send_in(db, text("25"))                                   # the flow is gone: back to the menu
        assert "Stock & prices" in titles(phone) and price(db, "Parotta") == 2000


@pytest.mark.asyncio
async def test_sold_out_lists_only_what_is_still_there_and_back_in_stock_asks_how_many():
    db = world(mode="menus")
    connect(db)
    item(db, "Parotta", 2000, stock=40), item(db, "Chicken Biryani", 18000, stock=0)
    db.add("stock_movements", tenant_id=SHOP, catalog_item_id=db.rows("catalog_items")[-1]["id"], delta=-5, reason="sale")
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Mark sold out")
        assert titles(phone) == ["Parotta"]
        await send_in(db, text("hi"))
        await send_in(db, tap(phone.button("Stock & prices")))
        await send_in(db, tap(phone.button("Back in stock")))
        assert titles(phone) == ["Chicken Biryani"]
        await send_in(db, tap(phone.button("Chicken Biryani")))
        assert "How many" in phone.last["text"]
        await send_in(db, text("20"))
        assert "Chicken Biryani: stock 0 → 20" in phone.last["text"]


# ── orders, chats, words ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_mark_ready_from_the_menu_tells_the_customer_like_the_alert_button():
    db = restaurant()
    made = order(db)
    with running(db) as phone, patch("app.services.orders.move_delivery",
                                      AsyncMock(return_value={"message": {"sent": True}})) as move:
        await open_menu(db, phone, "Orders", "Mark ready")
        await send_in(db, tap(phone.last["rows"][0]["id"]))
        assert "Order AST-1046 (Kumar, ₹220): ready." in phone.last["text"]
        move.assert_not_awaited()
        await send_in(db, tap(phone.button("Yes")))
    assert move.await_args.args[1:] == (SHOP, made["id"], "ready")
    assert "Kumar has been told on WhatsApp" in phone.last["text"]


@pytest.mark.asyncio
async def test_payment_received_asks_how_with_buttons():
    db = restaurant()
    order(db, paid_paise=0, stage="awaiting_payment")
    with running(db) as phone:
        await open_menu(db, phone, "Orders", "Payment received")
        await send_in(db, tap(phone.last["rows"][0]["id"]))
        assert [b["title"] for b in phone.last["buttons"]] == ["Cash", "UPI", "Card"]
        await send_in(db, tap(phone.button("UPI")))
        assert "₹220 received by UPI, fully paid" in phone.last["text"]


@pytest.mark.asyncio
async def test_a_reply_goes_word_for_word():
    db = restaurant()
    lead = customer(db, "Meena")
    with running(db) as phone, patch("app.routes.leads.send_human_message", AsyncMock()) as sent:
        await open_menu(db, phone, "Chats", "Reply to a customer")
        await send_in(db, tap(phone.button("Meena")))
        await send_in(db, text("Yes, OPEN till 10pm!! 🙏"))
        assert "“Yes, OPEN till 10pm!! 🙏”" in phone.last["text"]
        await send_in(db, tap(phone.button("Yes")))
    assert sent.await_args.args[0] == lead["id"] and sent.await_args.args[1].content == "Yes, OPEN till 10pm!! 🙏"


@pytest.mark.asyncio
async def test_ai_on_or_off_is_two_buttons():
    db = restaurant()
    customer(db, "Meena")
    with running(db) as phone:
        await open_menu(db, phone, "Chats", "AI on or off")
        await send_in(db, tap(phone.button("Meena")))
        await send_in(db, tap(phone.button("Off")))
        assert "AI replies for Meena: on → off" in phone.last["text"]


# ── which parts a business sees ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_clinic_sees_only_bookings_chats_and_reports():
    db = world(mode="menus")
    connect(db)
    db.add("booking_services", tenant_id=SHOP, name="Consultation")
    with running(db) as phone:
        await send_in(db, text("hello"))
        assert titles(phone) == ["Bookings", "Chats", "Reports"]
        await send_in(db, tap(phone.button("Reports")))
        assert "Sales today" not in titles(phone)


@pytest.mark.asyncio
async def test_an_area_the_business_does_not_use_is_not_shown_even_by_a_made_up_tap():
    db = world(mode="menus")
    connect(db)
    db.add("booking_services", tenant_id=SHOP, name="Consultation")
    with running(db) as phone:
        await send_in(db, tap("ow:m:a:property"))
        assert titles(phone) == ["Bookings", "Chats", "Reports"]


@pytest.mark.asyncio
async def test_a_made_up_tap_with_a_unicode_digit_is_too_old_not_a_crash():
    db = restaurant()
    order(db, paid_paise=0, stage="awaiting_payment")
    with running(db) as phone:
        await send_in(db, tap("ow:m:do:orders:²"))
        assert "too old" in phone.last["text"]
        await open_menu(db, phone, "Orders", "Payment received")
        await send_in(db, tap(phone.last["rows"][0]["id"]))
        await send_in(db, tap("ow:m:c:²"))
        assert "went wrong" not in phone.last["text"]


def test_every_change_is_in_a_menu_or_named_ai_only():
    in_menus = {e.action for area in menus.AREAS.values() for e in area.entries}
    assert set(actions.ACTIONS) - in_menus == menus.AI_ONLY == {"move_booking"}


# ── reports ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sales_today_is_a_fixed_sentence_with_no_ai():
    db = restaurant()
    summary = {"period": "today", "sales_count": 5, "sales_total_rupees": 1240.0,
               "top_items_by_quantity": [{"name": "Parotta", "qty": 12}, {"name": "Chicken Biryani", "qty": 4}],
               "unpaid_payment_links": [{"amount_rupees": 300.0}, {"amount_rupees": 180.0}], "low_stock_items": []}
    order(db)                                                           # the business takes orders
    with running(db) as phone, patch("app.services.deals_reports.sales_summary", return_value=summary):
        await open_menu(db, phone, "Reports", "Sales today")
        assert "5 orders, ₹1,240" in phone.last["text"] and "Parotta ×12" in phone.last["text"]
        assert "2 orders, ₹480" in phone.last["text"]
        phone.ai.assert_not_awaited()
        phone.chat.assert_not_awaited()


@pytest.mark.parametrize("mode,shown", [("menus", "menus"), ("ai", "ai"), (None, "menus")])
def test_the_owners_settings_page_and_welcome_follow_the_mode(mode, shown):
    from app.owner_wa import inbound
    from app.routes import owner_whatsapp as route
    db = world(mode=mode)
    connect(db)
    with running(db):
        assert route.status({"tenant_id": SHOP, "user_id": OWNER, "role": "owner"})["mode"] == shown
    said = inbound.welcome("Meena Foods", shown).text
    assert "Type *menu*" in said and ("*help* for examples" in said) == (shown == "ai")


# ── found in review ───────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("typed", ["nan", "inf", "1e999"])
async def test_a_number_that_is_not_a_real_number_leaves_the_flow_quietly(typed):
    db = restaurant()
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Change a price")
        await send_in(db, tap(phone.button("Parotta")))
        await send_in(db, text(typed))
        assert "went wrong" not in phone.last["text"] and price(db, "Parotta") == 2000


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["cancel", "no", "ok"])
async def test_stopping_a_menu_never_answers_an_older_card(word):
    db = restaurant()
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Change a price")
        await send_in(db, tap(phone.button("Parotta")))
        await send_in(db, text("25"))                                   # card 1 is open
        await send_in(db, text("hi"))
        await send_in(db, tap(phone.button("Stock & prices")))
        await send_in(db, tap(phone.button("Change a price")))
        await send_in(db, tap(phone.button("Egg Parotta")))
        await send_in(db, text(word))
        assert "stopped" in phone.last["text"]
        assert [r["status"] for r in db.rows("owner_wa_actions")] == ["open"] and price(db, "Parotta") == 2000


@pytest.mark.asyncio
async def test_back_in_stock_for_one_size_asks_the_size_then_how_many():
    db = world(mode="menus")
    connect(db)
    saree = item(db, "Silk Saree", 250000, stock=0)
    medium = add(db, "catalog_item_variants", id=str(uuid.uuid4()), tenant_id=SHOP, catalog_item_id=saree["id"],
                 size="M", colour=None, stock_quantity=0, price_paise=None)
    with running(db) as phone:
        await open_menu(db, phone, "Stock & prices", "Back in stock")
        await send_in(db, tap(phone.button("Silk Saree")))
        assert titles(phone) == ["M"]
        await send_in(db, tap(phone.last["rows"][0]["id"]))
        assert "How many" in phone.last["text"]
        await send_in(db, text("5"))
        assert "Silk Saree (M): stock 0 → 5" in phone.last["text"]
    assert medium["stock_quantity"] == 0


@pytest.mark.asyncio
async def test_new_leads_this_week_is_an_exact_count():
    from owner_wa_kit import iso
    db = restaurant()
    for n in range(3):
        customer(db, f"New {n}", created_at=iso(minutes=1))
    customer(db, "Old", created_at=iso(days=40))
    customer(db, "Gone", created_at=iso(minutes=1), deleted_at=iso(minutes=1))
    with running(db) as phone:
        await open_menu(db, phone, "Reports", "New leads this week")
        assert phone.last["text"] == "New leads this week (since Monday): 3."
