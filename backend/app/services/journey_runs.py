"""Journey runs: one customer going through one journey (docs/plans/journeys-engine-step-1.md, section E).

start_for_event is called by the booking actions (Came, Didn't come) and starts a run for each enabled journey
with that start; a run keeps its own copy of the steps, so editing a journey never changes a run that has begun.
process_due is the every-minute job: for each due run, check() decides stop / skip / wait, else the step goes
out through lead_reply_followups.deliver_step (the follow-ups' sender: number picking, 24-hour window and
backup template), with its chat row labelled "journey". A held run has hold_until set and isn't looked at
again before then; next_at stays the true due time, so a step held over 2 days in all is dropped (expired).

One journey message per customer per India day (journey_day.py): of the runs due in the same sweep the highest
priority goes, then the one that started first; the rest wait for tomorrow. That wait moves next_at too, so giving
way is never what drops a step. A birthday's wish goes first and on the day, whoever has it. SERVICE_TRIGGERS, call steps and test runs neither take the day nor wait for it.

Test runs (start_test) go to a phone instead of a customer: every wait becomes 1 minute, no checks, no chat rows.
"""
import logging
from datetime import datetime, timedelta, timezone

from app.services import daily_limit, journey_day
from app.services import followup_clock as fc
from app.services import lead_reply_followups as lr
from app.services.automation_guards import ai_replies_allowed, lead_blocks_automated_outbound
from app.services.lead_sources import is_meta_ad_lead
from app.services.message_hours import IST, get_message_hours, may_send_now, next_send_time

logger = logging.getLogger(__name__)

RUNS, SENDS = "journey_runs", "journey_sends"
SLACK = timedelta(days=2)          # a step due longer ago than this is dropped
SHORT_HOLD = timedelta(minutes=15)  # look again after this (AI off, payment in progress, no number free)
TEST_WAIT = timedelta(minutes=1)
BATCH = 200

_WORDS = {
    "journey_off": "The journey was switched off or deleted",
    "booked": "Booked again after this journey started",
    "replied": "They replied after this journey started",
    "already_sent": "They already got that message recently",
    "hours": "Outside the hours messages go out",
    "window": "They hadn't written in 24 hours and there's no backup template",
    "stopped_by_team": "Stopped by your team",
    "ordered": "They placed an order after this journey started",
    "no_call": "They can't be called (Do Not Call or Said stop)",
    "deleted": "The customer was deleted",
    "cancelled": "The order or booking was cancelled",
    "replaced": "A newer date replaced it",
    "next_visit_changed": "The next visit's date was changed or removed",
    "next_visit_booked": "The next visit is now a booking, which gets its own reminder",
    "next_visit_passed": "The day of the next visit has passed",
    "offer_ended": "The sale or code ended",
    "offer_used": "They used the code",
    "too_late": "Joined too late: the sale or code ends before this step",
    "daily_cap": "Waiting for tomorrow: they already got the day's limit of automatic messages",
    journey_day.OTHER_JOURNEY: "Waiting for tomorrow: another journey messaged them today",
    journey_day.SAME_JOURNEY: "Waiting for tomorrow: this journey already messaged them today",
}

PRIORITIES = {"high": 0, "normal": 1, "low": 2}    # journeys.priority, first to go first
# Journeys that are service messages (a delay, a paid booking, an agreed next visit): the daily limit and the
# one-a-day rule never hold them.
SERVICE_TRIGGERS = frozenset({"order_date_moved", "booking_paid", "next_visit_due"})

# What a test run fills in for a start's details (journey_starts.py; the editor lists them as DETAIL_FIELDS), so the test reads like the real one.
SAMPLE_VALUES = {"order_number": "#1024", "amount": "₹1,250", "new_date": "Tue 30 Dec", "item": "Silk saree",
                 "price": "₹2,400", "cart_link": "https://wa.me/", "items": "2", "service": "Facial",
                 "when": "Tue 30 Dec, 11:00 AM", "sale_price": "₹1,920", "ends": "Tue 30 Dec", "code": "DIWALI10",
                 "offer_link": "https://wa.me/", "next_date": "Tue 30 Dec"}

