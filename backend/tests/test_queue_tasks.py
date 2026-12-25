"""M2: the 27 scheduled jobs as Procrastinate periodic tasks (SPEC.md section 5).

Run with:
    cd backend && python -m pytest tests/test_queue_tasks.py -q -p no:cacheprovider
"""
import inspect
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from croniter import croniter

import app.main
from app.queue import tasks as queue_tasks
from app.queue.app import queue_app
from app.services.scoring_rules import MORNING_SUMMARY_HOUR_IST

START = datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc)  # a Monday
FIRES = 30

MESSAGES = {
    "scheduled-broadcasts", "reengagement-rules", "silence-nudge", "callback-notifications",
    "pending-whatsapp-alerts", "auto-messages", "scheduled-templates", "sms-send",
    "call-alert-summary", "brain-weekly-digest", "instant-forms-catch-up", "otp-sweep", "voice-campaign-dispatch",
    "unmarked-bookings", "campaign-morning-summary", "order-payment-reminders", "batch-expiry", "alert-sweeps",
    "booking-release-holds", "booking-reminders", "booking-call-now", "shop-cod-timeout", "shop-accept-timeout", "visit-loan-followup", "course-waitlist-seats", "owner-whatsapp-alerts",
    "feedback-ask", "reports-monthly-bells", "evening-summary", "comeback-offers", "fee-reminders", "journeys",
    "journey-starts", "staff-attendance", "pay-page-sweep",
}
CALLS = {"call-ai-sweep", "crm-cutoff-sweep", "call-break-limits"}
COMPANION = {"companion-memory", "companion-diary", "companion-kb-ingest", "companion-kb-learning", "companion-grade-sample"}
CLASS_B = {"numbers-pool-sync", "send-log-prune", "password-help-prune", "scheduler-runs-prune", "private-send-meta-reconcile", "auto-archive-idle",
           "companion-app-data-prune", "companion-chips-prune", "companion-grade-sample", "razorpay-refund-check", "call-recordings-sweep",
           "customer-files-sweep"}
CLASS_C = {
    "reengagement-rules", "silence-nudge", "pending-whatsapp-alerts", "callback-notifications",
    "call-alert-summary", "brain-weekly-digest", "unmarked-bookings", "campaign-morning-summary", "order-payment-reminders", "batch-expiry",
    "booking-release-holds", "booking-reminders", "booking-call-now", "shop-cod-timeout", "shop-accept-timeout", "visit-loan-followup", "course-waitlist-seats", "owner-whatsapp-alerts",
    "feedback-ask", "reports-monthly-bells", "call-break-limits", "evening-summary", "comeback-offers", "fee-reminders",
    "journeys", "staff-attendance", "pay-page-sweep",
}
SYNC_JOBS = {
    "assignment-sweep", "recycle-contacts", "password-help-prune", "callback-notifications", "call-alert-summary",
    "ad-insights-sync", "brain-weekly-digest", "handover-stale-alert", "inbound-stopped-replying", "unmarked-bookings", "campaign-morning-summary", "batch-expiry", "alert-sweeps",
    "expense-repeats", "booking-call-now", "reports-monthly-bells", "call-break-limits",
    "evening-summary", "comeback-offers", "call-recordings-sweep", "customer-files-sweep", "bug-scan",
    "journey-starts", "staff-attendance",
}

