"""The 36 scheduled jobs as Procrastinate periodic tasks (SPEC.md M2). Each task calls its service
function with no try/except, so a failure marks the job failed. Cron is UTC; IST is UTC+5:30."""
import asyncio
import logging


from app.queue.app import queue_app
from app.services.scoring_rules import MORNING_SUMMARY_HOUR_IST

logger = logging.getLogger(__name__)

# A: a sweep, the next tick redoes it. B: idempotent daily, rescued and re-run once.
# C: could double-send, never re-run, and never two copies at once (see _one_at_a_time).
RETRY_CLASS: dict[str, str] = {
    "scheduled-broadcasts": "A",
    "token-health-check": "A",
    "reengagement-rules": "C",
    "silence-nudge": "C",
    "journeys": "C",   # sends to customers: never retried (a retry could send a step twice)
    "journey-starts": "A",   # only starts runs; each start's key lets it start once, so the next tick redoes it
    "assignment-sweep": "A",
    "recycle-contacts": "A",
    "callback-notifications": "C",
    "number-quality-sync": "A",
    "ad-insights-sync": "A",
    "call-ai-sweep": "A",
    "pending-whatsapp-alerts": "C",
    "astro-push-reconcile": "A",
    "intake-staleness-sweep": "A",
    "auto-messages": "A",
    "scheduled-templates": "A",
    "sms-send": "A",
    "sms-reconcile": "A",
    "sms-balance-sync": "A",
    "otp-sweep": "A",
    "voice-campaign-dispatch": "A",
    "numbers-pool-sync": "B",
    "send-log-prune": "B",
    "password-help-prune": "B",
    "scheduler-runs-prune": "B",
    "companion-app-data-prune": "B",
    "companion-chips-prune": "B",
    "private-send-meta-reconcile": "B",
    "auto-archive-idle": "B",
    "crm-cutoff-sweep": "A",
    "instant-forms-catch-up": "A",
    "call-alert-summary": "C",
    "brain-weekly-digest": "C",
    "companion-memory": "A",
    "companion-diary": "A",
    "companion-kb-ingest": "A",
    "companion-kb-learning": "A",
    "companion-grade-sample": "B",
    "inbound-stopped-replying": "A",
    "handover-stale-alert": "A",
    "unmarked-bookings": "C",
    "campaign-morning-summary": "C",
    "batch-expiry": "C",
    "alert-sweeps": "A",
    "expense-repeats": "A",
    "order-payment-reminders": "C",
    "pay-page-sweep": "C",
    "meta-catalogue-sync": "A",
    "booking-release-holds": "C",
    "booking-reminders": "C",
    "booking-call-now": "C",
    "shop-cod-timeout": "C",
    "shop-accept-timeout": "C",
    "feedback-ask": "C",
    "visit-loan-followup": "C",
    "course-waitlist-seats": "C",
    "owner-whatsapp-alerts": "C",
    "reports-monthly-bells": "C",
    "call-break-limits": "C",
    "evening-summary": "C",
    "fee-reminders": "C",
    "comeback-offers": "C",
    "razorpay-refund-check": "B",
    "call-recordings-sweep": "B",
    "customer-files-sweep": "B",
    "bug-scan": "A",
    "staff-attendance": "C",
}


def _one_at_a_time(job_id: str) -> dict:
    """Task options for a class-C job (and sms-send). The worker runs 4 jobs at once, so without these an
    every-minute job overlapped itself and each copy messaged the same people. lock: a copy
    waits until the running one finishes. queueing_lock: at most one copy waits in line
    (the periodic deferrer skips a slot while one is queued). A dead worker's copy is marked
    failed by rescue-stalled, which releases the lock."""
    return {"lock": job_id, "queueing_lock": job_id}


def _daily_ist_as_utc_cron(hour: int, minute: int) -> str:
    """Daily cron for a fixed IST clock time, in UTC (IST has no DST)."""
    total = (hour * 60 + minute - 330) % 1440
    return f"{total % 60} {total // 60} * * *"


@queue_app.periodic(cron="* * * * *", periodic_id="scheduled-broadcasts")
@queue_app.task(name="scheduled-broadcasts", queue="messages")
async def scheduled_broadcasts(timestamp: int) -> None:
    from datetime import datetime, timezone
    from app import main
    main._heartbeats["scheduled-broadcasts"] = datetime.now(timezone.utc)
    await main._process_scheduled_broadcasts()


