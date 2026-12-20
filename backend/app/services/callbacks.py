"""A scheduled call ("call back") in Calling › Leads to call: one follow_up_jobs row (channel phone, cadence
callback). Shared by the Schedule a call button (routes/follow_ups.py) and journey call steps
(services/journey_runs.py). Who sees it follows the lead's assigned caller; an unassigned lead's call is in the
shared list, so nothing here picks a person."""
import logging

from app.services.call_wrapup import CLOSED_LEAD_STATUSES

logger = logging.getLogger(__name__)


def can_call(lead: dict) -> bool:
    return not (lead.get("do_not_call") or lead.get("opted_out"))


def add_callback(db, tenant_id: str, lead: dict, when_iso: str, note: str | None,
                 by_caller_id: str | None = None, *, set_status: bool = True) -> dict:
    """Save the call and, when set_status, mark the lead "callback" (a person scheduling it; a journey leaves the
    caller's own status alone: the call list reads these rows, not the status). Callers check can_call() first."""
    row = db.table("follow_up_jobs").insert({
        "lead_id": str(lead["id"]),
        "channel": "phone",
        "cadence": "callback",
        "status": "pending",
        "scheduled_for": when_iso,
        "message_preview": (note or "").strip()[:500] or None,
        "scheduled_by_caller_id": by_caller_id,
        "tenant_id": tenant_id,
    }).execute()
    if set_status and lead.get("call_status") not in CLOSED_LEAD_STATUSES and not lead.get("converted_at"):
        # A closed or converted customer keeps their status; the scheduled call is still saved. Never raises
        # once the call is saved, so a caller retrying on an error can't save it twice.
        try:
            db.table("leads").update({"call_status": "callback"}).eq("id", str(lead["id"])).eq("tenant_id", tenant_id).execute()
        except Exception:  # noqa: BLE001
            logger.exception("callbacks: lead %s status not set to callback", lead.get("id"))
    return row.data[0] if row.data else {}
