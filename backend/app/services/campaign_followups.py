"""Campaign follow-ups: named ladders of 1-5 steps after one broadcast.

Design: docs/superpowers/specs/2026-12-01-campaign-followups-design.md (migration 358).

Who: the people the broadcast went to (broadcast_recipients, send_status 'sent'), then the follow-up's lead
types, sources, group and Booked/Lost skips. A lead in several campaign follow-ups belongs to the newest
one that has a live round for her, so a new follow-up never takes a lead away from an older one mid-ladder.

Rounds. clock 'broadcast': one round, starting when the broadcast reached her; replies don't change it.
clock 'last_reply': the round starts at the later of the broadcast and her last message, so each new message
starts the ladder over; with after_done 'hand_back' only until one round has run to its last step.
Step 1 is due its wait after the round start, each next step its wait after the step before was handled.
A round only counts when its step 1 fell due no earlier than 2 days (SLACK) before the follow-up was
switched on (enabled_at), so picking an old broadcast or switching an old follow-up back on blasts nobody.

A campaign follow-up wins over Lead Reply follow-ups: campaign_holds() tells the Lead Reply engine which
leads are held right now and, for a finished round, when it let go (Lead Reply then only answers newer
messages). Every gate, the sender and the History logger are the Lead Reply engine's (lead_reply_followups).
Runs inside the every-minute reengagement-rules job, before the Lead Reply engine.
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.services import lead_reply_followups as lr
from app.services import lead_sources
from app.services.reports_common import paged

logger = logging.getLogger(__name__)

CLOCKS = ("broadcast", "last_reply")
AFTER_DONE = ("hand_back", "restart")
TABLE = "campaign_followup_sends"
_BATCH = 200
_HOLDS_FRESH = timedelta(seconds=90)   # the job runs campaign follow-ups right before Lead Reply

# tenant_id -> (computed at, holds) from this process's last campaign run
_HOLDS: dict[str, tuple[datetime, dict[str, datetime | None]]] = {}


@dataclass(frozen=True)
class Round:
    cycle_at: datetime
    next_index: int | None       # None = every step handled
    due_at: datetime | None      # when next_index is due
    live: bool                   # counts, not finished, not expired
    ended_at: datetime | None    # finished: last row's time; expired: due_at + SLACK; else None
    last_at: datetime | None = None   # when the campaign last acted in this round (round start if never)


# ── pure planning ────────────────────────────────────────────────────────────────────────────────

def round_start(clock: str, sent_at: datetime, last_inbound_at: datetime | None) -> datetime:
    if clock == "last_reply" and last_inbound_at and last_inbound_at > sent_at:
        return last_inbound_at
    return sent_at


def _index(row: dict) -> int:
    return int(row.get("step_index") or 0)


def plan_round(fu: dict, sent_at: datetime, last_inbound_at: datetime | None,
               rows: list[dict], now: datetime) -> Round | None:
    """Where this lead's current round of this follow-up stands, or None when it doesn't count.
    `rows`: this follow-up's History rows for the lead, every round
    ({step_index, cycle_at, created_at, status})."""
    steps = fu.get("steps") or []
    enabled_at = lr._ts(fu.get("enabled_at"))
    if not steps or not enabled_at:
        return None
    clock = fu.get("clock")
    cycle = round_start(clock, sent_at, last_inbound_at)
    last = len(steps) - 1
    mine = [r for r in rows if lr._ts(r.get("cycle_at")) == cycle]
    if clock == "last_reply" and (fu.get("after_done") or "hand_back") == "hand_back":
        # Her one round is used up once an earlier round of THIS broadcast ran to its last step and
        # something in it actually went out. A round that only skipped (she hadn't replied, no backup)
        # doesn't count, so her later reply still gets the ladder.
        ended = {c for r in rows if _index(r) >= last and (c := lr._ts(r.get("cycle_at")))
                 and c != cycle and c >= sent_at}
        if any(lr._ts(r.get("cycle_at")) in ended and r.get("status") in lr.SENT_STATUSES for r in rows):
            return None  # her later messages are Lead Reply's
    first_due = cycle + timedelta(minutes=int(steps[0].get("delay_minutes") or 0))
    if first_due < enabled_at - lr.SLACK:
        return None
    if mine:
        top = max(mine, key=_index)
        k = _index(top) + 1
        prev = lr._ts(top.get("created_at")) or cycle
    else:
        k, prev = 0, cycle
    if k > last:
        return Round(cycle, None, None, False, prev, prev)
    due = prev + timedelta(minutes=int(steps[k].get("delay_minutes") or 0))
    if now > due + lr.SLACK:
        return Round(cycle, k, due, False, due + lr.SLACK, prev)   # held until the very end of its slack
    return Round(cycle, k, due, True, None, prev)


def horizon(steps: list[dict]) -> timedelta:
    """How long after its start a round can still matter: every wait, plus the slack each step may use."""
    return timedelta(minutes=lr.offsets(steps)[-1]) + lr.SLACK * (len(steps) + 1)


# ── reading ──────────────────────────────────────────────────────────────────────────────────────

def _recipients(db, tenant_id: str, broadcast_id: str) -> dict[str, datetime]:
    """lead_id -> when the broadcast first reached her (send_status 'sent'), paged past 1000 rows."""
    rows = paged(lambda: db.table("broadcast_recipients").select("lead_id, created_at")
                 .eq("tenant_id", tenant_id).eq("broadcast_id", broadcast_id).eq("send_status", "sent"))
    out: dict[str, datetime] = {}
    for r in rows:
        lid, at = r.get("lead_id"), lr._ts(r.get("created_at"))
        if lid and at and (str(lid) not in out or at < out[str(lid)]):
            out[str(lid)] = at
    return out


def _broadcast_times(db, tenant_id: str, ids: list[str]) -> dict[str, datetime]:
    """broadcast id -> when it went out (executed_at, else fire_at)."""
    if not ids:
        return {}
    rows = (db.table("scheduled_broadcasts").select("id, fire_at, executed_at").eq("tenant_id", tenant_id)
            .in_("id", ids).execute().data or [])
    out = {}
    for r in rows:
        at = lr._ts(r.get("executed_at")) or lr._ts(r.get("fire_at"))
        if at:
            out[str(r["id"])] = at
    return out


def _leads(db, tenant_id: str, ids: list[str], wrote_since: datetime | None = None) -> dict[str, dict]:
    """These leads; with `wrote_since`, only the ones who wrote since then."""
    out: dict[str, dict] = {}
    for i in range(0, len(ids), _BATCH):
        batch = ids[i:i + _BATCH]
        q = db.table("leads").select(lr._LEAD_COLUMNS).eq("tenant_id", tenant_id).in_("id", batch)
        if wrote_since:
            q = q.gte("last_inbound_at", lr._iso(wrote_since))
        for lead in (q.execute().data or []):
            out[str(lead["id"])] = lead
    return out


def _history(db, followup_id: str, ids: list[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for i in range(0, len(ids), _BATCH):
        batch = ids[i:i + _BATCH]
        for r in paged(lambda: db.table(TABLE).select("lead_id, step_index, cycle_at, created_at, status")
                       .eq("followup_id", followup_id).in_("lead_id", batch)):
            out.setdefault(str(r["lead_id"]), []).append(r)
    return out


# ── who belongs where ────────────────────────────────────────────────────────────────────────────

def _survey(db, tenant_id: str, fus: list[dict], now: datetime):
    """(claims, holds). claims: [(fu, lead, Round, source key)] for live rounds, each lead once, newest
    follow-up first. holds: lead_id -> None (held now) or when her last round let go."""
    from app.services.reengagement_service import _group_member_ids

    claims: list[tuple[dict, dict, Round, str]] = []
    holds: dict[str, datetime | None] = {}
    claimed: set[str] = set()
    group_cache: dict = {}

    def released(lid: str, at: datetime | None) -> None:
        if at is None or (lid in holds and holds[lid] is None):
            return  # held by another follow-up, which wins
        prev = holds.get(lid)
        holds[lid] = at if prev is None or at > prev else prev

    went_out = _broadcast_times(db, tenant_id, list({str(f["broadcast_id"]) for f in fus if f.get("broadcast_id")}))
    for fu in fus:  # newest first
        steps = fu.get("steps") or []
        segments = set(fu.get("target_segments") or [])
        enabled_at = lr._ts(fu.get("enabled_at"))
        if not steps or not segments or not enabled_at or not fu.get("broadcast_id"):
            continue
        # Past its horizon a broadcast-clock follow-up can't have a live round: don't read it every minute.
        # A last-reply one only needs the people who wrote within the horizon.
        sent_at = went_out.get(str(fu["broadcast_id"]))
        wrote_since = None
        if sent_at and now - sent_at > horizon(steps):
            if fu.get("clock") != "last_reply":
                continue
            wrote_since = now - horizon(steps)
        recipients = _recipients(db, tenant_id, str(fu["broadcast_id"]))
        if fu.get("clock") != "last_reply":
            # The broadcast clock never moves: drop rounds that can't count before reading any lead.
            first_wait = timedelta(minutes=int(steps[0].get("delay_minutes") or 0))
            recipients = {k: v for k, v in recipients.items() if v + first_wait >= enabled_at - lr.SLACK}
        if not recipients:
            continue
        members = None
        if fu.get("target_group_id"):
            members = _group_member_ids(db, tenant_id, fu["target_group_id"], group_cache)
            if not members:
                continue
        leads = _leads(db, tenant_id, list(recipients), wrote_since)
        leads = {lid: lead for lid, lead in leads.items()
                 if lead.get("segment") in segments and (members is None or lid in members)}
        if not leads:
            continue
        platforms = lead_sources.ad_platforms(db, [l.get("ad_campaign_id") for l in leads.values()])
        wanted = set(fu.get("target_sources") or [])
        history = _history(db, str(fu["id"]), list(leads))
        for lid, lead in leads.items():
            key = lead_sources.source_key(lead, platforms)
            if wanted and key not in wanted:
                continue
            rnd = plan_round(fu, recipients[lid], lr._ts(lead.get("last_inbound_at")), history.get(lid, []), now)
            if rnd is None:
                continue
            if not rnd.live:
                released(lid, rnd.ended_at)
            elif lr._stopped(fu, lead):
                released(lid, rnd.last_at)  # Booked/Lost: not held; Lead Reply may answer newer messages
            elif lid not in claimed:
                claimed.add(lid)
                holds[lid] = None
                claims.append((fu, lead, rnd, key))
    return claims, holds


def _enabled(db, tenant_id: str | None = None) -> list[dict]:
    q = db.table("campaign_followups").select("*").eq("enabled", True)
    if tenant_id:
        q = q.eq("tenant_id", tenant_id)
    return q.order("created_at", desc=True).execute().data or []


def campaign_holds(db, tenant_id: str, now: datetime) -> dict[str, datetime | None]:
    """lead_id -> None while a campaign follow-up holds her, else when her campaign round let go.
    Leads not listed are free for Lead Reply follow-ups."""
    cached = _HOLDS.get(tenant_id)
    if cached and abs(now - cached[0]) <= _HOLDS_FRESH:
        return cached[1]
    try:
        _, holds = _survey(db, tenant_id, _enabled(db, tenant_id), now)
    except Exception:  # noqa: BLE001 - table missing or bad data: hold nobody rather than stop Lead Reply
        logger.exception("campaign_followups: holds not read for tenant %s", tenant_id)
        return {}
    _HOLDS[tenant_id] = (now, holds)
    return holds


# ── the run ──────────────────────────────────────────────────────────────────────────────────────

async def process_due(db=None) -> int:
    """Send every due Campaign follow-up step. Returns how many messages went out."""
    if db is None:
        from app.db.supabase import get_supabase
        db = get_supabase()
    try:
        rows = _enabled(db)
    except Exception as e:  # noqa: BLE001 - migration 358 not applied yet
        logger.warning("campaign_followups: not read (%s)", e)
        return 0
    by_tenant: dict[str, list[dict]] = {}
    for fu in rows:
        by_tenant.setdefault(str(fu["tenant_id"]), []).append(fu)
    now = lr.utcnow()
    sent = 0
    for tenant_id, fus in by_tenant.items():
        try:
            sent += await _run_tenant(db, tenant_id, fus, now)
        except Exception:  # noqa: BLE001 - one tenant's bad data must not stop the others
            logger.exception("campaign_followups: tenant %s failed", tenant_id)
    return sent


async def _run_tenant(db, tenant_id: str, fus: list[dict], now: datetime) -> int:
    settings = lr.read_settings(tenant_id)
    if lr.in_quiet_hours(settings, now):
        return 0
    claims, holds = _survey(db, tenant_id, fus, now)
    _HOLDS[tenant_id] = (now, holds)
    sent = 0
    for fu, lead, rnd, key in claims:
        if rnd.due_at is None or now < rnd.due_at:
            continue
        if await _send_step(db, tenant_id, fu, rnd, lead, key, settings, now):
            sent += 1
    return sent


async def _send_step(db, tenant_id: str, fu: dict, rnd: Round, lead: dict, key: str,
                     settings: dict, now: datetime) -> bool:
    """Gates, then one step to one lead. True when a message went out."""
    lead_id = str(lead["id"])
    k = rnd.next_index
    day_step = lr.offsets(fu["steps"])[k] >= lr.WINDOW_MINUTES
    if lr.must_wait(db, tenant_id, fu, lead, key, day_step, settings, now):
        return False
    if lr._already_logged(db, fu["id"], lead_id, rnd.cycle_at, k, table=TABLE):
        return False
    status, reason, what, sid = await lr._deliver(db, tenant_id, lead, fu["steps"][k], lr._window_open(lead, now))
    if status is None:
        return False  # nothing could go right now (no number free, template under review): no row
    lr._log(db, {"tenant_id": tenant_id, "followup_id": fu["id"], "lead_id": lead_id, "step_index": k,
                 "cycle_at": lr._iso(rnd.cycle_at), "day_step": day_step, "status": status, "reason": reason,
                 "what": what, "meta_message_id": sid, "created_at": lr._iso(now)}, table=TABLE)
    return status in lr.SENT_STATUSES
