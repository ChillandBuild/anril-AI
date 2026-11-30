"""Lead Reply follow-ups: named ladders of 1-5 steps for leads who go quiet after messaging.

Design: docs/superpowers/specs/2026-11-30-lead-reply-followups-design.md (migration 355).

How a ladder runs. A "cycle" starts at the lead's last message (leads.last_inbound_at); a lead from a
form source who never wrote starts at created_at. Step 1 is due its wait after that, each next step its
wait after the step before was handled. When the lead writes again, last_inbound_at moves, the old
cycle's rows no longer match and the ladder starts over from step 1. One row per handled step per
cycle in lead_reply_followup_sends (sent / sent_fallback / failed / skipped_window).

Anything that only has to wait (quiet hours, daily limit, team has taken over, AI replies off, no
number free...) writes no row: the step is simply tried again on a later run.

Runs inside the every-minute reengagement-rules job (reengagement_service.process_due_reengagements).
"""
import logging
from datetime import datetime, time, timedelta, timezone

from app.config_dynamic import get_setting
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

QUIET_ENABLED_KEY = "lead_reply_quiet_enabled"
QUIET_START_KEY = "lead_reply_quiet_start"
QUIET_END_KEY = "lead_reply_quiet_end"
DAILY_CAP_KEY = "lead_reply_daily_cap"
DEFAULT_QUIET_START = "21:00"
DEFAULT_QUIET_END = "09:00"

# Same set the silence nudge uses: every non-terminal intake_sessions status (migration 176).
_ACTIVE_INTAKE = ("offer_pending", "awaiting_package_choice", "collecting", "awaiting_confirmation",
                  "awaiting_payment", "paid")
_LEAD_COLUMNS = (
    "id, name, phone, source, segment, ad_campaign_id, last_inbound_at, created_at, "
    "last_inbound_phone_number_id, whatsapp_undeliverable, opted_out, blocked_at, converted_at, "
    "booked_at, lost_at, ai_enabled, needs_human_attention"
)
# leads.source values of the form sources (lead_sources.FORM_SOURCE_KEYS).
_FORM_LEAD_SOURCES = ["meta_form", "justdial", "indiamart", "website", "api", "store"]
_NO_WINDOW_CHANNELS = ("telegram", "instagram", "facebook")   # as reengagement_service: no 24h window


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

def _clock(raw: str | None, fallback: str) -> str:
    try:
        hh, mm = (raw or "").strip().split(":")
        return f"{time(int(hh), int(mm)):%H:%M}"
    except (ValueError, AttributeError):
        return fallback


def read_settings(tenant_id: str) -> dict:
    try:
        cap = int((get_setting(DAILY_CAP_KEY, tenant_id=tenant_id) or "").strip())
    except ValueError:
        cap = DEFAULT_CAP
    return {
        "quiet_enabled": (get_setting(QUIET_ENABLED_KEY, fallback="true", tenant_id=tenant_id) or "true") != "false",
        "quiet_start": _clock(get_setting(QUIET_START_KEY, tenant_id=tenant_id), DEFAULT_QUIET_START),
        "quiet_end": _clock(get_setting(QUIET_END_KEY, tenant_id=tenant_id), DEFAULT_QUIET_END),
        "daily_cap": cap if 1 <= cap <= MAX_CAP else DEFAULT_CAP,
    }


def in_quiet_hours(settings: dict, now: datetime) -> bool:
    if not settings.get("quiet_enabled"):
        return False
    start = time.fromisoformat(settings["quiet_start"])
    end = time.fromisoformat(settings["quiet_end"])
    if start == end:
        return False
    t = (now + IST).time()
    return start <= t < end if start < end else (t >= start or t < end)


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


def cycle_start(lead: dict, key: str) -> datetime | None:
    last = _ts(lead.get("last_inbound_at"))
    if last:
        return last
    if key in lead_sources.FORM_SOURCE_KEYS:
        return _ts(lead.get("created_at"))
    return None


def _stopped(fu: dict, lead: dict) -> bool:
    if fu.get("stop_on_booked") and (lead.get("booked_at") or lead.get("converted_at")):
        return True
    return bool(fu.get("stop_on_lost") and lead.get("lost_at"))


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