@queue_app.periodic(cron="0 */4 * * *", periodic_id="token-health-check")
@queue_app.task(name="token-health-check", queue="maintenance")
async def token_health_check(timestamp: int) -> None:
    from app import main
    await main._check_token_health()


@queue_app.periodic(cron="* * * * *", periodic_id="reengagement-rules")
@queue_app.task(name="reengagement-rules", **_one_at_a_time("reengagement-rules"), queue="messages")
async def reengagement_rules(timestamp: int) -> None:
    from app.services.reengagement_service import process_due_reengagements
    await process_due_reengagements()


@queue_app.periodic(cron="* * * * *", periodic_id="silence-nudge")
@queue_app.task(name="silence-nudge", **_one_at_a_time("silence-nudge"), queue="messages")
async def silence_nudge(timestamp: int) -> None:
    from app.services.silence_nudge import drain_due_nudges
    await drain_due_nudges()


@queue_app.periodic(cron="*/2 * * * *", periodic_id="assignment-sweep")
@queue_app.task(name="assignment-sweep", queue="maintenance")
def assignment_sweep(timestamp: int) -> None:
    from app.services.assignment import sweep_unassigned_leads
    sweep_unassigned_leads()


# Class A: each lead's template is claimed pending -> sending, so a re-run or an
# overlap with the live webhook never sends twice.
@queue_app.periodic(cron="*/10 * * * *", periodic_id="instant-forms-catch-up")
@queue_app.task(name="instant-forms-catch-up", queue="messages")
async def instant_forms_catch_up(timestamp: int) -> None:
    from app.services.meta_lead_forms import catch_up_all
    await catch_up_all()


@queue_app.periodic(cron="*/30 * * * *", periodic_id="recycle-contacts")
@queue_app.task(name="recycle-contacts", queue="maintenance")
def recycle_contacts(timestamp: int) -> None:
    from app.services.contact_recycler import recycle_all_tenants
    recycle_all_tenants()


@queue_app.periodic(cron="* * * * *", periodic_id="callback-notifications")
@queue_app.task(name="callback-notifications", **_one_at_a_time("callback-notifications"), queue="messages")
def callback_notifications(timestamp: int) -> None:
    from app.services.callback_notifications import process_callback_notifications
    from app.services.interested_alerts import process_interested_alerts
    try:
        process_callback_notifications()
    finally:
        # Bulk Calls pressed-1 alerts run even when the call-back pass fails; that failure still
        # propagates afterwards so the job is marked failed. process_interested_alerts never raises.
        process_interested_alerts()


@queue_app.periodic(cron="0 */4 * * *", periodic_id="number-quality-sync")
@queue_app.task(name="number-quality-sync", queue="maintenance")
async def number_quality_sync(timestamp: int) -> None:
    from app.services.number_sync import sync_all_number_quality
    await sync_all_number_quality()


@queue_app.periodic(cron="0 * * * *", periodic_id="ad-insights-sync")
@queue_app.task(name="ad-insights-sync", queue="maintenance")
def ad_insights_sync(timestamp: int) -> None:
    from app.services.meta_ads_insights_sync import sync_all_tenants_ad_insights
    sync_all_tenants_ad_insights()


@queue_app.periodic(cron="*/3 * * * *", periodic_id="call-ai-sweep")
@queue_app.task(name="call-ai-sweep", queue="calls")
async def call_ai_sweep(timestamp: int) -> None:
    from app.services.call_ai_pipeline import sweep_call_ai
    await sweep_call_ai()


@queue_app.periodic(cron="* * * * *", periodic_id="pending-whatsapp-alerts")
@queue_app.task(name="pending-whatsapp-alerts", **_one_at_a_time("pending-whatsapp-alerts"), queue="messages")
async def pending_whatsapp_alerts(timestamp: int) -> None:
    from app.services.whatsapp_notify import process_due_whatsapp_alerts
    await process_due_whatsapp_alerts()


@queue_app.periodic(cron="*/5 * * * *", periodic_id="astro-push-reconcile")
@queue_app.task(name="astro-push-reconcile", queue="maintenance")
async def astro_push_reconcile(timestamp: int) -> None:
    from app.services.intake import reconcile_pending_astro_pushes
    await reconcile_pending_astro_pushes()


@queue_app.periodic(cron="*/5 * * * *", periodic_id="intake-staleness-sweep")
@queue_app.task(name="intake-staleness-sweep", queue="maintenance")
async def intake_staleness_sweep(timestamp: int) -> None:
    from app.services.intake import sweep_stale_intake_sessions
    await sweep_stale_intake_sessions()


