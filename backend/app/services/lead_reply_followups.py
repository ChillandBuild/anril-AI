"""Lead Reply follow-ups: named ladders of 1-5 steps for leads who go quiet after messaging.

Design: docs/superpowers/specs/2026-11-30-lead-reply-followups-design.md (migration 355).

How a ladder runs. A "cycle" starts at the lead's last message (leads.last_inbound_at); a lead from a
form source who never wrote starts at created_at. Step 1 is due its wait after that, each next step its
wait after the step before was handled. When the lead writes again, last_inbound_at moves, the old
cycle's rows no longer match and the ladder starts over from step 1. One row per handled step per
cycle in lead_reply_followup_sends (sent / sent_fallback / failed / skipped_window).

Anything that only has to wait (message hours, daily limit, team has taken over, AI replies off, no
number free...) writes no row: the step is simply tried again on a later run.

Runs inside the every-minute reengagement-rules job (reengagement_service.process_due_reengagements).
"""
import logging
from datetime import datetime, timedelta, timezone

from app.config_dynamic import get_setting
from app.services.wa_identity import address
from app.services import daily_limit
from app.services import followup_clock as fc
from app.services.message_hours import get_message_hours, may_send_now, next_send_time
from app.services import lead_sources
from app.services.automation_guards import ai_replies_allowed, lead_blocks_automated_outbound
from app.services.reports_common import paged

logger = logging.getLogger(__name__)

IST = timedelta(hours=5, minutes=30)
MAX_STEPS = 5
MAX_DELAY_MINUTES = 30 * 24 * 60
WINDOW_MINUTES = 24 * 60          # WhatsApp's customer-service window
SLACK = timedelta(days=2)         # how far past its due time a step can still be picked up
DEFAULT_CAP = 3
MAX_CAP = 10
SEGMENTS = ("A", "B", "C", "D")
MESSAGE_TYPES = ("ai", "text", "template")
SENT_STATUSES = ("sent", "sent_fallback")
TABLE = "lead_reply_followup_sends"

DAILY_CAP_KEY = "lead_reply_daily_cap"

# Same set the silence nudge uses: every non-terminal intake_sessions status (migration 176).
_ACTIVE_INTAKE = ("offer_pending", "awaiting_package_choice", "collecting", "awaiting_confirmation",
                  "awaiting_payment", "paid")
_LEAD_COLUMNS = (
    "id, name, phone, wa_user_id, source, segment, ad_campaign_id, last_inbound_at, created_at, "
    "last_inbound_phone_number_id, whatsapp_undeliverable, opted_out, blocked_at, converted_at, "
    "booked_at, lost_at, ai_enabled, needs_human_attention"
)
# leads.source values of the form sources (lead_sources.FORM_SOURCE_KEYS).
_FORM_LEAD_SOURCES = ["meta_form", "justdial", "indiamart", "website", "api", "store"]
_NO_WINDOW_CHANNELS = ("telegram", "instagram", "facebook")   # as reengagement_service: no 24h window


def allowed_from(hours: dict | None, due: datetime) -> datetime:
    """The first moment a step due at `due` may go under the message hours (`due` itself when no hours)."""
    return next_send_time(hours, due) if hours else due


