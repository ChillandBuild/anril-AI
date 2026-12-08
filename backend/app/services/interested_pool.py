"""The Interested page: everyone who pressed 1 on a Bulk Calls campaign, in four lists.

Example (Lakshmi opens the page at 10:06): Ravi (nobody's) -> waiting, Meena (hers) -> mine, Arun (Kumar took him
at 10:01) -> others, with "Take over at 10:16", Selvi (called at 9:40) -> done today.

Rows are follow_up_jobs tagged with voice_campaign_id (migration 365). Ordinary call-backs are never listed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.services import call_rules
from app.services.voice_campaign_common import CALLED_BACK

OWNER_FIRST = timedelta(minutes=15)   # the owner gets this long before anyone else may take the person
LIST_CAP = 200
_FETCH_CAP = 1000
_CHUNK = 100
_JOB_COLUMNS = "id,lead_id,status,scheduled_for,pressed_one_at,voice_campaign_id,updated_at,message_preview"
_CALL_COLUMNS = "id,status,outcome,manual_status,created_at,caller_id,lead_id,follow_up_job_id"


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _chunks(ids: list[str]):
    for i in range(0, len(ids), _CHUNK):
        yield ids[i:i + _CHUNK]


def _fetch_by_ids(db, table: str, columns: str, tenant_id: str, ids, column: str = "id",
                  since: str | None = None) -> list[dict]:
    """Rows whose `column` is in `ids`, fetched in small chunks so the request stays short.
    since: only rows created at or after it (call_logs), so a busy lead's old history never fills the page."""
    found: list[dict] = []
    for part in _chunks(sorted({str(i) for i in ids if i})):
        query = db.table(table).select(columns).eq("tenant_id", tenant_id).in_(column, part)
        if since:
            query = query.gte("created_at", since)
        found.extend(query.execute().data or [])
    return found


def _pending_tagged(db, tenant_id: str) -> list[dict]:
    return (db.table("follow_up_jobs").select(_JOB_COLUMNS).eq("tenant_id", tenant_id)
            .eq("status", "pending").not_.is_("voice_campaign_id", "null")
            .order("pressed_one_at", desc=True).limit(_FETCH_CAP).execute().data or [])


def waiting_count(db, tenant_id: str) -> int:
    """How many pressed-1 people have no telecaller yet (the badge on the Interested tab)."""
    jobs = _pending_tagged(db, tenant_id)
    leads = _fetch_by_ids(db, "leads", "id,assigned_to,blocked_at,deleted_at", tenant_id, [j["lead_id"] for j in jobs])
    return sum(1 for lead in leads if not lead.get("assigned_to") and _listable(lead))


def _listable(lead: dict) -> bool:
    """A blocked or deleted person is never offered to the team (same rule as the alerts)."""
    return not lead.get("blocked_at") and not lead.get("deleted_at")


def _can_see_full_number(ctx: dict, mine: bool) -> bool:
    return mine or ctx.get("role") == "owner" or "bulk_calls.manage" in (ctx.get("permissions") or [])


def _matching_calls(job: dict, logs_by_lead: dict[str, list[dict]]) -> list[dict]:
    """Calls that count as "this person was called": to this person at or after the slot. Newest first.
    By time only: a call-back pulled forward by a new press keeps its id, so an old call linked to it must not count."""
    slot = _parse(job.get("scheduled_for"))
    hits = []
    for log in logs_by_lead.get(str(job["lead_id"]), []):
        at = _parse(log.get("created_at"))
        if slot and at and at >= slot:
            hits.append(log)
    hits.sort(key=lambda log: str(_parse(log.get("created_at")) or ""), reverse=True)
    return hits