@queue_app.periodic(cron="* * * * *", periodic_id="journeys")
@queue_app.task(name="journeys", **_one_at_a_time("journeys"), queue="messages")
async def journeys(timestamp: int) -> None:
    from app.services.journey_runs import process_due
    await process_due()


@queue_app.periodic(cron="*/10 * * * *", periodic_id="journey-starts")
@queue_app.task(name="journey-starts", queue="messages")
def journey_starts(timestamp: int) -> None:
    """Every 10 minutes: journeys "Leaves items in the cart" and "It's their birthday" (sends nothing itself)."""
    from app.services.journey_starts import run_scans
    run_scans()


@queue_app.periodic(cron="* * * * *", periodic_id="auto-messages")
@queue_app.task(name="auto-messages", queue="messages")
async def auto_messages(timestamp: int) -> None:
    from app.services.auto_messages import process_due_sends
    await process_due_sends()


@queue_app.periodic(cron="* * * * *", periodic_id="scheduled-templates")
@queue_app.task(name="scheduled-templates", queue="messages")
async def scheduled_templates(timestamp: int) -> None:
    from app.services.scheduled_templates import process_due
    await process_due()


@queue_app.periodic(cron="* * * * *", periodic_id="sms-send")
# Class A, but locked: overlapping copies could both build one campaign once a build
# runs past BUILD_STALE (10 min) and send its SMS twice (sms_campaigns.build_preparing).
@queue_app.task(name="sms-send", **_one_at_a_time("sms-send"), queue="messages")
async def sms_send(timestamp: int) -> None:
    from app.db.supabase import get_supabase
    from app.services.sms_campaigns import process_due_sms
    await process_due_sms(get_supabase())


@queue_app.periodic(cron="*/15 * * * *", periodic_id="sms-reconcile")
@queue_app.task(name="sms-reconcile", queue="maintenance")
async def sms_reconcile(timestamp: int) -> None:
    from app.db.supabase import get_supabase
    from app.services.sms_delivery import reconcile
    await reconcile(get_supabase())


@queue_app.periodic(cron="*/15 * * * *", periodic_id="sms-balance-sync")
@queue_app.task(name="sms-balance-sync", queue="maintenance")
async def sms_balance_sync(timestamp: int) -> None:
    from app.db.supabase import get_supabase
    from app.services.sms_wallet import sync_balances
    await sync_balances(get_supabase())


@queue_app.periodic(cron="* * * * *", periodic_id="otp-sweep")
# Class A (claims are atomic), locked so two copies don't both try the same overdue backups.
@queue_app.task(name="otp-sweep", **_one_at_a_time("otp-sweep"), queue="messages")
async def otp_sweep(timestamp: int) -> None:
    from app.db.supabase import get_supabase
    from app.services.otp import sweep
    await sweep(get_supabase())


@queue_app.periodic(cron="* * * * *", periodic_id="voice-campaign-dispatch")
# Bulk Calls (migration 357). Class A: each call row is claimed queued -> dialing before Piopiy is asked,
# so a re-run never phones anyone twice. Locked so two copies never count the 4 free lines at once.
# Call reports also wake the dispatcher (routes/voice_campaign_hooks.py); this tick is the safety net.
@queue_app.task(name="voice-campaign-dispatch", **_one_at_a_time("voice-campaign-dispatch"), queue="messages")
async def voice_campaign_dispatch(timestamp: int) -> None:
    from app.services.voice_campaign_dispatcher import dispatch_once
    await dispatch_once()


@queue_app.periodic(cron="30 0,12 * * *", periodic_id="numbers-pool-sync")  # 06:00 and 18:00 IST
@queue_app.task(name="numbers-pool-sync", queue="maintenance")
async def numbers_pool_sync(timestamp: int) -> None:
    from app.services.number_sync import sync_all_tenants_pool
    await sync_all_tenants_pool()


@queue_app.periodic(cron="30 21 * * *", periodic_id="send-log-prune")  # 03:00 IST
@queue_app.task(name="send-log-prune", queue="maintenance")
async def send_log_prune(timestamp: int) -> None:
    from app.services.outbound_router import prune_send_log
    await prune_send_log()


@queue_app.periodic(cron="15 22 * * *", periodic_id="password-help-prune")  # 03:45 IST
@queue_app.task(name="password-help-prune", queue="maintenance")
def password_help_prune(timestamp: int) -> None:
    """Forgot-password requests hold an email or phone: keep them 90 days, then delete."""
    from app.db.supabase import get_supabase
    from app.services.password_help import prune_old
    prune_old(get_supabase())


