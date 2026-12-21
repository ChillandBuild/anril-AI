"""Shared pieces of the two follow-up engines (lead_reply_followups.py, campaign_followups.py).

Design: docs/superpowers/specs/2026-12-02-followup-clock-forms-reasons-design.md.
What lives here: the "clock starts" rule (their last reply / our last message / both), our last message
per lead, the Instant-form filter, the bought / lost stop rule, the plain words for every reason, and
the Waiting-row writers (one row per follow-up + lead + round + step, updated in place).
"""
import logging
from datetime import datetime, timezone

from app.services.reports_common import paged

logger = logging.getLogger(__name__)

CLOCKS = ("last_reply", "our_last", "both")
# A Skipped row with one of these reasons ends its round (the rest of the steps are dropped).
ROUND_ENDERS = frozenset({"expired", "bought", "lost", "taken", "replied"})
_BATCH = 200

# Our messages that never move "our last message": follow-ups, and AI replies to the lead (answering her
# isn't reaching out; Keerthi: under our_last a lead who replied gets nothing, and Both counts from her
# own message when the AI only answered her).
NOT_OUTREACH = frozenset({"reengagement", "ai", "knowledge"})

# lead_blocks_automated_outbound() reason text -> reason_code
BLOCK_CODES = {"no phone": "no_phone", "whatsapp undeliverable": "unreachable",
               "opted out": "opted_out", "blocked": "blocked"}

_WORDS = {
    "team": "Your team has taken over this chat",
    "intake": "A booking or payment is in progress",
    "daily_cap": "Daily limit reached today",
    "day_total": "Waiting for tomorrow: they already got the day's limit of automatic messages",
    "day_step": "Already got a day-later follow-up today; goes tomorrow",
    "no_sender": "No WhatsApp number free right now",
    "template": "The template isn't approved yet",
    "opted_out": "Opted out",
    "blocked": "Blocked",
    "no_phone": "No phone number",
    "unreachable": "Number not on WhatsApp",
    "bought": "Bought after this follow-up started",
    "lost": "Marked Lost after this follow-up started",
    "expired": "Waited over 2 days, dropped (the rest of this round is dropped too)",
    "replied": 'They replied, so "Our last message" doesn\'t follow them up',
    "superseded": "A newer message started this follow-up over",
    "changed": "The follow-up was switched off or changed",
    "skipped_window": "They hadn't written in 24 hours and there's no backup template",
}