def _item(job, lead, owner_name, campaign_name, calls, ctx, hide, now, bucket) -> dict:
    caller_id = ctx.get("caller_id")
    owner_id = lead.get("assigned_to")
    mine = bool(caller_id) and str(owner_id) == str(caller_id)
    phone = lead.get("phone") or ""
    if hide or not _can_see_full_number(ctx, mine):
        phone = call_rules.mask_phone(phone)
    called = bool(calls)
    take_at = None
    can_take = False
    if bucket == "waiting":
        can_take = bool(caller_id)
    elif bucket == "others" and not called:
        slot = _parse(job.get("scheduled_for"))
        if slot:
            take_at = slot + OWNER_FIRST
            can_take = bool(caller_id) and now >= take_at
    last = calls[0] if calls else None
    return {
        "job_id": job["id"], "lead_id": job["lead_id"], "name": lead.get("name"), "phone": phone,
        "campaign_name": campaign_name, "pressed_one_at": job.get("pressed_one_at"),
        # Rang the Bulk Calls number back (migration 387) rather than pressing 1 on our call.
        "called_back": str(job.get("message_preview") or "").startswith(CALLED_BACK),
        "owner_caller_id": owner_id, "owner_name": owner_name,
        "can_take": can_take, "take_over_at": take_at.isoformat() if take_at else None,
        "called": called,
        "last_call": ({k: last.get(k) for k in ("id", "status", "outcome", "manual_status", "created_at", "caller_id")}
                      if last else None),
    }


def _done_today(db, tenant_id: str, now: datetime) -> list[dict]:
    since = call_rules.ist_day_start_utc(now).isoformat()
    return (db.table("follow_up_jobs").select(_JOB_COLUMNS).eq("tenant_id", tenant_id)
            .not_.is_("voice_campaign_id", "null").neq("status", "pending").gte("updated_at", since)
            .order("updated_at", desc=True).limit(LIST_CAP + 1).execute().data or [])


def list_interested(db, tenant_id: str, ctx: dict, now: datetime) -> dict:
    """The four lists for one viewer. Waiting: oldest press first. The rest: newest first. 200 rows each."""
    pending, done = _pending_tagged(db, tenant_id), _done_today(db, tenant_id, now)
    jobs = pending + done
    leads = {r["id"]: r for r in _fetch_by_ids(db, "leads", "id,name,phone,assigned_to,blocked_at,deleted_at", tenant_id,
                                               [j["lead_id"] for j in jobs]) if _listable(r)}
    owners = {r["id"]: r.get("name") for r in _fetch_by_ids(
        db, "callers", "id,name", tenant_id, [lead.get("assigned_to") for lead in leads.values()])}
    campaigns = {r["id"]: r.get("name") for r in _fetch_by_ids(
        db, "voice_campaigns", "id,name", tenant_id, [j["voice_campaign_id"] for j in jobs])}
    logs_by_lead: dict[str, list[dict]] = {}
    slots = [s for s in (_parse(j.get("scheduled_for")) for j in jobs) if s]
    since = min(slots).isoformat() if slots else None
    for log in _fetch_by_ids(db, "call_logs", _CALL_COLUMNS, tenant_id, leads.keys(), column="lead_id", since=since):
        logs_by_lead.setdefault(str(log["lead_id"]), []).append(log)
    hide = call_rules.hides_numbers(db, tenant_id, ctx)
    caller_id = ctx.get("caller_id")

    out: dict = {"waiting": [], "mine": [], "others": [], "done_today": []}
    for job, is_done in [(j, False) for j in pending] + [(j, True) for j in done]:
        lead = leads.get(job["lead_id"])
        if not lead:
            continue
        owner = lead.get("assigned_to")
        if is_done:
            bucket = "done_today"
        elif not owner:
            bucket = "waiting"
        elif caller_id and str(owner) == str(caller_id):
            bucket = "mine"
        else:
            bucket = "others"
        out[bucket].append(_item(job, lead, owners.get(owner), campaigns.get(job["voice_campaign_id"]),
                                 _matching_calls(job, logs_by_lead), ctx, hide, now, bucket))
    out["waiting"].sort(key=lambda i: str(i["pressed_one_at"] or ""))       # oldest press first
    for bucket in ("mine", "others"):
        out[bucket].sort(key=lambda i: str(i["pressed_one_at"] or ""), reverse=True)
    out["truncated"] = any(len(out[b]) > LIST_CAP for b in ("waiting", "mine", "others", "done_today"))
    for bucket in ("waiting", "mine", "others", "done_today"):
        out[bucket] = out[bucket][:LIST_CAP]
    return out