@queue_app.periodic(cron="20 22 * * *", periodic_id="call-recordings-sweep")  # 03:50 IST
@queue_app.task(name="call-recordings-sweep", queue="maintenance")
def call_recordings_sweep(timestamp: int) -> None:
    """Remove call recordings whose call row is gone (lead cascades, operator clears, dashboard deletes)."""
    from app.db.supabase import get_supabase
    from app.services.call_recordings import sweep_orphan_recordings
    sweep_orphan_recordings(get_supabase())


@queue_app.periodic(cron="40 22 * * *", periodic_id="customer-files-sweep")  # 04:10 IST
@queue_app.task(name="customer-files-sweep", queue="maintenance")
def customer_files_sweep(timestamp: int) -> None:
    """Delete customers' own files a year after upload (services/record_files.py; kept a year, Prem 18 Dec 2026)."""
    from app.db.supabase import get_supabase
    from app.services.record_files import sweep_all_expired
    sweep_all_expired(get_supabase())


# Developer console bug list (services/bug_scan.py). Class A: each run reads only its own 15 minutes, so a missed
# slot loses that slot's errors and test results. A test bug still closes at the next passing run.
@queue_app.periodic(cron="*/15 * * * *", periodic_id="bug-scan")
@queue_app.task(name="bug-scan", queue="maintenance")
def bug_scan(timestamp: int) -> None:
    """Server-log errors and failed test runs on main become bugs on the Developer console."""
    from app.services.bug_scan import scan
    scan(timestamp)


@queue_app.periodic(cron="45 21 * * *", periodic_id="scheduler-runs-prune")  # 03:15 IST
@queue_app.task(name="scheduler-runs-prune", queue="maintenance")
async def scheduler_runs_prune(timestamp: int) -> None:
    from app import main
    await main._prune_scheduler_runs()


@queue_app.periodic(cron="50 21 * * *", periodic_id="companion-app-data-prune")  # 03:20 IST
@queue_app.task(name="companion-app-data-prune", queue="maintenance")
async def companion_app_data_prune(timestamp: int) -> None:
    """The app data each live reply was given is kept 7 days (companion_app_data_log, migration 351)."""
    from app.companion.app_data_log import prune
    await prune()


@queue_app.periodic(cron="55 21 * * *", periodic_id="companion-chips-prune")  # 03:25 IST
@queue_app.task(name="companion-chips-prune", queue="maintenance")
async def companion_chips_prune(timestamp: int) -> None:
    """The chips a person was shown are kept 30 days (companion_chips, migration 354); starter sets stay."""
    from app.companion.chip_pair import prune
    await prune()


@queue_app.periodic(cron="30 22 * * *", periodic_id="auto-archive-idle")  # 04:00 IST
@queue_app.task(name="auto-archive-idle", queue="maintenance")
async def auto_archive_idle(timestamp: int) -> None:
    from app.services.auto_archive import archive_idle_chats
    await archive_idle_chats()


@queue_app.periodic(cron="0 22 * * *", periodic_id="private-send-meta-reconcile")  # 03:30 IST
@queue_app.task(name="private-send-meta-reconcile", queue="maintenance")
async def private_send_meta_reconcile(timestamp: int) -> None:
    from app.services.private_send import process_meta_reconcile
    await process_meta_reconcile()


@queue_app.periodic(cron="*/10 * * * *", periodic_id="crm-cutoff-sweep")
@queue_app.task(name="crm-cutoff-sweep", queue="calls")
async def crm_cutoff_sweep(timestamp: int) -> None:
    from app.services.call_ai_pipeline import sweep_crm_cutoff
    await sweep_crm_cutoff()


@queue_app.periodic(cron=_daily_ist_as_utc_cron(MORNING_SUMMARY_HOUR_IST, 0), periodic_id="call-alert-summary")
@queue_app.task(name="call-alert-summary", **_one_at_a_time("call-alert-summary"), queue="messages")
def call_alert_summary(timestamp: int) -> None:
    from app.db.supabase import get_supabase
    from app.services.call_alerts import send_morning_summaries
    send_morning_summaries(get_supabase())


# Class A: v9.2 #157. stale_alerted_at is claimed with "still null" before the owner is told, so a re-run or an
# overlap never alerts the same handover twice.
@queue_app.periodic(cron="*/5 * * * *", periodic_id="handover-stale-alert")
@queue_app.task(name="handover-stale-alert", queue="maintenance")
def handover_stale_alert(timestamp: int) -> None:
    """A chat handed to a person 15 minutes ago and nobody replied: tell the owner once."""
    from app.services.handover_alerts import send_daily_handover_reminders, sweep_stale_handovers
    sweep_stale_handovers()
    send_daily_handover_reminders()  # only acts in the 10:00 IST hour; one per business per day (table claim)


