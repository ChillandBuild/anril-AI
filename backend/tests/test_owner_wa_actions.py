"""Orders, stock, bookings, property and courses from WhatsApp: the card is right, and the real services are
called with this business and this owner."""
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from owner_wa_kit import OTHER, OWNER, SHOP, add, customer, item, world
from app.owner_wa import actions
from app.owner_wa.actions import bookings, chats, listings, shop
from app.owner_wa.actions.base import Ask, Owner, Refused
from app.services.reports_common import IST, today_ist


@pytest.fixture
def o():
    actions._parts.clear()
    return Owner(world(), SHOP, OWNER)


def order(o, name="Lakshmi", number=43, **more) -> dict:
    lead = customer(o.db, name)
    return add(o.db, "deals", **{"id": str(uuid.uuid4()), "tenant_id": SHOP, "deal_number": number, "order_code": f"MF-{number:04d}", "stage": "won",
                                 "lead_id": lead["id"], "total_paise": 54000, "paid_paise": 54000, "handover": "courier",
                                 "delivery_status": "working", "shop_payment": "online", **more})


# ── orders ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("message,said", [({"sent": True}, "has been told on WhatsApp"),
                                          ({"sent": False, "reason": "opted_out"}, "was NOT told: they asked for no messages"),
                                          ({"sent": False, "reason": "other"}, "was NOT told")])
async def test_ready_says_what_really_happened_to_the_customers_message(o, message, said):
    made = order(o)
    step = shop._prepare_move("ready")(o, {"order": "43"})
    assert step.line.startswith("Order MF-0043 (Lakshmi, ₹540): ready.")
    with patch("app.services.orders.move_delivery", AsyncMock(return_value={"message": message})) as move:
        done = await shop.run_move(o, step.params)
    assert move.await_args.args[1:] == (SHOP, made["id"], "ready") and move.await_args.kwargs["user_id"] == OWNER
    assert said in done.text and done.undo is None


@pytest.mark.asyncio
async def test_an_order_is_found_by_customer_and_not_moved_twice(o):
    made = order(o)
    order(o, "Ravi", 44, delivery_status="delivered")
    step = shop._prepare_move("ready")(o, {"order": "lakshmi"})
    made["delivery_status"] = "ready"
    with patch("app.services.orders.move_delivery", AsyncMock()) as move, pytest.raises(Refused, match="meantime"):
        await shop.run_move(o, step.params)
    move.assert_not_awaited()
    with pytest.raises(Refused, match="already ready"):
        shop._prepare_move("ready")(o, {"order": "MF-0043"})
    with pytest.raises(Ask):
        shop._prepare_move("ready")(o, {"order": "99"})
    with pytest.raises(Ask, match="courier"):
        shop._prepare_move("shipped")(o, {"order": "43"})


def stages(db, *names):
    import json
    rows = [{"name": n, "tell_customer": True, "message": ""} for n in names]
    db.add("app_settings", tenant_id=SHOP, key="orders_settings", value=json.dumps({"stages": rows}))
    return patch("app.config_dynamic.get_setting", side_effect=lambda key, fallback=None, tenant_id=None: next(
        (r["value"] for r in db.rows("app_settings") if r["key"] == key and r["tenant_id"] == tenant_id), fallback))


@pytest.mark.asyncio
async def test_an_order_goes_to_its_next_stage_or_the_one_named(o):
    made = order(o, handover="pickup")
    with stages(o.db, "Cutting", "Stitching", "Trial"):
        assert "stages" in actions.parts_in_use(o)
        step = shop.prepare_stage(o, {"order": "43"})
        assert step.line == "Order MF-0043 (Lakshmi): Cutting → Stitching. Lakshmi gets a WhatsApp message."
        assert shop.prepare_stage(o, {"order": "43", "stage": "trial"}).params["to"] == "Trial"
        with pytest.raises(Ask, match="Cutting, Stitching, Trial"):
            shop.prepare_stage(o, {"order": "43", "stage": "Painting"})
        with patch("app.services.orders.move_delivery", AsyncMock(return_value={"message": {"sent": True}})) as move:
            done = await shop.run_stage(o, step.params)
        assert move.await_args.args[1:] == (SHOP, made["id"], "working") and move.await_args.kwargs["stage"] == "Stitching"
        assert done.text == "Order MF-0043 is now at Stitching. Lakshmi has been told on WhatsApp."
        made.update({"work_stage": "Trial", "work_stage_pos": 2})
        with pytest.raises(Refused, match="last stage"):
            shop.prepare_stage(o, {"order": "43"})
        with pytest.raises(Refused, match="meantime"):
            await shop.run_stage(o, step.params)
        assert "· Trial ·" in (await shop.open_orders(o, {})).text


