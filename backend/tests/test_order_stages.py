"""Group 5: named order stages (Cutting, Stitching, Trial) in place of the single "working on it" step.
services/order_stages.py holds the list and the moves; orders.move_delivery runs them. Fake database, WhatsApp mocked."""
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import order_stages, orders
from app.services.orders import OrderError
from tests.fake_supabase import FakeSupabase

T, USER = "tenant-1", "user-1"
THREE = [{"name": "Cutting", "tell_customer": False, "message": ""},
         {"name": "Stitching", "tell_customer": True, "message": ""},
         {"name": "Trial", "tell_customer": True, "message": "Order {order} is ready for a {stage}. Come any day after 5!"}]


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db():
    d = FakeSupabase()
    d.add("tenants", id=T, name="Demo Tailors")
    d.add("callers", id="c1", tenant_id=T, user_id=USER, name="Ravi", active=True)
    d.add("leads", id="L1", tenant_id=T, phone="+919812345678", name="Priya", blocked_at=None,
          last_inbound_at=(datetime.now(timezone.utc) - timedelta(hours=2)).isoformat())
    return d


def _deal(db, **extra):
    row = {"id": "d1", "tenant_id": T, "deal_number": 12, "order_code": "AST-0012", "stage": "won",
           "total_paise": 240000, "paid_paise": 240000, "lead_id": "L1", "shop_payment": None, "ready_at": None,
           "delivery_status": "working", "handover": "pickup", "bill_token": "t" * 22, "work_stage": None,
           "work_stage_pos": None, "work_started_at": None, "created_at": datetime.now(timezone.utc).isoformat(), **extra}
    db.rows("deals").append(row)
    return row


def _setting(db):
    """get_setting for the code under test: WhatsApp connected, and order settings read from the fake table."""
    def get(key, fallback=None, tenant_id=None):
        if key in ("meta_phone_number_id", "meta_access_token", "meta_waba_id"):
            return "x"
        return next((r["value"] for r in db.rows("app_settings") if r["key"] == key and r["tenant_id"] == tenant_id), fallback)
    return patch("app.config_dynamic.get_setting", side_effect=get)


def _save(db, stages=THREE, **more):
    with _setting(db):
        return orders.save_order_settings(db, T, {"stages": stages, "working_label": "Working on it", **more})


def _move(db, stage=None, action="working", templates=(), sid="w1", **kw):
    """One tap on the order page. Returns (what move_delivery gave back, the WhatsApp text mock, the template mock)."""
    with _setting(db), patch("app.services.ai_reply.send_whatsapp", AsyncMock(return_value=sid)) as text, \
         patch("app.services.call_details_share._approved_templates", return_value=list(templates)), \
         patch("app.services.meta_cloud.send_template_message", AsyncMock(return_value={"messages": [{"id": "t1"}]})) as tpl:
        out = run(orders.move_delivery(db, T, "d1", action, stage=stage, user_id=USER, **kw))
    return out, text, tpl


def _notices(db):
    return [m for m in db.rows("deal_messages") if m["kind"] == "stage"]


# ── the list in Order settings ───────────────────────────────────────────────

def test_a_business_that_never_touched_it_has_one_stage_with_its_old_label(db):
    with _setting(db):
        assert orders.order_settings(T)["stages"] == [{"name": "Working on it", "tell_customer": False, "message": ""}]
    db.add("app_settings", tenant_id=T, key=orders.SETTINGS_KEY, value=json.dumps({"working_label": "Stitching"}))
    with _setting(db):
        got = orders.order_settings(T)
    assert got["stages"] == [{"name": "Stitching", "tell_customer": False, "message": ""}] and got["working_label"] == "Stitching"


def test_stages_are_cleaned_and_saved_in_order(db):
    saved = _save(db, [{"name": "  Cutting ", "tell_customer": False}, {"name": "Trial", "tell_customer": True, "message": " Come\nin "}])
    assert saved["stages"] == [{"name": "Cutting", "tell_customer": False, "message": ""},
                               {"name": "Trial", "tell_customer": True, "message": "Come in"}]
    assert saved["working_label"] == "Cutting"
    with _setting(db):
        assert orders.order_settings(T)["stages"] == saved["stages"]


