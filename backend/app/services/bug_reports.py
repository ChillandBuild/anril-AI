"""The Developer console's bug list (table bug_reports, migration 399).

Developers read it, and agents will later, so nothing about a customer goes in: people are hidden in every text
before it is saved, and a wrong reply is stored as a pointer to the message, never its words."""
import logging
import re

from postgrest.exceptions import APIError

from app.services.hide_people import hide_people

logger = logging.getLogger(__name__)

PAGE_SIZE = 25
NOTE_MAX = 2000
VIEWS = {
    "open": ["new", "diagnosing", "pr_open", "needs_human"],
    "fixed": ["merged"],
    "dismissed": ["dismissed"],
}
# One error, different numbers or ids: the same bug.
_CHANGES_EACH_TIME = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}|\d+", re.I)


class NotFound(Exception):
    pass


class CameBack(Exception):
    """Reopening is impossible: the same error already has a newer open line."""


def _from_admin(db, source: str, tenant_id: str, note: str, admin: dict, **where) -> str:
    note = hide_people(note, NOTE_MAX * 3)  # "(number hidden)" is longer than the number
    return db.rpc("record_bug_report", {
        "p_source": source, "p_title": note.split("\n")[0][:120], "p_tenant_id": tenant_id,
        "p_detail": {"note": note, **where, "reported_by": admin.get("email")},
    }).execute().data


def report_problem(db, tenant_id: str, note: str, section: str, admin: dict) -> str:
    if not db.table("tenants").select("id").eq("id", tenant_id).limit(1).execute().data:
        raise NotFound
    return _from_admin(db, "admin_report", tenant_id, note, admin, section=section)


def report_wrong_reply(db, tenant_id: str, lead_id: str, message_id: str, note: str, admin: dict) -> str:
    reply = (db.table("messages").select("id").eq("id", message_id).eq("lead_id", lead_id).eq("tenant_id", tenant_id)
             .eq("direction", "outbound").eq("is_ai_generated", True).limit(1).execute()).data
    if not reply:
        raise NotFound
    return _from_admin(db, "wrong_ai_reply", tenant_id, note, admin, lead_id=lead_id, message_id=message_id)


def job_failure(job_id: str, error: str) -> dict:
    """The bug for one failed background job. A server stop cuts off many jobs at once and each simply runs again,
    so all of those are one quiet line instead of one bug per job."""
    from app.queue.safety import STALLED_NOTE

    if error == STALLED_NOTE:
        return {"source": "health_check", "severity": "info", "fingerprint": "job:server-stopped",
                "title": "Background jobs cut off because the server stopped",
                "detail": {"error": "Each job runs again at its next turn."}}
    shape = hide_people(_CHANGES_EACH_TIME.sub("#", error), 100)  # ids first: hiding numbers would cut them up
    error = hide_people(error) or "No error text"
    return {"source": "health_check", "severity": "warning", "fingerprint": f"job:{job_id[:60]}:{shape}",
            "title": f"Background job failing: {job_id}", "detail": {"error": error}}


def page(db, view: str, number: int) -> dict:
    first = (number - 1) * PAGE_SIZE
    rows = (db.table("bug_reports")
            .select("id, source, title, detail, status, severity, pr_url, occurrences, created_at, last_seen_at, tenants(name)")
            .in_("status", VIEWS[view]).order("last_seen_at", desc=True).order("id")
            .range(first, first + PAGE_SIZE - 1).execute()).data or []
    counts = {
        name: db.table("bug_reports").select("id", count="exact").in_("status", statuses).limit(1).execute().count or 0
        for name, statuses in VIEWS.items()
    }
    items = [{**{k: v for k, v in r.items() if k != "tenants"}, "business": (r["tenants"] or {}).get("name")} for r in rows]
    return {"items": items, "counts": counts}


def set_status(db, bug_id: str, status: str, user_id: str | None) -> None:
    try:
        changed = db.table("bug_reports").update({"status": status}).eq("id", bug_id).execute().data
    except APIError as e:
        if e.code == "23505":  # bug_reports_one_open_idx
            raise CameBack from e
        raise
    if not changed:
        raise NotFound
    logger.info("Bug %s set to %s by user_id=%s", bug_id, status, user_id)