# Class A: the update re-checks every condition, so a re-run or overlap marks nobody twice.
@queue_app.periodic(cron="17 * * * *", periodic_id="inbound-stopped-replying")
@queue_app.task(name="inbound-stopped-replying", queue="maintenance")
def inbound_stopped_replying(timestamp: int) -> None:
    from app.services.inbound_auto_results import mark_stopped_replying
    mark_stopped_replying()


# Class C: a reminder is counted before it is sent, so an overlap or re-run never sends one twice.
@queue_app.periodic(cron="23 * * * *", periodic_id="order-payment-reminders")
@queue_app.task(name="order-payment-reminders", **_one_at_a_time("order-payment-reminders"), queue="messages")
async def order_payment_reminders(timestamp: int) -> None:
    """Orders & payments: day 1, 3 and 7 reminders while something is left to pay (10 AM-7 PM IST)."""
    from app.services.orders import send_due_reminders
    await send_due_reminders()


# Class C: it records payments and sends receipts; never two copies at once.
@queue_app.periodic(cron="*/10 * * * *", periodic_id="pay-page-sweep")
@queue_app.task(name="pay-page-sweep", **_one_at_a_time("pay-page-sweep"), queue="messages")
async def pay_page_sweep(timestamp: int) -> None:
    """Anril's pay page: record payments whose customer paid and never came back to the page."""
    from app.services.pay_page import sweep_unconfirmed_orders
    await sweep_unconfirmed_orders()


# Class C: one bell per owner per day (it checks for today's bell first), never two at once.
@queue_app.periodic(cron=_daily_ist_as_utc_cron(9, 0), periodic_id="campaign-morning-summary")
@queue_app.task(name="campaign-morning-summary", **_one_at_a_time("campaign-morning-summary"), queue="messages")
def campaign_morning_summary(timestamp: int) -> None:
    """9 AM IST: yesterday's campaigns (sent, read, replied) as a bell to the owner and admins."""
    from app.services.campaign_morning_summary import send_morning_summaries
    send_morning_summaries()


@queue_app.periodic(cron=_daily_ist_as_utc_cron(20, 0), periodic_id="unmarked-bookings")
@queue_app.task(name="unmarked-bookings", **_one_at_a_time("unmarked-bookings"), queue="messages")
def unmarked_bookings(timestamp: int) -> None:
    from app.services.inbound_auto_results import remind_unmarked_bookings
    remind_unmarked_bookings()


# Class C: one bell per owner per day (it checks for today's bell first), never two at once.
@queue_app.periodic(cron=_daily_ist_as_utc_cron(9, 30), periodic_id="batch-expiry")
@queue_app.task(name="batch-expiry", **_one_at_a_time("batch-expiry"), queue="messages")
def batch_expiry(timestamp: int) -> None:
    """Batches & expiry: owners hear about expired and soon-expiring batches at 9:30 AM IST."""
    from app.services.stock_batches import ring_expiry_bells
    ring_expiry_bells()


# Class A: a sweep. "Hot customer waiting 30 minutes" claims a per-lead-per-day row (alert_fired) before it rings,
# so a re-run or an overlap never rings the same lead twice.
@queue_app.periodic(cron="*/5 * * * *", periodic_id="alert-sweeps")
@queue_app.task(name="alert-sweeps", queue="messages")
def alert_sweeps(timestamp: int) -> None:
    """Settings > Alerts: a Hot chat nobody has answered for 30 minutes."""
    from app.services.alert_events import sweep_hot_leads
    sweep_hot_leads()


# Class A: each repeat is added once a month (unique index), so a re-run adds nothing twice.
@queue_app.periodic(cron=_daily_ist_as_utc_cron(6, 15), periodic_id="expense-repeats")
@queue_app.task(name="expense-repeats", **_one_at_a_time("expense-repeats"), queue="maintenance")
def expense_repeats(timestamp: int) -> None:
    """Expenses: rent, salary… added by themselves on their day each month (6:15 AM IST)."""
    from app.services.expenses import run_repeats
    run_repeats()