# Steps that went out but whose History row could not be written: never sent twice by this process.
_UNLOGGED: set[tuple[str, int]] = set()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


_ts = fc._ts


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def words(code: str) -> str:
    return _WORDS.get(code) or fc.reason_words(code) or code


def _due_after(step: dict, at: datetime, test: bool) -> datetime:
    return at + (TEST_WAIT if test else timedelta(minutes=int(step.get("delay_minutes") or 0)))


# ── starting ─────────────────────────────────────────────────────

def start_for_event(db, tenant_id: str, lead_id: str | None, trigger: str, ref_id: str | None,
                    service_id: str | None = None, at: datetime | None = None, *, ref_key: str | None = None,
                    context: dict | None = None, once_while_running: bool = False,
                    replace_running: bool = False, journey_ids: set[str] | None = None) -> int:
    """Start a run in every enabled journey with this start. Returns how many started; never raises, so a
    journey problem can never stop the action that called it. ref_id / ref_key say what started it (the
    once-only index lets the same pair start once); context is the run's own details for its steps;
    once_while_running skips a journey this customer is already in; replace_running stops this customer's running
    runs of the journey for the same ref_id first (the order's date moved again: only the newest date is said);
    journey_ids limits it to these journeys (an offer scan: each journey has its own hours before the end)."""
    if not lead_id:
        return 0
    try:
        at = at or utcnow()
        journeys = (db.table("journeys").select("*").eq("tenant_id", tenant_id).eq("trigger", trigger)
                    .eq("enabled", True).execute().data or [])
        started = 0
        for j in journeys:
            only = (j.get("trigger_filter") or {}).get("service_ids") or []
            steps = j.get("steps") or []
            if (only and str(service_id) not in {str(x) for x in only}) or not steps:
                continue
            if journey_ids is not None and str(j["id"]) not in journey_ids:
                continue
            if once_while_running and (db.table(RUNS).select("id").eq("journey_id", j["id"]).eq("lead_id", lead_id)
                                       .eq("status", "running").limit(1).execute().data):
                continue
            try:
                inserted = db.table(RUNS).insert({
                    "tenant_id": tenant_id, "journey_id": j["id"], "journey_version": j.get("version") or 1,
                    "steps": steps, "lead_id": lead_id, "ref_id": ref_id, "ref_key": ref_key,
                    "context": dict(context or {}), "test_phone": None,
                    "started_at": _iso(at), "next_index": 0, "next_at": _iso(_due_after(steps[0], at, False)),
                    "hold_until": None, "status": "running",
                    "created_at": _iso(utcnow()), "updated_at": _iso(utcnow()),
                }).execute()
                started += 1
                if inserted.data and _too_late(db, inserted.data[0], _due_after(steps[0], at, False)):
                    _finish(db, inserted.data[0], "stopped", "too_late")
                if replace_running and ref_id and inserted.data:   # only once the new run exists
                    (db.table(RUNS).update({"status": "stopped", "stop_reason": "replaced", "next_at": None,
                                            "hold_until": None, "updated_at": _iso(utcnow())})
                     .eq("journey_id", j["id"]).eq("lead_id", lead_id).eq("ref_id", ref_id).eq("status", "running")
                     .neq("id", inserted.data[0]["id"]).execute())
            except Exception as e:  # noqa: BLE001
                if not fc._is_duplicate(e):    # Came pressed twice: the run already exists
                    raise
        return started
    except Exception:  # noqa: BLE001
        logger.exception("journeys: could not start %s for lead %s (tenant %s)", trigger, lead_id, tenant_id)
        return 0


def start_test(db, tenant_id: str, journey_id: str, phone: str) -> dict:
    """A test run of a journey (on or off) to the owner's own phone. Raises journeys.JourneyNotFound."""
    from app.services.journeys import get_journey
    j = get_journey(db, tenant_id, journey_id)
    now = utcnow()
    return (db.table(RUNS).insert({
        "tenant_id": tenant_id, "journey_id": j["id"], "journey_version": j.get("version") or 1,
        "steps": j.get("steps") or [], "lead_id": None, "ref_id": None, "test_phone": phone,
        "started_at": _iso(now), "next_index": 0, "next_at": _iso(now), "hold_until": None,
        "status": "running", "created_at": _iso(now), "updated_at": _iso(now),
    }).execute().data or [{}])[0]


