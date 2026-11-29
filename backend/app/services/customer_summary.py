"""New bill customer line (P72): who handled this customer, and how much they have spent.

Handled by credits "Handled-by sales" in Reports, so it is only a suggestion staff can change:
the last STAFF replier in the chat, else the person the lead is assigned to, else nothing.
Never the AI. Spent = money actually paid, net of refunds. Reads only; sends nothing."""
from app.services.reports_common import paged


def _active_caller(db, tenant_id: str, **match) -> str | None:
    """This tenant's active team row matching `match` (e.g. user_id=..., id=...), or None."""
    q = db.table("callers").select("id, active").eq("tenant_id", tenant_id)
    for col, value in match.items():
        q = q.eq(col, value)
    rows = q.limit(5).execute().data or []
    return next((str(r["id"]) for r in rows if r.get("active") is not False), None)


def handled_by_for_lead(db, tenant_id: str, lead_id: str) -> str | None:
    """Caller id to prefill "Handled by" with, or None. Never "ai"."""
    sent = (
        db.table("messages").select("sent_by_user_id, is_ai_generated, created_at")
        .eq("tenant_id", tenant_id).eq("lead_id", lead_id).eq("direction", "outbound")
        .not_.is_("sent_by_user_id", "null")
        .order("created_at", desc=True).limit(50).execute()
    ).data or []
    last_staff = next((m for m in sent if not m.get("is_ai_generated")), None)
    if last_staff:
        caller = _active_caller(db, tenant_id, user_id=last_staff["sent_by_user_id"])
        if caller:
            return caller
    lead = (
        db.table("leads").select("assigned_to").eq("tenant_id", tenant_id).eq("id", lead_id).limit(1).execute()
    ).data or []
    assigned = lead[0].get("assigned_to") if lead else None
    return _active_caller(db, tenant_id, id=assigned) if assigned else None


def total_spent_paise(db, tenant_id: str, lead_id: str) -> int:
    """Σ over the lead's orders of what was paid minus what was refunded (never below 0 per order)."""
    rows = paged(lambda: db.table("deals").select("id, paid_paise, refunded_paise")
                 .eq("tenant_id", tenant_id).eq("lead_id", lead_id))
    return sum(max(0, int(d.get("paid_paise") or 0) - int(d.get("refunded_paise") or 0)) for d in rows)
