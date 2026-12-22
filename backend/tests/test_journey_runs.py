"""Journey runs: starting, the checks before every send, sending, test runs
(docs/plans/journeys-engine-step-1.md, section E; migration 408)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services import daily_limit
from app.services import journey_runs as jr
from app.services import lead_reply_followups as lr
from app.services import lead_sources
from app.services import reengagement_service as reng
from tests.fake_supabase import FakeSupabase

T, OTHER = "t1", "t2"
NOW = datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc)          # Monday 12:00 IST
NEXT_IST_MIDNIGHT = datetime(2026, 12, 21, 18, 30, tzinfo=timezone.utc)
TEST_PHONE = "919800000099"


@pytest.fixture
def db():
    lead_sources._PLATFORM.clear()
    return FakeSupabase()


@pytest.fixture
def sends():
    m = MagicMock()
    m.template = AsyncMock(return_value="wamid.t")
    m.whatsapp = AsyncMock(return_value="wamid.w")
    m.meta_template = AsyncMock(return_value={"messages": [{"id": "wamid.test"}]})
    return m


@pytest.fixture
def switches():
    return {"ai": True, "hours_open": True, "next_open": NOW + timedelta(hours=9)}


@pytest.fixture(autouse=True)
def _patched(sends, switches):
    with patch.object(jr, "utcnow", return_value=NOW), \
         patch.object(jr, "ai_replies_allowed", side_effect=lambda *a, **k: switches["ai"]), \
         patch.object(jr, "get_message_hours", return_value={"on": True}), \
         patch.object(jr, "may_send_now", side_effect=lambda hours, now: switches["hours_open"]), \
         patch.object(jr, "next_send_time", side_effect=lambda hours, now: switches["next_open"]), \
         patch.object(daily_limit, "get_setting", return_value=None), \
         patch.object(reng, "send_followup_template", new=sends.template), \
         patch.object(reng, "_header_component", return_value=None), \
         patch("app.services.ai_reply.send_whatsapp", new=sends.whatsapp), \
         patch("app.services.ai_reply.get_last_send_error", return_value="(#131047) Re-engagement message"), \
         patch("app.services.meta_cloud.send_template_message", new=sends.meta_template):
        yield


def step(minutes=60, kind="text", **kw):
    s = {"delay_minutes": minutes, "message_type": kind,
         "message_content": "Thank you for coming!" if kind == "text" else None,
         "template_name": "come_back" if kind == "template" else None, "template_variables": [],
         "fallback_template_name": None, "fallback_template_variables": [], "can_wait": True,
         "skip_if_sent": None}
    s.update(kw)
    return s


def journey(db, steps, tenant=T, name="After the visit", **kw):
    row = dict(tenant_id=tenant, name=name, trigger="booking_came", trigger_filter={}, steps=steps,
               stop_on_reply=False, stop_on_booked=True, enabled=True, version=1)
    row.update(kw)
    return db.add("journeys", **row)


def lead(db, wrote=NOW - timedelta(hours=1), tenant=T, **kw):
    row = dict(tenant_id=tenant, name="Asha", phone="919800000001", source="whatsapp",
               last_inbound_at=wrote.isoformat() if wrote else None, opted_out=False,
               whatsapp_undeliverable=False, ai_enabled=True, needs_human_attention=False)
    row.update(kw)
    return db.add("leads", **row)


def start(db, who, ref="b1", at=NOW, service_id=None, trigger="booking_came", tenant=T):
    return jr.start_for_event(db, tenant, who["id"] if who else None, trigger, ref, service_id=service_id, at=at)


async def run(db, now=NOW):
    with patch.object(jr, "utcnow", return_value=now):
        return await jr.process_due(db, now=now)


def runs(db):
    return db.rows("journey_runs")


def history(db):
    return sorted(db.rows("journey_sends"), key=lambda r: r["step_index"])


def chat(db, minutes_ago, **kw):
    row = dict(tenant_id=T, direction="outbound", channel="whatsapp", content="x", sent_by_user_id=None,
               reply_source=None, created_at=(NOW - timedelta(minutes=minutes_ago)).isoformat())
    row.update(kw)
    db.rows("messages").append(row)


# ── starting ─────────────────────────────────────────────────────

def test_came_starts_one_run_per_enabled_matching_journey(db):
    a = journey(db, [step(60), step(120)])
    journey(db, [step(30)], name="Second")
    journey(db, [step(30)], name="Didn't come", trigger="booking_no_show")
    journey(db, [step(30)], tenant=OTHER)
    who = lead(db)
    assert start(db, who) == 2
    first = next(r for r in runs(db) if r["journey_id"] == a["id"])
    assert first["status"] == "running" and first["next_index"] == 0 and first["journey_version"] == 1
    assert jr._ts(first["next_at"]) == NOW + timedelta(minutes=60) and first["steps"] == a["steps"]
    assert first["lead_id"] == who["id"] and first["ref_id"] == "b1" and first["test_phone"] is None


def test_came_twice_starts_one_run(db):
    journey(db, [step()])
    who = lead(db)
    assert start(db, who) == 1
    assert start(db, who) == 0
    assert len(runs(db)) == 1


def test_service_filter_limits_starts(db):
    journey(db, [step()], trigger_filter={"service_ids": ["s1"]})
    who = lead(db)
    assert start(db, who, service_id="s2") == 0
    assert start(db, who, service_id="s1") == 1


def test_disabled_journey_starts_nothing(db):
    journey(db, [step()], enabled=False)
    assert start(db, lead(db)) == 0


def test_booking_without_lead_starts_nothing(db):
    journey(db, [step()])
    assert start(db, None) == 0 and runs(db) == []


def test_start_never_raises_when_db_fails():
    broken = MagicMock()
    broken.table.side_effect = RuntimeError("db down")
    assert jr.start_for_event(broken, T, "l1", "booking_came", "b1") == 0


# ── sending ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_due_step_sends_and_schedules_next(db, sends):
    journey(db, [step(60), step(120, message_content="See you soon")])
    start(db, lead(db))
    assert await run(db, NOW + timedelta(minutes=59)) == 0
    assert await run(db, NOW + timedelta(minutes=60)) == 1
    sends.whatsapp.assert_awaited_once()
    assert sends.whatsapp.await_args.args[1] == "Thank you for coming!"
    [row] = history(db)
    assert row["status"] == "sent" and row["step_index"] == 0 and row["meta_message_id"] == "wamid.w"
    r = runs(db)[0]
    assert r["next_index"] == 1 and jr._ts(r["next_at"]) == NOW + timedelta(minutes=180)
    assert [m["reply_source"] for m in db.rows("messages")] == ["journey"]


@pytest.mark.asyncio
async def test_last_step_finishes_run(db):
    journey(db, [step(0)])
    start(db, lead(db))
    assert await run(db) == 1
    assert runs(db)[0]["status"] == "finished" and runs(db)[0]["next_at"] is None
    assert await run(db, NOW + timedelta(days=1)) == 0


@pytest.mark.asyncio
async def test_run_keeps_its_steps_after_edit(db, sends):
    j = journey(db, [step(0)])
    start(db, lead(db))
    db.table("journeys").update({"steps": [step(0, message_content="New words")], "version": 2}).eq("id", j["id"]).execute()
    await run(db)
    assert sends.whatsapp.await_args.args[1] == "Thank you for coming!"


@pytest.mark.asyncio
async def test_turned_off_journey_stops_runs(db, sends):
    j = journey(db, [step(0)])
    start(db, lead(db))
    db.table("journeys").update({"enabled": False}).eq("id", j["id"]).execute()
    assert await run(db) == 0
    sends.whatsapp.assert_not_awaited()
    assert runs(db)[0]["status"] == "stopped" and runs(db)[0]["stop_reason"] == "journey_off"


@pytest.mark.asyncio
async def test_opted_out_stops_run(db, sends):
    journey(db, [step(0)])
    start(db, lead(db, opted_out=True))
    assert await run(db) == 0
    assert runs(db)[0]["stop_reason"] == "opted_out" and history(db)[0]["status"] == "skipped"


@pytest.mark.asyncio
async def test_reply_after_start_stops_run_only_when_turned_on(db, sends):
    journey(db, [step(0)])
    journey(db, [step(0)], name="Stops on reply", stop_on_reply=True)
    start(db, lead(db, wrote=NOW + timedelta(minutes=5)), at=NOW)
    assert await run(db, NOW + timedelta(minutes=10)) == 1
    reasons = {r["stop_reason"] for r in runs(db)}
    assert reasons == {None, "replied"}


@pytest.mark.asyncio
async def test_new_booking_stops_run(db, sends):
    journey(db, [step(60)])
    who = lead(db)
    start(db, who)
    db.add("bookings", id="b2", tenant_id=T, lead_id=who["id"], status="booked",
           created_at=(NOW + timedelta(minutes=10)).isoformat())
    assert await run(db, NOW + timedelta(minutes=60)) == 0
    assert runs(db)[0]["stop_reason"] == "booked"


@pytest.mark.asyncio
async def test_team_takeover_waits_not_stops(db, sends):
    journey(db, [step(0), step(180 * 24 * 60)])
    start(db, lead(db, needs_human_attention=True))
    assert await run(db) == 0
    r = runs(db)[0]
    assert r["status"] == "running" and r["hold_until"] and history(db)[0]["reason_code"] == "team"


@pytest.mark.asyncio
async def test_held_step_still_expires_and_later_steps_go_on(db, sends, switches):
    switches["ai"] = False
    journey(db, [step(0), step(60)])
    start(db, lead(db), at=NOW - timedelta(days=3))
    assert await run(db) == 0
    assert history(db)[0]["status"] == "skipped" and history(db)[0]["reason_code"] == "expired"
    assert runs(db)[0]["next_index"] == 1


@pytest.mark.asyncio
async def test_next_visit_booked_before_start_stops_run(db, sends):
    journey(db, [step(60)])
    who = lead(db)
    db.add("bookings", id="b0", tenant_id=T, lead_id=who["id"], status="booked",
           created_at=(NOW - timedelta(minutes=5)).isoformat(), start_at=(NOW + timedelta(days=30)).isoformat())
    db.add("bookings", id="old", tenant_id=T, lead_id=who["id"], status="came",
           created_at=(NOW - timedelta(days=60)).isoformat(), start_at=(NOW - timedelta(days=59)).isoformat())
    start(db, who)
    assert await run(db, NOW + timedelta(minutes=60)) == 0
    assert runs(db)[0]["stop_reason"] == "booked"


@pytest.mark.asyncio
async def test_step_with_a_sent_row_is_not_sent_again(db, sends):
    journey(db, [step(0), step(60)])
    start(db, lead(db))
    r = runs(db)[0]
    db.add("journey_sends", tenant_id=T, run_id=r["id"], journey_id=r["journey_id"], lead_id=r["lead_id"],
           step_index=0, status="sent", what="Your text")
    assert await run(db) == 0
    sends.whatsapp.assert_not_awaited()
    assert runs(db)[0]["next_index"] == 1


@pytest.mark.asyncio
async def test_intake_in_progress_waits_not_stops(db, sends):
    journey(db, [step(0)])
    who = lead(db)
    db.add("intake_sessions", tenant_id=T, lead_id=who["id"], status="awaiting_payment")
    start(db, who)
    assert await run(db) == 0
    r = runs(db)[0]
    assert r["status"] == "running" and r["hold_until"]
    assert history(db)[0]["status"] == "waiting" and history(db)[0]["reason_code"] == "intake"


@pytest.mark.asyncio
async def test_skip_if_sent_skips_step_and_continues(db, sends):
    journey(db, [step(0, skip_if_sent={"template_name": "feedback_ask", "hours": 48}), step(60)])
    who = lead(db)
    chat(db, 600, lead_id=who["id"], template_name="feedback_ask")
    start(db, who)
    assert await run(db) == 0
    assert history(db)[0]["status"] == "skipped" and history(db)[0]["reason_code"] == "already_sent"
    assert runs(db)[0]["next_index"] == 1


@pytest.mark.asyncio
async def test_daily_cap_holds_until_next_ist_day(db, sends):
    journey(db, [step(0)])
    who = lead(db)
    for _ in range(3):
        chat(db, 30, lead_id=who["id"], template_name="offer")
    start(db, who)
    assert await run(db) == 0
    assert jr._ts(runs(db)[0]["hold_until"]) == NEXT_IST_MIDNIGHT
    assert history(db)[0]["reason_code"] == "daily_cap"


@pytest.mark.asyncio
async def test_held_run_is_not_rechecked_before_hold_until(db, sends):
    journey(db, [step(0)])
    who = lead(db)
    for _ in range(3):
        chat(db, 30, lead_id=who["id"], template_name="offer")
    start(db, who)
    await run(db)
    db.tables["messages"] = []
    assert await run(db, NOW + timedelta(minutes=5)) == 0
    assert history(db)[0]["reason_code"] == "daily_cap"   # not looked at again: still the old reason
    assert await run(db, NEXT_IST_MIDNIGHT) == 1          # hold over (hours are mocked open)


@pytest.mark.asyncio
async def test_outside_message_hours_holds(db, sends, switches):
    switches["hours_open"] = False
    journey(db, [step(0)])
    start(db, lead(db))
    assert await run(db) == 0
    assert jr._ts(runs(db)[0]["hold_until"]) == switches["next_open"]
    assert history(db)[0]["reason_code"] == "hours"
    switches["hours_open"] = True
    assert await run(db, switches["next_open"]) == 1
    assert history(db)[0]["status"] == "sent"


@pytest.mark.asyncio
async def test_cant_wait_step_ignores_hours_and_cap_but_counts(db, sends, switches):
    switches["hours_open"] = False
    journey(db, [step(0, can_wait=False)])
    who = lead(db)
    for _ in range(3):
        chat(db, 30, lead_id=who["id"], template_name="offer")
    start(db, who)
    assert await run(db) == 1
    db.rows("messages")[-1]["created_at"] = NOW.isoformat()   # the fake stamps new rows in January
    assert db.rows("messages")[-1]["reply_source"] == "journey"
    assert daily_limit.automatic_sent_today(db, T, who["id"], NOW) == 4


@pytest.mark.asyncio
async def test_closed_window_uses_fallback_else_skips(db, sends):
    # Two customers: one gets one journey message a day (test_journey_safety.py).
    journey(db, [step(0, fallback_template_name="come_back")])
    journey(db, [step(0)], name="No backup", trigger="booking_no_show")
    start(db, lead(db, wrote=NOW - timedelta(days=3)))
    start(db, lead(db, wrote=NOW - timedelta(days=3), phone="919800000002"), trigger="booking_no_show")
    assert await run(db) == 1
    statuses = sorted((r["status"], r["reason_code"]) for r in history(db))
    assert statuses == [("sent_fallback", None), ("skipped", "window")]
    sends.whatsapp.assert_not_awaited()


@pytest.mark.asyncio
async def test_ai_replies_off_waits(db, sends, switches):
    switches["ai"] = False
    journey(db, [step(0)])
    start(db, lead(db))
    assert await run(db) == 0
    assert history(db)[0]["reason_code"] == "ai_off" and runs(db)[0]["status"] == "running"


@pytest.mark.asyncio
async def test_no_number_free_waits(db, sends):
    sends.template.side_effect = reng.NoSenderAvailable()
    journey(db, [step(0, kind="template")])
    start(db, lead(db))
    assert await run(db) == 0
    assert history(db)[0]["status"] == "waiting" and history(db)[0]["reason_code"] == "no_sender"
    assert runs(db)[0]["next_index"] == 0 and runs(db)[0]["hold_until"]


@pytest.mark.asyncio
async def test_expired_step_is_skipped(db, sends):
    journey(db, [step(0), step(60)])
    start(db, lead(db), at=NOW - timedelta(days=3))
    assert await run(db) == 0
    assert history(db)[0]["reason_code"] == "expired"
    assert runs(db)[0]["next_index"] == 1


@pytest.mark.asyncio
async def test_journey_chat_rows_say_journey_and_followups_still_say_reengagement(db, sends):
    journey(db, [step(0, kind="template")])
    who = lead(db)
    start(db, who)
    await run(db)
    assert sends.template.await_args.kwargs["reply_source"] == "journey"
    await lr.deliver_step(db, T, who, step(0), True)
    assert db.rows("messages")[-1]["reply_source"] == "reengagement"


# ── test runs ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_test_run_shortens_waits_and_sends_only_to_test_phone(db, sends):
    db.add("message_templates", tenant_id=T, name="come_back", language="ta", status="APPROVED")
    j = journey(db, [step(24 * 60), step(2 * 24 * 60, kind="template", template_variables=["name"])],
                enabled=False)
    who = lead(db)
    r = jr.start_test(db, T, j["id"], TEST_PHONE)
    assert r["test_phone"] == TEST_PHONE and r["lead_id"] is None
    assert await run(db) == 1
    assert sends.whatsapp.await_args.args[0] == TEST_PHONE
    assert jr._ts(runs(db)[0]["next_at"]) == NOW + timedelta(minutes=1)
    assert await run(db, NOW + timedelta(minutes=1)) == 1
    args = sends.meta_template.await_args
    assert args.args[:3] == (TEST_PHONE, "come_back", "ta")
    assert args.kwargs["components"] == [{"type": "body", "parameters": [{"type": "text", "text": "Test"}]}]
    assert runs(db)[0]["status"] == "finished"
    assert db.rows("messages") == [] and not any(r.get("lead_id") == who["id"] for r in runs(db))


def test_stop_run_ends_it_and_only_for_its_business(db):
    journey(db, [step()])
    start(db, lead(db))
    rid = runs(db)[0]["id"]
    assert jr.stop_run(db, OTHER, rid) is False
    assert jr.stop_run(db, T, rid) is True
    assert runs(db)[0]["status"] == "stopped" and runs(db)[0]["stop_reason"] == "stopped_by_team"
    assert jr.stop_run(db, T, rid) is False


# ── more starts (docs/plans/journeys-more-starts.md, D2) ─────────

def order(db, who, minutes_after_start=10, stage="awaiting_payment", **kw):
    row = dict(tenant_id=T, lead_id=who["id"], stage=stage,
               created_at=(NOW + timedelta(minutes=minutes_after_start)).isoformat())
    row.update(kw)
    return db.add("deals", **row)


@pytest.mark.asyncio
async def test_ordered_since_stops_the_run(db, sends):
    journey(db, [step(60)], trigger="cart_left", stop_on_ordered=True)
    who = lead(db)
    jr.start_for_event(db, T, who["id"], "cart_left", None, ref_key="cart:1")
    order(db, who)
    assert await run(db, NOW + timedelta(minutes=60)) == 0
    sends.whatsapp.assert_not_awaited()
    assert runs(db)[0]["status"] == "stopped" and runs(db)[0]["stop_reason"] == "ordered"


@pytest.mark.asyncio
async def test_the_order_that_started_it_does_not_stop_it(db, sends):
    journey(db, [step(60)], trigger="order_paid", stop_on_ordered=True)
    who = lead(db)
    mine = order(db, who, minutes_after_start=0)
    jr.start_for_event(db, T, who["id"], "order_paid", mine["id"])
    assert await run(db, NOW + timedelta(minutes=60)) == 1


@pytest.mark.asyncio
async def test_cancelled_or_older_order_does_not_stop_it(db, sends):
    journey(db, [step(60)], trigger="cart_left", stop_on_ordered=True)
    who = lead(db)
    order(db, who, stage="lost")
    order(db, who, minutes_after_start=-60)
    jr.start_for_event(db, T, who["id"], "cart_left", None, ref_key="cart:1")
    assert await run(db, NOW + timedelta(minutes=60)) == 1


@pytest.mark.asyncio
async def test_stop_on_ordered_off_keeps_going(db, sends):
    journey(db, [step(60)], trigger="cart_left", stop_on_ordered=False)
    who = lead(db)
    jr.start_for_event(db, T, who["id"], "cart_left", None, ref_key="cart:1")
    order(db, who)
    assert await run(db, NOW + timedelta(minutes=60)) == 1


def call_step(minutes=0, note="Ask how the fit is"):
    return step(minutes, kind="call", message_content=None, note=note, can_wait=False)


@pytest.mark.asyncio
async def test_call_step_adds_a_callback_and_moves_on(db, sends):
    journey(db, [call_step(), step(60)], name="After delivery")
    who = lead(db, call_status="new")
    start(db, who)
    assert await run(db) == 0
    sends.whatsapp.assert_not_awaited()
    [job] = db.rows("follow_up_jobs")
    assert job["lead_id"] == who["id"] and job["channel"] == "phone" and job["cadence"] == "callback"
    assert job["status"] == "pending" and job["tenant_id"] == T and job["scheduled_for"] == NOW.isoformat()
    assert job["message_preview"] == "Journey: After delivery. Ask how the fit is"
    assert db.rows("leads")[0]["call_status"] == "new"   # a journey never rewrites the call status
    [row] = history(db)
    assert row["status"] == "sent" and row["what"] == "Added to Leads to call"
    assert runs(db)[0]["next_index"] == 1


@pytest.mark.asyncio
async def test_call_step_adds_one_callback_even_if_its_history_row_fails(db, sends):
    journey(db, [call_step(), step(60)])
    start(db, lead(db))
    with patch.object(jr, "_record", side_effect=RuntimeError("db hiccup")):
        await run(db)
        await run(db, now=NOW + timedelta(minutes=1))
    assert len(db.rows("follow_up_jobs")) == 1
    jr._UNLOGGED.clear()


@pytest.mark.asyncio
async def test_a_deleted_customer_is_stopped(db, sends):
    journey(db, [step(60)])
    start(db, lead(db, deleted_at="2026-12-01T00:00:00+00:00"))
    await run(db, now=NOW + timedelta(minutes=61))
    sends.whatsapp.assert_not_awaited()
    assert runs(db)[0]["status"] == "stopped" and runs(db)[0]["stop_reason"] == "deleted"


@pytest.mark.asyncio
async def test_call_step_is_not_held_by_ai_off_or_a_team_takeover(db, sends):
    journey(db, [call_step()])
    start(db, lead(db))
    with patch.object(jr, "ai_replies_allowed", return_value=False), \
         patch.object(jr.lr, "_team_has_it", return_value="team"):
        await run(db)
    assert len(db.rows("follow_up_jobs")) == 1


@pytest.mark.asyncio
async def test_call_step_skips_do_not_call(db):
    journey(db, [call_step()])
    start(db, lead(db, do_not_call=True))
    await run(db)
    assert db.rows("follow_up_jobs") == []
    [row] = history(db)
    assert row["status"] == "skipped" and row["reason_code"] == "no_call"


@pytest.mark.asyncio
async def test_call_step_ignores_message_hours_and_daily_limit(db, switches):
    switches["hours_open"] = False
    journey(db, [call_step()])
    who = lead(db)
    for m in range(5):
        chat(db, m + 1, lead_id=who["id"])
    start(db, who)
    await run(db)
    assert len(db.rows("follow_up_jobs")) == 1


@pytest.mark.asyncio
async def test_test_run_call_step_adds_nothing(db):
    j = journey(db, [call_step()])
    jr.start_test(db, T, j["id"], TEST_PHONE)
    await run(db, NOW + timedelta(minutes=1))
    assert db.rows("follow_up_jobs") == []
    assert history(db)[0]["what"] == "Call (test run: nobody added)"


@pytest.mark.asyncio
async def test_context_fills_template_variables_and_text(db, sends):
    journey(db, [step(0, message_content="Order {order_number} is now due on {new_date}, {name}.")],
            trigger="order_date_moved")
    who = lead(db)
    jr.start_for_event(db, T, who["id"], "order_date_moved", "d1", ref_key="date:2026-12-30",
                       context={"order_number": "#12", "new_date": "30 Dec"})
    await run(db)
    assert sends.whatsapp.await_args.args[1] == "Order #12 is now due on 30 Dec, Asha."


@pytest.mark.asyncio
async def test_context_reaches_template_sends(db, sends):
    journey(db, [step(0, kind="template", template_variables=["name", "new_date"])], trigger="order_date_moved")
    who = lead(db)
    jr.start_for_event(db, T, who["id"], "order_date_moved", "d1", ref_key="date:2026-12-30",
                       context={"new_date": "30 Dec"})
    await run(db)
    assert sends.template.await_args.kwargs["values"] == {"new_date": "30 Dec"}


def test_once_while_running_skips_a_second_start(db):
    journey(db, [step(60)], trigger="item_asked")
    who = lead(db)
    assert jr.start_for_event(db, T, who["id"], "item_asked", None, ref_key="item:a", once_while_running=True) == 1
    assert jr.start_for_event(db, T, who["id"], "item_asked", None, ref_key="item:b", once_while_running=True) == 0
    db.table("journey_runs").update({"status": "finished"}).eq("lead_id", who["id"]).execute()
    assert jr.start_for_event(db, T, who["id"], "item_asked", None, ref_key="item:b", once_while_running=True) == 1


def test_same_ref_key_starts_once(db):
    journey(db, [step(60)], trigger="birthday")
    who = lead(db)
    assert jr.start_for_event(db, T, who["id"], "birthday", None, ref_key="birthday:2026") == 1
    assert jr.start_for_event(db, T, who["id"], "birthday", None, ref_key="birthday:2026") == 0
    assert jr.start_for_event(db, T, who["id"], "birthday", None, ref_key="birthday:2027") == 1
    assert {r["ref_key"] for r in runs(db)} == {"birthday:2026", "birthday:2027"}


# ── second review fixes ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_moved_booking_is_sent_with_its_new_time(db, sends):
    journey(db, [step(0, message_content="See you on {when} for {service}")], trigger="booking_paid")
    who = lead(db)
    db.add("booking_services", id="s1", tenant_id=T, name="Facial")
    b = db.add("bookings", tenant_id=T, lead_id=who["id"], service_id="s1", status="booked",
               start_at="2026-12-30T05:30:00+00:00")
    jr.start_for_event(db, T, who["id"], "booking_paid", b["id"], context={"service": "Facial", "when": "Wed 30 Dec, 11:00 AM"})
    db.table("bookings").update({"start_at": "2026-12-31T08:30:00+00:00"}).eq("id", b["id"]).execute()
    await run(db)
    assert sends.whatsapp.await_args.args[1] == "See you on Thu 31 Dec, 2:00 PM for Facial"


@pytest.mark.asyncio
async def test_a_cancelled_order_stops_its_journey(db, sends):
    journey(db, [step(0)], trigger="order_paid")
    who = lead(db)
    d = db.add("deals", tenant_id=T, lead_id=who["id"], stage="lost")
    jr.start_for_event(db, T, who["id"], "order_paid", d["id"])
    await run(db)
    sends.whatsapp.assert_not_awaited()
    assert runs(db)[0]["status"] == "stopped" and runs(db)[0]["stop_reason"] == "cancelled"


@pytest.mark.asyncio
async def test_a_cancelled_booking_stops_its_journey(db, sends):
    journey(db, [step(0)], trigger="booking_paid")
    who = lead(db)
    b = db.add("bookings", tenant_id=T, lead_id=who["id"], status="cancelled", start_at="2026-12-30T05:30:00+00:00")
    jr.start_for_event(db, T, who["id"], "booking_paid", b["id"])
    await run(db)
    sends.whatsapp.assert_not_awaited()
    assert runs(db)[0]["stop_reason"] == "cancelled"


@pytest.mark.asyncio
async def test_a_quote_is_not_an_order(db, sends):
    journey(db, [step(60)], trigger="cart_left", stop_on_ordered=True)
    who = lead(db)
    jr.start_for_event(db, T, who["id"], "cart_left", None, ref_key="cart:x", at=NOW - timedelta(hours=2))
    db.add("deals", tenant_id=T, lead_id=who["id"], stage="quoted", created_at=(NOW - timedelta(hours=1)).isoformat())
    await run(db)
    sends.whatsapp.assert_awaited_once()
    db.add("deals", tenant_id=T, lead_id=who["id"], stage="awaiting_payment",
           created_at=(NOW - timedelta(minutes=30)).isoformat())
    assert jr._ordered_since(db, runs(db)[0]) is True


# ── their next visit is tomorrow (migration 417) ─────────────────

def next_visit_run(db, **journey_kw):
    """Started Mon 21 Dec for a visit on Tue 22 Dec; the first step is due at once."""
    journey(db, [step(0, "template")], trigger="next_visit_due", **journey_kw)
    who = lead(db)
    b = db.add("bookings", tenant_id=T, lead_id=who["id"], status="came", next_visit_on="2026-12-22",
               next_booking_id=None, start_at=(NOW - timedelta(days=7)).isoformat(),
               created_at=(NOW - timedelta(days=9)).isoformat())
    assert jr.start_for_event(db, T, who["id"], "next_visit_due", b["id"], at=NOW, ref_key="next:2026-12-22",
                              context={"service": "Facial", "next_date": "Tue 22 Dec"}, replace_running=True) == 1
    return db.rows("bookings")[0]


@pytest.mark.asyncio
async def test_next_visit_reminder_goes_and_the_daily_limit_does_not_hold_it(db, sends):
    next_visit_run(db)
    with patch.object(daily_limit, "reached", return_value=True):
        assert await run(db) == 1
    assert sends.template.await_count == 1 and runs(db)[0]["status"] == "finished"
    assert db.rows("journey_days") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change,code", [
    ({"next_visit_on": "2026-12-29"}, "next_visit_changed"),
    ({"next_visit_on": None}, "next_visit_changed"),
    ({"next_visit_on": None, "next_booking_id": "b9"}, "next_visit_booked"),
])
async def test_next_visit_changed_cleared_or_booked_stops_the_run(db, sends, change, code):
    next_visit_run(db).update(change)
    assert await run(db) == 0
    r = runs(db)[0]
    assert (r["status"], r["stop_reason"]) == ("stopped", code) and jr.words(code) != code
    assert sends.template.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("service,start,end", [
    ("s2", "2027-02-28T05:30:00+00:00", ("finished", None)),       # another service, months away
    ("s1", "2027-02-28T05:30:00+00:00", ("stopped", "booked")),    # the same service, booked instead
])
async def test_next_visit_run_stops_only_for_a_booking_that_replaces_it(db, sends, service, start, end):
    b = next_visit_run(db)
    b.update(service_id="s1", start_at="2026-12-14T05:30:00+00:00")
    db.add("bookings", tenant_id=T, lead_id=b["lead_id"], service_id=service, status="booked", start_at=start,
           created_at="2026-12-14T07:00:00+00:00")
    await run(db)
    assert (runs(db)[0]["status"], runs(db)[0]["stop_reason"]) == end


@pytest.mark.asyncio
async def test_next_visit_reminder_held_by_message_hours_never_goes_after_the_visit_day(db, sends, switches):
    next_visit_run(db)
    switches["hours_open"] = False
    switches["next_open"] = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
    assert await run(db) == 0 and history(db)[0]["reason_code"] == "hours"
    switches["hours_open"] = True
    after = datetime(2026, 12, 22, 18, 30, tzinfo=timezone.utc)          # Wed 23 Dec, midnight IST
    assert await run(db, after) == 0
    assert (runs(db)[0]["status"], runs(db)[0]["stop_reason"]) == ("stopped", "next_visit_passed")


@pytest.mark.asyncio
async def test_next_visit_reminder_may_still_go_on_the_day_itself(db, sends):
    next_visit_run(db)
    assert await run(db, datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)) == 1


@pytest.mark.asyncio
async def test_aftercare_still_goes_to_someone_who_booked_again_at_the_counter(db, sends):
    for name, stops in (("Aftercare tips", False), ("6-month recall", True)):
        journey(db, [step(180, fallback_template_name="thanks")], name=name, stop_on_booked=stops)
    who = lead(db)
    db.add("bookings", id="b1", tenant_id=T, lead_id=who["id"], status="came", start_at=NOW.isoformat())
    db.add("bookings", id="b2", tenant_id=T, lead_id=who["id"], status="booked",
           start_at=(NOW + timedelta(days=14)).isoformat(), created_at=(NOW - timedelta(minutes=5)).isoformat())
    assert start(db, who) == 2
    assert await run(db, NOW + timedelta(hours=3)) == 1
    assert sorted((r["status"], r["stop_reason"]) for r in runs(db)) == [("finished", None), ("stopped", "booked")]
