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
    journey(db, [step(0, fallback_template_name="come_back")])
    journey(db, [step(0)], name="No backup")
    start(db, lead(db, wrote=NOW - timedelta(days=3)))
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