def test_a_business_with_one_stage_is_never_offered_stages(o):
    order(o)
    with stages(o.db, "Packing"):
        assert "order_stage" not in {a.name for a in actions.offered(o)}


@pytest.mark.asyncio
async def test_cash_is_recorded_for_what_is_owed_and_never_more(o):
    made = order(o, paid_paise=0, stage="awaiting_payment")
    step = shop.prepare_paid(o, {"order": "43"})
    assert step.line == "Order MF-0043 (Lakshmi): ₹540 received by cash, fully paid"
    with pytest.raises(Refused, match="Only ₹540"):
        shop.prepare_paid(o, {"order": "43", "rupees": 600})
    with patch("app.services.orders.take_payment", AsyncMock()) as take:
        await shop.run_paid(o, step.params)
        assert take.await_args.args[1:] == (SHOP, made["id"], 54000, "cash")
        made["paid_paise"] = 10000
        with pytest.raises(Refused, match="meantime"):
            await shop.run_paid(o, step.params)
        assert take.await_count == 1


@pytest.mark.asyncio
async def test_open_orders_lists_only_this_business(o):
    order(o)
    add(o.db, "deals", tenant_id=OTHER, deal_number=1, stage="won", total_paise=1, paid_paise=0, delivery_status="working")
    said = (await shop.open_orders(o, {})).text
    assert said == "1 open order:\nMF-0043 · Lakshmi · ₹540 · to pack · paid"


# ── stock ─────────────────────────────────────────────────────────────────────

def test_sizes_are_asked_for_and_sold_out_covers_them_all(o):
    saree = item(o.db, "Cotton Saree", 90000)
    for size, n in (("Red", 2), ("Blue", 0)):
        add(o.db, "catalog_item_variants", tenant_id=SHOP, catalog_item_id=saree["id"], size=None, colour=size, stock_quantity=n, price_paise=None)
    with pytest.raises(Ask) as e:
        shop.prepare_set_stock(o, {"item": "cotton saree", "quantity": 5})
    assert [c[1] for c in e.value.choices] == ["Red", "Blue"] and e.value.param == "size"
    assert shop.prepare_set_stock(o, {"item": "cotton saree", "size": "red", "quantity": 5}).line == "Cotton Saree (Red): stock 2 → 5"
    assert shop.prepare_sold_out(o, {"item": "cotton saree"}).line == "Cotton Saree (Red): stock 2 → sold out"   # Blue already is


@pytest.mark.asyncio
async def test_two_sizes_change_together_or_say_which_one_did_not(o):
    saree = item(o.db, "Cotton Saree", 90000)
    sizes = [add(o.db, "catalog_item_variants", id=str(uuid.uuid4()), tenant_id=SHOP, catalog_item_id=saree["id"], size=None, colour=c,
                 stock_quantity=2, price_paise=None) for c in ("Red", "Blue")]
    step = shop.prepare_sold_out(o, {"item": "cotton saree"})
    with patch("app.routes.catalog.correct_stock", AsyncMock(side_effect=[None, RuntimeError("down")])):
        done = await shop.run_set(o, step.params)
    assert done.text == "Cotton Saree (Red): sold out\nCotton Saree (Blue): NOT changed, please try that one again"
    assert [u["label"] for u in done.undo[0]["params"]["set"]] == ["Cotton Saree (Red)"]
    both = {**step.params, "set": [{**t, "to": 5} for t in step.params["set"]]}
    sizes[1]["stock_quantity"] = 1
    with patch("app.routes.catalog.correct_stock", AsyncMock()) as save, pytest.raises(Refused, match="Blue"):
        await shop.run_set(o, both)
    save.assert_not_awaited()


def test_a_customer_name_with_a_number_is_not_an_order_number(o):
    order(o, "Ravi 2", 43)
    assert shop.find_order(o, "Ravi 2")["deal_number"] == 43