def _ts(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


# ── the clock ────────────────────────────────────────────────────────────────────────────────────

def clock_start(clock: str, t_in: datetime | None, t_out: datetime | None) -> datetime | None:
    """Where a round starts. last_reply: their last message. our_last: our last message, only when they
    haven't written since. both: whichever of the two came last."""
    if clock == "last_reply":
        return t_in
    if clock == "our_last":
        if t_out is not None and (t_in is None or t_in < t_out):
            return t_out
        return None
    present = [t for t in (t_in, t_out) if t is not None]
    return max(present) if present else None


def _later(out: dict[str, datetime], lead_id: str, ts: datetime | None) -> None:
    if ts is not None and (lead_id not in out or ts > out[lead_id]):
        out[lead_id] = ts


def our_last_message_at(db, tenant_id: str, lead_ids: list[str],
                        since: datetime | None = None) -> dict[str, datetime]:
    """Latest message we sent each lead: a non-follow-up outbound chat message or a broadcast that reached
    them (a broadcast doesn't always leave a chat row). Leads we never messaged (or not since `since`)
    are missing from the result."""
    out: dict[str, datetime] = {}
    since_iso = _iso(since) if since else None
    for i in range(0, len(lead_ids), _BATCH):
        batch = [str(x) for x in lead_ids[i:i + _BATCH]]

        def msgs(batch=batch):
            q = (db.table("messages").select("lead_id, created_at, reply_source")
                 .eq("tenant_id", tenant_id).eq("direction", "outbound").in_("lead_id", batch))
            return q.gte("created_at", since_iso) if since_iso else q

        def reach(batch=batch):
            q = (db.table("broadcast_recipients").select("lead_id, created_at")
                 .eq("tenant_id", tenant_id).eq("send_status", "sent").in_("lead_id", batch))
            return q.gte("created_at", since_iso) if since_iso else q

        for r in paged(msgs):
            if r.get("reply_source") not in NOT_OUTREACH:   # follow-ups and AI answers never move it
                _later(out, str(r["lead_id"]), _ts(r.get("created_at")))
        for r in paged(reach):
            _later(out, str(r["lead_id"]), _ts(r.get("created_at")))
    return out


def leads_messaged_since(db, tenant_id: str, since: datetime) -> set[str]:
    """Lead ids we messaged (non-follow-up chat message or broadcast reach) at or after `since`."""
    since_iso = _iso(since)
    ids: set[str] = set()
    for r in paged(lambda: db.table("messages").select("lead_id, reply_source")
                   .eq("tenant_id", tenant_id).eq("direction", "outbound").gte("created_at", since_iso)):
        if r.get("reply_source") not in NOT_OUTREACH and r.get("lead_id"):
            ids.add(str(r["lead_id"]))
    for r in paged(lambda: db.table("broadcast_recipients").select("lead_id")
                   .eq("tenant_id", tenant_id).eq("send_status", "sent").gte("created_at", since_iso)):
        if r.get("lead_id"):
            ids.add(str(r["lead_id"]))
    return ids


# ── Instant forms ────────────────────────────────────────────────────────────────────────────────

def lead_form_ids(db, tenant_id: str, lead_ids: list[str]) -> dict[str, set[str]]:
    """The Instant forms each lead came through (a lead can have several)."""
    out: dict[str, set[str]] = {}
    for i in range(0, len(lead_ids), _BATCH):
        batch = [str(x) for x in lead_ids[i:i + _BATCH]]
        for r in paged(lambda batch=batch: db.table("meta_form_leads").select("lead_id, form_id")
                       .eq("tenant_id", tenant_id).in_("lead_id", batch)):
            if r.get("lead_id") and r.get("form_id"):
                out.setdefault(str(r["lead_id"]), set()).add(str(r["form_id"]))
    return out


def form_matches(fu: dict, key: str, forms: set[str]) -> bool:
    """The form filter only applies to leads from the Instant forms source; other sources pass."""
    targets = {str(x) for x in (fu.get("target_form_ids") or [])}
    if key != "instant_forms" or not targets:
        return True
    return bool(targets & {str(x) for x in forms})


# ── stop rule ────────────────────────────────────────────────────────────────────────────────────

def stop_reason(fu: dict, lead: dict, cycle_at: datetime, day_step: bool) -> str | None:
    """Why this round should stop for the lead, counting only what happened after the round started."""
    converted = _ts(lead.get("converted_at"))
    if fu.get("stop_on_booked"):
        booked = _ts(lead.get("booked_at"))
        if (booked and booked > cycle_at) or (converted and converted > cycle_at):
            return "bought"
    elif day_step and converted and converted > cycle_at:
        return "bought"
    lost = _ts(lead.get("lost_at"))
    if fu.get("stop_on_lost") and lost and lost > cycle_at:
        return "lost"
    return None


# ── words ────────────────────────────────────────────────────────────────────────────────────────

def reason_words(code: str, **ctx) -> str:
    """Plain words for a reason_code (History's Why column). ctx: name (taken), channel (ai_off)."""
    if code == "ai_off":
        return f"AI replies are off for {ctx.get('channel') or 'this channel'}"
    if code == "taken":
        return f"{ctx.get('name') or 'Another follow-up'} is following up this lead"
    return _WORDS.get(code or "", "")


# ── Waiting rows ─────────────────────────────────────────────────────────────────────────────────

def _is_duplicate(e: Exception) -> bool:
    return "23505" in str(e) or "duplicate" in str(e).lower()


def _find_row(db, table: str, key: dict) -> dict | None:
    """The row of this (follow-up, lead, round, step), matching the round by parsed time."""
    want = _ts(key.get("cycle_at"))
    rows = (db.table(table).select("*").eq("tenant_id", key["tenant_id"])
            .eq("followup_id", key["followup_id"]).eq("lead_id", key["lead_id"])
            .eq("step_index", key["step_index"]).execute().data or [])
    for r in rows:
        if _ts(r.get("cycle_at")) == want:
            return r
    return None


def record_wait(db, table: str, key: dict, code: str, now: datetime, extra: dict | None = None) -> None:
    """Write (or refresh) the Waiting row for a step that is due but held. One row per step, updated in
    place and only when the reason changed; a row that is no longer waiting is never touched."""
    existing = _find_row(db, table, key)
    now_iso = _iso(now)
    if existing is not None:
        if existing.get("status") == "waiting" and existing.get("reason_code") != code:
            db.table(table).update({"reason_code": code, "updated_at": now_iso}).eq("id", existing["id"]).execute()
        return
    row = {**key, **(extra or {}), "status": "waiting", "reason_code": code,
           "created_at": now_iso, "updated_at": now_iso}
    try:
        db.table(table).insert(row).execute()
    except Exception as e:
        if not _is_duplicate(e):
            raise


def close_waiting(db, table: str, followup_ids: list[str], code: str, now: datetime,
                  older_than: datetime | None = None) -> None:
    """Turn Waiting rows of these follow-ups into Skipped with `code` (all of them, or only those first written
    before `older_than`): a follow-up switched off / changed, or a wait nobody resolved."""
    if not followup_ids:
        return
    q = (db.table(table).update({"status": "skipped", "reason_code": code, "reason": reason_words(code),
                                 "updated_at": _iso(now)})
         .in_("followup_id", [str(x) for x in followup_ids]).eq("status", "waiting"))
    if older_than is not None:
        q = q.lt("created_at", _iso(older_than))
    q.execute()


def resolve_row(db, table: str, key: dict, row: dict) -> None:
    """Write the final row of a step (sent / failed / skipped / skipped_window). A Waiting row becomes it
    in place, with created_at set to row["created_at"] (step N+1 waits from step N's row); otherwise
    insert. An already-final row means another run wrote it: leave it."""
    existing = _find_row(db, table, key)
    if existing is not None:
        if existing.get("status") == "waiting":
            patch = {k: v for k, v in row.items() if k not in key}
            patch["updated_at"] = row.get("created_at") or patch.get("updated_at")
            db.table(table).update(patch).eq("id", existing["id"]).execute()
        return
    try:
        db.table(table).insert({**key, **row}).execute()
    except Exception as e:
        if not _is_duplicate(e):
            raise