@queue_app.periodic(cron="30 3 * * 1", periodic_id="brain-weekly-digest")  # Monday 09:00 IST
@queue_app.task(name="brain-weekly-digest", **_one_at_a_time("brain-weekly-digest"), queue="messages")
def brain_weekly_digest(timestamp: int) -> None:
    from app.db.supabase import get_supabase
    from app.services.brain_digest import send_weekly_digests
    send_weekly_digests(get_supabase())


@queue_app.periodic(cron="30 20 * * *", periodic_id="companion-memory")  # 02:00 IST
@queue_app.task(name="companion-memory", **_one_at_a_time("companion-memory"), queue="companion")
async def companion_memory(timestamp: int) -> None:
    """Aira Companion Level 2 memory card: turns the day's chat messages into facts, nightly.
    Locked so a long night (up to 500 pairs) never runs twice at once. Diary lines: companion-diary."""
    from app.companion.memory_sweep import run_memory_sweep
    await run_memory_sweep()


@queue_app.periodic(cron="5 * * * *", periodic_id="companion-diary")  # hourly, :05
@queue_app.task(name="companion-diary", **_one_at_a_time("companion-diary"), queue="companion")
async def companion_diary(timestamp: int) -> None:
    """Aira Companion Level 2: one diary line per finished local day of each person (their own
    timezone), retried hourly when an AI call fails; also fills search vectors that failed earlier."""
    from app.companion.memory_sweep import run_diary_job
    await run_diary_job()


@queue_app.task(name="companion-search-backfill", **_one_at_a_time("companion-search-backfill"),
                queue="companion")
async def companion_search_backfill() -> None:
    """One-time (defer by hand after migration 256): indexes old chat history for long-term memory
    search. Stops after 50 minutes; defer again until its log shows left=0."""
    from app.companion.memory_sweep import run_search_backfill
    await run_search_backfill()


@queue_app.periodic(cron="* * * * *", periodic_id="companion-kb-ingest")
@queue_app.task(name="companion-kb-ingest", **_one_at_a_time("companion-kb-ingest"), queue="companion")
async def companion_kb_ingest(timestamp: int) -> None:
    """Anril Agents knowledge base: reads the next pages of every unfinished book, in a 45-second
    time box (a 320-page scan takes many runs). Locked: one copy at a time, so a slow run never
    piles up and at most one of the 4 worker slots is ever busy reading books."""
    from app.companion.kb import ingest
    await ingest.run_pending()


@queue_app.periodic(cron="0 21 * * *", periodic_id="companion-kb-learning")  # 02:30 IST
@queue_app.task(name="companion-kb-learning", **_one_at_a_time("companion-kb-learning"), queue="companion")
async def companion_kb_learning(timestamp: int) -> None:
    """Anril Agents knowledge base: turns the day's question log into learned shortcuts and the
    owner's gap list, nightly, half an hour after the memory sweep."""
    from app.companion.kb import learning
    await learning.run_nightly()


@queue_app.periodic(cron=_daily_ist_as_utc_cron(3, 30), periodic_id="companion-grade-sample")
@queue_app.task(name="companion-grade-sample", **_one_at_a_time("companion-grade-sample"), queue="companion")
async def companion_grade_sample(timestamp: int) -> None:
    """Grade a 10% sample of yesterday's companion replies offline (03:30 IST).
    At most 200 grades a night, each about 2k tokens in on the grader model."""
    from datetime import datetime, timedelta
    from app.companion import reply_grader

    import os
    # Paid grader calls: off until Prem turns it on (Render env COMPANION_GRADE_SAMPLE=on) after migration 376.
    if os.getenv("COMPANION_GRADE_SAMPLE", "").strip().lower() != "on":
        logger.info("companion-grade-sample: off (set COMPANION_GRADE_SAMPLE=on to grade)")
        return
    yesterday = (datetime.now(reply_grader.IST) - timedelta(days=1)).date()
    counts = await reply_grader.grade_day(yesterday)
    logger.info("companion-grade-sample %s: %s", yesterday.isoformat(), counts)


@queue_app.periodic(cron="* * * * *", periodic_id="rescue-stalled")
@queue_app.task(name="rescue-stalled", queue="maintenance", pass_context=True)
async def rescue_stalled(context, timestamp: int) -> None:
    from app.queue import safety
    await safety.rescue_stalled(context.app)


@queue_app.periodic(cron="15 22 * * *", periodic_id="queue-cleanup")  # 03:45 IST
@queue_app.task(name="queue-cleanup", queue="maintenance", pass_context=True)
async def queue_cleanup(context, timestamp: int) -> None:
    from app.queue import safety
    await safety.cleanup(context.app)
    from app.owner_wa.alerts import tidy
    await asyncio.to_thread(tidy)