@pytest.mark.parametrize("stages, why", [
    ([], "1 to 6"),
    ([{"name": f"S{i}"} for i in range(7)], "1 to 6"),
    ([{"name": "Cutting"}, {"name": " cutting "}], "twice"),
    ([{"name": "   "}], "name"),
    ([{"name": "x" * 31}], "30"),
    ([{"name": "Trial", "message": "x" * 201}], "200"),
    ([{"name": "Trial", "message": "Hi {name}"}], "{order} and {stage}"),
])
def test_a_wrong_list_is_refused_in_plain_words(db, stages, why):
    with pytest.raises(OrderError) as e:
        _save(db, stages)
    assert why in str(e.value) and db.rows("app_settings") == []


def test_six_stages_and_the_longest_words_are_fine(db):
    six = [{"name": f"{i}" * 30, "tell_customer": True, "message": "y" * 200} for i in range(6)]
    assert len(_save(db, six)["stages"]) == 6


def test_an_old_screen_that_only_knows_the_label_keeps_the_list(db):
    _save(db)
    with _setting(db):
        saved = orders.save_order_settings(db, T, {"working_label": "Cutting", "stages": None})
    assert [s["name"] for s in saved["stages"]] == ["Cutting", "Stitching", "Trial"]
    assert saved["stages"][2]["message"].startswith("Order {order}")


# ── where an order is ────────────────────────────────────────────────────────

def test_an_order_starts_at_the_first_stage_and_knows_the_next(db):
    _save(db)
    deal = _deal(db)
    with _setting(db):
        stages = orders.order_settings(T)["stages"]
    assert order_stages.current(deal, stages) == {"name": "Cutting", "position": 0, "total": 3, "next": "Stitching"}
    assert order_stages.current({**deal, "work_stage": "Trial", "work_stage_pos": 2}, stages)["next"] is None
    assert order_stages.current({**deal, "delivery_status": "none"}, stages) is None
    ready = order_stages.current({**deal, "work_stage": "Trial", "work_stage_pos": 2, "delivery_status": "ready"}, stages)
    assert (ready["name"], ready["next"]) == ("Trial", None)


def test_an_orders_stage_keeps_its_name_when_the_settings_change(db):
    _save(db)
    _deal(db)
    _move(db, "Stitching")
    _save(db, [{"name": "Measuring"}, {"name": "Trial"}])
    deal = db.rows("deals")[0]
    assert (deal["work_stage"], deal["work_stage_pos"]) == ("Stitching", 1)
    with _setting(db):
        now = orders.order_detail(db, T, "d1")["work_stage"]
    assert (now["name"], now["next"]) == ("Stitching", "Trial")      # the stage that took its place


def test_orders_already_working_keep_the_old_first_name_when_it_is_changed(db):
    db.add("app_settings", tenant_id=T, key=orders.SETTINGS_KEY, value=json.dumps({"working_label": "Stitching"}))
    _deal(db)
    _deal(db, id="d2", delivery_status="none")
    _deal(db, id="d3", tenant_id="other")
    _save(db, [{"name": "Cutting"}, {"name": "Stitching"}])
    assert [d["work_stage"] for d in db.rows("deals")] == ["Stitching", None, None]


def test_renaming_the_only_stage_offers_no_next_step(db):
    old = {"delivery_status": "working", "work_stage": "Stitching", "work_stage_pos": 0, "stage": "won"}
    assert order_stages.current(old, [{"name": "Packing", "tell_customer": False, "message": ""}])["next"] is None


# ── moving it ────────────────────────────────────────────────────────────────

def test_a_stage_with_tell_off_moves_quietly_and_one_with_it_on_tells_the_customer_once(db):
    _save(db)
    _deal(db, work_stage="Stitching", work_stage_pos=1)
    out, text, _ = _move(db, "Cutting")
    assert out["message"] is None and not text.await_args and _notices(db) == []
    out, text, _ = _move(db, "Stitching")
    assert out["message"]["sent"] and text.await_args.args[1] == \
        "Your order AST-0012 is now at: Stitching. We'll update you at the next step."
    _move(db, "Cutting")
    out, text, _ = _move(db, "Stitching")            # back and forward again: said once per order
    assert out["message"] is None and not text.await_args and len(_notices(db)) == 1


