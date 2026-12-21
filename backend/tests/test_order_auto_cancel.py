"""Group 3 A: an unpaid pay-link order is cancelled on day N (owner setting, default 8, or Off) once all three
payment reminders have gone, and a part-paid or finished order rings a "Balance still due" bell instead, once.
services/orders.close_overdue_orders runs inside send_due_reminders. Fake database; WhatsApp and the bell mocked."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import orders
from app.services.orders import OrderError
from tests.fake_supabase import FakeSupabase

T = "tenant-1"
IST = timezone(timedelta(hours=5, minutes=30))
START = datetime(2026, 11, 10, 11, 0, tzinfo=IST)     # the pay link was made at 11 AM


def run(coro):
    return asyncio.run(coro)


def day(n: int, hours: int = 1) -> datetime:
    return START + timedelta(days=n, hours=hours)


@pytest.fixture
def db():
    d = FakeSupabase()
    d.add("catalog_items", id="saree", tenant_id=T, name="Kanchi pattu", stock_quantity=4, status="ready")
    d.add("leads", id="L1", tenant_id=T, phone="+919812345678", name="Priya", last_inbound_at=None, blocked_at=None)
    return d


def _deal(db, **extra):
    row = {"id": "d1", "tenant_id": T, "deal_number": 12, "order_code": "AST-0012", "stage": "awaiting_payment",
           "total_paise": 240000, "paid_paise": 0, "lead_id": "L1", "shop_payment": None, "ready_at": None,
           "delivery_status": "none", "handover": None, "reminders_from": START.isoformat(),
           "reminders_sent": 3, "last_reminder_at": day(7).isoformat(), "overdue_done_at": None,
           "created_at": START.isoformat()}
    row.update(extra)
    db.rows("deals").append(row)
    return row


def _days(db, value):
    db.add("app_settings", tenant_id=T, key=orders.CANCEL_DAYS_KEY, value=value)


def _sweep(db, now, **mocks):
    """One run of the reminder job; returns (notify mock, bell mock)."""
    notify = mocks.get("notify") or AsyncMock(return_value={"sent": True})
    bell = mocks.get("bell") or patch("app.services.alert_events.order_balance_due").start()
    with patch.object(orders, "notify", notify), \
         patch.object(orders, "_balance_link", AsyncMock(return_value="https://rzp.io/l/x")):
        run(orders.send_due_reminders(db, now=now))
    return notify, bell


@pytest.fixture(autouse=True)
def _stop_patches():
    yield
    patch.stopall()


def _deal_row(db):
    return db.rows("deals")[0]


# ── cancel ───────────────────────────────────────────────────────────────────

def test_day_8_nothing_paid_is_cancelled_by_the_system_coupon_freed_customer_told_once(db):
    _deal(db)
    db.add("coupon_uses", tenant_id=T, coupon_id="c1", deal_id="d1", discount_paise=1000)
    notify, bell = _sweep(db, day(8))
    deal = _deal_row(db)
    assert deal["stage"] == "lost" and deal["lost_reason"] == "Not paid in 8 days"
    assert deal["overdue_done_at"]
    assert db.rows("coupon_uses") == []                          # the code goes back
    assert db.rows("catalog_items")[0]["stock_quantity"] == 4    # nothing was taken off for an unpaid order
    assert db.rows("stock_movements") == []
    notify.assert_awaited_once()
    assert notify.await_args.args[2:4] == ("d1", "auto_cancelled")
    bell.assert_not_called()
    notify2, _ = _sweep(db, day(9), notify=notify)               # the next run: nothing more
    assert notify2.await_count == 1 and _deal_row(db)["stage"] == "lost"


def test_day_7_is_too_early(db):
    _deal(db)
    notify, bell = _sweep(db, day(7, hours=5))
    assert _deal_row(db)["stage"] == "awaiting_payment"
    notify.assert_not_awaited()
    bell.assert_not_called()


def test_setting_off_never_cancels(db):
    _deal(db)
    _days(db, "off")
    notify, bell = _sweep(db, day(25))
    assert _deal_row(db)["stage"] == "awaiting_payment"
    notify.assert_not_awaited()
    bell.assert_not_called()


def test_setting_10_waits_until_day_10(db):
    _deal(db)
    _days(db, "10")
    _sweep(db, day(9))
    assert _deal_row(db)["stage"] == "awaiting_payment"
    _sweep(db, day(10))
    assert _deal_row(db)["stage"] == "lost" and _deal_row(db)["lost_reason"] == "Not paid in 10 days"


def test_not_before_all_three_reminders_went(db):
    """Reminders switched off keep reminders_sent below 3: the order is never cancelled behind the owner's back."""
    _deal(db, reminders_sent=2, last_reminder_at=day(3).isoformat())
    with patch.object(orders, "balance_reminders_on", return_value=False):
        _sweep(db, day(12))
    assert _deal_row(db)["stage"] == "awaiting_payment"


