"""Call IQ reports (v9.2 #21): Live, Evaluation, Results. Read-only, nothing here writes.

Who is shown: active telecallers of this client. The owner's own caller record is left out, as on every
other telecaller number. A person without team.view (a plain telecaller) sees only themself. A Team
leader sees only their team (call_teams.caller_scope). Everyone else sees all.
Days are Indian (IST) calendar days. A missing table or a failed read gives an empty answer, never a 500.
"""
import logging
from datetime import datetime, timedelta, timezone

from app.dependencies.tenant import _has_permission
from app.services.assignment import get_telecalling_config
from app.services.call_rules import phone_mask_for
from app.services.call_marking import CHECKS
from app.services.call_teams import caller_scope
from app.services.callback_stats import callbacks_in
from app.services.reports_common import chunks, paged, safe
from app.services.telecaller_performance import COUNTED_STATUSES, IST_OFFSET, ist_day_bounds, summarize_calls

logger = logging.getLogger(__name__)

ON_CALL_STATUSES = ("initiated", "in_progress")
CALLBACK_LATE = timedelta(minutes=30)    # a callback is "due now" from 30 minutes late ...
CALLBACK_AHEAD = timedelta(minutes=15)   # ... up to 15 minutes before its time
WAITING_SHOWN = 50
ON_CALL_MAX_AGE = timedelta(hours=3)  # a call row stuck "in progress" for longer than this is not a live call
EVAL_DAYS = {"7d": 7, "30d": 30}
RESULT_DAYS = {"today": 1, "7d": 7, "30d": 30, "month": 0}  # "month" = 1st of this month so far (0 = not a fixed length)
WEAK_POINTS_SHOWN = 3
LOWEST_CALLS_SHOWN = 10
CONNECT_SAFE_PCT = 40  # Live board: "Connected" is safe above this share of today's calls
INTERESTED_OUTCOMES = ("interested_booked", "interested_needs_time")
VISIT_STATUSES = ["booked", "came", "no_show"]  # a phone booking counts as a visit unless cancelled / unpaid
_CHECK_LABELS = {c["key"]: c["label"] for c in CHECKS}


def _ist_midnight(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, tzinfo=timezone.utc) - IST_OFFSET


def period_bounds(period: str, days_by_name: dict[str, int], now: datetime | None = None) -> tuple[str, str] | None:
    """(start_iso, end_iso) for 'today' / '7d' / '30d' / 'month' in IST days, ending at the end of today.
    'month' = the 1st of this month 00:00 IST up to the end of today. None if unknown."""
    days = days_by_name.get(period)
    if days is None:
        return None
    today_start, today_end = ist_day_bounds(now)
    if period == "month":
        ist = (now or datetime.now(timezone.utc)) + IST_OFFSET
        return _ist_midnight(ist.year, ist.month, 1).isoformat(), today_end
    start = datetime.fromisoformat(today_start) - timedelta(days=days - 1)
    return start.isoformat(), today_end


def previous_bounds(period: str, now: datetime | None = None) -> tuple[str, str] | None:
    """The days to compare a Results period with: today -> yesterday up to the same IST time of day (today so
    far vs yesterday by this time); 7d / 30d -> the same number of days just before; month -> the 1st of last
    month up to the same day of the month (cut to last month's length)."""
    bounds = period_bounds(period, RESULT_DAYS, now)
    if bounds is None:
        return None
    start, end = (datetime.fromisoformat(b) for b in bounds)
    if period == "today":
        same_time = (now or datetime.now(timezone.utc)) - timedelta(days=1)
        return (start - timedelta(days=1)).isoformat(), same_time.astimezone(timezone.utc).isoformat()
    if period != "month":
        length = end - start
        return (start - length).isoformat(), start.isoformat()
    ist = (now or datetime.now(timezone.utc)) + IST_OFFSET
    year, month = (ist.year - 1, 12) if ist.month == 1 else (ist.year, ist.month - 1)
    last_day = (_ist_midnight(ist.year, ist.month, 1) - timedelta(days=1) + IST_OFFSET).day  # days in last month
    upto = min(ist.day, last_day)
    return _ist_midnight(year, month, 1).isoformat(), (_ist_midnight(year, month, upto) + timedelta(days=1)).isoformat()


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# ── Who is shown ─────────────────────────────────────────────────────────────


