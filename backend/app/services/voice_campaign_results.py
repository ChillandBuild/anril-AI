"""Bulk Calls: turn Piopiy's messages into one result per call.

Piopiy tells us two things, on two addresses (routes/voice_campaign_hooks.py):
  key press    "this person pressed 1"            -> record_keypress
  call report  "the call was answered / was not"  -> record_report

The result is decided in ONE place, classify():
  answered + pressed 1 -> interested | answered, no 1 -> not_interested | anything else -> no_answer

Example (AstroTamil, "New year offer"): Lakshmi answers and presses 1.
  7:00:31 pm  key press arrives   -> her row keeps digits "1"
  7:00:40 pm  call report arrives -> row is done / interested, 9 billed seconds, ₹0.39
              and a call-back job lands in AstroTamil's telecaller list.
Karthik answers and hangs up: done / not_interested, no call-back. Meena never picks up: done / no_answer.

Piopiy signs nothing, so both functions trust only OUR row: the tenant comes from the row, and a
message whose phone number does not match the row is dropped. Messages can repeat or arrive in the
wrong order; a finished row is never changed by a repeat.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.db.supabase import get_supabase
from app.services.assignment import maybe_assign_lead
from app.services.segmentation import new_lead_score_and_segment
from app.services.voice_campaign_common import (
    CALL_DONE, CALLS, CAMPAIGNS, DIALING, INTERESTED, NO_ANSWER, NOT_INTERESTED, normalize_phone, phone_forms,
)

logger = logging.getLogger(__name__)

NO_REPORT = "no_report"  # hangup_reason the dispatcher writes when a call never sent its report
START_FAILED = "start_failed"  # …and the start of the one it writes when asking Piopiy went wrong
_ROW_FIELDS = "id, campaign_id, tenant_id, lead_id, phone, name, status, result, digits, hangup_reason"


def classify(report_status: str | None, digits: str | None) -> str:
    """The one rule. Example: ('answered', '1') -> interested; ('answered', None) -> not_interested;
    ('unanswered', '1') -> no_answer (a key press without an answered call cannot be real)."""
    if (report_status or "").strip().lower() != "answered":
        return NO_ANSWER
    return INTERESTED if (digits or "").strip() == "1" else NOT_INTERESTED


def record_keypress(row_id: str, payload: dict) -> bool:
    """Save the key this person pressed. The first key wins. Returns True when something was saved."""
    db = get_supabase()
    row = _load_row(db, row_id)
    if not row or not _same_phone(row, payload):
        return False
    digits = str(payload.get("digits") or payload.get("dtmf") or "").strip()[:8]
    if not digits or row.get("digits"):
        return False
    if row["status"] not in (DIALING, CALL_DONE):
        return False

    db.table(CALLS).update({"digits": digits}).eq("id", row["id"]).eq("tenant_id", row["tenant_id"]).execute()

    # Wrong order: the report beat the key press here, so the row already says "not interested".
    # Read the row again first: the report may have landed between our read above and our write.
    row = _load_row(db, row_id) or row
    if row["status"] == CALL_DONE and row.get("result") == NOT_INTERESTED and classify("answered", digits) == INTERESTED:
        changed = (
            db.table(CALLS).update({"result": INTERESTED})
            .eq("id", row["id"]).eq("tenant_id", row["tenant_id"]).eq("result", NOT_INTERESTED).execute()
        )
        if changed.data:
            _on_interested(db, row)
    return True


def record_report(row_id: str, payload: dict) -> bool:
    """Close the call with its result. Returns True only the first time a real report lands."""
    db = get_supabase()
    row = _load_row(db, row_id)
    if not row or not _same_phone(row, payload):
        return False

    # A row WE closed without hearing from Piopiy: the stuck sweep ("no_report"), or a start that
    # timed out or errored ("start_failed:…") although Piopiy did place the call. A real report wins.
    reason = row.get("hangup_reason") or ""
    placeholder = row["status"] == CALL_DONE and (reason == NO_REPORT or reason.startswith(START_FAILED))
    if row["status"] != DIALING and not placeholder:
        return False  # already closed by a real report, or never dialled

    voice = (payload.get("billing") or {}).get("voice") or {}
    stamps = payload.get("timestamps") or {}
    result = classify(payload.get("status"), row.get("digits"))
    update = {
        "status": CALL_DONE,
        "result": result,
        "piopiy_call_id": _text(payload.get("call_id"), 80),
        "billed_seconds": _int(voice.get("billed_sec")),
        "cost_inr": _money(voice.get("billed_amount")),
        "hangup_reason": _text((payload.get("disconnect_info") or {}).get("reason_code"), 80) or "unknown",
        "answered_at": _text((stamps.get("answer") or {}).get("utc_iso"), 40),
        "ended_at": _text((stamps.get("end") or {}).get("utc_iso"), 40) or datetime.now(timezone.utc).isoformat(),
    }
    # Compare-and-set: only the state we just read may be overwritten, so a repeat changes nothing.
    query = db.table(CALLS).update(update).eq("id", row["id"]).eq("tenant_id", row["tenant_id"])
    query = query.eq("hangup_reason", reason) if placeholder else query.eq("status", DIALING)
    if not query.execute().data:
        return False

    if result == INTERESTED:
        _on_interested(db, row)
    return True


def _on_interested(db, row: dict) -> None:
    """Put this person in the client's telecaller call-back list (the same follow_up_jobs row a
    telecaller's own "call back later" makes). Never raises: the call result is already saved."""
    tenant_id = row["tenant_id"]
    try:
        lead_id = row.get("lead_id") or _find_or_create_lead(db, row)
        if not lead_id:
            return
        pending = (
            db.table("follow_up_jobs").select("id")
            .eq("tenant_id", tenant_id).eq("lead_id", lead_id)
            .eq("cadence", "callback").eq("status", "pending").limit(1).execute()
        )
        if pending.data:
            return
        campaign = (
            db.table(CAMPAIGNS).select("name")
            .eq("id", row["campaign_id"]).eq("tenant_id", tenant_id).maybe_single().execute()
        )
        name = (campaign.data or {}).get("name") if campaign else None
        db.table("follow_up_jobs").insert({
            "lead_id": lead_id, "tenant_id": tenant_id, "channel": "phone", "cadence": "callback",
            "status": "pending", "scheduled_for": datetime.now(timezone.utc).isoformat(),
            "message_preview": f"Pressed 1 on the bulk call: {name or 'campaign'}"[:200],
        }).execute()

        lead = (
            db.table("leads").select("assigned_to, segment")
            .eq("id", lead_id).eq("tenant_id", tenant_id).maybe_single().execute()
        )
        if lead and lead.data and not lead.data.get("assigned_to"):
            maybe_assign_lead(lead_id, tenant_id, lead.data.get("segment"), None, reason="bulk_call_interested")
    except Exception as exc:  # the result must survive a failed hand-off
        logger.warning("bulk call %s: could not create the call-back for tenant %s: %s", row["id"], tenant_id, exc)


