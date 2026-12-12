"""What Anril sends the owner by itself: nothing while off, one message per customer, and one paid message at most
when the free 24 hours are over."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from owner_wa_kit import ANRIL, OTHER, OWNER, SHOP, STAFF, add, connect, customer, iso, running, send_in, tap, text, world
from app.owner_wa import alerts, links, templates

NOON = datetime(2026, 12, 14, 6, 30, tzinfo=timezone.utc)      # 12:00 in India


def waiting(db, name="Lakshmi", **more) -> dict:
    lead = customer(db, name, **more)
    db.add("chat_handovers", tenant_id=SHOP, lead_id=lead["id"], status="pending", reason="asked", opened_at=iso())
    return lead


def ring(db, lead, alert_type="handover_new", user=OWNER, **kw) -> bool:
    return alerts.enqueue(SHOP, user, alert_type, "New handover in pool", f"{lead['name']} needs a human. [handover_id:h1] [lead_id:{lead['id']}]",
                          f"/dashboard/conversations?lead={lead['id']}", db=db, **kw)


def states(db) -> list[str]:
    return [a["status"] for a in db.rows("owner_wa_alerts")]


@pytest.fixture(autouse=True)
def daytime():
    with patch.object(alerts, "NIGHT_FROM", 25), patch.object(alerts, "MORNING", 0):
        yield


@pytest.fixture
def approved():
    with patch.object(templates, "approved", return_value=True):
        yield


def test_nothing_is_kept_while_off_or_for_people_who_did_not_connect():
    db = world()
    connect(db)
    lead = waiting(db)
    with running(db, number=""):
        assert ring(db, lead) is False
    with running(db):
        assert ring(db, lead, user=STAFF) is False
        assert ring(db, lead, alert_type="lead_assigned") is False     # not one of the alerts that go here
        assert ring(db, lead) is True
    db2 = world(features=())
    connect(db2)
    with running(db2):
        assert ring(db2, waiting(db2)) is False


@pytest.mark.asyncio
async def test_a_waiting_customer_is_one_free_message_with_a_reply_button():
    db = world()
    connect(db)
    lead = waiting(db)
    db.add("messages", tenant_id=SHOP, lead_id=lead["id"], direction="inbound", content="Where is my order?")
    with running(db) as phone:
        assert ring(db, lead) and not ring(db, lead) and not ring(db, lead, "hot_lead_waiting")
        await alerts.send_due(db)
        await alerts.send_due(db)
        assert len(phone.seen) == 1 and "Where is my order?" in phone.last["text"]
        assert [b["title"] for b in phone.last["buttons"]] == ["Reply", "Mark done"]
        assert phone.last["tenant_id"] == ANRIL                        # sent from Anril's number, not the shop's
        await send_in(db, tap(phone.button("Mark done")))
        assert db.rows("chat_handovers")[0]["status"] == "resolved"
        await send_in(db, tap(phone.button("Undo")))
        assert db.rows("chat_handovers")[0]["status"] == "pending"


@pytest.mark.asyncio
async def test_several_customers_come_as_one_list():
    db = world()
    connect(db)
    with running(db) as phone:
        for name in ("Lakshmi", "Ravi", "Devi"):
            ring(db, waiting(db, name))
        await alerts.send_due(db)
        assert len(phone.seen) == 1 and phone.last["text"].endswith("3 customers need you.")
        assert [r["title"] for r in phone.last["rows"]] == ["Lakshmi", "Ravi", "Devi"]


@pytest.mark.asyncio
async def test_a_customer_somebody_already_answered_makes_no_message():
    db = world()
    connect(db)
    done, replied = waiting(db, "Done"), waiting(db, "Replied")
    with running(db) as phone:
        ring(db, done), ring(db, replied)
        db.rows("chat_handovers")[0]["status"] = "resolved"
        db.add("messages", tenant_id=SHOP, lead_id=replied["id"], direction="outbound", is_ai_generated=False, content="Hi")
        await alerts.send_due(db)
        assert phone.seen == [] and states(db) == ["skipped", "skipped"]


@pytest.mark.asyncio
async def test_after_24_hours_one_paid_message_then_the_rest_is_free(approved):
    db = world()
    connect(db, last_inbound_at=iso(hours=30))
    with running(db) as phone:
        ring(db, waiting(db, "Lakshmi"))
        await alerts.send_due(db)
        assert [m["kind"] for m in phone.seen] == ["template"]
        ring(db, waiting(db, "Ravi"))
        await alerts.send_due(db)
        assert len(phone.seen) == 1                                    # no second paid message so soon
        await send_in(db, {"id": "wamid.t", "from": "919000000001", "type": "button",
                           "button": {"payload": "ow:show", "text": "Show me"}})
        assert len(phone.seen) == 2 and [r["title"] for r in phone.last["rows"]] == ["Lakshmi", "Ravi"]
        assert states(db) == ["shown", "shown"]


@pytest.mark.asyncio
async def test_money_does_not_wait_for_the_gap_but_the_daily_cap_holds(approved):
    db = world()
    link = connect(db, last_inbound_at=iso(hours=30))
    with running(db) as phone:
        ring(db, waiting(db))
        await alerts.send_due(db)
        alerts.enqueue(SHOP, OWNER, "order_new", "New order D-0001: ₹540", "x", "/dashboard/deals/orders/" + "1" * 36, db=db)
        await alerts.send_due(db)
        assert len(phone.seen) == 2
        for _ in range(alerts.NUDGES_A_DAY):
            db.add("owner_wa_messages", wa_id=link["wa_id"], link_id=link["id"], direction="out", kind="template", body="")
        alerts.enqueue(SHOP, OWNER, "order_new", "New order D-0002: ₹540", "x", "/dashboard/deals/orders/" + "2" * 36, db=db)
        await alerts.send_due(db)
        assert len(phone.seen) == 2


@pytest.mark.asyncio
async def test_no_approved_template_means_it_waits_and_comes_when_the_owner_writes():
    db = world()
    connect(db, last_inbound_at=iso(hours=30))
    with running(db) as phone:
        ring(db, waiting(db))
        await alerts.send_due(db)
        assert phone.seen == [] and states(db) == ["waiting"]
        await send_in(db, text("help"))
        await alerts.send_due(db)
        assert "A customer needs you" in phone.last["text"]


@pytest.mark.asyncio
async def test_a_refused_message_is_tried_again_and_a_removed_owner_gets_nothing():
    db = world()
    connect(db)
    with running(db) as phone:
        ring(db, waiting(db))
        phone.fail = True
        await alerts.send_due(db)
        assert states(db) == ["waiting"]
        assert db.rows("owner_wa_alerts")[0]["send_after"] > iso(minutes=-5)
        phone.fail = False
        db.rows("owner_wa_alerts")[0]["send_after"] = iso(minutes=1)
        next(r for r in db.rows("tenant_users") if r["user_id"] == OWNER)["role"] = "member"
        await alerts.send_due(db)
        assert phone.seen == [] and states(db) == ["skipped"]


def test_at_night_only_orders_and_money_go_at_once():
    night = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)         # 22:30 in India
    early = datetime(2026, 12, 14, 0, 30, tzinfo=timezone.utc)         # 06:00 in India
    with patch.object(alerts, "NIGHT_FROM", 21), patch.object(alerts, "MORNING", 8):
        morning = datetime(2026, 12, 15, 2, 30, tzinfo=timezone.utc)
        assert alerts._send_after("handover_new", night) == morning
        assert alerts._send_after("handover_new", early) == datetime(2026, 12, 14, 2, 30, tzinfo=timezone.utc)
        assert alerts._send_after("order_new", night) == night
        assert alerts._send_after("handover_new", NOON) == NOON


def test_the_older_paid_alert_skips_only_a_phone_told_about_this_handover_here():
    db = world()
    link = connect(db)
    lead = waiting(db)
    phones = ["+919000000001", "+919222222222"]
    left = lambda handover="h1", tenant=SHOP: links.without_connected(db, tenant, phones, lead["id"], handover)
    with running(db):
        assert left() == phones                                        # nothing queued here: bell off, or too early
        ring(db, lead)
        assert left() == ["+919222222222"]
        assert left("h2") == phones and left(tenant=OTHER) == phones   # another handover, another business
        row = db.rows("owner_wa_alerts")[0]
        row["send_after"] = iso(minutes=-300)                          # kept for the morning: the older one goes now
        assert left() == phones
        row["send_after"] = iso(minutes=1)
        link["last_inbound_at"] = iso(hours=30)                        # would cost money here too
        assert left() == phones
        row["status"] = "nudged"                                       # already paid for here: not twice
        assert left() == ["+919222222222"]
    with running(db, number=""):
        assert left() == phones


# ── nothing lost, nothing twice ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_second_request_the_same_day_is_told_again_and_shown_as_one_person():
    db = world()
    connect(db)
    lead = waiting(db)
    with running(db) as phone:
        ring(db, lead)
        await alerts.send_due(db)
        again = lambda h: alerts.enqueue(SHOP, OWNER, "handover_new", "New handover in pool", f"x [handover_id:{h}]",
                                         f"/dashboard/conversations?lead={lead['id']}", db=db)
        assert again("h2") and again("h3") and not again("h3")
        ring(db, waiting(db, "Ravi"))
        await alerts.send_due(db)
        ids = [r["id"] for r in phone.last["rows"]]
        assert len(phone.seen) == 2 and len(ids) == len(set(ids)) == 2 and "2 customers" in phone.last["text"]


@pytest.mark.asyncio
async def test_an_alert_kept_overnight_is_still_tried_again_but_not_for_ever():
    db = world()
    connect(db)
    with running(db) as phone:
        ring(db, waiting(db))
        row = db.rows("owner_wa_alerts")[0]
        row["created_at"] = iso(hours=9)
        phone.fail = True
        for n in range(1, alerts.TRIES + 1):
            assert row["status"] == "waiting"
            row["send_after"] = iso(minutes=1)
            await alerts.send_due(db)
            assert row["tries"] == n
        assert row["status"] == "skipped"


@pytest.mark.asyncio
async def test_a_restart_or_a_crash_in_the_middle_never_strands_an_alert():
    db = world()
    connect(db)
    with running(db) as phone:
        ring(db, waiting(db))
        row = db.rows("owner_wa_alerts")[0]
        row.update(status="sending", sent_at=iso(minutes=1))
        await alerts.send_due(db)
        assert phone.seen == []                                        # another run may be sending it right now
        row["sent_at"] = iso(minutes=6)
        with patch.object(alerts, "_says", side_effect=RuntimeError("boom")):
            await alerts.send_due(db)
        assert row["status"] == "waiting" and row["tries"] == 1
        row["send_after"] = iso(minutes=1)
        await alerts.send_due(db)
        assert len(phone.seen) == 1 and row["status"] == "shown"


@pytest.mark.asyncio
async def test_two_payments_that_read_the_same_both_arrive():
    db = world()
    connect(db)
    with running(db) as phone:
        for _ in range(2):
            assert alerts.enqueue(SHOP, OWNER, "intake_paid", "Payment received", "A customer paid ₹500", "/dashboard/intake", db=db)
        await alerts.send_due(db)
        assert phone.last["text"].count("Payment received") == 2


@pytest.mark.asyncio
async def test_held_alerts_do_not_block_and_come_free_when_the_owner_writes(approved):
    db = world()
    connect(db, last_inbound_at=iso(hours=30))
    with running(db) as phone:
        ring(db, waiting(db, "Lakshmi"))
        await alerts.send_due(db)
        ring(db, waiting(db, "Ravi"))
        await alerts.send_due(db)
        held = db.rows("owner_wa_alerts")[1]
        assert held["why"] == alerts.HELD and held["send_after"] > iso(minutes=-170)   # set aside, not read every minute
        await send_in(db, text("help"))
        await alerts.send_due(db)
        assert [r["title"] for r in phone.last["rows"]] == ["Lakshmi", "Ravi"]


def test_old_messages_and_codes_are_cleared_away_each_night():
    db = world()
    for days in (1, 100):
        add(db, "owner_wa_messages", wa_id="9", direction="in", kind="text", body=str(days), created_at=iso(hours=24 * days))
        add(db, "owner_wa_codes", code_hash=str(days), expires_at=iso(hours=24 * days + 1))
    with running(db, number=""):
        alerts.tidy(db)
        assert len(db.rows("owner_wa_messages")) == 2
    with running(db):
        alerts.tidy(db)
    assert [m["body"] for m in db.rows("owner_wa_messages")] == ["1"] and db.rows("owner_wa_codes") == []


def test_a_fault_here_never_costs_anybody_the_bell():
    from app.services.notify import notify_user
    db = world()
    connect(db)
    with running(db), patch.object(alerts, "enqueue", side_effect=RuntimeError("boom")), \
            patch("app.services.notification_config.push_allowed", return_value=False):
        notify_user(SHOP, OWNER, "handover_new", "t", "m", db=db)
    assert len(db.rows("app_notifications")) == 1


# ── the bell and the new-order event ──────────────────────────────────────────

def _order(db, **more) -> dict:
    lead = customer(db)
    deal = db.add("deals", **{"tenant_id": SHOP, "deal_number": 12, "lead_id": lead["id"], "total_paise": 54000, "paid_paise": 54000,
                              "shop_payment": "online", "cod_confirmed_at": None, "stage": "won", **more})
    db.add("deal_items", tenant_id=SHOP, deal_id=deal["id"], name="Chicken Biryani", qty=2)
    return deal


def test_a_new_shop_order_rings_once_and_reaches_whatsapp():
    from app.services import alert_events
    db = world()
    connect(db)
    deal = _order(db)
    with running(db), patch("app.services.notification_config.delivery_allowed", return_value=True), \
            patch("app.services.notification_config.push_allowed", return_value=False):
        assert alert_events.shop_order_new(db, SHOP, deal["id"]) == 1
        assert alert_events.shop_order_new(db, SHOP, deal["id"]) == 0
        manual = _order(db, shop_payment=None)                         # a bill made in Anril is not a shop order
        assert alert_events.shop_order_new(db, SHOP, manual["id"]) == 0
    bell = db.rows("app_notifications")
    assert len(bell) == 1 and bell[0]["title"] == "New order D-0012: ₹540"
    assert bell[0]["message"] == "Lakshmi: 2 × Chicken Biryani (paid)"
    assert db.rows("owner_wa_alerts")[0]["alert_type"] == "order_new"


@pytest.mark.parametrize("deal,rings", [({"shop_payment": "online"}, 1), ({"shop_payment": "cod", "cod_confirmed_at": iso()}, 0),
                                        ({"shop_payment": "cod"}, 1), ({"shop_payment": None}, 0)])
def test_paying_rings_for_a_new_order_but_not_when_cod_cash_arrives(deal, rings):
    from app.services import deals
    db = world()
    made = _order(db, stage="awaiting_payment", **deal)
    with patch("app.services.deals._deduct_for_deal", return_value=[]), patch("app.services.properties.on_deal_paid"), \
            patch("app.services.alert_events.shop_order_new") as rang:
        deals.mark_won(SHOP, made["id"], payment_method="cash", db=db)
        assert rang.call_count == rings
        deals.mark_won(SHOP, made["id"], payment_method="cash", db=db)
        assert rang.call_count == rings


def test_the_templates_pass_anrils_own_checks():
    from app.routes.templates import CreateTemplate
    for spec in templates.SPECS.values():
        CreateTemplate(name=spec["name"], category="UTILITY", language="en", body_text=spec["body"], body_examples=spec["examples"],
                       buttons=[{"type": "QUICK_REPLY", "text": templates.BUTTON}])