# id -> (patch target, is the callee async, receives the Supabase client)
CALLEES = {
    "scheduled-broadcasts": ("app.main._process_scheduled_broadcasts", True, False),
    "token-health-check": ("app.main._check_token_health", True, False),
    "reengagement-rules": ("app.services.reengagement_service.process_due_reengagements", True, False),
    "silence-nudge": ("app.services.silence_nudge.drain_due_nudges", True, False),
    "journeys": ("app.services.journey_runs.process_due", True, False),
    "journey-starts": ("app.services.journey_starts.run_scans", False, False),
    "assignment-sweep": ("app.services.assignment.sweep_unassigned_leads", False, False),
    "recycle-contacts": ("app.services.contact_recycler.recycle_all_tenants", False, False),
    "callback-notifications": ("app.services.callback_notifications.process_callback_notifications", False, False),
    "number-quality-sync": ("app.services.number_sync.sync_all_number_quality", True, False),
    "ad-insights-sync": ("app.services.meta_ads_insights_sync.sync_all_tenants_ad_insights", False, False),
    "call-ai-sweep": ("app.services.call_ai_pipeline.sweep_call_ai", True, False),
    "pending-whatsapp-alerts": ("app.services.whatsapp_notify.process_due_whatsapp_alerts", True, False),
    "astro-push-reconcile": ("app.services.intake.reconcile_pending_astro_pushes", True, False),
    "intake-staleness-sweep": ("app.services.intake.sweep_stale_intake_sessions", True, False),
    "auto-messages": ("app.services.auto_messages.process_due_sends", True, False),
    "scheduled-templates": ("app.services.scheduled_templates.process_due", True, False),
    "sms-send": ("app.services.sms_campaigns.process_due_sms", True, True),
    "sms-reconcile": ("app.services.sms_delivery.reconcile", True, True),
    "sms-balance-sync": ("app.services.sms_wallet.sync_balances", True, True),
    "otp-sweep": ("app.services.otp.sweep", True, True),
    "voice-campaign-dispatch": ("app.services.voice_campaign_dispatcher.dispatch_once", True, False),
    "numbers-pool-sync": ("app.services.number_sync.sync_all_tenants_pool", True, False),
    "send-log-prune": ("app.services.outbound_router.prune_send_log", True, False),
    "password-help-prune": ("app.services.password_help.prune_old", False, True),
    "call-recordings-sweep": ("app.services.call_recordings.sweep_orphan_recordings", False, True),
    "customer-files-sweep": ("app.services.record_files.sweep_all_expired", False, True),
    "scheduler-runs-prune": ("app.main._prune_scheduler_runs", True, False),
    "companion-app-data-prune": ("app.companion.app_data_log.prune", True, False),
    "companion-chips-prune": ("app.companion.chip_pair.prune", True, False),
    "private-send-meta-reconcile": ("app.services.private_send.process_meta_reconcile", True, False),
    "auto-archive-idle": ("app.services.auto_archive.archive_idle_chats", True, False),
    "crm-cutoff-sweep": ("app.services.call_ai_pipeline.sweep_crm_cutoff", True, False),
    "instant-forms-catch-up": ("app.services.meta_lead_forms.catch_up_all", True, False),
    "call-alert-summary": ("app.services.call_alerts.send_morning_summaries", False, True),
    "brain-weekly-digest": ("app.services.brain_digest.send_weekly_digests", False, True),
    "companion-memory": ("app.companion.memory_sweep.run_memory_sweep", True, False),
    "companion-diary": ("app.companion.memory_sweep.run_diary_job", True, False),
    "companion-kb-ingest": ("app.companion.kb.ingest.run_pending", True, False),
    "companion-kb-learning": ("app.companion.kb.learning.run_nightly", True, False),
    "companion-grade-sample": ("app.companion.reply_grader.grade_day", True, False),
    "inbound-stopped-replying": ("app.services.inbound_auto_results.mark_stopped_replying", False, False),
    "handover-stale-alert": ("app.services.handover_alerts.sweep_stale_handovers", False, False),
    "unmarked-bookings": ("app.services.inbound_auto_results.remind_unmarked_bookings", False, False),
    "campaign-morning-summary": ("app.services.campaign_morning_summary.send_morning_summaries", False, False),
    "order-payment-reminders": ("app.services.orders.send_due_reminders", True, False),
    "pay-page-sweep": ("app.services.pay_page.sweep_unconfirmed_orders", True, False),
    "batch-expiry": ("app.services.stock_batches.ring_expiry_bells", False, False),
    "alert-sweeps": ("app.services.alert_events.sweep_hot_leads", False, False),
    "expense-repeats": ("app.services.expenses.run_repeats", False, False),
    "meta-catalogue-sync": ("app.services.meta_catalog.sync_all_tenants", True, False),
    "booking-release-holds": ("app.services.booking_messages.release_holds", True, False),
    "booking-reminders": ("app.services.booking_messages.send_reminders", True, False),
    "booking-call-now": ("app.services.booking_messages.flag_call_now", False, False),
    "shop-cod-timeout": ("app.services.shop_cod.cancel_unconfirmed", True, False),
    "shop-accept-timeout": ("app.services.shop_accept.expire", True, False),
    "feedback-ask": ("app.services.customer_feedback.ask_due_feedback", True, False),
    "visit-loan-followup": ("app.services.property_visit_messages.send_loan_followups", True, False),
    "course-waitlist-seats": ("app.services.courses.tell_waitlists", True, False),
    "owner-whatsapp-alerts": ("app.owner_wa.alerts.send_due", True, False),
    "reports-monthly-bells": ("app.services.reports_monthly.send_due_bells", False, False),
    "call-break-limits": ("app.services.call_rules.check_break_limits", False, True),
    "evening-summary": ("app.services.evening_summary.send_evening_summaries", False, True),
    "comeback-offers": ("app.services.comeback_offer.send_comeback_offers", False, True),
    "fee-reminders": ("app.services.fee_plans.send_fee_reminders", True, False),
    "razorpay-refund-check": ("app.services.order_refunds.check_pending_razorpay_refunds", True, False),
    "bug-scan": ("app.services.bug_scan.scan", False, False),
    "staff-attendance": ("app.staff_attendance.jobs.run_jobs", False, False),
}


