"""Group 6 Journey safety (docs/plans/group6-journey-safety.md; migration 414): journey priority, one journey message
per customer per India day, and the one daily limit that holds only marketing but counts everything automatic."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services import daily_limit
from app.services import journey_day
from app.services import journey_runs as jr
from app.services import lead_reply_followups as lr
from app.services import lead_sources
from app.services import message_hours
from app.services import reengagement_service as reng
from tests.fake_supabase import FakeSupabase

T, OTHER = "t1", "t2"
NOW = datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc)          # Monday 12:00 IST
MIDNIGHT = datetime(2026, 12, 21, 18, 30, tzinfo=timezone.utc)    # Tuesday 00:00 IST
TOMORROW_9 = datetime(2026, 12, 22, 3, 30, tzinfo=timezone.utc)   # Tuesday 09:00 IST, when messages go out again


class ClockedDB(FakeSupabase):
    """New rows are stamped with the test's time, so what a sweep sends counts towards that day."""
    now = NOW

    def _stamp(self):
        return self.now.isoformat()


@pytest.fixture
def db():
    lead_sources._PLATFORM.clear()
    return ClockedDB()


@pytest.fixture
def sends():
    m = MagicMock()
    m.whatsapp = AsyncMock(return_value="wamid.w")
    return m


@pytest.fixture
def switches():
    return {"cap": None, "hours": message_hours.default_hours()}


@pytest.fixture(autouse=True)
def _patched(sends, switches):
    with patch.object(jr, "ai_replies_allowed", return_value=True), \
         patch.object(lr, "ai_replies_allowed", return_value=True), \
         patch.object(jr, "get_message_hours", side_effect=lambda *a: switches["hours"]), \
         patch.object(lr, "get_message_hours", side_effect=lambda *a: switches["hours"]), \
         patch.object(daily_limit, "get_setting", side_effect=lambda *a, **k: switches["cap"]), \
         patch.object(lr, "get_setting", return_value=None), \
         patch("app.services.ai_reply.send_whatsapp", new=sends.whatsapp), \
         patch("app.services.ai_reply.get_last_send_error", return_value="(#131026) Message undeliverable"):
        jr._UNLOGGED.clear()
        yield


def step(minutes=0, text="Hello", **kw):
    return {"delay_minutes": minutes, "message_type": "text", "message_content": text, "template_name": None,
            "template_variables": [], "fallback_template_name": None, "fallback_template_variables": [],
            "can_wait": True, "skip_if_sent": None, **kw}


def journey(db, name, *steps, tenant=T, **kw):
    return db.add("journeys", **{**dict(tenant_id=tenant, name=name, trigger="booking_came", trigger_filter={},
                                        steps=list(steps) or [step(text=name)], stop_on_reply=False,
                                        stop_on_booked=False, enabled=True, version=1, priority="normal"), **kw})


def lead(db, tenant=T, **kw):
    return db.add("leads", **{**dict(tenant_id=tenant, name="Asha", phone="919800000001", source="whatsapp", segment="A",
                                     last_inbound_at=(NOW - timedelta(hours=1)).isoformat(), opted_out=False,
                                     whatsapp_undeliverable=False, ai_enabled=True, needs_human_attention=False), **kw})


def start(db, j, who, at=NOW, ref="r1"):
    assert jr.start_for_event(db, j["tenant_id"], who["id"], j["trigger"], ref, at=at, journey_ids={j["id"]}) == 1
    return next(r for r in db.rows("journey_runs") if r["journey_id"] == j["id"] and r["ref_id"] == ref)


async def sweep(db, now=NOW):
    db.now = now
    with patch.object(jr, "utcnow", return_value=now):
        return await jr.process_due(db, now=now)


def went(sends):
    return [c.args[1] for c in sends.whatsapp.await_args_list]


def history(db, run, k=0):
    return next((r for r in db.rows("journey_sends") if r["run_id"] == run["id"] and r["step_index"] == k), None)


def row(db, run):
    return next(r for r in db.rows("journey_runs") if r["id"] == run["id"])