def _find_or_create_lead(db, row: dict) -> str | None:
    """A person from an uploaded file may not be a lead yet. Only this tenant's leads are looked at.
    Leads are stored as '+919840011223' (routes/upload.py); our row holds '919840011223'."""
    tenant_id, phone = row["tenant_id"], row["phone"]
    match = (db.table("leads").select("id").eq("tenant_id", tenant_id)
             .in_("phone", phone_forms(phone)).is_("deleted_at", "null").limit(1).execute())
    if match.data:
        lead_id = match.data[0]["id"]
    else:
        score, segment = new_lead_score_and_segment(tenant_id)
        new = {"phone": f"+{phone}", "source": "manual", "score": score, "segment": segment,
               "tenant_id": tenant_id, "call_status": "callback"}
        if row.get("name"):
            new["name"] = row["name"]
        created = db.table("leads").insert(new).execute()
        lead_id = created.data[0]["id"] if created.data else None
    if lead_id:
        db.table(CALLS).update({"lead_id": lead_id}).eq("id", row["id"]).eq("tenant_id", tenant_id).execute()
    return lead_id


def _load_row(db, row_id: str) -> dict | None:
    found = db.table(CALLS).select(_ROW_FIELDS).eq("id", row_id).maybe_single().execute()
    return found.data if found and found.data else None


def _same_phone(row: dict, payload: dict) -> bool:
    """The number Piopiy says it dialled must be the number on our row."""
    if normalize_phone(str(payload.get("to") or "")) == row["phone"]:
        return True
    logger.warning("bulk call %s: message for a different phone number dropped", row["id"])
    return False


def _text(value, limit: int) -> str | None:
    return str(value)[:limit] if value not in (None, "") else None


def _int(value) -> int:
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


def _money(value) -> float:
    try:
        return max(round(float(value), 2), 0)
    except (TypeError, ValueError):
        return 0