def hours_gap(hours: dict | None) -> timedelta:
    """Longest a step can be held by the days switched off (a daily window's overnight gap is already
    covered by the day allowed per step)."""
    return timedelta(days=7) if hours and hours.get("on", True) and len(hours.get("days") or []) < 7 else timedelta(0)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ts(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


# ── settings ─────────────────────────────────────────────────────────────────────────────────────

def read_settings(tenant_id: str) -> dict:
    try:
        cap = int((get_setting(DAILY_CAP_KEY, tenant_id=tenant_id) or "").strip())
    except ValueError:
        cap = DEFAULT_CAP
    return {
        "daily_cap": cap if 1 <= cap <= MAX_CAP else DEFAULT_CAP,
    }


# ── steps ────────────────────────────────────────────────────────────────────────────────────────

def offsets(steps: list[dict]) -> list[int]:
    """Minutes from the lead's last message to each step (the waits add up)."""
    out, total = [], 0
    for s in steps:
        total += int(s.get("delay_minutes") or 0)
        out.append(total)
    return out


def step_label(step: dict) -> str:
    kind = step.get("message_type")
    if kind == "ai":
        return "AI message"
    if kind == "text":
        return "Your text"
    return step.get("template_name") or "Template"


def cycle_start(lead: dict, key: str, clock: str = "last_reply", t_out: datetime | None = None) -> datetime | None:
    """Where this lead's round starts under the follow-up's clock (followup_clock.clock_start). A lead from a
    form source who never wrote and got nothing from us starts when the lead came in (not under our_last)."""
    t_in = _ts(lead.get("last_inbound_at"))
    start = fc.clock_start(clock, t_in, t_out)
    if start:
        return start
    if clock != "our_last" and not t_in and not t_out and key in lead_sources.FORM_SOURCE_KEYS:
        return _ts(lead.get("created_at"))
    return None


# ── the run ──────────────────────────────────────────────────────────────────────────────────────

async def process_due(db=None) -> int:
    """Send every due Lead Reply follow-up step. Returns how many messages went out."""
    if db is None:
        from app.db.supabase import get_supabase
        db = get_supabase()
    try:
        rows = (db.table("lead_reply_followups").select("*").eq("enabled", True)
                .order("created_at", desc=True).execute().data or [])
    except Exception as e:  # noqa: BLE001 - migration 355 not applied yet
        logger.warning("lead_reply_followups: not read (%s)", e)
        return 0
    by_tenant: dict[str, list[dict]] = {}
    for fu in rows:
        by_tenant.setdefault(str(fu["tenant_id"]), []).append(fu)
    now = utcnow()
    sent = 0
    for tenant_id, fus in by_tenant.items():
        try:
            sent += await _run_tenant(db, tenant_id, fus, now)
        except Exception:  # noqa: BLE001 - one tenant's bad data must not stop the others
            logger.exception("lead_reply_followups: tenant %s failed", tenant_id)
    return sent


def _candidates(db, tenant_id: str, segments: list[str], since: datetime, clock: str = "last_reply") -> list[dict]:
    """Leads whose round may have started since `since`: they wrote since then, or (form sources) came in
    since then and never wrote, or (our_last / both) we messaged them since then."""
    since_iso = _iso(since)
    wrote = paged(lambda: db.table("leads").select(_LEAD_COLUMNS).eq("tenant_id", tenant_id)
                  .in_("segment", segments).gte("last_inbound_at", since_iso))
    forms = paged(lambda: db.table("leads").select(_LEAD_COLUMNS).eq("tenant_id", tenant_id)
                  .in_("segment", segments).is_("last_inbound_at", "null")
                  .in_("source", _FORM_LEAD_SOURCES).gte("created_at", since_iso))
    out = {str(lead["id"]): lead for lead in wrote + forms}
    if clock in ("our_last", "both"):
        ids = [i for i in fc.leads_messaged_since(db, tenant_id, since) if i not in out]
        for i in range(0, len(ids), 200):
            for lead in (db.table("leads").select(_LEAD_COLUMNS).eq("tenant_id", tenant_id)
                         .in_("segment", segments).in_("id", ids[i:i + 200]).execute().data or []):
                out[str(lead["id"])] = lead
    return list(out.values())


async def _run_tenant(db, tenant_id: str, fus: list[dict], now: datetime) -> int:
    # A wait nobody resolved (the lead left the follow-up's filters, another follow-up took her...) is
    # dropped after the longest a step may be held.
    fc.close_waiting(db, TABLE, [str(f["id"]) for f in fus], "expired", now, now - SLACK - timedelta(days=1))
    settings = read_settings(tenant_id)
    hours = get_message_hours(db, tenant_id)   # read once per tenant per run
    if not may_send_now(hours, now):
        return 0
    from app.services.campaign_followups import campaign_holds
    from app.services.reengagement_service import _group_member_ids

    # A campaign follow-up wins: skip the leads it holds, and once it lets go, the messages she wrote
    # during it (only a newer message starts a Lead Reply round).
    holds = campaign_holds(db, tenant_id, now, hours)

    claimed: dict[str, str] = {}   # lead id -> the newest follow-up that fits her (its name)
    lost: list[tuple[dict, dict, datetime, str]] = []   # (fu, lead, round start, who has her)
    replied: list[tuple[dict, dict, datetime]] = []   # our_last rounds the lead dropped by writing
    work: list[tuple[dict, list[tuple[dict, datetime, str]]]] = []
    group_cache: dict = {}
    for fu in fus:  # newest first
        steps = fu.get("steps") or []
        segments = [s for s in (fu.get("target_segments") or []) if s in SEGMENTS]
        enabled_at = _ts(fu.get("enabled_at"))
        if not steps or not segments or not enabled_at:
            continue
        # Each step can be held up to about a day (daily limit, message hours), so allow a day per step.
        since = max(enabled_at, now - timedelta(minutes=offsets(steps)[-1]) - SLACK - (timedelta(days=1) + hours_gap(hours)) * len(steps))
        clock = fu.get("clock") or "last_reply"
        leads = _candidates(db, tenant_id, segments, since, clock)
        if not leads:
            continue
        ids = [str(lead["id"]) for lead in leads]
        t_outs = fc.our_last_message_at(db, tenant_id, ids, since) if clock != "last_reply" else {}
        forms = fc.lead_form_ids(db, tenant_id, ids) if fu.get("target_form_ids") else {}
        members = None
        if fu.get("target_group_id"):
            members = _group_member_ids(db, tenant_id, fu["target_group_id"], group_cache)
            if not members:
                continue
        platforms = lead_sources.ad_platforms(db, [l.get("ad_campaign_id") for l in leads])
        wanted = set(fu.get("target_sources") or [])
        mine = []
        for lead in leads:
            lid = str(lead["id"])
            key = lead_sources.source_key(lead, platforms)
            if wanted and key not in wanted:
                continue
            if members is not None and lid not in members:
                continue
            if not fc.form_matches(fu, key, forms.get(lid, set())):
                continue
            cycle = cycle_start(lead, key, clock, t_outs.get(lid))
            if clock == "our_last" and cycle is None and t_outs.get(lid):
                replied.append((fu, lead, t_outs[lid]))   # wrote after our last message
            if not cycle or cycle < enabled_at:
                continue
            if lid in holds and (holds[lid] is None or cycle <= holds[lid]):
                if holds[lid] is None:
                    lost.append((fu, lead, cycle, "A campaign follow-up"))
                continue
            if lid in claimed:
                lost.append((fu, lead, cycle, claimed[lid]))
                continue
            claimed[lid] = fu.get("name") or "Another follow-up"
            mine.append((lead, cycle, key))
        if mine:
            work.append((fu, mine))

    for fu, lead, t_out in replied:
        _drop_replied(db, fu, lead, t_out, now)
    _mark_taken(db, tenant_id, lost, now)

    sent = 0
    for fu, mine in work:
        steps = fu["steps"]
        offs = offsets(steps)
        _supersede(db, TABLE, fu["id"], {str(lead["id"]): cycle for lead, cycle, _ in mine}, now)
        handled = _handled_this_cycle(db, fu["id"], mine)
        for lead, cycle, key in mine:
            k, due = next_step(steps, cycle, handled.get(str(lead["id"]), []))
            if k is None or now < due:
                continue
            if now > allowed_from(hours, due) + SLACK:   # held over 2 days past its first allowed time: dropped, and so is the rest of the round
                _log(db, {**_row_key(tenant_id, fu["id"], lead["id"], cycle, k), "status": "skipped",
                          "reason_code": "expired", "reason": fc.reason_words("expired"),
                          "what": step_label(steps[k]), "day_step": offs[k] >= WINDOW_MINUTES,
                          "created_at": _iso(now)})
                continue
            if await _send_step(db, tenant_id, fu, k, offs[k], lead, cycle, key, settings, now):
                sent += 1
    return sent


def next_step(steps: list[dict], cycle: datetime, rows: list[dict]) -> tuple[int | None, datetime | None]:
    """(index of the next step, when it is due) for one round, from its History rows. Waiting rows don't
    count as handled; a step skipped for a reason in ROUND_ENDERS ends the round."""
    done = [r for r in rows if r.get("status") != "waiting"]
    if any(r.get("reason_code") in fc.ROUND_ENDERS for r in done):
        return None, None
    k = (max(int(r["step_index"]) for r in done) + 1) if done else 0
    if k >= len(steps):
        return None, None
    prev = cycle if k == 0 else (_ts(max(done, key=lambda r: int(r["step_index"])).get("created_at")) or cycle)
    return k, prev + timedelta(minutes=int(steps[k].get("delay_minutes") or 0))


def _mark_taken(db, tenant_id: str, lost: list[tuple[dict, dict, datetime, str]], now: datetime,
                table: str = TABLE) -> None:
    """A due step of a lead that another follow-up has: Skipped / taken, once (it ends that round)."""
    by_fu: dict[str, tuple[dict, list]] = {}
    for fu, lead, cycle, name in lost:
        by_fu.setdefault(str(fu["id"]), (fu, []))[1].append((lead, cycle, name))
    for fu, items in by_fu.values():
        handled = _handled_this_cycle(db, fu["id"], [(lead, cycle, None) for lead, cycle, _ in items], table)
        for lead, cycle, name in items:
            k, due = next_step(fu["steps"], cycle, handled.get(str(lead["id"]), []))
            if k is None or now < due:
                continue
            _log(db, {**_row_key(tenant_id, fu["id"], lead["id"], cycle, k), "status": "skipped",
                      "reason_code": "taken", "reason": fc.reason_words("taken", name=name),
                      "what": step_label(fu["steps"][k]),
                      "day_step": offsets(fu["steps"])[k] >= WINDOW_MINUTES, "created_at": _iso(now)}, table)


def _row_key(tenant_id: str, followup_id, lead_id, cycle: datetime, k: int) -> dict:
    return {"tenant_id": tenant_id, "followup_id": followup_id, "lead_id": str(lead_id),
            "cycle_at": _iso(cycle), "step_index": k}


def _supersede(db, table: str, followup_id, current: dict[str, datetime], now: datetime) -> None:
    """A Waiting row from an older round of these leads: a newer message started the follow-up over."""
    ids = list(current)
    for i in range(0, len(ids), 200):
        for r in (db.table(table).select("id, lead_id, cycle_at").eq("followup_id", followup_id)
                  .eq("status", "waiting").in_("lead_id", ids[i:i + 200]).execute().data or []):
            if _ts(r.get("cycle_at")) != current.get(str(r["lead_id"])):
                patch = {"status": "skipped", "reason_code": "superseded",
                         "reason": fc.reason_words("superseded"), "updated_at": _iso(now)}
                db.table(table).update(patch).eq("id", r["id"]).execute()


def _drop_replied(db, fu: dict, lead: dict, t_out: datetime, now: datetime, table: str = TABLE) -> None:
    """An our_last round the lead left by writing: its next step shows Skipped, once."""
    rows = [r for r in (db.table(table).select("step_index, cycle_at, status, reason_code, created_at")
                        .eq("followup_id", fu["id"]).eq("lead_id", str(lead["id"])).execute().data or [])
            if _ts(r.get("cycle_at")) == t_out]
    if not rows or any(r.get("reason_code") == "replied" for r in rows):
        return
    k, _ = next_step(fu.get("steps") or [], t_out, rows)
    if k is None:
        return
    _log(db, {**_row_key(str(fu["tenant_id"]), fu["id"], lead["id"], t_out, k), "status": "skipped",
              "reason_code": "replied", "reason": fc.reason_words("replied"),
              "what": step_label(fu["steps"][k]), "day_step": False, "created_at": _iso(now)}, table)


def _handled_this_cycle(db, followup_id: str, mine: list, table: str = TABLE) -> dict[str, list[dict]]:
    """lead id -> this follow-up's rows for the lead's current cycle."""
    cycles = {str(lead["id"]): cycle for lead, cycle, _ in mine}
    earliest = min(cycles.values())
    out: dict[str, list[dict]] = {}
    ids = list(cycles)
    for i in range(0, len(ids), 200):
        batch = ids[i:i + 200]
        rows = paged(lambda: db.table(table)
                     .select("lead_id, step_index, cycle_at, created_at, status, reason_code")
                     .eq("followup_id", followup_id).in_("lead_id", batch).gte("cycle_at", _iso(earliest)))
        for r in rows:
            lid = str(r["lead_id"])
            if _ts(r.get("cycle_at")) == cycles.get(lid):
                out.setdefault(lid, []).append(r)
    return out


def _ist_day_start(now: datetime) -> datetime:
    ist = now + IST
    return ist.replace(hour=0, minute=0, second=0, microsecond=0) - IST


def sent_today(db, tenant_id: str, lead_id: str, now: datetime) -> list[dict]:
    """Messages this lead got since the IST day start from Lead Reply and campaign follow-ups."""
    out: list[dict] = []
    for table in ("lead_reply_followup_sends", "campaign_followup_sends"):
        out += (db.table(table).select("id, day_step")
                .eq("tenant_id", tenant_id).eq("lead_id", lead_id).in_("status", list(SENT_STATUSES))
                .gte("created_at", _iso(_ist_day_start(now))).execute().data or [])
    return out


def _team_has_it(db, lead: dict) -> str | None:
    """"team" when the team has taken over the chat, "intake" while a booking / payment is in progress."""
    if lead.get("ai_enabled") is False or lead.get("needs_human_attention"):
        return "team"
    lid = str(lead["id"])
    if (db.table("chat_handovers").select("id").eq("lead_id", lid).eq("status", "pending")
            .limit(1).execute().data):
        return "team"
    if (db.table("intake_sessions").select("id").eq("lead_id", lid)
            .in_("status", list(_ACTIVE_INTAKE)).limit(1).execute().data):
        return "intake"
    return None


# Steps that went out but whose History row could not be written: never sent twice by this process.
_UNLOGGED: set[tuple[str, str, str, str, int]] = set()


def _already_logged(db, followup_id: str, lead_id: str, cycle: datetime, step_index: int,
                    table: str = "lead_reply_followup_sends") -> bool:
    if (table, str(followup_id), str(lead_id), _iso(cycle), step_index) in _UNLOGGED:
        return True
    rows = (db.table(table).select("cycle_at, status").eq("followup_id", followup_id)
            .eq("lead_id", lead_id).eq("step_index", step_index).gte("cycle_at", _iso(cycle))
            .execute().data or [])
    return any(_ts(r.get("cycle_at")) == cycle and r.get("status") != "waiting" for r in rows)


def _window_open(lead: dict, now: datetime) -> bool:
    if (lead.get("source") or "") in _NO_WINDOW_CHANNELS:
        return True
    last = _ts(lead.get("last_inbound_at"))
    return bool(last) and now - last <= timedelta(minutes=WINDOW_MINUTES)


def wait_reason(db, tenant_id: str, lead: dict, key: str, day_step: bool,
                settings: dict, now: datetime) -> str | None:
    """Why this lead's due step has to wait right now (a reason_code), or None. Tried again next run."""
    block = lead_blocks_automated_outbound(lead)
    if block:
        return fc.BLOCK_CODES.get(block, "blocked")
    if not ai_replies_allowed(tenant_id, "whatsapp", lead.get("source"), key == "meta_ads"):
        return "ai_off"
    team = _team_has_it(db, lead)
    if team:
        return team
    today = sent_today(db, tenant_id, str(lead["id"]), now)
    if len(today) >= settings["daily_cap"]:
        return "daily_cap"
    if day_step and any(r.get("day_step") for r in today):
        return "day_step"
    # The limit above counts only follow-ups; this one counts every automatic message. The stricter one wins.
    if daily_limit.reached(db, tenant_id, str(lead["id"]), now):
        return "day_total"
    return None


async def _send_step(db, tenant_id: str, fu: dict, k: int, offset_minutes: int, lead: dict,
                     cycle: datetime, key: str, settings: dict, now: datetime, table: str = TABLE,
                     stop_from: datetime | None = None) -> bool:
    """One due step to one lead: stopped (Skipped row), held (Waiting row) or sent. True when it went.
    Shared with campaign_followups (table="campaign_followup_sends", stop_from = when the broadcast reached
    her). A purchase / Lost counts from `stop_from`, else from the earlier of the round start and her last
    message, so our own "you're booked" message after a booking never makes it look old."""
    lead_id = str(lead["id"])
    if (table, str(fu["id"]), lead_id, _iso(cycle), k) in _UNLOGGED:
        return False   # went out earlier in this process; its History row could not be written
    day_step = offset_minutes >= WINDOW_MINUTES
    step = fu["steps"][k]
    key_row = _row_key(tenant_id, fu["id"], lead_id, cycle, k)
    base = {"day_step": day_step, "what": step_label(step)}
    t_in = _ts(lead.get("last_inbound_at"))
    stop = fc.stop_reason(fu, lead, stop_from or (min(cycle, t_in) if t_in else cycle), day_step)
    if stop:
        _log(db, {**key_row, **base, "status": "skipped", "reason_code": stop,
                  "reason": fc.reason_words(stop), "created_at": _iso(now)}, table)
        return False
    code = wait_reason(db, tenant_id, lead, key, day_step, settings, now)
    if code:
        fc.record_wait(db, table, key_row, code, now, base)
        return False
    if _already_logged(db, fu["id"], lead_id, cycle, k, table=table):
        return False
    status, reason, what, sid = await deliver_step(db, tenant_id, lead, step, _window_open(lead, now))
    if status is None:   # no number free / template under review: wait, tried again later
        fc.record_wait(db, table, key_row, reason or "no_sender", now, base)
        return False
    row = {**key_row, **base, "status": status, "reason": reason, "what": what, "created_at": _iso(now)}
    if table != TABLE:
        row["meta_message_id"] = sid
    _log(db, row, table)
    return status in SENT_STATUSES


async def deliver_step(db, tenant_id: str, lead: dict, step: dict, window_open: bool,
                       reply_source: str = "reengagement", values: dict | None = None):
    """(status, reason, what, meta_message_id) for the row, or (None, ..) when it must simply wait.
    Shared with journeys (journey_runs.py), which pass reply_source="journey" for their chat rows."""
    from app.services import reengagement_service as reng
    from app.services.send_reasons import REASON_TEXT, plain_reason

    kind = step.get("message_type")
    fallback = (step.get("fallback_template_name") or "").strip()

    async def _template(name: str, variables, status: str):
        try:
            sid = await reng.send_followup_template(db, tenant_id, lead, template_name=name,
                                                    template_variables=variables, reply_source=reply_source,
                                                    values=values)
        except reng.NoSenderAvailable as e:
            return None, getattr(e, "reason", "no_sender"), None, None
        except Exception as e:  # noqa: BLE001
            logger.error("Lead Reply follow-up template %s failed for lead %s: %s", name, lead.get("id"), e)
            return "failed", reng._failure_reason(e)[:300], name, None
        return status, None, name, sid

    if kind == "template":
        return await _template(step.get("template_name") or "", step.get("template_variables"), "sent")
    if not window_open:
        if fallback:
            return await _template(fallback, step.get("fallback_template_variables"), "sent_fallback")
        return "skipped_window", REASON_TEXT["skipped_window"], step_label(step), None

    from app.services.ai_reply import generate_silence_nudge, get_last_send_error, send_whatsapp

    if kind == "ai":
        from app.services.entitlements import check_quota, meter
        if not check_quota(db, tenant_id, "ai_reply"):
            if fallback:
                return await _template(fallback, step.get("fallback_template_variables"), "sent_fallback")
            return "failed", "Your plan's AI replies are used up", "AI message", None
        text = await generate_silence_nudge(str(lead["id"]), db=db, include_open_hours=True)
    else:
        text = (step.get("message_content") or "").strip()
    sid = await send_whatsapp(address(lead), text, tenant_id=tenant_id)
    if not sid:
        return "failed", plain_reason(get_last_send_error() or "channel send returned no id")[:300], step_label(step), None
    try:
        db.table("messages").insert({
            "lead_id": str(lead["id"]), "tenant_id": tenant_id, "direction": "outbound", "channel": "whatsapp",
            "content": text, "is_ai_generated": True, "meta_message_id": sid, "reply_source": reply_source,
        }).execute()
    except Exception as e:  # noqa: BLE001 - the text already went out: it still counts as sent
        logger.error("Lead Reply follow-up: chat row not stored for lead %s: %s", lead.get("id"), e)
    if kind == "ai":
        meter(db, tenant_id, "ai_reply")
    return "sent", None, step_label(step), sid


_KEY = ("tenant_id", "followup_id", "lead_id", "cycle_at", "step_index")


def _log(db, row: dict, table: str = TABLE) -> None:
    """Write a step's final History row (a Waiting row becomes it in place). It is what stops a step going
    twice, so try twice, and if it still fails remember the step in this process."""
    key = {k: row[k] for k in _KEY}
    rest = {k: v for k, v in row.items() if k not in _KEY}
    for attempt in range(2):
        try:
            fc.resolve_row(db, table, key, rest)
            return
        except Exception as e:  # noqa: BLE001
            if attempt:
                logger.error("lead_reply_followups: history row not written (%s)", e)
    _UNLOGGED.add((table, str(row["followup_id"]), str(row["lead_id"]), row["cycle_at"], int(row["step_index"])))