@queue_app.periodic(cron="* * * * *", periodic_id="meta-catalogue-sync")
@queue_app.task(name="meta-catalogue-sync", queue="maintenance")
async def meta_catalogue_sync(timestamp: int) -> None:
    """Catalogue changes (a sale, a price, a photo) to each shop's Meta catalogue, within a minute."""
    from app.services.meta_catalog import sync_all_tenants
    await sync_all_tenants()


# Bookings (v9.2 #19). Class C: they message customers, so never two copies at once and never re-run.
@queue_app.periodic(cron="* * * * *", periodic_id="booking-release-holds")
@queue_app.task(name="booking-release-holds", **_one_at_a_time("booking-release-holds"), queue="messages")
async def booking_release_holds(timestamp: int) -> None:
    """A held slot whose advance is not paid within 15 minutes is released; one that was paid is booked."""
    from app.services.booking_messages import release_holds
    await release_holds()


@queue_app.periodic(cron="*/5 * * * *", periodic_id="shop-cod-timeout")
@queue_app.task(name="shop-cod-timeout", **_one_at_a_time("shop-cod-timeout"), queue="messages")
async def shop_cod_timeout(timestamp: int) -> None:
    """WhatsApp shop: a cash-on-delivery order not confirmed within 2 hours is cancelled."""
    from app.services.shop_cod import cancel_unconfirmed
    await cancel_unconfirmed()


@queue_app.periodic(cron="* * * * *", periodic_id="shop-accept-timeout")
@queue_app.task(name="shop-accept-timeout", **_one_at_a_time("shop-accept-timeout"), queue="messages")
async def shop_accept_timeout(timestamp: int) -> None:
    """Accept orders first: a chat order the owner didn't answer by its accept_by is cancelled and the customer told."""
    from app.services.shop_accept import expire
    await expire()


@queue_app.periodic(cron="*/5 * * * *", periodic_id="booking-reminders")
@queue_app.task(name="booking-reminders", **_one_at_a_time("booking-reminders"), queue="messages")
async def booking_reminders(timestamp: int) -> None:
    """Day-before (9 AM-8 PM IST) and 2-hour reminders with Yes, coming / Cancel buttons."""
    from app.services.booking_messages import send_reminders
    await send_reminders()


@queue_app.periodic(cron="*/5 * * * *", periodic_id="booking-call-now")
@queue_app.task(name="booking-call-now", **_one_at_a_time("booking-call-now"), queue="messages")
def booking_call_now(timestamp: int) -> None:
    """No 'Yes, coming' an hour after the 2-hour reminder: flag the booking Call now, one bell."""
    from app.services.booking_messages import flag_call_now
    flag_call_now()


@queue_app.periodic(cron="*/15 * * * *", periodic_id="visit-loan-followup")
@queue_app.task(name="visit-loan-followup", **_one_at_a_time("visit-loan-followup"), queue="messages")
async def visit_loan_followup(timestamp: int) -> None:
    """Property site visits marked "Liked it, thinking": the home-loan help message 2 days later (10 AM-8 PM IST)."""
    from app.services.property_visit_messages import send_loan_followups
    await send_loan_followups()


@queue_app.periodic(cron="*/15 * * * *", periodic_id="course-waitlist-seats")
@queue_app.task(name="course-waitlist-seats", **_one_at_a_time("course-waitlist-seats"), queue="messages")
async def course_waitlist_seats(timestamp: int) -> None:
    """v9.2 #216: a course seat freed: tell the next person on that batch's waiting list (9 AM-8 PM IST)."""
    from app.services.courses import tell_waitlists
    await tell_waitlists()


# Anril in WhatsApp (app/owner_wa). Class C: it messages business owners, and some of it is charged.
@queue_app.periodic(cron="* * * * *", periodic_id="owner-whatsapp-alerts")
@queue_app.task(name="owner-whatsapp-alerts", **_one_at_a_time("owner-whatsapp-alerts"), queue="messages")
async def owner_whatsapp_alerts(timestamp: int) -> None:
    """Alerts waiting to go to the owners' own WhatsApp. Does nothing until the assistant's number is set."""
    from app.owner_wa.alerts import send_due
    await send_due()