def stop_run(db, tenant_id: str, run_id: str, reason: str = "stopped_by_team") -> bool:
    rows = (db.table(RUNS).select("id").eq("tenant_id", tenant_id).eq("id", str(run_id))
            .eq("status", "running").limit(1).execute().data or [])
    if not rows:
        return False
    _finish(db, rows[0], "stopped", reason)
    return True


FOR_LEAD_DONE = 5


def for_lead(db, tenant_id: str, lead_id: str) -> list[dict]:
    """One customer's journeys for the chat panel: running ones first, then the latest finished or stopped.
    Test runs have no lead, so they never show here."""
    rows = (db.table(RUNS).select("id, journey_id, status, stop_reason, next_index, next_at, hold_until, steps, "
                                  "updated_at").eq("tenant_id", tenant_id).eq("lead_id", str(lead_id))
            .order("updated_at", desc=True).limit(50).execute().data or [])
    running = [r for r in rows if r["status"] == "running"]
    done = [r for r in rows if r["status"] != "running"][:FOR_LEAD_DONE]
    keep = running + done
    if not keep:
        return []
    names = {str(j["id"]): j["name"] for j in (
        db.table("journeys").select("id, name").eq("tenant_id", tenant_id)
        .in_("id", list({str(r["journey_id"]) for r in keep})).execute().data or [])}
    return [{
        "run_id": r["id"], "journey_id": r["journey_id"], "journey_name": names.get(str(r["journey_id"])),
        "status": r["status"], "step": int(r.get("next_index") or 0) + 1, "steps": len(r.get("steps") or []),
        "next_at": r.get("next_at"), "hold_until": r.get("hold_until"),
        "stop_words": words(r["stop_reason"]) if r.get("stop_reason") else None,
        "finished_at": r.get("updated_at") if r["status"] != "running" else None,
    } for r in keep]


# ── the run's rows ───────────────────────────────────────────────

def _finish(db, run: dict, status: str, reason: str | None = None) -> None:
    db.table(RUNS).update({"status": status, "stop_reason": reason, "next_at": None, "hold_until": None,
                           "updated_at": _iso(utcnow())}).eq("id", run["id"]).execute()


def _offer_end(db, run: dict) -> datetime | None:
    """When the sale or code an offer reminder is about ends (ref_key "sale:<id>" / "coupon:<id>"); None otherwise."""
    kind, _, ref = str(run.get("ref_key") or "").partition(":")
    table = {"sale": "sales", "coupon": "coupons"}.get(kind)
    if not table or not ref or run.get("test_phone"):
        return None
    rows = (db.table(table).select("ends_at").eq("tenant_id", run["tenant_id"]).eq("id", ref).limit(1)
            .execute().data)
    return _ts(rows[0].get("ends_at")) if rows else None


def _too_late(db, run: dict, when: datetime | None) -> bool:
    """An offer reminder step that would go out at or after the end: it never sends, so the run stops now and says
    why (people who join late, or a hold for message hours or the daily limit). Waits only add up, so later steps
    can't fit either."""
    end = _offer_end(db, run) if when else None
    return bool(end and when >= end)


def _move_on(db, run: dict, k: int, now: datetime) -> None:
    steps = run.get("steps") or []
    if k + 1 >= len(steps):
        _finish(db, run, "finished")
        return
    due = _due_after(steps[k + 1], now, bool(run.get("test_phone")))
    if _too_late(db, run, due):
        _finish(db, run, "stopped", "too_late")
        return
    db.table(RUNS).update({"next_index": k + 1, "next_at": _iso(due),
                           "hold_until": None, "updated_at": _iso(utcnow())}).eq("id", run["id"]).execute()