IST = timezone(timedelta(hours=5, minutes=30))
MONDAY = 0

# The intended schedule, as people say it. Interval jobs: seconds between runs, aligned to the
# clock. Daily jobs: IST wall-clock times, optionally on one weekday only.
EVERY = {
    "scheduled-broadcasts": 60, "reengagement-rules": 60, "silence-nudge": 60, "journeys": 60, "journey-starts": 600, "pay-page-sweep": 600,
    "callback-notifications": 60, "pending-whatsapp-alerts": 60, "auto-messages": 60,
    "scheduled-templates": 60, "sms-send": 60, "companion-kb-ingest": 60, "otp-sweep": 60, "voice-campaign-dispatch": 60,
    "meta-catalogue-sync": 60, "booking-release-holds": 60, "owner-whatsapp-alerts": 60, "shop-accept-timeout": 60,
    "booking-reminders": 300, "booking-call-now": 300, "shop-cod-timeout": 300, "alert-sweeps": 300, "call-break-limits": 300, "feedback-ask": 900, "visit-loan-followup": 900, "course-waitlist-seats": 900,
    "assignment-sweep": 120, "call-ai-sweep": 180,
    "astro-push-reconcile": 300, "intake-staleness-sweep": 300, "handover-stale-alert": 300, "crm-cutoff-sweep": 600,
    "sms-reconcile": 900, "sms-balance-sync": 900, "recycle-contacts": 1800, "instant-forms-catch-up": 600, "ad-insights-sync": 3600, "comeback-offers": 3600,
    "token-health-check": 4 * 3600, "number-quality-sync": 4 * 3600, "bug-scan": 900, "staff-attendance": 60,
}
AT_IST = {
    "companion-memory": (["02:00"], None),
    "companion-kb-learning": (["02:30"], None),
    "companion-grade-sample": (["03:30"], None),
    "inbound-stopped-replying": ([f"{h:02d}:47" for h in range(24)], None),  # hourly at :17 UTC
    "unmarked-bookings": (["20:00"], None),
    "campaign-morning-summary": (["09:00"], None),
    "batch-expiry": (["09:30"], None),
    "expense-repeats": (["06:15"], None),
    "order-payment-reminders": ([f"{h:02d}:53" for h in range(24)], None),  # hourly at :23 UTC
    "companion-diary": ([f"{h:02d}:35" for h in range(24)], None),  # hourly at :05 UTC
    "numbers-pool-sync": (["06:00", "18:00"], None),
    "send-log-prune": (["03:00"], None),
    "password-help-prune": (["03:45"], None),
    "call-recordings-sweep": (["03:50"], None),
    "customer-files-sweep": (["04:10"], None),
    "scheduler-runs-prune": (["03:15"], None),
    "companion-app-data-prune": (["03:20"], None),
    "companion-chips-prune": (["03:25"], None),
    "private-send-meta-reconcile": (["03:30"], None),
    "auto-archive-idle": (["04:00"], None),
    "call-alert-summary": ([f"{MORNING_SUMMARY_HOUR_IST:02d}:00"], None),
    "brain-weekly-digest": (["09:00"], MONDAY),
    "reports-monthly-bells": (["09:00"], None),
    "evening-summary": (["20:00"], None),
    "fee-reminders": (["10:00"], None),
    "razorpay-refund-check": (["07:00"], None),
}