def chat(db, who, at=NOW - timedelta(minutes=30), **kw):
    db.rows("messages").append({**dict(tenant_id=T, lead_id=who["id"], direction="outbound", channel="whatsapp", content="x",
                                       sent_by_user_id=None, reply_source=None, meta_message_id=None,
                                       created_at=at.isoformat()), **kw})


def fill_the_limit(db, who, n=3, **kw):
    for _ in range(n):
        chat(db, who, **kw)


# ── B: one journey message a day ─────────────────────────────────

@pytest.mark.asyncio
async def test_the_highest_priority_goes_and_the_rest_wait_for_tomorrow(db, sends):
    who = lead(db)
    low = start(db, journey(db, "Low", priority="low"), who, at=NOW - timedelta(hours=3))
    normal = start(db, journey(db, "Normal"), who, at=NOW - timedelta(hours=2))
    high = start(db, journey(db, "High", priority="high"), who, at=NOW)
    assert await sweep(db) == 1
    assert went(sends) == ["High"]
    assert row(db, high)["status"] == "finished"
    for run in (low, normal):
        r, h = row(db, run), history(db, run)
        assert (r["status"], r["next_index"], jr._ts(r["hold_until"])) == ("running", 0, TOMORROW_9)
        assert (h["status"], h["reason_code"]) == ("waiting", "journey_day")
        assert h["reason"] == "Waiting for tomorrow: another journey messaged them today"


@pytest.mark.asyncio
async def test_same_priority_the_older_run_goes_first(db, sends):
    who = lead(db)
    # Due first but started later: the older run is the one that started first.
    start(db, journey(db, "Newer", step(0, "Newer")), who, at=NOW - timedelta(minutes=30))
    start(db, journey(db, "Older", step(60, "Older")), who, at=NOW - timedelta(minutes=60))
    assert await sweep(db) == 1
    assert went(sends) == ["Older"]


@pytest.mark.asyncio
async def test_waiting_runs_go_one_a_day_exactly_once_however_many_there_are(db, sends):
    """Four due together take four days; the 2-day drop for stale steps never eats one that only gave way."""
    who = lead(db, last_inbound_at=(NOW + timedelta(days=9)).isoformat())        # the 24-hour window stays open
    for n in range(1, 5):
        start(db, journey(db, f"J{n}"), who, at=NOW - timedelta(minutes=10 - n))
    for day in range(6):
        for minutes in (0, 1, 60):
            await sweep(db, (NOW if day == 0 else TOMORROW_9 + timedelta(days=day - 1)) + timedelta(minutes=minutes))
        assert went(sends) == [f"J{n}" for n in range(1, min(day + 1, 4) + 1)]
    assert {r["status"] for r in db.rows("journey_runs")} == {"finished"}
    assert [h["status"] for h in db.rows("journey_sends")] == ["sent"] * 4


@pytest.mark.asyncio
async def test_giving_way_never_drops_a_step_with_a_limit_of_one_either(db, sends, switches):
    """The journey that went also fills a limit of 1: still "another journey today", not a stale step after 2 days."""
    switches["cap"] = "1"
    who = lead(db, last_inbound_at=(NOW + timedelta(days=9)).isoformat())
    runs = [start(db, journey(db, f"J{n}"), who, at=NOW - timedelta(minutes=10 - n)) for n in range(1, 5)]
    for day in range(6):
        await sweep(db, NOW if day == 0 else TOMORROW_9 + timedelta(days=day - 1))
        if day == 0:
            assert history(db, runs[1])["reason_code"] == "journey_day"
    assert went(sends) == ["J1", "J2", "J3", "J4"]


@pytest.mark.asyncio
async def test_a_birthday_wish_goes_on_the_birthday(db, sends):
    """A wish a day late is wrong, so another journey's message that morning doesn't move it."""
    who = lead(db)
    start(db, journey(db, "Morning", priority="high"), who)
    await sweep(db)
    start(db, journey(db, "Wish", step(0, "Happy birthday"), step(2 * 1440, "Gift"), trigger="birthday"), who,
          at=NOW + timedelta(hours=1))
    assert await sweep(db, NOW + timedelta(hours=1)) == 1
    assert went(sends) == ["Morning", "Happy birthday"]