# Customers › Feedback (v9.2 #17). Class C: it messages customers; the row is written before the send and
# a unique index per order/booking means a re-run never asks twice. Only inside each business's message hours (checked inside).
@queue_app.periodic(cron="*/15 * * * *", periodic_id="feedback-ask")
@queue_app.task(name="feedback-ask", **_one_at_a_time("feedback-ask"), queue="messages")
async def feedback_ask(timestamp: int) -> None:
    """1 day after a delivered order or a booking marked Came: the 5-star message (only where Feedback is on)."""
    from app.services.customer_feedback import ask_due_feedback
    await ask_due_feedback()


# Reports (v9.2 #16). Class C: one bell per owner per month (each function checks the date and its own
# per-month marker), never two at once. 9 AM IST daily; only the 1st and the 5th do anything.
@queue_app.periodic(cron=_daily_ist_as_utc_cron(9, 0), periodic_id="reports-monthly-bells")
@queue_app.task(name="reports-monthly-bells", **_one_at_a_time("reports-monthly-bells"), queue="messages")
def reports_monthly_bells(timestamp: int) -> None:
    """1st: "Your report for last month". 5th: "Last month's accountant file is ready"."""
    from app.services.reports_monthly import send_due_bells
    send_due_bells()


# Call IQ (v9.2 #21). Class C: one bell per break (callers.break_alert_sent_at is stamped first), never two at
# once. The same run starts any leave whose first day has arrived (moves that person's open leads).
@queue_app.periodic(cron="*/5 * * * *", periodic_id="call-break-limits")
@queue_app.task(name="call-break-limits", **_one_at_a_time("call-break-limits"), queue="calls")
def call_break_limits(timestamp: int) -> None:
    """Bell the owner when a telecaller stays on break past the business's limit; start due leaves."""
    from app.db.supabase import get_supabase
    from app.services.call_rules import check_break_limits
    check_break_limits(get_supabase())


# Alerts & automations (v9.2 #26). Class C: each sends WhatsApp messages. The evening summary records the day
# it was sent per business before it sends; the come-back offer claims a row per customer first (30-day rule).
# Both are OFF until the owner switches them on.
@queue_app.periodic(cron=_daily_ist_as_utc_cron(20, 0), periodic_id="evening-summary")
@queue_app.task(name="evening-summary", **_one_at_a_time("evening-summary"), queue="messages")
def evening_summary(timestamp: int) -> None:
    """8 PM IST: today's chats, new customers, orders and money to the owner on WhatsApp."""
    from app.db.supabase import get_supabase
    from app.services.evening_summary import send_evening_summaries
    send_evening_summaries(get_supabase())


# Courses (v9.2 P2). Class C: WhatsApp fee reminders 3 days before, on, and 3 days after each part's due date.
# Each send is claimed first, so a re-run never double-sends. Off until the template is approved and switched on.
@queue_app.periodic(cron=_daily_ist_as_utc_cron(10, 0), periodic_id="fee-reminders")
@queue_app.task(name="fee-reminders", **_one_at_a_time("fee-reminders"), queue="messages")
async def fee_reminders(timestamp: int) -> None:
    """10 AM IST: fee instalment reminders to students (or their parent)."""
    from app.services.fee_plans import send_fee_reminders
    await send_fee_reminders()


@queue_app.periodic(cron="0 * * * *", periodic_id="comeback-offers")
@queue_app.task(name="comeback-offers", **_one_at_a_time("comeback-offers"), queue="messages")
def comeback_offers(timestamp: int) -> None:
    """Hourly: the come-back offer to customers who bought before but not in 60 days (at most once a month), only in each business's message hours, at most 100 a business a day."""
    from app.db.supabase import get_supabase
    from app.services.comeback_offer import send_comeback_offers
    send_comeback_offers(get_supabase())


# Razorpay refunds (migration 364). Class B: a refund only moves from pending once, so a re-run is harmless.
@queue_app.periodic(cron=_daily_ist_as_utc_cron(7, 0), periodic_id="razorpay-refund-check")
@queue_app.task(name="razorpay-refund-check", queue="maintenance")
async def razorpay_refund_check(timestamp: int) -> None:
    """7 AM IST: ask Razorpay about refunds still pending, and forget webhook event ids older than a week."""
    from app.services.order_refunds import check_pending_razorpay_refunds
    await check_pending_razorpay_refunds()


@queue_app.periodic(cron="* * * * *", periodic_id="staff-attendance")
@queue_app.task(name="staff-attendance", **_one_at_a_time("staff-attendance"), queue="messages")
def staff_attendance(timestamp: int) -> None:
    """Reminders, daily summaries, surprise checks and clean-up of Staff Attendance (every client that has it)."""
    from app.staff_attendance import jobs
    jobs.run_jobs()