def _only_today(run: dict, journey: dict) -> bool:
    """A birthday journey's message due on the birthday itself: tomorrow would be wrong. Its later steps can wait."""
    due, started = _ts(run.get("next_at")), _ts(run.get("started_at"))
    return bool(journey.get("trigger") == "birthday" and due and started
                and due.astimezone(IST).date() == started.astimezone(IST).date())


def _wait_for_tomorrow(db, run: dict, k: int, step: dict, code: str, now: datetime, hours: dict) -> None:
    """Another journey step has this customer's day: the same step tomorrow, when messages may go out again. With no
    message hours (or a step that ignores them) that is the same time tomorrow, never midnight."""
    until = now + timedelta(days=1)
    if step.get("can_wait", True) and hours.get("on", True):
        until = next_send_time(hours, daily_limit.ist_day_start(now) + timedelta(days=1))
    if _too_late(db, run, until):
        _record(db, run, k, "skipped", "too_late")
        _finish(db, run, "stopped", "too_late")
        return
    _record(db, run, k, "waiting", code)
    db.table(RUNS).update({"next_at": _iso(until), "hold_until": _iso(until),
                           "updated_at": _iso(utcnow())}).eq("id", run["id"]).execute()


def _hold(db, run: dict, until: datetime) -> None:
    db.table(RUNS).update({"hold_until": _iso(until), "updated_at": _iso(utcnow())}).eq("id", run["id"]).execute()


def _record(db, run: dict, k: int, status: str, code: str | None = None, what: str | None = None,
            reason: str | None = None, sid: str | None = None) -> None:
    """Write this step's History row: a Waiting row is updated in place, a final row is never overwritten."""
    now = _iso(utcnow())
    fields = {"status": status, "reason_code": code, "reason": reason or (words(code) if code else None),
              "what": what, "meta_message_id": sid, "updated_at": now}
    existing = (db.table(SENDS).select("id, status").eq("run_id", run["id"]).eq("step_index", k)
                .limit(1).execute().data or [])
    if existing:
        if existing[0].get("status") == "waiting":
            db.table(SENDS).update(fields).eq("id", existing[0]["id"]).execute()
        return
    db.table(SENDS).insert({**fields, "tenant_id": run["tenant_id"], "run_id": run["id"],
                            "journey_id": run["journey_id"], "lead_id": run.get("lead_id"),
                            "step_index": k, "created_at": now}).execute()


def _handled(db, run: dict, k: int) -> bool:
    return any(r.get("status") != "waiting" for r in (
        db.table(SENDS).select("status").eq("run_id", run["id"]).eq("step_index", k).limit(1).execute().data or []))


# ── the checks before every send ─────────────────────────────────

def _booked_since(db, run: dict, now: datetime, trigger: str | None = None) -> bool:
    """A newer booking than the one that started the run: made after it started, or an upcoming visit
    (held / booked) even if it was made earlier, e.g. at the counter before Came was pressed. A next-visit
    reminder stops only for a booking that replaces that visit (next_visit.replaced)."""
    rows = (db.table("bookings").select("id, status, service_id, created_at, start_at").eq("tenant_id", run["tenant_id"])
            .eq("lead_id", run["lead_id"]).in_("status", ["held", "booked", "came"]).execute().data or [])
    if trigger == "next_visit_due":
        from app.services.next_visit import replaced
        visit = next((r for r in rows if str(r["id"]) == str(run.get("ref_id"))), None)
        return bool(visit) and replaced(visit, str(run.get("ref_key") or "").removeprefix("next:"), rows, now)
    started = _ts(run.get("started_at"))
    for r in rows:
        if str(r["id"]) == str(run.get("ref_id")):
            continue
        made, starts = _ts(r.get("created_at")), _ts(r.get("start_at"))
        if (made and started and made > started) or (r["status"] in ("held", "booked") and starts and starts > now):
            return True
    return False


ORDER_TRIGGERS = frozenset({"order_paid", "order_delivered", "order_date_moved"})
BOOKING_REF_TRIGGERS = frozenset({"booking_came", "booking_no_show", "booking_paid"})
PLACED = ("awaiting_payment", "won")            # a quote is not an order