def test_a_double_tap_changes_and_says_nothing_twice(db):
    _save(db)
    _deal(db)
    _move(db, "Stitching")
    out, text, _ = _move(db, "stitching")
    assert out["message"] is None and not text.await_args and len(_moves(db)) == 1


def test_the_owners_own_words_go_with_the_order_and_stage_filled_in(db):
    _save(db)
    _deal(db)
    _, text, _ = _move(db, "Trial")
    assert text.await_args.args[1] == "Order AST-0012 is ready for a Trial. Come any day after 5!"
    assert order_stages.words({"name": "{order}", "message": "{stage} {order}"}, "D-1") == "{order} D-1"   # filled once


def test_staff_can_leave_the_customer_out(db):
    _save(db)
    _deal(db)
    out, text, _ = _move(db, "Trial", tell_customer=False)
    assert out["message"] is None and not text.await_args and db.rows("order_stage_notices") == []


def test_outside_24_hours_the_stage_template_goes(db):
    db.rows("leads")[0]["last_inbound_at"] = None
    _save(db)
    _deal(db)
    spec = orders.ORDER_TEMPLATES[orders.TEMPLATE_FOR_KIND["stage"]]
    out, text, tpl = _move(db, "Trial", templates=[{"id": "ts", "name": spec["name"], "body_text": spec["body"]}])
    assert out["message"]["via"] == "template" and not text.await_args and tpl.await_args.args[1] == "anril_order_stage"
    values = [p["text"] for p in tpl.await_args.kwargs["components"][0]["parameters"]]
    assert values == ["Priya", "AST-0012", "Demo Tailors", "Trial"]


def test_a_message_that_could_not_go_can_go_later_unless_staff_shared_it(db):
    db.rows("leads")[0]["last_inbound_at"] = None
    _save(db)
    _deal(db)
    out, _, _ = _move(db, "Trial")
    assert out["message"]["reason"] == "outside_24h_no_template" and out["message"]["share_url"]
    assert db.rows("order_stage_notices") == []
    orders.log_shared(db, T, "d1", "stage", out["message"]["text"], USER)       # Share on WhatsApp
    db.rows("leads")[0]["last_inbound_at"] = datetime.now(timezone.utc).isoformat()
    _move(db, "Cutting")
    out, text, _ = _move(db, "Trial")
    assert out["message"] is None and not text.await_args


@pytest.mark.parametrize("extra, why", [
    ({"stage": "lost"}, "cancelled"), ({"handover": "taken"}, "took"), ({"stage": "quoted"}, "accepted"),
    ({"delivery_status": "ready"}, "ready"), ({"delivery_status": "shipped"}, "sent"), ({"delivery_status": "delivered"}, "delivered"),
])
def test_an_order_past_the_working_step_is_not_pulled_back(db, extra, why):
    _save(db)
    _deal(db, **extra)
    with pytest.raises(OrderError, match=why):
        _move(db, "Trial")
    assert db.rows("deals")[0]["work_stage"] is None


def test_a_stage_that_is_not_in_settings_is_refused(db):
    _save(db)
    _deal(db)
    with pytest.raises(OrderError, match="Order settings"):
        _move(db, "Painting")
    with pytest.raises(OrderError):
        _move(db, "Trial", action="ready")


def test_ready_shipped_and_delivered_work_as_before(db):
    _save(db)
    _deal(db, work_stage="Trial", work_stage_pos=2)
    out, text, _ = _move(db, action="ready", handover="pickup")
    deal = db.rows("deals")[0]
    assert deal["delivery_status"] == "ready" and deal["ready_at"] and "ready for pickup" in text.await_args.args[1]
    _move(db, action="shipped", courier="DTDC", tracking_id="X1")
    assert (deal["delivery_status"], deal["courier"], deal["work_stage"]) == ("shipped", "DTDC", "Trial")
    with patch("app.services.auto_archive.archive_after_delivery"), patch("app.services.journey_starts.on_delivered"):
        _move(db, action="delivered")
    assert deal["delivery_status"] == "delivered"
    assert [m["kind"] for m in db.rows("deal_messages")] == ["ready", "shipped", "delivered"] and _moves(db) == []


