"""Alerts for Bulk Calls "pressed 1" people (follow_up_jobs rows tagged with voice_campaign_id).

They do NOT depend on the telecalling switch: tenants are found from the pending tagged rows themselves.
Three alerts, each guarded by a once-only column that is stamped BEFORE sending (the _claim pattern in
callback_notifications.py), so a crash or an overlapping run never double-sends:
  pool      claimable_notified_at   everyone is told, ONE batched alert per person for all new unowned rows
  nudge     late_alerted_at         the business owner, 10 min after the press, row still unowned
  takeover  reminder_notified_at    other telecallers, 15 min after the slot, owner has not called yet
A lead with leads.blocked_at set never alerts.
"""
import logging
from datetime import datetime, timedelta, timezone

from app.db.supabase import get_supabase
from app.services.callback_notifications import _claim
from app.services.notify import _enrolled_caller_user_ids, _owner_user_id, notify_user

logger = logging.getLogger(__name__)

NUDGE_AFTER_MINUTES = 10     # owner nudge: pressed this long ago and still nobody's
OWNER_FIRST_MINUTES = 15     # the owner gets this long before others are told to take over
INTERESTED_URL = "/dashboard/call-iq/bulk-calls/interested"
_COLUMNS = "id,tenant_id,lead_id,scheduled_for,pressed_one_at,claimable_notified_at,late_alerted_at,reminder_notified_at"


def _parse(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _leads_by_id(db, tid: str, lead_ids: list[str]) -> dict[str, dict]:
    res = (
        db.table("leads").select("id,name,assigned_to,blocked_at,deleted_at")
        .eq("tenant_id", tid).in_("id", lead_ids).execute()
    )
    return {str(r["id"]): r for r in (res.data or [])}


def _everyone(db, tid: str) -> list[str]:
    owner = _owner_user_id(db, tid)
    return list(dict.fromkeys(([owner] if owner else []) + _enrolled_caller_user_ids(db, tid)))


def _name(lead: dict) -> str:
    return lead.get("name") or "A lead"


def _pool_pass(db, tid: str, rows: list[dict], leads: dict, now_iso: str) -> int:
    """One batched alert per person for every new row nobody owns yet."""
    fresh = [r for r in rows if not r.get("claimable_notified_at") and not leads[str(r["lead_id"])].get("assigned_to")]
    claimed = [r for r in fresh if _claim(db, tid, r["id"], "claimable_notified_at", now_iso)]
    if not claimed:
        return 0
    message = (
        f"{_name(leads[str(claimed[0]['lead_id'])])} pressed 1 on Bulk Calls. Tap to take."
        if len(claimed) == 1 else f"{len(claimed)} people pressed 1 on Bulk Calls. Tap to take."
    )
    for uid in _everyone(db, tid):
        notify_user(tid, uid, "bulk_interested_pool", "Bulk Calls: interested", message, db=db, push_url=INTERESTED_URL)
    return len(claimed)


def _nudge_pass(db, tid: str, rows: list[dict], leads: dict, now: datetime, now_iso: str) -> int:
    """The business owner hears about each unowned row that has waited NUDGE_AFTER_MINUTES since the press."""
    cutoff = now - timedelta(minutes=NUDGE_AFTER_MINUTES)
    owner = None
    sent = 0
    for r in rows:
        lead = leads[str(r["lead_id"])]
        pressed = _parse(r.get("pressed_one_at") or r.get("scheduled_for"))
        if r.get("late_alerted_at") or lead.get("assigned_to") or pressed is None or pressed > cutoff:
            continue
        owner = owner or _owner_user_id(db, tid)
        if not owner or not _claim(db, tid, r["id"], "late_alerted_at", now_iso):
            continue
        notify_user(
            tid, owner, "bulk_interested_nudge", "Bulk Calls: nobody has taken this",
            f"{_name(lead)} pressed 1 {NUDGE_AFTER_MINUTES} min ago and nobody has taken them.",
            db=db, push_url=INTERESTED_URL,
        )
        sent += 1
    return sent


def _called_since(db, tid: str, lead_id: str, since_iso: str) -> bool:
    res = (
        db.table("call_logs").select("id").eq("tenant_id", tid).eq("lead_id", lead_id)
        .gte("created_at", since_iso).limit(1).execute()
    )
    return bool(res.data)


def _takeover_pass(db, tid: str, rows: list[dict], leads: dict, now: datetime, now_iso: str) -> int:
    """15 min past the slot, an owned row nobody has called: the other telecallers may take it over."""
    cutoff = now - timedelta(minutes=OWNER_FIRST_MINUTES)
    everyone: list[str] | None = None
    sent = 0
    for r in rows:
        lead = leads[str(r["lead_id"])]
        slot = _parse(r.get("scheduled_for"))
        if r.get("reminder_notified_at") or not lead.get("assigned_to") or slot is None or slot > cutoff:
            continue
        if _called_since(db, tid, str(r["lead_id"]), r["scheduled_for"]):
            continue
        if not _claim(db, tid, r["id"], "reminder_notified_at", now_iso):
            continue
        if everyone is None:
            everyone = _enrolled_caller_user_ids(db, tid)
        res = db.table("callers").select("user_id").eq("id", lead["assigned_to"]).eq("tenant_id", tid).maybe_single().execute()
        owner_user = ((res.data or {}) if res else {}).get("user_id")
        for uid in (u for u in everyone if u != owner_user):
            notify_user(
                tid, uid, "bulk_interested_takeover", "Bulk Calls: free to take over",
                f"{_name(lead)} is free to take over.", db=db, push_url=INTERESTED_URL,
            )
        sent += 1
    return sent


def process_interested_alerts(now: datetime | None = None, db=None) -> dict:
    """Scheduler job (every minute). Never raises. Returns {"pool": n, "nudges": n, "takeovers": n} (rows alerted)."""
    db = db or get_supabase()
    now = now or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    counts = {"pool": 0, "nudges": 0, "takeovers": 0}
    try:
        jobs = (
            db.table("follow_up_jobs").select(_COLUMNS)
            .eq("cadence", "callback").eq("status", "pending").not_.is_("voice_campaign_id", "null")
            .order("scheduled_for", desc=True).limit(500)  # newest first: old unworked rows never crowd out new presses
           .execute().data or []
        )
    except Exception as e:
        logger.warning(f"interested alerts skipped: could not read the pending rows ({e})")
        return counts
    by_tenant: dict[str, list[dict]] = {}
    for j in jobs:
        by_tenant.setdefault(str(j["tenant_id"]), []).append(j)
    for tid, rows in by_tenant.items():
        try:
            leads = _leads_by_id(db, tid, sorted({str(r["lead_id"]) for r in rows}))
            rows = [r for r in rows if str(r["lead_id"]) in leads
                    and not leads[str(r["lead_id"])].get("blocked_at") and not leads[str(r["lead_id"])].get("deleted_at")]
            counts["pool"] += _pool_pass(db, tid, rows, leads, now_iso)
            counts["nudges"] += _nudge_pass(db, tid, rows, leads, now, now_iso)
            counts["takeovers"] += _takeover_pass(db, tid, rows, leads, now, now_iso)
        except Exception as e:
            logger.warning(f"interested alerts failed for tenant {tid}: {e}")
    if any(counts.values()):
        logger.info(f"Interested alerts: {counts}")
    return counts