def test_back_in_stock_asks_for_a_number_only_where_stock_was_counted(o):
    idli, soap = item(o.db, "Idli", 1000, stock=0), item(o.db, "Soap", 4000, stock=0)
    add(o.db, "stock_movements", tenant_id=SHOP, catalog_item_id=soap["id"], delta=-3)
    assert shop.prepare_back(o, {"item": "idli"}).params["set"][0]["to"] is None
    with pytest.raises(Ask, match="How many Soap"):
        shop.prepare_back(o, {"item": "soap"})
    assert shop.prepare_back(o, {"item": "soap", "quantity": 12}).line == "Soap: stock 0 → 12"
    idli["stock_quantity"] = None
    with pytest.raises(Refused, match="already available"):
        shop.prepare_back(o, {"item": "idli"})


@pytest.mark.asyncio
async def test_new_stock_adds_to_what_is_there_after_a_sale(o):
    soap = item(o.db, "Soap", 4000, stock=10)
    step = shop.prepare_restock(o, {"item": "soap", "quantity": 20})
    assert step.line == "Soap: add 20 (stock 10 → 30)"
    soap["stock_quantity"] = 8                              # two sold before the Yes
    with patch("app.routes.catalog.correct_stock", AsyncMock()) as save:
        await shop.run_restock(o, step.params)
    assert save.await_args.args[1] == {"to": 28, "why": "stock_in"} and save.await_args.args[2] == SHOP


@pytest.mark.parametrize("typed,found", [("chicken biriyani", "Chicken Biryani"), ("CHICKEN", "Chicken Biryani"), ("பரோட்டா", "பரோட்டா")])
def test_spelling_slips_and_tamil_names_find_the_item(o, typed, found):
    for name in ("Chicken Biryani", "Mutton Curry", "பரோட்டா"):
        item(o.db, name)
    assert shop.find_item(o, typed)["name"] == found


@pytest.mark.parametrize("rupees", ["free", None, -5, 0, float("inf"), float("nan")])
def test_a_price_that_is_not_a_price_is_asked_again(o, rupees):
    item(o.db, "Idli")
    with pytest.raises(Ask):
        shop.prepare_price(o, {"item": "idli", "rupees": rupees})


# ── customers ─────────────────────────────────────────────────────────────────

def test_customers_are_found_by_name_or_number_and_never_guessed(o):
    customer(o.db, "Lakshmi R", phone="+919876543210"), customer(o.db, "Lakshmi S", phone="+919876500000")
    customer(o.db, "Ravi", tenant=OTHER, phone="+919123456789")
    assert chats.find_customer(o, "98765 43210")["name"] == "Lakshmi R"
    with pytest.raises(Ask) as e:
        chats.find_customer(o, "lakshmi")
    assert len(e.value.choices) == 2
    for wanted in ("ravi", "9123456789", ""):
        with pytest.raises(Ask):
            chats.find_customer(o, wanted)


@pytest.mark.parametrize("change,words", [({"blocked_at": "x"}, "blocked"), ({"last_inbound_at": None}, "24 hours")])
def test_a_reply_that_cannot_go_is_refused_before_the_card(o, change, words):
    customer(o.db, "Devi", **change)
    with pytest.raises(Refused, match=words):
        chats.prepare_reply(o, {"customer": "devi", "message": "Hi"})


# ── bookings ──────────────────────────────────────────────────────────────────

def booking(o, name="Ravi", day=1, hour=16, **more) -> dict:
    start = datetime.combine(today_ist() + timedelta(days=day), datetime.min.time(), tzinfo=IST).replace(hour=hour)
    return add(o.db, "bookings", **{"id": str(uuid.uuid4()), "tenant_id": SHOP, "customer_name": name, "phone": "+919333333333",
                                    "start_at": start.isoformat(), "booking_date": start.date().isoformat(), "status": "booked",
                                    "resource_id": "r1", "service_id": "s1", **more})


@pytest.mark.asyncio
async def test_a_booking_moves_once_the_owner_says_yes(o):
    made = booking(o)
    step = bookings.prepare_move(o, {"customer": "ravi", "new_time": "17:30"})
    assert "4:00 PM → " in step.line and "5:30 PM" in step.line
    with patch("app.services.bookings.move_booking", AsyncMock()) as move:
        await bookings.run_move(o, step.params)
        assert move.await_args.args[1:3] == (SHOP, made["id"])
        made["start_at"] = (datetime.fromisoformat(made["start_at"]) + timedelta(hours=1)).isoformat()
        with pytest.raises(Refused, match="meantime"):
            await bookings.run_move(o, step.params)
    for bad in ("", "evening", "25:00"):
        with pytest.raises(Ask, match="Which new time"):
            bookings.prepare_move(o, {"customer": "ravi", "new_time": bad})