def visible_callers(db, ctx: dict) -> list[dict]:
    """Active telecallers this person may see: [{id, name, status, status_changed_at}], sorted by name."""
    tenant_id = ctx["tenant_id"]
    rows = (
        db.table("callers").select("id,name,user_id,status,status_changed_at")
        .eq("tenant_id", tenant_id).eq("active", True).execute().data or []
    )
    owner = safe(lambda: (
        db.table("tenant_users").select("user_id").eq("tenant_id", tenant_id).eq("role", "owner")
        .limit(1).execute().data or []
    ), [], "owner")
    owner_user_id = owner[0].get("user_id") if owner else None
    if owner_user_id:
        rows = [r for r in rows if r.get("user_id") != owner_user_id]

    if _has_permission(ctx, "team.view"):
        scope = caller_scope(db, ctx)
        if scope is not None:
            rows = [r for r in rows if str(r["id"]) in scope]
    else:
        mine = str(ctx["caller_id"]) if ctx.get("caller_id") else None
        rows = [r for r in rows if mine and str(r["id"]) == mine]
    return sorted(rows, key=lambda r: (r.get("name") or "").lower())


def _name(caller: dict) -> str:
    return (caller.get("name") or "").strip() or "Unnamed"


# ── Live ─────────────────────────────────────────────────────────────────────


def break_minutes(status_rows: list[dict], now: datetime) -> dict[str, int]:
    """{caller_id: minutes on break} from caller_status_logs rows (an open break runs to now)."""
    out: dict[str, float] = {}
    for row in status_rows:
        if row.get("status") != "break":
            continue
        start = _parse(row.get("started_at"))
        if start is None:
            continue
        end = _parse(row.get("ended_at")) or now
        out[str(row["caller_id"])] = out.get(str(row["caller_id"]), 0.0) + max((end - start).total_seconds(), 0) / 60
    return {cid: round(minutes) for cid, minutes in out.items()}


def person_state(caller: dict, live_call_at: str | None) -> tuple[str, str | None]:
    """('on_call' | 'on_break' | 'idle' | 'off', since) for one person."""
    if live_call_at:
        return "on_call", live_call_at
    status = caller.get("status")
    since = caller.get("status_changed_at")
    if status == "break":
        return "on_break", since
    if status == "active":
        return "idle", since
    return "off", since


def not_logged_in_today(state: str, since: str | None, day_start: str) -> bool:
    """Off, and the status last changed before today's IST midnight (or never): they have not logged in today."""
    if state != "off":
        return False
    changed = _parse(since)
    return changed is None or changed < datetime.fromisoformat(day_start)


def lead_display_name(lead: dict) -> str | None:
    """The customer's name, else their WhatsApp @username (the same order as the app's lib/leadLabel)."""
    name = (lead.get("name") or "").strip()
    if name:
        return name
    return f"@{lead['wa_username']}" if lead.get("wa_username") else None