def _ref_cancelled(db, run: dict, trigger: str | None) -> bool:
    """The order or booking that started the run was cancelled since."""
    ref = run.get("ref_id")
    if not ref:
        return False
    if trigger in ORDER_TRIGGERS:
        rows = db.table("deals").select("stage").eq("tenant_id", run["tenant_id"]).eq("id", ref).limit(1).execute().data
        return bool(rows) and rows[0].get("stage") == "lost"
    if trigger in BOOKING_REF_TRIGGERS:
        rows = (db.table("bookings").select("status").eq("tenant_id", run["tenant_id"]).eq("id", ref).limit(1)
                .execute().data)
        return bool(rows) and rows[0].get("status") == "cancelled"
    return False


def _next_visit_over(db, run: dict, trigger: str | None, now: datetime) -> str | None:
    """A next-visit reminder whose date changed, went, became a real booking, or is over. On the day itself it may
    still go (a hold for message hours): {next_date} is right then, "tomorrow" after that never is."""
    if trigger != "next_visit_due":
        return None
    rows = (db.table("bookings").select("next_visit_on, next_booking_id").eq("tenant_id", run["tenant_id"])
            .eq("id", run.get("ref_id")).limit(1).execute().data or [{}])
    if rows[0].get("next_booking_id"):
        return "next_visit_booked"
    day = str(run.get("ref_key") or "").removeprefix("next:")
    if str(rows[0].get("next_visit_on") or "")[:10] != day:
        return "next_visit_changed"
    return "next_visit_passed" if now.astimezone(IST).date().isoformat() > day else None


SALE_TRIGGERS = frozenset({"sale_ending_cart", "sale_ending_asked"})


def _offer_over(db, run: dict, trigger: str | None, now: datetime) -> str | None:
    """An offer reminder whose sale or code ended (or was switched off or deleted), or whose code they used."""
    ref = run.get("ref_id")
    if not ref or trigger not in SALE_TRIGGERS | {"coupon_unused"}:
        return None
    table = "sales" if trigger in SALE_TRIGGERS else "coupons"
    rows = (db.table(table).select("ends_at, enabled").eq("tenant_id", run["tenant_id"]).eq("id", ref).limit(1)
            .execute().data)
    if not rows or not rows[0].get("enabled") or (_ts(rows[0].get("ends_at")) or now) <= now:
        return "offer_ended"
    if trigger == "coupon_unused" and run.get("lead_id") and (
            db.table("coupon_uses").select("id").eq("coupon_id", ref).eq("lead_id", run["lead_id"]).limit(1)
            .execute().data):
        return "offer_used"
    return None


def _fresh_context(db, run: dict, trigger: str | None) -> dict:
    """The run's details, with the booking's time read again: a booking moved since the run started is said
    with its new time."""
    context = dict(run.get("context") or {})
    if trigger == "booking_paid" and run.get("ref_id") and "when" in context:
        from app.services.booking_messages import when_text
        rows = (db.table("bookings").select("start_at").eq("tenant_id", run["tenant_id"]).eq("id", run["ref_id"])
                .limit(1).execute().data)
        if rows and rows[0].get("start_at"):
            context["when"] = when_text(rows[0]["start_at"])
    return context


def _ordered_since(db, run: dict) -> bool:
    """An order placed after the run started, other than the one that started it (quotes and cancelled ones
    don't count)."""
    started = run.get("started_at")
    if not started:
        return False
    rows = (db.table("deals").select("id, stage").eq("tenant_id", run["tenant_id"]).eq("lead_id", run["lead_id"])
            .gt("created_at", started).execute().data or [])
    return any(str(r["id"]) != str(run.get("ref_id")) and r.get("stage") in PLACED for r in rows)


def _already_sent(db, run: dict, skip: dict, now: datetime) -> bool:
    since = now - timedelta(hours=int(skip["hours"]))
    return bool(db.table("messages").select("id").eq("tenant_id", run["tenant_id"]).eq("lead_id", run["lead_id"])
                .eq("direction", "outbound").eq("template_name", skip["template_name"])
                .gte("created_at", _iso(since)).limit(1).execute().data)