def test_working_without_a_stage_is_todays_step(db):
    _deal(db, delivery_status="none")
    out, text, _ = _move(db)
    deal = db.rows("deals")[0]
    assert (deal["delivery_status"], deal["work_stage"], deal["work_started_at"]) == ("working", "Working on it", None)
    assert out["message"] is None and not text.await_args


# ── who moved it, and when ───────────────────────────────────────────────────

def _moves(db):
    return [r["metadata"] for r in db.rows("app_audit_logs") if r["action"] == "order.stage_moved"]


def test_each_move_is_on_the_order_with_who_did_it(db):
    _save(db)
    _deal(db)
    _move(db, "Stitching")
    _move(db, "Trial")
    with _setting(db):
        got = orders.order_detail(db, T, "d1")
    assert [(m["from"], m["to"], m["by"]) for m in got["stage_moves"]] == [("Cutting", "Stitching", "Ravi"), ("Stitching", "Trial", "Ravi")]
    assert all(m["at"] for m in got["stage_moves"])
    assert got["settings"]["stages"][1] == {"name": "Stitching", "tell_customer": True}
    assert "work_stage, work_stage_pos" in orders.ORDER_SELECT


# ── never auto-cancelled once work moved on ──────────────────────────────────

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=orders.IST)


def _overdue(db, **extra):
    start = NOON - timedelta(days=9)
    return _deal(db, stage="awaiting_payment", paid_paise=0, reminders_from=start.isoformat(), reminders_sent=3,
                 last_reminder_at=(start + timedelta(days=7)).isoformat(), overdue_done_at=None, **extra)


def _sweep(db):
    with patch.object(orders, "notify", AsyncMock(return_value={"sent": True})) as told, \
         patch("app.services.alert_events.order_balance_due") as bell:
        run(orders.close_overdue_orders(db, NOON))
    return told, bell


def test_an_unpaid_order_past_its_first_stage_rings_the_bell_and_is_never_cancelled(db):
    _save(db)
    _overdue(db)
    _move(db, "Stitching", tell_customer=False)
    _move(db, "Cutting", tell_customer=False)         # even moved back: the cloth is cut
    told, bell = _sweep(db)
    assert db.rows("deals")[0]["stage"] == "awaiting_payment"
    bell.assert_called_once()
    told.assert_not_awaited()


def test_an_unpaid_order_still_at_its_first_stage_is_cancelled_as_before(db):
    _save(db)
    _overdue(db, work_stage="Cutting", work_stage_pos=0)
    told, bell = _sweep(db)
    assert db.rows("deals")[0]["stage"] == "lost"
    assert told.await_args.args[3] == "auto_cancelled"
    bell.assert_not_called()


def test_a_move_that_lands_while_the_sweep_runs_blocks_the_cancel(db):
    _overdue(db)
    real = orders.deals_service.mark_lost

    def move_first(*a, **k):
        db.rows("deals")[0]["work_started_at"] = NOON.isoformat()
        return real(*a, **k)
    with patch.object(orders.deals_service, "mark_lost", side_effect=move_first):
        _sweep(db)
    assert db.rows("deals")[0]["stage"] == "awaiting_payment"


# ── the route, the AI, the owner's WhatsApp, the template ────────────────────

def test_a_stage_move_takes_the_same_permission_as_mark_ready():
    from app.routes import orders as routes
    route = next(r for r in routes.router.routes if r.path.endswith("/{deal_id}/delivery"))
    assert routes.require_deals_manage in [d.call for d in route.dependant.dependencies]
    assert routes.DeliveryIn(action="working", stage="Trial").stage == "Trial"
    assert routes.SharedIn(kind="stage", text="x").kind == "stage"