@pytest.mark.asyncio
async def test_a_birthday_wish_goes_before_a_higher_priority_and_takes_the_day(db, sends):
    who = lead(db)
    high = start(db, journey(db, "High", priority="high"), who, at=NOW - timedelta(hours=1))
    start(db, journey(db, "Wish", step(0, "Happy birthday"), trigger="birthday", priority="low"), who)
    assert await sweep(db) == 1
    assert went(sends) == ["Happy birthday"] and history(db, high)["reason_code"] == "journey_day"


@pytest.mark.asyncio
async def test_a_birthday_journeys_later_steps_wait_like_any_other(db, sends):
    who = lead(db)
    start(db, journey(db, "High", priority="high"), who)
    run = start(db, journey(db, "Wish", step(1440, "Gift"), trigger="birthday"), who, at=NOW - timedelta(days=1))
    assert await sweep(db) == 1
    assert went(sends) == ["High"] and history(db, run)["reason_code"] == "journey_day"


@pytest.mark.asyncio
async def test_later_waits_count_from_when_the_step_really_went(db, sends):
    who = lead(db)
    start(db, journey(db, "High", priority="high"), who)
    run = start(db, journey(db, "Two", step(0, "one"), step(2 * 1440, "two")), who)
    await sweep(db)
    await sweep(db, TOMORROW_9)
    assert went(sends) == ["High", "one"]
    assert jr._ts(row(db, run)["next_at"]) == TOMORROW_9 + timedelta(days=2)


@pytest.mark.asyncio
async def test_first_come_keeps_the_day_when_a_better_one_is_due_later(db, sends):
    who = lead(db)
    start(db, journey(db, "Low", priority="low"), who)
    high = start(db, journey(db, "High", step(60, "High"), priority="high"), who)
    assert await sweep(db) == 1                              # nothing is held back for a journey that might come
    assert await sweep(db, NOW + timedelta(hours=1)) == 0
    assert went(sends) == ["Low"] and history(db, high)["reason_code"] == "journey_day"


@pytest.mark.asyncio
async def test_a_second_step_of_the_same_journey_on_the_same_day_waits_too(db, sends):
    who = lead(db)
    run = start(db, journey(db, "Two", step(0, "one"), step(60, "two")), who)
    await sweep(db)
    assert await sweep(db, NOW + timedelta(hours=1)) == 0
    assert history(db, run, 1)["reason"] == "Waiting for tomorrow: this journey already messaged them today"
    assert await sweep(db, TOMORROW_9) == 1
    assert went(sends) == ["one", "two"]


@pytest.mark.asyncio
async def test_two_workers_at_once_send_one(db, sends):
    """The second worker runs while the first one's message is on its way: it sees the same due runs."""
    who = lead(db)
    a = start(db, journey(db, "A", priority="high"), who)
    b = start(db, journey(db, "B"), who)
    seen = []

    async def slow_send(*args, **kw):
        if not seen:
            seen.append(1)
            assert await jr.process_due(db, now=NOW) == 0
            assert row(db, a)["hold_until"] is None          # its own message is going: not held, not sent again
        return "wamid.w"
    sends.whatsapp.side_effect = slow_send
    assert await sweep(db) == 1
    assert went(sends) == ["A"]
    assert row(db, a)["status"] == "finished" and jr._ts(row(db, b)["hold_until"]) == TOMORROW_9


@pytest.mark.asyncio
async def test_a_worker_that_died_mid_send_is_taken_over_after_a_while(db, sends):
    who = lead(db)
    run = start(db, journey(db, "A"), who)
    assert journey_day.claim(db, run, 0, NOW) is None         # then the worker died
    assert await sweep(db, NOW + timedelta(minutes=1)) == 0
    assert await sweep(db, NOW + journey_day.LEASE + timedelta(minutes=1)) == 1


@pytest.mark.asyncio
async def test_a_message_that_never_left_gives_the_day_back(db, sends):
    who = lead(db)
    failed = start(db, journey(db, "High", priority="high"), who)
    start(db, journey(db, "Low", priority="low"), who)
    sends.whatsapp.side_effect = [None, "wamid.w"]            # WhatsApp refuses the first
    assert await sweep(db) == 1
    assert history(db, failed)["status"] == "failed"
    assert went(sends) == ["High", "Low"]