def check(db, tenant_id: str, run: dict, journey: dict, lead: dict, step: dict, now: datetime,
          hours: dict) -> tuple[str, str, datetime | None] | None:
    """("stop" | "skip" | "wait", reason_code, hold until) or None = send now. First match wins."""
    if lead.get("deleted_at"):
        return "stop", "deleted", None
    block = lead_blocks_automated_outbound(lead)
    if block:
        return "stop", fc.BLOCK_CODES.get(block, "blocked"), None
    if _ref_cancelled(db, run, journey.get("trigger")):
        return "stop", "cancelled", None
    visit = _next_visit_over(db, run, journey.get("trigger"), now)
    if visit:
        return "stop", visit, None
    offer = _offer_over(db, run, journey.get("trigger"), now)
    if offer:
        return "stop", offer, None
    started = _ts(run.get("started_at"))
    last_in = _ts(lead.get("last_inbound_at"))
    if journey.get("stop_on_reply") and last_in and started and last_in > started:
        return "stop", "replied", None
    if journey.get("stop_on_booked", True) and _booked_since(db, run, now, journey.get("trigger")):
        return "stop", "booked", None
    if journey.get("stop_on_ordered") and _ordered_since(db, run):
        return "stop", "ordered", None
    if step.get("skip_if_sent") and _already_sent(db, run, step["skip_if_sent"], now):
        return "skip", "already_sent", None
    due = _ts(run.get("next_at"))
    if due and now - due > SLACK:            # before every wait, so a held step never goes out stale
        return "skip", "expired", None
    if step.get("message_type") == "call":   # a task for a person: AI replies and a chat takeover don't hold it
        return None
    if not ai_replies_allowed(tenant_id, "whatsapp", lead.get("source"), is_meta_ad_lead(db, lead)):
        return "wait", "ai_off", now + SHORT_HOLD
    team = lr._team_has_it(db, lead)         # "team" (taken over) or "intake" (booking / payment in progress)
    if team:
        return "wait", team, now + SHORT_HOLD
    if step.get("can_wait", True):
        hold = None
        if journey.get("trigger") not in SERVICE_TRIGGERS and daily_limit.reached(db, tenant_id, str(lead["id"]), now):
            hold = "daily_cap", daily_limit.ist_day_start(now) + timedelta(days=1)
        elif not may_send_now(hours, now):
            hold = "hours", next_send_time(hours, now)
        if hold:
            return ("stop", "too_late", None) if _too_late(db, run, hold[1]) else ("wait", hold[0], hold[1])
    return None


# ── the job ──────────────────────────────────────────────────────

async def process_due(db=None, now: datetime | None = None) -> int:
    """Every minute: handle each due run once. Returns how many messages went out."""
    if db is None:
        from app.db.supabase import get_supabase
        db = get_supabase()
    now = now or utcnow()
    due = (db.table(RUNS).select("*").eq("status", "running").lte("next_at", _iso(now))
           .or_(f"hold_until.is.null,hold_until.lte.{_iso(now)}").order("next_at").limit(BATCH)
           .execute().data or [])
    if not due:
        return 0
    journeys = {str(j["id"]): j for j in (db.table("journeys").select("id, name, trigger, enabled, priority, "
                                                                     "stop_on_reply, stop_on_booked, stop_on_ordered")
                                            .in_("id", list({str(r["journey_id"]) for r in due})).execute().data or [])}
    lead_ids = list({str(r["lead_id"]) for r in due if r.get("lead_id")})
    leads = {str(l["id"]): l for l in (db.table("leads").select("*").in_("id", lead_ids).execute().data or [])} \
        if lead_ids else {}
    hours_by_tenant: dict[str, dict] = {}
    sent = 0

    def turn(run: dict) -> tuple:            # who gets the customer's day: a birthday wish, priority, the older run
        j = journeys.get(str(run["journey_id"])) or {}
        return (not _only_today(run, j), PRIORITIES.get(j.get("priority"), 1), _ts(run.get("started_at")) or now, _ts(run.get("created_at")) or now)

    for run in sorted(due, key=turn):
        try:
            tenant_id = str(run["tenant_id"])
            if tenant_id not in hours_by_tenant:
                hours_by_tenant[tenant_id] = get_message_hours(db, tenant_id)
            sent += await _advance(db, run, journeys.get(str(run["journey_id"])), leads.get(str(run.get("lead_id"))),
                                   now, hours_by_tenant[tenant_id])
        except Exception:  # noqa: BLE001 - one bad run never stops the rest
            logger.exception("journeys: run %s failed", run.get("id"))
    return sent


