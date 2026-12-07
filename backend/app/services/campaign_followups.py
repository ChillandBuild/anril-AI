"""Campaign follow-ups: named ladders of 1-5 steps after one broadcast.

Design: docs/superpowers/specs/2026-12-01-campaign-followups-design.md (migration 358).

Who: the people the broadcast went to (broadcast_recipients, send_status 'sent'), then the follow-up's lead
types, group and Booked/Lost skips (no lead-source or form filter: the broadcast already picks the people;
a purchase / Lost only counts after the broadcast
reached her). A lead in several campaign follow-ups belongs to the one whose broadcast reached her last (the
newest follow-up breaks a tie); the others get a Skipped / taken row that ends their round.

Rounds (clock, 2026-12-02 design): 'last_reply' starts at her last message after the broadcast (people who
replied only); 'our_last' at our last message to her, broadcast included (people who haven't written since;
if she writes, the round is dropped); 'both' at whichever came last. Follow-ups and AI answers never count as
"our last message" (followup_clock.NOT_OUTREACH). after_done 'hand_back' = one round per lead.
Step 1 is due its wait after the round start, each next step its wait after the step before was handled.
A round only counts when its step 1 fell due no earlier than 2 days (SLACK) before the follow-up was
switched on (enabled_at), so picking an old broadcast or switching an old follow-up back on blasts nobody.
Steps that wait write a Waiting row, steps dropped a Skipped row (followup_clock reasons).

A campaign follow-up wins over Lead Reply follow-ups: campaign_holds() tells the Lead Reply engine which
leads are held right now and, for a finished round, when it let go (Lead Reply then only answers newer
messages). Every gate, the sender and the History logger are the Lead Reply engine's (lead_reply_followups).
Runs inside the every-minute reengagement-rules job, before the Lead Reply engine.
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.services import followup_clock as fc
from app.services import lead_reply_followups as lr
from app.services import lead_sources
from app.services.message_hours import get_message_hours, may_send_now
from app.services.reports_common import paged

logger = logging.getLogger(__name__)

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

def _index(row: dict) -> int:
    return int(row.get("step_index") or 0)


def plan_round(fu: dict, sent_at: datetime, last_inbound_at: datetime | None,
               rows: list[dict], now: datetime, t_out: datetime | None = None,
               hours: dict | None = None) -> Round | None:
    """Where this lead's current round of this follow-up stands, or None when it doesn't count.
    sent_at: when this broadcast reached her. last_inbound_at: her last message (a reply only if after
    sent_at). t_out: our last message to her (follow-up messages excluded); never earlier than sent_at.
    `rows`: this follow-up's History rows for the lead, every round
    ({step_index, cycle_at, created_at, status, reason_code})."""
    steps = fu.get("steps") or []
    enabled_at = lr._ts(fu.get("enabled_at"))
    if not steps or not enabled_at:
        return None
    t_in = last_inbound_at if last_inbound_at and last_inbound_at > sent_at else None
    ours = max(sent_at, t_out) if t_out else sent_at
    cycle = fc.clock_start(fu.get("clock") or "both", t_in, ours)
    if cycle is None:
        return None
    last = len(steps) - 1
    done = [r for r in rows if r.get("status") != "waiting"]
    mine = [r for r in done if lr._ts(r.get("cycle_at")) == cycle]
    if (fu.get("after_done") or "hand_back") == "hand_back":
        # Her one round is used up once an earlier round of THIS broadcast ran to its last step and
        # something in it actually went out. A round that only skipped doesn't count.
        ended = {c for r in done if _index(r) >= last and (c := lr._ts(r.get("cycle_at")))
                 and c != cycle and c >= sent_at}
        if any(lr._ts(r.get("cycle_at")) in ended and r.get("status") in lr.SENT_STATUSES for r in done):
            return None  # her later messages are Lead Reply's
    first_due = cycle + timedelta(minutes=int(steps[0].get("delay_minutes") or 0))
    if first_due < enabled_at - lr.SLACK:
        return None
    if any(r.get("reason_code") in fc.ROUND_ENDERS for r in mine):
        end_at = max(lr._ts(r.get("created_at")) or cycle for r in mine)
        return Round(cycle, None, None, False, end_at, end_at)
    if mine:
        top = max(mine, key=_index)
        k = _index(top) + 1
        prev = lr._ts(top.get("created_at")) or cycle
    else:
        k, prev = 0, cycle
    if k > last:
        return Round(cycle, None, None, False, prev, prev)
    due = prev + timedelta(minutes=int(steps[k].get("delay_minutes") or 0))
    expires = lr.allowed_from(hours, due) + lr.SLACK   # the slack counts from when the hours first let it go
    if now > expires:
        return Round(cycle, k, due, False, expires, prev)   # held until the very end of its slack
    return Round(cycle, k, due, True, None, prev)


def horizon(steps: list[dict], hours: dict | None = None) -> timedelta:
    """How long after its start a round can still matter: every wait, plus the slack each step may use
    (and the days the message hours may hold it)."""
    return (timedelta(minutes=lr.offsets(steps)[-1]) + lr.SLACK * (len(steps) + 1)
            + lr.hours_gap(hours) * len(steps))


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
        for r in paged(lambda: db.table(TABLE).select("lead_id, step_index, cycle_at, created_at, status, reason_code")
                       .eq("followup_id", followup_id).in_("lead_id", batch)):
            out.setdefault(str(r["lead_id"]), []).append(r)
    return out


# ── who belongs where ────────────────────────────────────────────────────────────────────────────

def _skip_row(tenant_id: str, fu: dict, lead_id: str, rnd: Round, k: int, code: str, now: datetime,
              **ctx) -> dict:
    return {**lr._row_key(tenant_id, fu["id"], lead_id, rnd.cycle_at, k), "status": "skipped",
            "reason_code": code, "reason": fc.reason_words(code, **ctx),
            "what": lr.step_label(fu["steps"][k]), "created_at": lr._iso(now),
            "day_step": lr.offsets(fu["steps"])[k] >= lr.WINDOW_MINUTES}


def _survey(db, tenant_id: str, fus: list[dict], now: datetime, hours: dict | None = None):
    """(claims, holds, notes). claims: [(fu, lead, Round, source key, broadcast reach)] for live rounds,
    each lead once: the follow-up of the broadcast that reached her last (newest follow-up on a tie).
    holds: lead_id -> None (held now) or when her last round let go. notes: History rows to write for
    steps dropped here (expired, bought / lost, taken by another follow-up, an our_last round she left)."""
    from app.services.reengagement_service import _group_member_ids

    claims: list[tuple[dict, dict, Round, str, datetime]] = []
    holds: dict[str, datetime | None] = {}
    notes: list[tuple] = []   # ("row", row) to log, or ("replied", fu, lead, our last message)
    # lead id -> [(reach, order, fu, lead, Round, key)]: live rounds; the follow-up of the broadcast that
    # reached her last wins (the newest follow-up breaks a tie)
    offers: dict[str, list[tuple]] = {}
    group_cache: dict = {}

    def released(lid: str, at: datetime | None) -> None:
        if at is None or (lid in holds and holds[lid] is None):
            return  # held by another follow-up, which wins
        prev = holds.get(lid)
        holds[lid] = at if prev is None or at > prev else prev

    went_out = _broadcast_times(db, tenant_id, list({str(f["broadcast_id"]) for f in fus if f.get("broadcast_id")}))
    for order, fu in enumerate(fus):  # newest first
        steps = fu.get("steps") or []
        segments = set(fu.get("target_segments") or [])
        enabled_at = lr._ts(fu.get("enabled_at"))
        if not steps or not segments or not enabled_at or not fu.get("broadcast_id"):
            continue
        clock = fu.get("clock") or "both"
        recipients = _recipients(db, tenant_id, str(fu["broadcast_id"]))
        if not recipients:
            continue
        members = None
        if fu.get("target_group_id"):
            members = _group_member_ids(db, tenant_id, fu["target_group_id"], group_cache)
            if not members:
                continue
        # Past its horizon only people who wrote, or whom we messaged, within it can have a live round:
        # don't read every recipient every minute.
        sent_at = went_out.get(str(fu["broadcast_id"]))
        if sent_at and now - sent_at > horizon(steps, hours):
            cut = now - horizon(steps, hours)
            leads = _leads(db, tenant_id, list(recipients), cut)
            if clock != "last_reply":
                recent = [i for i in fc.leads_messaged_since(db, tenant_id, cut) if i in recipients]
                leads.update(_leads(db, tenant_id, recent))
        else:
            leads = _leads(db, tenant_id, list(recipients))
        leads = {lid: lead for lid, lead in leads.items()
                 if lead.get("segment") in segments and (members is None or lid in members)}
        if not leads:
            continue
        ids = list(leads)
        platforms = lead_sources.ad_platforms(db, [l.get("ad_campaign_id") for l in leads.values()])
        t_outs = (fc.our_last_message_at(db, tenant_id, ids, min(recipients[i] for i in ids))
                  if clock != "last_reply" else {})
        history = _history(db, str(fu["id"]), ids)
        for lid, lead in leads.items():
            key = lead_sources.source_key(lead, platforms)   # for the AI-replies-off check, not a filter
            t_in = lr._ts(lead.get("last_inbound_at"))
            rnd = plan_round(fu, recipients[lid], t_in, history.get(lid, []), now, t_outs.get(lid), hours)
            if rnd is None:
                ours = max(recipients[lid], t_outs[lid]) if t_outs.get(lid) else recipients[lid]
                if clock == "our_last" and t_in and t_in >= ours:
                    notes.append(("replied", fu, lead, ours))   # she wrote: her our_last round is dropped
                continue
            if not rnd.live:
                released(lid, rnd.ended_at)
                if rnd.next_index is not None:   # held past due + 2 days
                    notes.append(("row", _skip_row(tenant_id, fu, lid, rnd, rnd.next_index, "expired", now)))
                continue
            stop = fc.stop_reason(fu, lead, recipients[lid], False)   # bought / lost since the broadcast
            if stop:
                released(lid, rnd.last_at)  # Booked / Lost after the round started: not held
                notes.append(("row", _skip_row(tenant_id, fu, lid, rnd, rnd.next_index, stop, now)))
            else:
                offers.setdefault(lid, []).append((recipients[lid], -order, fu, lead, rnd, key))
    for lid, options in offers.items():
        options.sort(key=lambda o: (o[0], o[1]), reverse=True)
        _, _, fu, lead, rnd, key = options[0]
        holds[lid] = None
        claims.append((fu, lead, rnd, key, options[0][0]))
        for _, _, other, _, orn, _ in options[1:]:
            # Ends the losing round now, so it can't pick her up again when the winner's ladder is over.
            notes.append(("row", _skip_row(tenant_id, other, lid, orn, orn.next_index, "taken", now,
                                           name=fu.get("name") or "Another follow-up")))
    return claims, holds, notes


def _enabled(db, tenant_id: str | None = None) -> list[dict]:
    q = db.table("campaign_followups").select("*").eq("enabled", True)
    if tenant_id:
        q = q.eq("tenant_id", tenant_id)
    return q.order("created_at", desc=True).execute().data or []


def campaign_holds(db, tenant_id: str, now: datetime, hours: dict | None = None) -> dict[str, datetime | None]:
    """lead_id -> None while a campaign follow-up holds her, else when her campaign round let go.
    Leads not listed are free for Lead Reply follow-ups."""
    cached = _HOLDS.get(tenant_id)
    if cached and abs(now - cached[0]) <= _HOLDS_FRESH:
        return cached[1]
    try:
        _, holds, _ = _survey(db, tenant_id, _enabled(db, tenant_id), now, hours)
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
    hours = get_message_hours(db, tenant_id)   # read once per tenant per run
    if not may_send_now(hours, now):
        return 0
    claims, holds, notes = _survey(db, tenant_id, fus, now, hours)
    _HOLDS[tenant_id] = (now, holds)
    fc.close_waiting(db, TABLE, [str(f["id"]) for f in fus], "expired", now, now - lr.SLACK - timedelta(days=1))
    for note in notes:
        if note[0] == "row":
            lr._log(db, note[1], TABLE)
        else:
            _, fu, lead, ours = note
            lr._drop_replied(db, fu, lead, ours, now, table=TABLE)
    by_fu: dict[str, dict[str, datetime]] = {}
    for fu, lead, rnd, _, _ in claims:
        by_fu.setdefault(str(fu["id"]), {})[str(lead["id"])] = rnd.cycle_at
    for fid, current in by_fu.items():
        lr._supersede(db, TABLE, fid, current, now)
    sent = 0
    for fu, lead, rnd, key, reach in claims:
        if rnd.due_at is None or now < rnd.due_at:
            continue
        k = rnd.next_index
        if await lr._send_step(db, tenant_id, fu, k, lr.offsets(fu["steps"])[k], lead, rnd.cycle_at, key,
                               settings, now, table=TABLE, stop_from=reach):
            sent += 1
    return sent