def test_the_ai_says_the_stage_and_says_nothing_new_for_a_business_without_stages(db):
    from app.services import deal_actions, deal_engine
    _deal(db, intake_session_id=None, work_stage="Trial", work_stage_pos=2)
    db.add("deal_items", deal_id="d1", tenant_id=T, name="Blouse", qty=1)
    _save(db)
    with _setting(db):
        assert "PAID — now at: Trial" in deal_engine.orders_block(deal_actions.lead_orders(db, T, "L1"))
        db.rows("deals")[0].update({"delivery_status": "ready"})
        assert "now at" not in deal_engine.orders_block(deal_actions.lead_orders(db, T, "L1"))
        db.rows("app_settings").clear()
        db.rows("deals")[0].update({"delivery_status": "working", "work_stage": None})
        assert "now at" not in deal_engine.orders_block(deal_actions.lead_orders(db, T, "L1"))


def test_the_stage_template_is_in_the_default_set():
    from app.services import template_setup
    e = template_setup.entry("order_stage")
    assert e and e.name == "anril_order_stage" and len(e.labels) == 4 == e.spec["body"].count("{{")
    assert e.spec is orders.ORDER_TEMPLATES["order_stage"] and e.feature == "orders"


def test_the_migration_and_its_undo():
    mig = Path(__file__).resolve().parents[1] / "supabase" / "migrations"
    up, down = (mig / "413_order_stages.sql").read_text(encoding="utf-8"), (mig / "undo" / "413_order_stages_undo.sql").read_text(encoding="utf-8")
    assert "'auto_cancelled', 'stage'" in up and "ENABLE ROW LEVEL SECURITY" in up
    assert "'auto_cancelled']" in down and "DROP TABLE IF EXISTS public.order_stage_notices" in down


# ── hostile review (planner), 21 Dec ─────────────────────────────────────────

@pytest.mark.parametrize("landed", [{"delivery_status": "ready"}, {"delivery_status": "shipped"}, {"handover": "taken"}])
def test_a_stage_move_from_an_old_screen_never_undoes_ready(db, landed):
    """Ravi marks it ready while Mala's screen still says "Next: Stitching": her tap must not pull it back."""
    _save(db)
    _deal(db, work_stage="Cutting", work_stage_pos=0)
    real = order_stages.plan

    def plan(*a):
        out = real(*a)
        db.rows("deals")[0].update(landed)      # lands after the check, before the save
        return out
    with patch.object(order_stages, "plan", side_effect=plan), pytest.raises(OrderError):
        _move(db, "Stitching")
    deal = db.rows("deals")[0]
    assert deal["work_stage"] == "Cutting" and all(deal[k] == v for k, v in landed.items())
    assert _notices(db) == []


def _expire(db, deal):
    from app.routes import intake
    db.rows("deals").append(deal)
    lost, cleared = [], []

    def mark_lost(tenant_id, deal_id, reason, **kw):
        if kw.get("only_unstarted") and deal.get("work_started_at"):
            return None
        lost.append(reason)
        return deal
    with patch("app.routes.intake.get_supabase", return_value=db), patch("app.routes.intake._is_stale_link_event", return_value=False), \
         patch("app.services.deals.mark_lost", side_effect=mark_lost), \
         patch("app.services.deals.expire_deal_link", side_effect=lambda *a, **k: cleared.append(a) or True), \
         patch("app.services.shop_cart.restore_from_order"):
        run(intake._handle_deal_payment_event({"payload": {}}, "payment_link.expired", "d1", T))
    return lost, cleared


def test_an_online_shop_order_staff_started_on_is_not_cancelled_when_its_link_expires(db):
    base = {"id": "d1", "tenant_id": T, "stage": "awaiting_payment", "shop_payment": "online", "paid_paise": 0, "lead_id": "L1",
            "shop_link_id": "s1", "source": "shop"}
    lost, cleared = _expire(db, {**base, "work_started_at": "2026-12-20T10:00:00+00:00"})
    assert lost == [] and len(cleared) == 1          # stays open; only the dead link goes
    db.rows("deals").clear()
    lost, cleared = _expire(db, {**base, "work_started_at": None})
    assert lost == ["Not paid in 24 hours"] and cleared == []