def _candidates(db, tenant_id: str, segments: list[str], since: datetime) -> list[dict]:
    """Leads whose cycle may have started since `since`: they wrote since then, or (form sources)
    came in since then and never wrote."""
    since_iso = _iso(since)
    wrote = paged(lambda: db.table("leads").select(_LEAD_COLUMNS).eq("tenant_id", tenant_id)
                  .in_("segment", segments).gte("last_inbound_at", since_iso))
    forms = paged(lambda: db.table("leads").select(_LEAD_COLUMNS).eq("tenant_id", tenant_id)
                  .in_("segment", segments).is_("last_inbound_at", "null")
                  .in_("source", _FORM_LEAD_SOURCES).gte("created_at", since_iso))
    return wrote + forms


async def _run_tenant(db, tenant_id: str, fus: list[dict], now: datetime) -> int:
    settings = read_settings(tenant_id)
    if in_quiet_hours(settings, now):
        return 0
    from app.services.campaign_followups import campaign_holds
    from app.services.reengagement_service import _group_member_ids

    # A campaign follow-up wins: skip the leads it holds, and once it lets go, the messages she wrote
    # during it (only a newer message starts a Lead Reply round).
    holds = campaign_holds(db, tenant_id, now)

    claimed: set[str] = set()   # a lead belongs to the newest follow-up that fits it
    work: list[tuple[dict, list[tuple[dict, datetime, str]]]] = []
    group_cache: dict = {}
    for fu in fus:  # newest first
        steps = fu.get("steps") or []
        segments = [s for s in (fu.get("target_segments") or []) if s in SEGMENTS]
        enabled_at = _ts(fu.get("enabled_at"))
        if not steps or not segments or not enabled_at:
            continue
        # Each step can be held up to about a day (daily limit, quiet hours), so allow a day per step.
        since = max(enabled_at, now - timedelta(minutes=offsets(steps)[-1]) - SLACK - timedelta(days=len(steps)))
        leads = _candidates(db, tenant_id, segments, since)
        if not leads:
            continue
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
            if lid in claimed:
                continue
            key = lead_sources.source_key(lead, platforms)
            if wanted and key not in wanted:
                continue
            if members is not None and lid not in members:
                continue
            cycle = cycle_start(lead, key)
            if not cycle or cycle < enabled_at:
                continue
            if lid in holds and (holds[lid] is None or cycle <= holds[lid]):
                continue
            claimed.add(lid)
            mine.append((lead, cycle, key))
        if mine:
            work.append((fu, mine))

    sent = 0
    for fu, mine in work:
        steps = fu["steps"]
        offs = offsets(steps)
        handled = _handled_this_cycle(db, fu["id"], mine)
        for lead, cycle, key in mine:
            done = handled.get(str(lead["id"]), [])
            k = (max(r["step_index"] for r in done) + 1) if done else 0
            if k >= len(steps):
                continue
            prev = cycle if k == 0 else (_ts(max(done, key=lambda r: r["step_index"]).get("created_at")) or cycle)
            if now < prev + timedelta(minutes=int(steps[k].get("delay_minutes") or 0)):
                continue
            if await _send_step(db, tenant_id, fu, k, offs[k], lead, cycle, key, settings, now):
                sent += 1
    return sent