@pytest.mark.asyncio
async def test_a_skipped_step_a_waiting_step_and_a_crash_give_the_day_back(db, sends):
    who = lead(db, last_inbound_at=(NOW - timedelta(days=3)).isoformat())     # 24-hour window closed, no backup
    start(db, journey(db, "Closed window"), who)
    assert await sweep(db) == 0 and db.rows("journey_days") == []
    who = lead(db, phone="919800000002")
    start(db, journey(db, "No number", step(0, message_type="template", template_name="x")), who)
    with patch.object(reng, "send_followup_template", new=AsyncMock(side_effect=reng.NoSenderAvailable())):
        assert await sweep(db) == 0
    assert db.rows("journey_days") == []
    who = lead(db, phone="919800000003")
    start(db, journey(db, "Crash"), who)
    with patch.object(lr, "deliver_step", new=AsyncMock(side_effect=RuntimeError("boom"))):
        assert await sweep(db) == 0
    assert db.rows("journey_days") == []


@pytest.mark.asyncio
async def test_a_better_journey_that_is_skipped_lets_the_next_one_go(db, sends):
    who = lead(db)
    chat(db, who, template_name="feedback_ask")
    start(db, journey(db, "High", step(0, "High", skip_if_sent={"template_name": "feedback_ask", "hours": 24}),
                      priority="high"), who)
    start(db, journey(db, "Low", priority="low"), who)
    assert await sweep(db) == 1 and went(sends) == ["Low"]


@pytest.mark.asyncio
async def test_test_runs_neither_take_nor_obey_the_day(db, sends):
    who = lead(db)
    j = journey(db, "Real")
    start(db, j, who)
    with patch.object(jr, "utcnow", return_value=NOW):
        jr.start_test(db, T, j["id"], who["phone"])
        jr.start_test(db, T, j["id"], who["phone"])
    assert await sweep(db) == 3
    assert len(db.rows("journey_days")) == 1


@pytest.mark.asyncio
async def test_steps_that_send_nothing_are_never_held(db, sends):
    who = lead(db)
    fill_the_limit(db, who)
    start(db, journey(db, "Message", priority="high", trigger="booking_paid"), who)
    assert await sweep(db) == 1
    journey_day.claim(db, {"id": "other", "tenant_id": T, "lead_id": who["id"]}, 0, NOW)
    call = start(db, journey(db, "Call", {"delay_minutes": 0, "message_type": "call", "can_wait": False, "note": None}), who)
    with patch("app.services.callbacks.add_callback") as add:
        await sweep(db)
    add.assert_called_once()
    assert row(db, call)["status"] == "finished"


@pytest.mark.asyncio
async def test_the_day_turns_at_midnight_in_india(db, sends, switches):
    switches["hours"] = {**message_hours.default_hours(), "on": False}
    who = lead(db)
    late = MIDNIGHT - timedelta(minutes=10)
    start(db, journey(db, "Before"), who, at=late)
    start(db, journey(db, "After", step(20, "After")), who, at=late)
    assert await sweep(db, late) == 1
    assert await sweep(db, MIDNIGHT + timedelta(minutes=10)) == 1
    assert [d["day"] for d in db.rows("journey_days")] == ["2026-12-21", "2026-12-22"]


@pytest.mark.asyncio
async def test_with_no_message_hours_it_goes_at_the_same_time_tomorrow_not_at_midnight(db, sends, switches):
    switches["hours"] = {**message_hours.default_hours(), "on": False}
    who = lead(db)
    start(db, journey(db, "High", priority="high"), who)
    held = start(db, journey(db, "Low", priority="low"), who)
    await sweep(db)
    assert jr._ts(row(db, held)["hold_until"]) == NOW + timedelta(days=1)


@pytest.mark.asyncio
async def test_other_customers_and_other_businesses_have_their_own_day(db, sends):
    start(db, journey(db, "Mine"), lead(db))
    start(db, journey(db, "Second customer"), lead(db, phone="919800000002"))
    start(db, journey(db, "Other business", tenant=OTHER), lead(db, tenant=OTHER))
    assert await sweep(db) == 3