async def _advance(db, run: dict, journey: dict | None, lead: dict | None, now: datetime, hours: dict) -> int:
    k = int(run.get("next_index") or 0)
    steps = run.get("steps") or []
    if (run["id"], k) in _UNLOGGED:
        return 0
    if k >= len(steps):
        _finish(db, run, "finished")
        return 0
    step = steps[k]
    test = bool(run.get("test_phone"))
    if _handled(db, run, k):                 # sent before, but the run didn't move on (e.g. a restart)
        _move_on(db, run, k, now)
        return 0
    if journey is None or (not test and not journey.get("enabled")):
        _finish(db, run, "stopped", "journey_off")
        return 0
    if test:
        return await _test_step(db, run, k, step, now)
    if lead is None or str(lead.get("tenant_id")) != str(run["tenant_id"]):
        _finish(db, run, "stopped", "no_phone")
        return 0

    verdict = check(db, str(run["tenant_id"]), run, journey, lead, step, now, hours)
    if verdict:
        action, code, until = verdict
        if action == "wait":
            if code == "daily_cap":          # another journey's message can fill the limit: that is giving way too
                taken = journey_day.taken_by(db, run, now)
                if taken:
                    _wait_for_tomorrow(db, run, k, step, taken, now, hours)
                    return 0
            reason = None
            if code == "daily_cap":
                n = daily_limit.cap(str(run["tenant_id"]))
                reason = f"Waiting for tomorrow: they already got {n} automatic message{'' if n == 1 else 's'} today"
            _record(db, run, k, "waiting", code, reason=reason)
            _hold(db, run, until or now + SHORT_HOLD)
        else:
            _record(db, run, k, "skipped", code)
            if action == "stop":
                _finish(db, run, "stopped", code)
            else:
                _move_on(db, run, k, now)
        return 0

    if step.get("message_type") == "call":
        _call_step(db, run, k, step, lead, journey.get("name") or "Journey", now)
        return 0
    filled = {**run, "context": _fresh_context(db, run, journey.get("trigger"))}
    takes_day = journey.get("trigger") not in SERVICE_TRIGGERS
    if takes_day:                            # last, so a run that is skipped or held never takes the day
        taken = journey_day.claim(db, run, k, now)
        if taken == journey_day.BUSY:        # another worker is sending this very step
            return 0
        if taken and not _only_today(run, journey):
            _wait_for_tomorrow(db, run, k, step, taken, now, hours)
            return 0
    status = None
    try:
        status, reason, what, sid = await lr.deliver_step(db, str(run["tenant_id"]), lead,
                                                          fill_step(step, filled, lead), lr._window_open(lead, now),
                                                          reply_source="journey", values=filled["context"])
    finally:
        if takes_day and status not in lr.SENT_STATUSES:   # it never left
            journey_day.give_back(db, run, k, now)
    if status is None:                       # no number free / template not approved right now
        _record(db, run, k, "waiting", reason or "no_sender")
        _hold(db, run, now + SHORT_HOLD)
        return 0
    try:
        if status == "skipped_window":
            _record(db, run, k, "skipped", "window", what=what)
        else:
            _record(db, run, k, status, what=what, reason=reason, sid=sid)
        _move_on(db, run, k, now)
    except Exception:  # noqa: BLE001
        if status in lr.SENT_STATUSES:
            _UNLOGGED.add((run["id"], k))
        raise
    return 1 if status in lr.SENT_STATUSES else 0