@pytest.mark.asyncio
async def test_closing_a_day_warns_about_bookings_already_there_and_can_be_undone(o):
    add(o.db, "booking_resources", id=str(uuid.uuid4()), tenant_id=SHOP, name="Chair 1", active=True, sort=1)
    chair = o.db.rows("booking_resources")[0]["id"]
    booking(o, resource_id=chair)
    tomorrow = (today_ist() + timedelta(days=1)).isoformat()
    step = bookings.prepare_close(o, {"day": tomorrow})
    assert step.line.startswith("No new bookings tomorrow for Chair 1.") and "1 booking already that day stays" in step.line
    done = await bookings.run_close(o, step.params)
    assert len(o.db.rows("booking_leave")) == 1
    await actions.runner(done.undo[0]["name"])(o, done.undo[0]["params"])
    assert o.db.rows("booking_leave") == []


@pytest.mark.asyncio
async def test_the_days_bookings(o):
    booking(o), booking(o, "Cancelled", status="cancelled")
    tomorrow = (today_ist() + timedelta(days=1)).isoformat()
    assert (await bookings.day_bookings(o, {"day": tomorrow})).text.startswith("1 booking tomorrow:\n4:00 PM · Ravi")
    assert (await bookings.day_bookings(o, {})).text == "No bookings today."


# ── property and courses ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_units_and_property_price(o):
    flat = {"id": "p1", "name": "Lake View", "units_total": 40, "units_left": 14, "price_min_paise": 450000000, "price_max_paise": 450000000}
    with patch("app.services.properties.list_properties", return_value=[flat]), \
            patch("app.services.properties.get_property", return_value=dict(flat)), \
            patch("app.services.properties.update_property") as save:
        step = listings.prepare_units(o, {"property": "lake view", "units": 12})
        assert step.line == "Lake View: 14 → 12 units left"
        done = await listings.run_property(o, step.params)
        assert save.call_args.args[1:] == (SHOP, "p1", {"units_left": 12})
        assert done.undo[0]["params"]["to"] == {"units_left": 14}
        with pytest.raises(Refused, match="only 40"):
            listings.prepare_units(o, {"property": "lake view", "units": 50})
        assert listings.prepare_property_price(o, {"property": "lake view", "rupees_from": 4800000}).line \
            == "Lake View: ₹45,00,000 → ₹48,00,000"


@pytest.mark.asyncio
async def test_a_batch_is_marked_full(o):
    batch = {"id": "b1", "name": "Saturday", "seats_total": 20, "seats_left": 3, "status": "open", "stored_status": "open"}
    with patch("app.services.courses.list_courses", return_value=[{"name": "Tailoring", "batches": [batch]}]), \
            patch("app.services.courses.get_batch", return_value={"status": "open"}), \
            patch("app.services.courses.update_batch") as save:
        step = listings.prepare_batch(o, {"batch": "saturday", "status": "full"})
        assert step.line == "Tailoring - Saturday: open → full"
        await listings.run_batch(o, step.params)
        assert save.call_args.args[1:] == (SHOP, "b1", {"status": "full"})


def test_a_business_is_offered_only_the_parts_it_uses(o):
    assert actions.parts_in_use(o) == {"chats"}
    actions._parts.clear()
    item(o.db, "Flat", item_type="property"), add(o.db, "booking_services", tenant_id=SHOP, name="Visit")
    assert actions.parts_in_use(o) == {"chats", "property", "bookings"}


def test_rupees_are_grouped_the_indian_way():
    from app.owner_wa.actions.base import rupees
    assert [rupees(p) for p in (0, 2500, 99900, 100000, 12345600, 450000000, 2550)] \
        == ["₹0", "₹25", "₹999", "₹1,000", "₹1,23,456", "₹45,00,000", "₹25.50"]


def test_nothing_dangerous_is_on_the_list():
    for name in actions.ACTIONS:
        assert not any(w in name for w in ("broadcast", "refund", "delete", "team", "role", "plan")), name