# ── C: service journeys ──────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", ["order_date_moved", "booking_paid", "next_visit_due"])
async def test_service_journeys_go_on_a_taken_day_over_the_limit_and_count(db, sends, trigger):
    who = lead(db)
    start(db, journey(db, "Marketing", priority="high"), who)
    await sweep(db)
    fill_the_limit(db, who, 5)
    before = daily_limit.automatic_sent_today(db, T, who["id"], NOW)
    start(db, journey(db, "Service", step(0, "one"), step(0, "two"), trigger=trigger, priority="low"), who)
    if trigger == "next_visit_due":       # it is checked against the date on its booking before every step
        db.add("bookings", id="r1", tenant_id=T, lead_id=who["id"], status="came", next_visit_on="2026-12-22")
        db.rows("journey_runs")[-1]["ref_key"] = "next:2026-12-22"
    assert await sweep(db) == 1 and await sweep(db) == 1
    assert went(sends) == ["Marketing", "one", "two"]
    assert daily_limit.automatic_sent_today(db, T, who["id"], NOW) == before + 2


@pytest.mark.asyncio
async def test_a_service_journey_does_not_use_up_the_day(db, sends):
    who = lead(db)
    start(db, journey(db, "Service", trigger="order_date_moved", priority="high"), who)
    start(db, journey(db, "Marketing"), who)
    assert await sweep(db) == 2


# ── D: the one daily limit ───────────────────────────────────────

@pytest.mark.asyncio
async def test_a_journey_step_over_the_limit_says_why_and_goes_tomorrow(db, sends, switches):
    switches["cap"] = "2"
    who = lead(db)
    fill_the_limit(db, who, 2)
    run = start(db, journey(db, "J"), who)
    assert await sweep(db) == 0
    assert history(db, run)["reason_code"] == "daily_cap"
    assert history(db, run)["reason"] == "Waiting for tomorrow: they already got 2 automatic messages today"
    assert await sweep(db, TOMORROW_9) == 1 and await sweep(db, TOMORROW_9 + timedelta(minutes=1)) == 0
    assert went(sends) == ["J"]


@pytest.mark.asyncio
async def test_an_offer_reminder_waits_at_the_limit_and_goes_the_next_day(db, sends):
    who = lead(db)
    fill_the_limit(db, who)
    db.add("coupons", id="c1", tenant_id=T, code="DIWALI10", enabled=True, ends_at=(NOW + timedelta(days=3)).isoformat())
    j = journey(db, "Code ending", trigger="coupon_unused")
    assert jr.start_for_event(db, T, who["id"], "coupon_unused", "c1", at=NOW, ref_key="coupon:c1") == 1
    assert await sweep(db) == 0
    for at in (MIDNIGHT, TOMORROW_9, TOMORROW_9 + timedelta(minutes=1)):
        await sweep(db, at)
    assert went(sends) == [j["name"]]


async def followups(db, now=NOW):
    db.now = now
    with patch.object(lr, "utcnow", return_value=now):
        return await lr.process_due(db)


def followup(db, who):
    return db.add("lead_reply_followups", tenant_id=T, name="Quiet", enabled=True, target_segments=["A"], target_sources=[],
                  target_group_id=None, stop_on_booked=True, stop_on_lost=True, steps=[step(30, "Still there?")],
                  enabled_at=(NOW - timedelta(days=5)).isoformat())


@pytest.mark.asyncio
async def test_a_follow_up_waits_at_the_shared_limit_and_goes_the_next_day(db, sends):
    who = lead(db)
    fill_the_limit(db, who)            # none of them follow-ups, so the follow-ups' own limit isn't reached
    followup(db, who)
    assert await followups(db) == 0
    [r] = db.rows("lead_reply_followup_sends")
    assert (r["status"], r["reason_code"]) == ("waiting", "day_total")
    assert lr.fc.reason_words("day_total") == "Waiting for tomorrow: they already got the day's limit of automatic messages"
    assert await followups(db, TOMORROW_9) == 1
    assert [r["status"] for r in db.rows("lead_reply_followup_sends")] == ["sent"]