def test_never_on_top_of_a_reminder_just_sent(db):
    """Day 3 setting: the cancel waits a day after the third (day 7) reminder."""
    _deal(db, last_reminder_at=day(7, hours=0).isoformat())
    _days(db, "3")
    _sweep(db, day(7, hours=2))
    assert _deal_row(db)["stage"] == "awaiting_payment"
    _sweep(db, day(8, hours=1))
    assert _deal_row(db)["stage"] == "lost"


@pytest.mark.parametrize("finished", [
    {"ready_at": "2026-11-12T10:00:00+05:30"},
    {"delivery_status": "ready"},
    {"delivery_status": "shipped"},
    {"delivery_status": "delivered"},
])
def test_finished_or_handed_over_work_with_nothing_paid_is_never_cancelled(db, finished):
    _deal(db, **finished)
    notify, bell = _sweep(db, day(9))
    assert _deal_row(db)["stage"] == "awaiting_payment"
    notify.assert_not_awaited()
    assert bell.call_count == 1                                  # staff hear about it once instead


def test_part_paid_is_never_cancelled_and_rings_balance_still_due_once(db):
    _deal(db, paid_paise=100000)
    notify, bell = _sweep(db, day(8))
    assert _deal_row(db)["stage"] == "awaiting_payment"
    notify.assert_not_awaited()
    bell.assert_called_once()
    assert bell.call_args.kwargs["deal_id"] == "d1" and bell.call_args.kwargs["balance_paise"] == 140000
    _, bell2 = _sweep(db, day(9), bell=bell)
    _sweep(db, day(10), bell=bell)
    assert bell.call_count == 1


def test_shop_orders_are_untouched(db):
    _deal(db, shop_payment="online")
    _deal(db, id="d2", shop_payment="cod", paid_paise=0)
    notify, bell = _sweep(db, day(12))
    assert {d["stage"] for d in db.rows("deals")} == {"awaiting_payment"}
    notify.assert_not_awaited()
    bell.assert_not_called()


def test_a_booking_advance_order_is_left_to_the_booking_hold(db):
    _deal(db)
    db.add("bookings", id="bk-1", tenant_id=T, deal_id="d1", status="booked")
    notify, bell = _sweep(db, day(12))
    assert _deal_row(db)["stage"] == "awaiting_payment"
    bell.assert_not_called()


def test_money_landing_at_the_same_moment_stops_the_cancel(db):
    """The claiming update only matches an order with nothing paid."""
    from app.services import deals as deals_service
    _deal(db, paid_paise=0)
    _deal_row(db)["paid_paise"] = 5000          # a part payment landed after the read
    assert deals_service.mark_lost(T, "d1", "Not paid in 8 days", only_from=("awaiting_payment",),
                                   only_unpaid=True, db=db) is None
    assert _deal_row(db)["stage"] == "awaiting_payment"


# ── the message, the template and the setting ───────────────────────────────

def test_the_cancel_message_names_the_order_and_its_template_fills_three_blanks(db):
    deal = _deal(db)
    with patch.object(orders, "_shop_name", return_value="Demo Silks"):
        text, values = orders.compose(db, T, deal, "auto_cancelled")
    assert text == "Order AST-0012 was cancelled as it wasn't paid. Want it again? Reply here."
    assert values == ["Priya", "AST-0012", "Demo Silks"]
    spec = orders.ORDER_TEMPLATES[orders.TEMPLATE_FOR_KIND["auto_cancelled"]]
    assert spec["name"] == "anril_order_cancelled" and spec["body"].count("{{") == 3
    assert len(spec["examples"]) == 3


def test_the_template_is_in_set_up_templates():
    from app.services import template_setup
    e = template_setup.entry("order_cancelled")
    assert e and e.name == "anril_order_cancelled" and len(e.labels) == 3


def test_the_setting_reads_default_off_and_numbers_and_refuses_out_of_range(db):
    assert orders.unpaid_cancel_days(db, T) == 8
    assert orders.save_unpaid_cancel_days(db, T, None) is None
    assert orders.unpaid_cancel_days(db, T) is None
    assert orders.save_unpaid_cancel_days(db, T, 12) == 12
    assert orders.unpaid_cancel_days(db, T) == 12
    for bad in (2, 31):
        with pytest.raises(OrderError):
            orders.save_unpaid_cancel_days(db, T, bad)