# The queue's own upkeep tasks (app/queue/safety.py), not business jobs.
SAFETY_TASKS = {"rescue-stalled", "queue-cleanup"}


def _periodic() -> dict[str, object]:
    return {
        pid: pt for (_, pid), pt in queue_app.periodic_registry.periodic_tasks.items() if pid not in SAFETY_TASKS
    }


def _call_task(name: str):
    func = queue_app.tasks[name].func
    return func(timestamp=0)


def test_every_scheduled_job_has_a_periodic_task():
    every = {pid for (_, pid) in queue_app.periodic_registry.periodic_tasks}
    assert every == set(EVERY) | set(AT_IST) | SAFETY_TASKS
    assert len(_periodic()) == 68


def test_task_name_matches_periodic_id():
    for (task_name, periodic_id), pt in queue_app.periodic_registry.periodic_tasks.items():
        assert task_name == periodic_id == pt.task.name


def _ist_fires(times: list[str], weekday: int | None) -> list[datetime]:
    fires, day = [], START.astimezone(IST).date()
    while len(fires) < FIRES:
        if weekday is None or day.weekday() == weekday:
            for t in times:
                h, m = map(int, t.split(":"))
                at = datetime(day.year, day.month, day.day, h, m, tzinfo=IST).astimezone(timezone.utc)
                if at > START:
                    fires.append(at)
        day += timedelta(days=1)
    return sorted(fires)[:FIRES]


def _croniter_fires(cron: str) -> list[datetime]:
    it = croniter(cron, START)
    return [it.get_next(datetime) for _ in range(FIRES)]


def test_daily_jobs_fire_at_their_ist_times():
    for job_id, (times, weekday) in AT_IST.items():
        assert _croniter_fires(_periodic()[job_id].cron) == _ist_fires(times, weekday), job_id


def test_interval_jobs_keep_their_period_aligned_to_the_clock():
    for job_id, seconds in EVERY.items():
        fires = _croniter_fires(_periodic()[job_id].cron)
        gaps = {(b - a).total_seconds() for a, b in zip(fires, fires[1:])}
        assert gaps == {seconds}, job_id
        assert all(f.timestamp() % seconds == 0 for f in fires), job_id


def test_queues():
    for job_id, pt in _periodic().items():
        want = ("messages" if job_id in MESSAGES else "calls" if job_id in CALLS
                else "companion" if job_id in COMPANION else "maintenance")
        assert queue_app.tasks[job_id].queue == want, job_id
        assert pt.task.queue == want, job_id


def test_retry_classes():
    assert set(queue_tasks.RETRY_CLASS) == set(_periodic())
    for job_id, cls in queue_tasks.RETRY_CLASS.items():
        want = "B" if job_id in CLASS_B else "C" if job_id in CLASS_C else "A"
        assert cls == want, job_id
    values = list(queue_tasks.RETRY_CLASS.values())
    assert (values.count("A"), values.count("B"), values.count("C")) == (29, 12, 27)


def test_sync_and_async_split():
    assert set(CALLEES) == set(_periodic())
    for job_id in _periodic():
        is_coro = inspect.iscoroutinefunction(queue_app.tasks[job_id].func)
        assert is_coro == (job_id not in SYNC_JOBS), job_id


def _patched(job_id: str):
    target, is_async, _ = CALLEES[job_id]
    mock = AsyncMock() if is_async else MagicMock()
    return patch(target, mock), mock


async def _run(job_id: str) -> None:
    result = _call_task(job_id)
    if inspect.isawaitable(result):
        await result