def fill_text(text: str, values: dict) -> str:
    """{key} in a text step becomes the run's detail; an unknown {key} is left as written."""
    for key, val in values.items():
        text = text.replace("{" + key + "}", str(val if val is not None else ""))
    return text


def fill_step(step: dict, run: dict, lead: dict) -> dict:
    if step.get("message_type") != "text" or "{" not in (step.get("message_content") or ""):
        return step
    values = {**(run.get("context") or {}), "name": lead.get("name") or "there"}
    return {**step, "message_content": fill_text(step["message_content"], values)}


def _call_step(db, run: dict, k: int, step: dict, lead: dict, journey_name: str, now: datetime) -> None:
    """A task for a person: the customer goes to Calling › Leads to call (their own caller, else anyone)."""
    from app.services import callbacks
    if not callbacks.can_call(lead):
        _record(db, run, k, "skipped", "no_call")
    else:
        note = f"Journey: {journey_name}." + (f" {step['note']}" if step.get("note") else "")
        callbacks.add_callback(db, str(run["tenant_id"]), lead, _iso(now), note, set_status=False)
        try:
            _record(db, run, k, "sent", what="Added to Leads to call")
        except Exception:                    # the call is saved: never add it again (like a sent message)
            _UNLOGGED.add((run["id"], k))
            raise
    _move_on(db, run, k, now)


# ── test runs ────────────────────────────────────────────────────

async def _test_step(db, run: dict, k: int, step: dict, now: datetime) -> int:
    tenant_id, phone = str(run["tenant_id"]), run["test_phone"]
    kind = step.get("message_type")
    if kind == "call":                       # nobody is added to Leads to call for a test
        _record(db, run, k, "sent", what="Call (test run: nobody added)")
        _move_on(db, run, k, now)
        return 0
    if kind == "template":
        status, reason, sid = await _test_template(db, tenant_id, phone, step.get("template_name") or "",
                                                   step.get("template_variables") or [])
        what = step.get("template_name")
    else:                                    # text (journeys have no AI steps)
        from app.services.ai_reply import get_last_send_error, send_whatsapp
        from app.services.send_reasons import plain_reason
        text = fill_text(step.get("message_content") or "", {**SAMPLE_VALUES, "name": "Test"})
        sid = await send_whatsapp(phone, text, tenant_id=tenant_id)
        status = "sent" if sid else "failed"
        reason = None if sid else plain_reason(get_last_send_error() or "channel send returned no id")[:300]
        what = "Your text"
    _record(db, run, k, status, what=what, reason=reason, sid=sid)
    _move_on(db, run, k, now)
    return 1 if status == "sent" else 0


async def _test_template(db, tenant_id: str, phone: str, name: str, variables: list[str]):
    """(status, reason, message id): the template with sample values ("Test" for the name)."""
    from app.services import reengagement_service as reng
    from app.services.meta_cloud import send_template_message
    rows = (db.table("message_templates").select("name, language, status").eq("tenant_id", tenant_id)
            .eq("name", name).limit(1).execute().data or [])
    if not rows or (rows[0].get("status") or "").upper() != "APPROVED":
        return "failed", "Meta has not approved this template, so it can't be sent.", None
    sample = {**SAMPLE_VALUES, "name": "Test", "phone": phone}
    components = []
    header = reng._header_component(db, tenant_id, name, sample)
    if header:
        components.append(header)
    if variables:
        components.append({"type": "body", "parameters": [{"type": "text", "text": sample.get(v, "")} for v in variables]})
    try:
        res = await send_template_message(phone, name, rows[0].get("language") or "en",
                                          components=components, tenant_id=tenant_id)
    except Exception as e:  # noqa: BLE001
        return "failed", str(getattr(e, "detail", None) or "The test message could not be sent")[:300], None
    sid = ((res or {}).get("messages") or [{}])[0].get("id")
    return ("sent", None, sid) if sid else ("failed", "WhatsApp gave no message id", None)