@pytest.mark.asyncio
async def test_the_follow_ups_own_stricter_limit_still_holds(db, sends, switches):
    switches["cap"] = "10"
    who = lead(db)
    followup(db, who)
    for _ in range(3):
        db.add("lead_reply_followup_sends", tenant_id=T, lead_id=who["id"], followup_id="old", status="sent", day_step=False)
    assert await followups(db) == 0
    assert [r["reason_code"] for r in db.rows("lead_reply_followup_sends") if r["status"] == "waiting"] == ["daily_cap"]


def _count(db, who, now=NOW):
    return daily_limit.automatic_sent_today(db, T, who["id"], now)


def test_a_broadcast_counts_once_with_or_without_its_chat_row(db):
    who = lead(db)
    reach = dict(tenant_id=T, lead_id=who["id"], broadcast_id="b1", created_at=NOW.isoformat())
    chat(db, who, meta_message_id="wamid.1")
    db.add("broadcast_recipients", **reach, send_status="sent", meta_message_id="wamid.1")       # the same message
    assert _count(db, who) == 1
    db.add("broadcast_recipients", **reach, send_status="sent", meta_message_id="wamid.2")       # chat row not written
    assert _count(db, who) == 2
    db.add("broadcast_recipients", **reach, send_status="failed", meta_message_id=None)
    db.add("broadcast_recipients", **{**reach, "tenant_id": OTHER}, send_status="sent", meta_message_id="wamid.3")
    db.add("broadcast_recipients", **{**reach, "lead_id": "else"}, send_status="sent", meta_message_id="wamid.4")
    assert _count(db, who) == 2


def test_a_payment_message_without_a_chat_row_counts_once(db):
    who = lead(db)
    daily_limit.note_sent(db, T, who["id"], "receipt", "wamid.9")
    assert _count(db, who) == 1
    chat(db, who, meta_message_id="wamid.9")
    assert _count(db, who) == 1
    daily_limit.note_sent(db, T, who["id"], "receipt", None)          # WhatsApp gave no id: it never left
    daily_limit.note_sent(db, T, None, "receipt", "wamid.10")         # not a saved customer
    assert _count(db, who) == 1
    assert _count(db, who, MIDNIGHT) == 0


def test_an_order_message_logged_in_both_places_counts_once(db):
    """orders.notify writes the chat row and deal_messages for the same message; only the chat row is counted."""
    who = lead(db)
    chat(db, who, id="m1", meta_message_id="wamid.1")
    db.add("deal_messages", tenant_id=T, deal_id="d1", kind="shipped", sent_via="template", message_id="m1")
    assert _count(db, who) == 1


def test_noting_a_sent_message_never_raises():
    broken = MagicMock()
    broken.table.side_effect = RuntimeError("db down")
    daily_limit.note_sent(broken, T, "l1", "receipt", "wamid.1")


@pytest.mark.asyncio
async def test_a_payment_link_message_is_noted(db, sends):
    from app.services import deals
    who = lead(db)
    deal = db.add("deals", tenant_id=T, lead_id=who["id"], stage="awaiting_payment", deal_number=1, total_paise=50000,
                  paid_paise=0, payment_link="https://rzp.io/x", link_expires_at=(NOW + timedelta(days=300)).isoformat())
    with patch("app.services.blocked_guard.is_blocked", new=AsyncMock(return_value=False)), \
         patch.object(deals, "_link_is_live", return_value=True):
        await deals.send_payment_link(T, deal["id"], db=db)
        sends.whatsapp.return_value = None                            # refused: never left
        await deals.send_payment_link(T, deal["id"], db=db)
    assert [(n["lead_id"], n["kind"], n["meta_message_id"]) for n in db.rows("automatic_notices")] == \
        [(who["id"], "pay_link", "wamid.w")]