def _leads_by_id(db, tenant_id: str, lead_ids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for part in chunks(sorted(set(lead_ids))):
        for lead in db.table("leads").select("id,name,wa_username,phone,assigned_to,do_not_call,opted_out") \
                .eq("tenant_id", tenant_id).in_("id", part).execute().data or []:
            out[str(lead["id"])] = lead
    return out


def _callable(lead: dict | None) -> bool:
    return bool(lead) and not lead.get("do_not_call") and not lead.get("opted_out")


def callbacks_due_now(db, tenant_id: str, callers: list[dict], mask, now: datetime) -> list[dict]:
    """Pending callbacks due from 30 minutes ago to 15 minutes from now, for people of `callers`, earliest first."""
    ids = {str(c["id"]) for c in callers}
    names = {str(c["id"]): _name(c) for c in callers}
    jobs = paged(lambda: (
        db.table("follow_up_jobs").select("id,lead_id,scheduled_for,message_preview").eq("tenant_id", tenant_id)
        .eq("cadence", "callback").eq("status", "pending")
        .gte("scheduled_for", (now - CALLBACK_LATE).isoformat()).lte("scheduled_for", (now + CALLBACK_AHEAD).isoformat())
    ))
    leads = _leads_by_id(db, tenant_id, [j["lead_id"] for j in jobs])
    rows = []
    for job in sorted(jobs, key=lambda j: j["scheduled_for"]):
        lead = leads.get(str(job["lead_id"]))
        if not _callable(lead) or str(lead.get("assigned_to")) not in ids:
            continue
        phone = lead.get("phone") or ""
        rows.append({
            "job_id": job["id"], "lead_id": lead["id"], "name": lead_display_name(lead),
            "phone": mask(phone) if mask and phone else phone, "caller_id": str(lead["assigned_to"]),
            "caller_name": names.get(str(lead["assigned_to"])), "due_at": job["scheduled_for"],
            "why": (job.get("message_preview") or "").strip() or None,
            "late": (_parse(job["scheduled_for"]) or now) < now,
        })
    return rows


def waiting_hot_leads(db, tenant_id: str, callers: list[dict], mask, called_today: set[str],
                      now: datetime | None = None) -> dict:
    """Hot leads held by people of `callers` that nobody has called yet today:
    {total, rows (best score first), oldest_wait_minutes (since it was given out, else since it came in)}."""
    ids = [str(c["id"]) for c in callers]
    names = {str(c["id"]): _name(c) for c in callers}
    waiting: list[dict] = []
    for part in chunks(ids):
        waiting += paged(lambda part=part: (
            db.table("leads").select("id,name,wa_username,phone,assigned_to,score,do_not_call,opted_out,assigned_at,created_at")
            .eq("tenant_id", tenant_id)
            .in_("assigned_to", part).eq("call_status", "hot").is_("deleted_at", "null")
        ))
    waiting = [ld for ld in waiting if _callable(ld) and str(ld["id"]) not in called_today]
    waiting.sort(key=lambda ld: (-(ld.get("score") or 0), (ld.get("name") or "").lower()))
    rows = []
    for ld in waiting[:WAITING_SHOWN]:
        phone = ld.get("phone") or ""
        rows.append({
            "lead_id": ld["id"], "name": lead_display_name(ld),
            "phone": mask(phone) if mask and phone else phone, "caller_id": str(ld["assigned_to"]),
            "caller_name": names.get(str(ld["assigned_to"])),
        })
    now = now or datetime.now(timezone.utc)
    since = [t for t in (_parse(ld.get("assigned_at") or ld.get("created_at")) for ld in waiting) if t]
    oldest = round(max((now - min(since)).total_seconds(), 0) / 60) if since else None
    return {"total": len(waiting), "rows": rows, "oldest_wait_minutes": oldest}


def open_lead_counts(db, tenant_id: str, caller_ids: list[str]) -> dict[str, int]:
    """{caller_id: open leads held} with the same "still being worked" rule Move leads uses."""
    from app.services.caller_leave import open_leads_filter, still_open

    out: dict[str, int] = {}
    for part in chunks(caller_ids):
        for row in paged(lambda part=part: open_leads_filter(
            db.table("leads").select("id,assigned_to,call_status").eq("tenant_id", tenant_id).in_("assigned_to", part)
        )):
            if still_open(row):
                out[str(row["assigned_to"])] = out.get(str(row["assigned_to"]), 0) + 1
    return out


def _visits_today(db, tenant_id: str, callers: list[dict], day_start: str, day_end: str) -> int:
    users = [str(c["user_id"]) for c in callers if c.get("user_id")]
    if not users:
        return 0
    return len(paged(lambda: (
        db.table("bookings").select("id").eq("tenant_id", tenant_id).eq("source", "phone")
        .in_("created_by", users).in_("status", VISIT_STATUSES)
        .gte("created_at", day_start).lt("created_at", day_end))))


def _pct(part: int, whole: int) -> int:
    return round(part / whole * 100) if whole else 0


def _empty_stats() -> dict:
    return {"calls_today": 0, "calls_yesterday": 0, "connected": 0, "connected_pct": 0, "interested": 0,
            "visits_today": 0, "callbacks_due": 0, "callbacks_late": 0, "hot_waiting": 0, "oldest_wait_minutes": None}


def live(db, ctx: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    callers = visible_callers(db, ctx)
    ids = [str(c["id"]) for c in callers]
    if not ids:
        return {"callers": [], "callbacks_due": [], "waiting": {"total": 0, "rows": [], "oldest_wait_minutes": None},
                "stats": _empty_stats(), "idle_with_leads": [], "as_of": now.isoformat()}
    tenant_id = ctx["tenant_id"]
    day_start, day_end = ist_day_bounds(now)
    yesterday_start = (datetime.fromisoformat(day_start) - timedelta(days=1)).isoformat()

    today_calls = safe(lambda: paged(lambda: (
        db.table("call_logs")
        .select("id,caller_id,lead_id,status,manual_status,outcome,duration_seconds,provider,created_at")
        .eq("tenant_id", tenant_id)
        .in_("caller_id", ids).gte("created_at", day_start).lt("created_at", day_end))), [], "today's calls")
    # "vs yesterday by this time": yesterday's calls up to the same IST time of day as now.
    yesterday_same_time = (now - timedelta(days=1)).astimezone(timezone.utc).isoformat()
    calls_yesterday = len(safe(lambda: paged(lambda: (
        db.table("call_logs").select("id").eq("tenant_id", tenant_id)
        .in_("caller_id", ids).gte("created_at", yesterday_start).lt("created_at", yesterday_same_time))), [], "yesterday's calls"))
    calls_today: dict[str, int] = {}
    connected: dict[str, int] = {}
    talk: dict[str, int] = {}
    provider: dict[str, tuple[str, str | None]] = {}  # caller -> (created_at, provider) of their latest call today
    live_since: dict[str, str] = {}
    live_lead: dict[str, str | None] = {}
    for row in today_calls:
        cid = str(row["caller_id"])
        calls_today[cid] = calls_today.get(cid, 0) + 1
        connected[cid] = connected.get(cid, 0) + (1 if row.get("manual_status") == "connected" else 0)
        talk[cid] = talk.get(cid, 0) + int(row.get("duration_seconds") or 0)
        at = row.get("created_at") or ""
        if cid not in provider or at > provider[cid][0]:
            provider[cid] = (at, row.get("provider"))
    # A call can start before midnight and still be going: look at open calls separately, not only today's.
    open_calls = safe(lambda: (
        db.table("call_logs").select("id,caller_id,lead_id,status,created_at").eq("tenant_id", tenant_id)
        .in_("caller_id", ids).in_("status", list(ON_CALL_STATUSES))
        .gte("created_at", (now - ON_CALL_MAX_AGE).isoformat()).execute().data or []), [], "open calls")
    for row in open_calls:
        cid = str(row["caller_id"])
        if cid not in live_since or (row.get("created_at") or "") > live_since[cid]:
            live_since[cid] = row.get("created_at")
            live_lead[cid] = str(row["lead_id"]) if row.get("lead_id") else None
    # Only the name of the lead on the call: never their number.
    on_call_names = _lead_names(db, tenant_id, sorted({lid for lid in live_lead.values() if lid}))
    open_leads = safe(lambda: open_lead_counts(db, tenant_id, ids), {}, "open leads")

    status_rows = safe(lambda: paged(lambda: (
        db.table("caller_status_logs").select("id,caller_id,status,started_at,ended_at").eq("tenant_id", tenant_id)
        .in_("caller_id", ids).eq("status", "break").gte("started_at", day_start).lt("started_at", day_end))), [], "breaks")
    breaks = break_minutes(status_rows, now)

    people = []
    for c in callers:
        cid = str(c["id"])
        state, since = person_state(c, live_since.get(cid))
        lead_id = live_lead.get(cid) if state == "on_call" else None
        people.append({
            "caller_id": cid, "name": _name(c), "state": state, "since": since,
            "calls_today": calls_today.get(cid, 0), "break_minutes_today": breaks.get(cid, 0),
            "connected": connected.get(cid, 0), "talk_seconds": talk.get(cid, 0),
            "provider": provider.get(cid, ("", None))[1],
            "on_call_lead": {"lead_id": lead_id, "name": on_call_names.get(lead_id) or None} if lead_id else None,
            "open_leads": open_leads.get(cid, 0),
        })
    mask = phone_mask_for(db, tenant_id, ctx)
    called_today = {str(r["lead_id"]) for r in today_calls if r.get("lead_id")}
    due = safe(lambda: callbacks_due_now(db, tenant_id, callers, mask, now), [], "callbacks due now")
    waiting = safe(lambda: waiting_hot_leads(db, tenant_id, callers, mask, called_today, now),
                   {"total": 0, "rows": [], "oldest_wait_minutes": None}, "waiting hot leads")
    total_calls = sum(calls_today.values())
    total_connected = sum(connected.values())
    stats = {
        "calls_today": total_calls, "calls_yesterday": calls_yesterday,
        "connected": total_connected, "connected_pct": _pct(total_connected, total_calls),
        "interested": sum(1 for r in today_calls if r.get("outcome") in INTERESTED_OUTCOMES),
        "visits_today": safe(lambda: _visits_today(db, tenant_id, callers, day_start, day_end), 0, "visits today"),
        "callbacks_due": len(due), "callbacks_late": sum(1 for r in due if r["late"]),
        "hot_waiting": waiting["total"], "oldest_wait_minutes": waiting.get("oldest_wait_minutes"),
    }
    # People who have not logged in today (off, and their status last changed before today's IST midnight)
    # while leads wait with them: the Live board offers Move leads. Someone who worked today and then
    # logged out is not on this list.
    idle_with_leads = [
        {"caller_id": p["caller_id"], "name": p["name"], "open_leads": p["open_leads"], "since": p["since"]}
        for p in people if p["open_leads"] > 0 and not_logged_in_today(p["state"], p["since"], day_start)
    ]
    return {"callers": people, "callbacks_due": due, "waiting": waiting, "stats": stats,
            "idle_with_leads": idle_with_leads, "as_of": now.isoformat()}


# ── Evaluation ───────────────────────────────────────────────────────────────


def is_sim_client(db, tenant_id: str) -> bool:
    cfg = safe(lambda: get_telecalling_config(tenant_id, db=db), {}, "calling settings")
    return (cfg or {}).get("calling_provider", "telecmi") == "sim_basic"


def weak_points(criteria_avg: dict[str, float]) -> list[str]:
    """The weakest checks as plain sentences, weakest first. Checks at 100% are not weak points."""
    weak = sorted(((pct, key) for key, pct in criteria_avg.items() if pct < 100), key=lambda x: (x[0], x[1]))
    return [f"{_CHECK_LABELS.get(key, key)}: {round(pct)}% of the marks on average" for pct, key in weak[:WEAK_POINTS_SHOWN]]


def _scored_calls(db, tenant_id: str, ids: list[str], start_iso: str, end_iso: str) -> list[dict]:
    return paged(lambda: (
        db.table("call_logs").select("id,caller_id,lead_id,status,score,score_status,evaluation,created_at")
        .eq("tenant_id", tenant_id).in_("caller_id", ids).in_("status", list(COUNTED_STATUSES))
        .gte("created_at", start_iso).lt("created_at", end_iso)))


def _lead_names(db, tenant_id: str, lead_ids: list[str]) -> dict[str, str]:
    if not lead_ids:
        return {}
    rows = safe(lambda: (
        db.table("leads").select("id,name,wa_username").eq("tenant_id", tenant_id).in_("id", lead_ids).execute().data or []
    ), [], "lead names")
    return {str(r["id"]): lead_display_name(r) or "" for r in rows}


def evaluation(db, ctx: dict, period: str, now: datetime | None = None) -> dict:
    bounds = period_bounds(period, EVAL_DAYS, now)
    assert bounds is not None
    tenant_id = ctx["tenant_id"]
    empty = {"period": period, "available": True, "callers": [], "lowest_calls": []}
    if is_sim_client(db, tenant_id):
        return {**empty, "available": False,
                "message": "Call scores are not part of the phone-app (SIM) plan, so there is nothing to show here."}
    callers = visible_callers(db, ctx)
    ids = [str(c["id"]) for c in callers]
    if not ids:
        return empty
    rows = safe(lambda: _scored_calls(db, tenant_id, ids, *bounds), [], "scored calls")
    by_caller: dict[str, list[dict]] = {cid: [] for cid in ids}
    for row in rows:
        by_caller.setdefault(str(row["caller_id"]), []).append(row)

    people = []
    scored_rows: list[dict] = []
    for c in callers:
        cid = str(c["id"])
        mine = by_caller.get(cid, [])
        summary = summarize_calls(mine)
        scored = [r for r in mine if r.get("score_status") == "scored" and r.get("score") is not None]
        scored_rows.extend(scored)
        scores = [float(r["score"]) for r in scored]
        people.append({
            "caller_id": cid, "name": _name(c), "calls_scored": summary["scored_calls"],
            "avg_score": summary["avg_score"],
            "best": round(max(scores), 1) if scores else None,
            "worst": round(min(scores), 1) if scores else None,
            "top_weak_points": weak_points(summary["criteria_avg"]),
        })
    names = {str(c["id"]): _name(c) for c in callers}
    lowest = sorted(scored_rows, key=lambda r: (float(r["score"]), r.get("created_at") or ""))[:LOWEST_CALLS_SHOWN]
    leads = _lead_names(db, tenant_id, [str(r["lead_id"]) for r in lowest if r.get("lead_id")])
    return {
        "period": period, "available": True, "callers": people,
        "lowest_calls": [{
            "call_log_id": str(r["id"]), "caller_id": str(r["caller_id"]), "caller_name": names.get(str(r["caller_id"])),
            "score": round(float(r["score"]), 1), "at": r.get("created_at"),
            "lead_id": str(r["lead_id"]) if r.get("lead_id") else None,
            "lead_name": leads.get(str(r["lead_id"])) or None if r.get("lead_id") else None,
        } for r in lowest],
    }


# ── Results ──────────────────────────────────────────────────────────────────


def _tally(db, tenant_id: str, ids: list[str], callers: list[dict], bounds: tuple[str, str]) -> dict[str, dict]:
    """{caller_id: {calls, connected, interested, talk_seconds, visits, orders, revenue}} for the days in bounds."""
    calls = safe(lambda: paged(lambda: (
        db.table("call_logs").select("id,caller_id,manual_status,outcome,duration_seconds").eq("tenant_id", tenant_id)
        .in_("caller_id", ids).gte("created_at", bounds[0]).lt("created_at", bounds[1]))), [], "calls") if ids else []
    deals = safe(lambda: paged(lambda: (
        db.table("deals").select("id,sold_by,total_paise,gst_paise").eq("tenant_id", tenant_id).eq("stage", "won")
        .in_("sold_by", ids).gte("won_at", bounds[0]).lt("won_at", bounds[1]))), [], "orders") if ids else []

    user_to_caller = {str(c["user_id"]): str(c["id"]) for c in callers if c.get("user_id")}
    visits = safe(lambda: paged(lambda: (
        db.table("bookings").select("id,created_by").eq("tenant_id", tenant_id).eq("source", "phone")
        .in_("created_by", list(user_to_caller)).in_("status", VISIT_STATUSES)
        .gte("created_at", bounds[0]).lt("created_at", bounds[1]))), [], "visits") if user_to_caller else []

    rows = {cid: {"calls": 0, "connected": 0, "interested": 0, "talk_seconds": 0, "visits": 0, "orders": 0, "revenue": 0} for cid in ids}
    for r in calls:
        row = rows.get(str(r["caller_id"]))
        if row is not None:
            row["calls"] += 1
            row["connected"] += 1 if r.get("manual_status") == "connected" else 0
            row["interested"] += 1 if r.get("outcome") in INTERESTED_OUTCOMES else 0
            row["talk_seconds"] += int(r.get("duration_seconds") or 0)
    for v in visits:
        row = rows.get(user_to_caller.get(str(v["created_by"]), ""))
        if row is not None:
            row["visits"] += 1
    for d in deals:
        row = rows.get(str(d["sold_by"]))
        if row is not None:
            row["orders"] += 1
            row["revenue"] += int(d.get("total_paise") or 0) - int(d.get("gst_paise") or 0)
    return rows


def results(db, ctx: dict, period: str, now: datetime | None = None) -> dict:
    """Calls -> visits booked -> orders -> money per telecaller. Visits = bookings that person made by phone
    in the days (not cancelled, not still waiting for the advance); orders = paid orders sold by that person;
    money = their sales before GST (the same number Reports shows), only for people with deals.view.
    talk_seconds = time on the phone, from each call's recorded length (calls with no length add nothing).
    interested = calls whose outcome is one of the two interested ones. previous = the same totals for the
    days before (see previous_bounds). callbacks = scheduled calls that fell due in the days, how many were late."""
    bounds = period_bounds(period, RESULT_DAYS, now)
    assert bounds is not None
    tenant_id = ctx["tenant_id"]
    sees_money = _has_permission(ctx, "deals.view")
    callers = visible_callers(db, ctx)
    ids = [str(c["id"]) for c in callers]
    rows = _tally(db, tenant_id, ids, callers, bounds)
    prev_bounds = previous_bounds(period, now)
    assert prev_bounds is not None
    prev_rows = _tally(db, tenant_id, ids, callers, prev_bounds)

    def shape(cid: str | None, name: str | None, row: dict, keys=("calls", "connected", "interested", "talk_seconds", "visits", "orders")) -> dict:
        out: dict = {k: row[k] for k in keys}
        if cid is not None:
            out = {"caller_id": cid, "name": name, **out}
        if sees_money:
            out["revenue_paise"] = row["revenue"]
        return out

    def add_up(source: dict[str, dict]) -> dict:
        return {k: sum(r[k] for r in source.values()) for k in ("calls", "connected", "interested", "talk_seconds", "visits", "orders", "revenue")}

    people = [shape(str(c["id"]), _name(c), rows[str(c["id"])]) for c in callers]
    previous = shape(None, None, add_up(prev_rows), ("calls", "connected", "visits", "orders", "interested"))
    scope = caller_scope(db, ctx)
    # None = the lookup failed: the screen says "Couldn't load", never "None due".
    callbacks = safe(lambda: callbacks_in(db, tenant_id, scope, bounds[0], bounds[1], now), None, "late callbacks")
    return {"period": period, "callers": people, "totals": shape(None, None, add_up(rows)), "previous": previous,
            "callbacks": None if callbacks is None else {"late": callbacks.get("late", 0), "total": callbacks.get("total", 0)}}