def test_an_unreadable_setting_cancels_nothing(db):
    class Broken(FakeSupabase):
        def table(self, name):
            if name == "app_settings":
                raise RuntimeError("down")
            return super().table(name)
    assert orders.unpaid_cancel_days(Broken(), T) is None


def test_the_setting_routes_are_owner_only_for_writing_and_refuse_bad_days(db):
    from fastapi import HTTPException
    from app.routes import orders as routes
    deps = {r.path + m: r for r in routes.router.routes for m in getattr(r, "methods", [])}
    put, get = deps["/unpaid-cancel" + "PUT"], deps["/unpaid-cancel" + "GET"]
    assert any(d.call is routes.require_owner for d in put.dependant.dependencies)
    assert any(d.call is routes.require_deals_view for d in get.dependant.dependencies)
    ctx = {"tenant_id": T}
    with patch.object(routes, "get_supabase", return_value=db):
        assert routes.put_unpaid_cancel(routes.CancelDaysIn(days=None), ctx) == {"days": None}
        assert routes.get_unpaid_cancel(ctx) == {"days": None}
        assert routes.put_unpaid_cancel(routes.CancelDaysIn(days=14), ctx) == {"days": 14}
        with pytest.raises(HTTPException):
            routes.put_unpaid_cancel(routes.CancelDaysIn(days=40), ctx)


def _connected(key, *a, tenant_id=None, **k):
    return {"meta_phone_number_id": "pn", "meta_access_token": "tok", "meta_waba_id": "waba"}.get(key)


def test_outside_24_hours_the_cancel_goes_by_its_template_or_is_skipped_quietly(db):
    _deal(db)
    db.add("tenants", id=T, name="Demo Silks")
    template = {"id": "tc", "name": "anril_order_cancelled", "body_text": orders.ORDER_TEMPLATES["order_cancelled"]["body"]}
    with patch("app.config_dynamic.get_setting", side_effect=_connected), \
         patch("app.services.call_details_share._approved_templates", return_value=[]):
        out = run(orders.notify(db, T, "d1", "auto_cancelled"))
    assert (out["sent"], out["reason"]) == (False, "outside_24h_no_template")
    with patch("app.config_dynamic.get_setting", side_effect=_connected), \
         patch("app.services.call_details_share._approved_templates", return_value=[template]), \
         patch("app.services.meta_cloud.send_template_message", AsyncMock(return_value={"messages": [{"id": "w1"}]})) as tpl:
        out = run(orders.notify(db, T, "d1", "auto_cancelled"))
    assert (out["sent"], out["via"]) == (True, "template")
    assert tpl.await_args.args[1] == "anril_order_cancelled"
    values = [p["text"] for p in tpl.await_args.kwargs["components"][0]["parameters"]]
    assert values[:2] == ["Priya", "AST-0012"]
    assert db.rows("deal_messages")[0]["kind"] == "auto_cancelled"


# ── hostile review (planner), 21 Dec ─────────────────────────────────────────

def test_orders_that_wait_never_starve_a_due_one(db):
    """Rows skipped on every run (a business with cancel Off) used to fill the 200-row page for ever."""
    for i in range(250):
        _deal(db, id=f"off{i}", tenant_id="tenant-off", lead_id="L1")
    db.add("app_settings", tenant_id="tenant-off", key=orders.CANCEL_DAYS_KEY, value="off")
    _deal(db, id="due", reminders_from=START.isoformat())
    _sweep(db, day(8))
    due = next(d for d in db.rows("deals") if d["id"] == "due")
    assert due["stage"] == "lost"


@pytest.mark.parametrize("days,sent,last", [(3, 1, 1), (5, 2, 3), (7, 2, 3)])
def test_an_early_cancel_day_is_kept_not_held_back_for_the_day_7_reminder(db, days, sent, last):
    """The screen says "On day 5 ... is cancelled": only the reminders due before that day must have gone."""
    _deal(db, reminders_sent=sent, last_reminder_at=day(last).isoformat())
    _days(db, str(days))
    _sweep(db, day(days, hours=-20))
    assert _deal_row(db)["stage"] == "awaiting_payment"
    _sweep(db, day(days))
    assert _deal_row(db)["stage"] == "lost"


def test_an_early_cancel_day_still_waits_for_its_own_reminders(db):
    _deal(db, reminders_sent=1, last_reminder_at=day(1).isoformat())
    _days(db, "5")
    with patch.object(orders, "REMINDER_HOURS_IST", (0, 24)):
        run(orders.close_overdue_orders(db, day(5)))
    assert _deal_row(db)["stage"] == "awaiting_payment"