def _handled_this_cycle(db, followup_id: str, mine: list) -> dict[str, list[dict]]:
    """lead id -> this follow-up's rows for the lead's current cycle."""
    cycles = {str(lead["id"]): cycle for lead, cycle, _ in mine}
    earliest = min(cycles.values())
    out: dict[str, list[dict]] = {}
    ids = list(cycles)
    for i in range(0, len(ids), 200):
        batch = ids[i:i + 200]
        rows = paged(lambda: db.table("lead_reply_followup_sends")
                     .select("lead_id, step_index, cycle_at, created_at")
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


def _team_has_it(db, lead: dict) -> bool:
    """The team has taken over the chat, or a booking / payment is in progress."""
    if lead.get("ai_enabled") is False or lead.get("needs_human_attention"):
        return True
    lid = str(lead["id"])
    if (db.table("chat_handovers").select("id").eq("lead_id", lid).eq("status", "pending")
            .limit(1).execute().data):
        return True
    return bool(db.table("intake_sessions").select("id").eq("lead_id", lid)
                .in_("status", list(_ACTIVE_INTAKE)).limit(1).execute().data)


# Steps that went out but whose History row could not be written: never sent twice by this process.
_UNLOGGED: set[tuple[str, str, str, str, int]] = set()


def _already_logged(db, followup_id: str, lead_id: str, cycle: datetime, step_index: int,
                    table: str = "lead_reply_followup_sends") -> bool:
    if (table, str(followup_id), str(lead_id), _iso(cycle), step_index) in _UNLOGGED:
        return True
    rows = (db.table(table).select("cycle_at").eq("followup_id", followup_id)
            .eq("lead_id", lead_id).eq("step_index", step_index).gte("cycle_at", _iso(cycle))
            .execute().data or [])
    return any(_ts(r.get("cycle_at")) == cycle for r in rows)


def _window_open(lead: dict, now: datetime) -> bool:
    if (lead.get("source") or "") in _NO_WINDOW_CHANNELS:
        return True
    last = _ts(lead.get("last_inbound_at"))
    return bool(last) and now - last <= timedelta(minutes=WINDOW_MINUTES)


def must_wait(db, tenant_id: str, fu: dict, lead: dict, key: str, day_step: bool,
              settings: dict, now: datetime) -> bool:
    """True when this lead must not get a follow-up right now (nothing is logged)."""
    lead_id = str(lead["id"])
    if lead_blocks_automated_outbound(lead):
        return True
    if not ai_replies_allowed(tenant_id, "whatsapp", lead.get("source"), key == "meta_ads"):
        return True
    if _stopped(fu, lead) or (day_step and lead.get("converted_at")):
        return True
    if _team_has_it(db, lead):
        return True
    today = sent_today(db, tenant_id, lead_id, now)
    return len(today) >= settings["daily_cap"] or (day_step and any(r.get("day_step") for r in today))


async def _send_step(db, tenant_id: str, fu: dict, k: int, offset_minutes: int, lead: dict,
                     cycle: datetime, key: str, settings: dict, now: datetime) -> bool:
    """Gates, then one step to one lead. True when a message went out."""
    lead_id = str(lead["id"])
    day_step = offset_minutes >= WINDOW_MINUTES
    if must_wait(db, tenant_id, fu, lead, key, day_step, settings, now):
        return False
    if _already_logged(db, fu["id"], lead_id, cycle, k):
        return False

    step = fu["steps"][k]
    row = {"tenant_id": tenant_id, "followup_id": fu["id"], "lead_id": lead_id, "step_index": k,
           "cycle_at": _iso(cycle), "day_step": day_step}
    status, reason, what, _ = await _deliver(db, tenant_id, lead, step, _window_open(lead, now))
    if status is None:
        return False  # nothing could go right now (no number free, template under review): no row
    _log(db, {**row, "status": status, "reason": reason, "what": what, "created_at": _iso(now)})
    return status in SENT_STATUSES


async def _deliver(db, tenant_id: str, lead: dict, step: dict, window_open: bool):
    """(status, reason, what, meta_message_id) for the row, or (None, ..) when it must simply wait."""
    from app.services import reengagement_service as reng
    from app.services.send_reasons import REASON_TEXT, plain_reason

    kind = step.get("message_type")
    fallback = (step.get("fallback_template_name") or "").strip()

    async def _template(name: str, variables, status: str):
        try:
            sid = await reng.send_followup_template(db, tenant_id, lead, template_name=name,
                                                    template_variables=variables)
        except reng.NoSenderAvailable:
            return None, None, None, None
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
    sid = await send_whatsapp(lead["phone"], text, tenant_id=tenant_id)
    if not sid:
        return "failed", plain_reason(get_last_send_error() or "channel send returned no id")[:300], step_label(step), None
    try:
        db.table("messages").insert({
            "lead_id": str(lead["id"]), "tenant_id": tenant_id, "direction": "outbound", "channel": "whatsapp",
            "content": text, "is_ai_generated": True, "meta_message_id": sid, "reply_source": "reengagement",
        }).execute()
    except Exception as e:  # noqa: BLE001 - the text already went out: it still counts as sent
        logger.error("Lead Reply follow-up: chat row not stored for lead %s: %s", lead.get("id"), e)
    if kind == "ai":
        meter(db, tenant_id, "ai_reply")
    return "sent", None, step_label(step), sid


def _log(db, row: dict, table: str = "lead_reply_followup_sends") -> None:
    """Write the History row. It is what stops a step going twice, so try twice, and if it still
    fails remember the step in this process (a duplicate key means another run already wrote it)."""
    for attempt in range(2):
        try:
            db.table(table).insert(row).execute()
            return
        except Exception as e:  # noqa: BLE001
            if "23505" in str(e) or "duplicate" in str(e).lower():
                return
            if attempt:
                logger.error("lead_reply_followups: history row not written (%s)", e)
    _UNLOGGED.add((table, str(row["followup_id"]), str(row["lead_id"]), row["cycle_at"], int(row["step_index"])))