@pytest.fixture(autouse=True)
def _grade_sample_on(monkeypatch):
    """companion-grade-sample is off unless COMPANION_GRADE_SAMPLE=on; these tests run it switched on."""
    monkeypatch.setenv("COMPANION_GRADE_SAMPLE", "on")


@pytest.mark.asyncio
async def test_companion_grade_sample_is_off_by_default(monkeypatch):
    from unittest.mock import AsyncMock, patch
    monkeypatch.delenv("COMPANION_GRADE_SAMPLE", raising=False)
    with patch("app.companion.reply_grader.grade_day", new=AsyncMock()) as grade:
        await _run("companion-grade-sample")
    grade.assert_not_awaited()


@pytest.mark.parametrize("job_id", sorted(CALLEES))
@pytest.mark.asyncio
async def test_each_task_calls_its_service_once(job_id):
    db = object()
    patcher, mock = _patched(job_id)
    with patcher, patch("app.db.supabase.get_supabase", return_value=db):
        await _run(job_id)
    if CALLEES[job_id][2]:
        mock.assert_called_once_with(db)
    elif job_id == "bug-scan":
        mock.assert_called_once_with(0)   # its slot: each run reads the 15 minutes before it
    elif job_id == "companion-grade-sample":
        mock.assert_called_once()
        assert isinstance(mock.call_args.args[0], date)
    else:
        mock.assert_called_once_with()


@pytest.mark.parametrize("job_id", sorted(CALLEES))
@pytest.mark.asyncio
async def test_a_service_error_propagates_so_the_job_is_marked_failed(job_id):
    patcher, mock = _patched(job_id)
    mock.side_effect = RuntimeError("boom")
    with patcher, patch("app.db.supabase.get_supabase", return_value=object()):
        with pytest.raises(RuntimeError, match="boom"):
            await _run(job_id)


@pytest.mark.asyncio
async def test_scheduled_broadcasts_sets_the_heartbeat_for_the_ready_check():
    app.main._heartbeats["scheduled-broadcasts"] = None
    with patch("app.main._process_scheduled_broadcasts", AsyncMock()):
        await _run("scheduled-broadcasts")
    assert isinstance(app.main._heartbeats["scheduled-broadcasts"], datetime)



# sms-send is class A (a sweep), but two overlapping copies can both build the same
# campaign when a build runs past BUILD_STALE (10 min), so it is locked too.
ONE_AT_A_TIME = CLASS_C | {"sms-send", "otp-sweep", "voice-campaign-dispatch", "companion-memory", "companion-diary", "companion-search-backfill",
                            "companion-kb-ingest", "companion-kb-learning", "companion-grade-sample"}


@pytest.mark.parametrize("job_id", sorted(ONE_AT_A_TIME))
def test_a_job_that_could_double_send_runs_one_copy_at_a_time(job_id):
    """Regression: with no lock, the worker (concurrency 4) ran up to 4 copies of
    reengagement-rules at once and each one messaged the same leads. lock makes
    a copy wait for the running one; queueing_lock keeps at most one waiting."""
    task = queue_app.tasks[job_id]
    assert task.lock == job_id
    assert task.queueing_lock == job_id


@pytest.mark.asyncio
async def test_companion_grade_sample_grades_yesterday_ist(caplog):
    """03:30 IST is 22:00 UTC the prior UTC day; yesterday must be computed in IST, not UTC."""
    fake_now_utc = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)  # 2026-12-07 03:30 IST
    grade_mock = AsyncMock(return_value={"picked": 3, "graded": 3, "flagged": 1, "failed": 0})
    real_datetime = datetime

    class _FakeDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now_utc.astimezone(tz) if tz else fake_now_utc.replace(tzinfo=None)

    with (
        patch("app.companion.reply_grader.grade_day", grade_mock),
        patch("datetime.datetime", _FakeDateTime),
        caplog.at_level("INFO"),
    ):
        await _run("companion-grade-sample")

    grade_mock.assert_awaited_once_with(date(2026, 12, 6))
    assert "2026-12-06" in caplog.text
    assert "graded" in caplog.text