@pytest.mark.asyncio
async def test_a_payment_receipt_and_the_view_order_button_go_over_the_limit_and_count(db, sends):
    from app.routes import intake
    who = lead(db)
    fill_the_limit(db, who, 5)
    paid = {"payload": {"payment": {"entity": {"id": "pay_1", "amount": 109900}}}}
    shop = {"shop_payment": "online", "deal_number": 42, "bill_token": "bt_1", "paid_paise": 0, "lead_id": who["id"]}
    with patch("app.services.deals.record_payment",
               return_value={"status": "recorded", "won": True, "deal": {"lead_id": who["id"]}, "stock_warnings": []}), \
         patch.object(intake, "get_supabase", return_value=db), patch.object(intake, "_shop_deal", return_value=shop), \
         patch.object(intake, "_send_invoice_if_asked", new=AsyncMock(return_value=False)), \
         patch.object(intake, "send_whatsapp", new=sends.whatsapp), \
         patch("app.services.booking_messages.confirm_paid_booking", new=AsyncMock()), \
         patch("app.services.meta_cloud.send_cta_url_message",
               new=AsyncMock(return_value={"messages": [{"id": "wamid.view"}]})):
        await intake._handle_deal_payment_event(paid, "payment_link.paid", "d1", T)
    assert [(n["kind"], n["meta_message_id"]) for n in db.rows("automatic_notices")] == \
        [("receipt", "wamid.w"), ("view_order", "wamid.view")]
    assert _count(db, who) == 7


@pytest.mark.asyncio
async def test_an_auto_message_goes_over_the_limit_and_counts(db):
    from app.services import auto_messages, automation_guards
    who = lead(db)
    fill_the_limit(db, who, 5)
    rule = db.add("auto_message_rules", tenant_id=T, enabled=True, template_id="tp1")
    db.add("message_templates", id="tp1", tenant_id=T, name="welcome", language="en", status="APPROVED", body_text="Hi",
           buttons=[])
    send = db.add("auto_message_sends", tenant_id=T, rule_id=rule["id"], lead_id=who["id"], phone=who["phone"],
                  status="queued", source="website")
    with patch.object(automation_guards, "instant_template_allowed", return_value=True), \
         patch("app.services.meta_cloud.send_template_message",
               new=AsyncMock(return_value={"messages": [{"id": "wamid.auto"}]})) as out:
        assert await auto_messages.send_one(db, send) is True
    out.assert_awaited_once()
    assert _count(db, who) == 6


def test_only_the_marketing_senders_look_at_the_limit():
    """Broadcasts, auto-messages, order, booking and payment messages must never be held: none of them may read the
    limit. Only the journey runner, the follow-ups and the settings screen do."""
    import re
    from pathlib import Path
    app = Path(daily_limit.__file__).resolve().parents[1]
    readers = {p.relative_to(app).as_posix() for p in app.rglob("*.py")
               if re.search(r"daily_limit\.(reached|cap|automatic_sent_today)\(", p.read_text(encoding="utf-8"))}
    assert readers == {"routes/journeys.py", "services/journey_runs.py", "services/lead_reply_followups.py"}


# ── A: priority ──────────────────────────────────────────────────

def test_priority_is_saved_checked_and_kept_by_older_screens(db):
    from app.services import journeys
    body = {"name": "J", "trigger": "booking_came", "steps": [{"delay_minutes": 0, "message_type": "call"}]}
    j = journeys.create_journey(db, T, body, "u1")
    assert j["priority"] == "normal"
    j = journeys.update_journey(db, T, j["id"], {**body, "priority": "high"})
    assert j["priority"] == "high" and j["version"] == 1              # not a change of steps
    assert journeys.update_journey(db, T, j["id"], body)["priority"] == "high"
    with pytest.raises(journeys.JourneyError, match="Pick High, Normal or Low"):
        journeys.update_journey(db, T, j["id"], {**body, "priority": "urgent"})


@pytest.mark.asyncio
async def test_the_sweep_reads_every_journey_column_it_uses(db, sends):
    """The fake database returns whole rows whatever is selected, so read the column list itself. `trigger` was once
    missing: on the real database no run then stopped for a cancelled order or an ended offer."""
    import inspect
    import re
    from tests.fake_supabase import _Query
    asked = []
    real = _Query.select

    def select(self, columns="*", count=None):
        if self.name == "journeys":
            asked.append(columns)
        return real(self, columns, count)
    start(db, journey(db, "J"), lead(db))
    with patch.object(_Query, "select", select):
        await sweep(db)
    used = set(re.findall(r'\b(?:journey|j)\.get\("(\w+)"', "".join(
        inspect.getsource(f) for f in (jr.check, jr._advance, jr.process_due))))
    assert "trigger" in used and used <= {c.strip() for c in asked[0].split(",")}
