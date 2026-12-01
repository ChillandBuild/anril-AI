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

Live connect (migration 360): on a campaign with on_interested = 'connect' the key press does not end
the call. handle_keypress answers Piopiy with "ring this telecaller" and the call becomes TWO calls:
  Ravi's side (leg a)        -> record_report, as before; it alone closes the row
  Lakshmi's side (leg b)     -> record_connect_report: did she pick up, how long, what it cost
Example: Ravi presses 1 at 7:00:31 pm -> Lakshmi's mobile rings -> they talk 4 minutes.
  row: interested, connect_status 'answered', connect_seconds 240. No call-back job: they already talked.
Lakshmi does not pick up in 20 s, or no telecaller is free -> 'missed' / 'none_free', and the usual call-back.

Piopiy signs nothing, so every function here trusts only OUR row: the tenant comes from the row, and a
message whose phone number does not match the row is dropped. Messages can repeat or arrive in the
wrong order; a finished row is never changed by a repeat.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.db.supabase import get_supabase
from app.services.assignment import _assign_to, maybe_assign_lead
from app.services.call_wrapup import CLOSED_LEAD_STATUSES
from app.services.piopiy_client import build_connect_step
from app.services.segmentation import new_lead_score_and_segment
from app.services.voice_campaign_common import (
    CALL_DONE, CALLS, CAMPAIGNS, CONNECT_ANSWERED, CONNECT_MISSED, CONNECT_NONE_FREE, CONNECT_RINGING, DIALING,
    INTERESTED, NO_ANSWER, NOT_INTERESTED, ON_CONNECT, PHONE_RE, normalize_phone, phone_forms,
)
from app.services.voice_campaign_connect import pick_free_telecaller

logger = logging.getLogger(__name__)

_CONNECT_TRIES = 3  # telecallers asked for one press of 1 (each try is about half a second of silence)
NO_REPORT = "no_report"  # hangup_reason the dispatcher writes when a call never sent its report
START_FAILED = "start_failed"  # …and the start of the one it writes when asking Piopiy went wrong
_ROW_FIELDS = ("id, campaign_id, tenant_id, lead_id, phone, name, status, result, digits, hangup_reason, "
               "connect_status, connect_phone, connect_call_id")


def classify(report_status: str | None, digits: str | None) -> str:
    """The one rule. Example: ('answered', '1') -> interested; ('answered', None) -> not_interested;
    ('unanswered', '1') -> no_answer (a key press without an answered call cannot be real)."""
    if (report_status or "").strip().lower() != "answered":
        return NO_ANSWER
    return INTERESTED if (digits or "").strip() == "1" else NOT_INTERESTED


def record_keypress(row_id: str, payload: dict) -> bool:
    """Save the key this person pressed. The first key wins. Returns True when something was saved."""
    return _save_keypress(get_supabase(), row_id, payload) is not None


def handle_keypress(row_id: str, payload: dict, *, later=None) -> list[dict] | None:
    """Save the key, then say what Piopiy should do next: the steps to run, or None for "hang up".
    Piopiy keeps the line open (the person hears silence) while it waits for this answer, so work that can
    wait is handed to `later` (the route passes "run this after the reply is sent"; without it, it runs now).
    Example: Ravi presses 1 on a 'connect' campaign and Lakshmi is free -> [ring 919840011223 for 20 s].
    Any other key, a call-back campaign, a repeated press, or nobody free -> None."""
    db = get_supabase()
    row = _save_keypress(db, row_id, payload)
    if not row:
        return None
    try:
        return _start_connect(db, row, later or (lambda job: job()))
    except Exception as exc:  # whatever breaks here, the person still gets the call-back from the report
        logger.warning("bulk call %s: live connect not started: %s", row["id"], type(exc).__name__)
        return None


def _save_keypress(db, row_id: str, payload: dict) -> dict | None:
    """Returns the row as it stands after the key was saved, or None when nothing was saved."""
    row = _load_row(db, row_id)
    if not row or not _same_phone(row, payload):
        return None
    digits = str(payload.get("digits") or payload.get("dtmf") or "").strip()[:8]
    if not digits or row.get("digits"):
        return None
    if row["status"] not in (DIALING, CALL_DONE):
        return None

    db.table(CALLS).update({"digits": digits}).eq("id", row["id"]).eq("tenant_id", row["tenant_id"]).execute()

    # Wrong order: the report beat the key press here, so the row already says "not interested".
    # Read the row again first: the report may have landed between our read above and our write.
    row = _load_row(db, row_id) or {**row, "digits": digits}
    if row["status"] == CALL_DONE and row.get("result") == NOT_INTERESTED and classify("answered", digits) == INTERESTED:
        changed = (
            db.table(CALLS).update({"result": INTERESTED})
            .eq("id", row["id"]).eq("tenant_id", row["tenant_id"]).eq("result", NOT_INTERESTED).execute()
        )
        if changed.data:
            put_in_callback_list(db, row)
    return row


def _start_connect(db, row: dict, later) -> list[dict] | None:
    """Ring ONE free telecaller for a person who just pressed 1. None = hang up; the report that follows
    then makes the usual call-back, because the row says nobody talked to them."""
    if classify("answered", row.get("digits")) != INTERESTED or row["status"] != DIALING or row.get("connect_status"):
        return None
    tenant_id = row["tenant_id"]
    found = (db.table(CAMPAIGNS).select("on_interested, caller_id")
             .eq("id", row["campaign_id"]).eq("tenant_id", tenant_id).maybe_single().execute())
    campaign = (found.data if found else None) or {}
    if campaign.get("on_interested") != ON_CONNECT or not PHONE_RE.match(campaign.get("caller_id") or ""):
        return None

    lead_id, owner, telecaller, claimed = row.get("lead_id"), None, None, None
    try:
        lead_id = lead_id or _find_or_create_lead(db, row)
        if lead_id:
            lead = (db.table("leads").select("assigned_to")
                    .eq("id", lead_id).eq("tenant_id", tenant_id).maybe_single().execute())
            owner = (lead.data or {}).get("assigned_to") if lead else None
    except Exception as exc:  # no lead yet is fine: the call can still be joined
        logger.warning("bulk call %s: lead not found for live connect: %s", row["id"], type(exc).__name__)

    taken: set[str] = set()  # telecallers another call got to first, in this same instant
    for _ in range(_CONNECT_TRIES):
        try:
            telecaller = pick_free_telecaller(db, tenant_id, prefer_caller_id=owner, exclude=taken)  # the lead's own first
        except Exception as exc:
            logger.warning("bulk call %s: could not look for a free telecaller: %s", row["id"], type(exc).__name__)
            telecaller = None
        if not telecaller:
            break
        claim = {"connect_status": CONNECT_RINGING, "connect_caller_id": telecaller["id"],
                 "connect_phone": telecaller["phone"], "connect_started_at": datetime.now(timezone.utc).isoformat()}
        try:  # only a call that is still up and has rung nobody yet
            claimed = (db.table(CALLS).update(claim).eq("id", row["id"]).eq("tenant_id", tenant_id)
                       .eq("status", DIALING).is_("connect_status", "null").execute().data)
            break  # claimed, or the call is no longer up: either way there is nothing to try again
        except Exception as exc:
            # The database allows one live call per telecaller (unique index, migration 360). Four calls play
            # the same recording, so presses of 1 bunch up: Meena's call took Lakshmi a blink before Ravi's.
            # Ask again without her, so Ravi gets Priya instead of a call-back.
            logger.info("bulk call %s: telecaller was just taken, trying the next: %s", row["id"], type(exc).__name__)
            taken.add(telecaller["id"])
    if not claimed:
        try:  # never overwrites a claim that did land
            db.table(CALLS).update({"connect_status": CONNECT_NONE_FREE}).eq("id", row["id"]) \
                .eq("tenant_id", tenant_id).is_("connect_status", "null").execute()
        except Exception as exc:
            logger.warning("bulk call %s: could not note that nobody was free: %s", row["id"], type(exc).__name__)
        return None

    if lead_id and not owner:
        later(lambda: _give_lead_to(db, lead_id, tenant_id, telecaller, row["id"]))
    return [build_connect_step(caller_id=campaign["caller_id"], to_number=telecaller["phone"], call_row_id=row["id"])]


def _give_lead_to(db, lead_id: str, tenant_id: str, telecaller: dict, row_id: str) -> None:
    """The person had no telecaller: they become this one's lead, with the usual bell alert, so Lakshmi
    sees "Ravi" on her screen while her mobile rings (the mobile itself shows the business number)."""
    try:
        _assign_to(db, lead_id, tenant_id, telecaller, reason="bulk_call_connect", method="bulk_call_connect")
    except Exception as exc:
        logger.warning("bulk call %s: lead not given to the telecaller: %s", row_id, type(exc).__name__)


def record_connect_report(row_id: str, payload: dict) -> bool:
    """The report for the TELECALLER's side of a joined call (Piopiy's "leg b"). Saves whether they picked
    up, the seconds and the bill. It never closes the call and never makes a call-back: the lead's own
    report (record_report) does both. Returns True only the first time a real one lands.
    Example: Lakshmi talked 16 s -> connect_status 'answered', connect_seconds 16, connect_cost_inr 0.39."""
    db = get_supabase()
    row = _load_row(db, row_id)
    if not row or not row.get("connect_phone") or row.get("connect_call_id"):
        return False  # nobody was rung on this call, or this report was already saved
    if normalize_phone(str(payload.get("to") or "")) != row["connect_phone"]:
        logger.warning("bulk call %s: telecaller report for a different phone number dropped", row["id"])
        return False

    voice = (payload.get("billing") or {}).get("voice") or {}
    update = {
        "connect_call_id": _text(payload.get("call_id"), 80) or "unknown",
        "connect_seconds": _int(voice.get("billed_sec")),
        "connect_cost_inr": _money(voice.get("billed_amount")),
    }
    # While the call is still up this report decides picked up / missed. Once the lead's report has closed
    # the call the call-back decision is already made, so a late report only adds the bill.
    if row["status"] == DIALING and row.get("connect_status") == CONNECT_RINGING:
        answered = (payload.get("status") or "").strip().lower() == "answered"
        update["connect_status"] = CONNECT_ANSWERED if answered else CONNECT_MISSED
    saved = (db.table(CALLS).update(update).eq("id", row["id"]).eq("tenant_id", row["tenant_id"])
             .eq("connect_phone", row["connect_phone"]).is_("connect_call_id", "null").execute())
    return bool(saved.data)


def record_report(row_id: str, payload: dict) -> bool:
    """Close the call with its result. Returns True only the first time a real report lands."""
    if str(payload.get("leg") or "").strip().lower() == "b":
        return False  # a telecaller's side of a joined call: record_connect_report's job, never a result
    db = get_supabase()
    for _ in range(2):  # a second go only when the row changed between our read and our write
        row = _load_row(db, row_id)
        if not row or not _same_phone(row, payload):
            return False
        closed = _close_with_report(db, row, payload)
        if closed is not None:
            return closed
    return False


def _close_with_report(db, row: dict, payload: dict) -> bool | None:
    """True = closed now, False = not ours to close, None = the row changed under us (read it again).
    Why None exists: Ravi presses 1 and hangs up at once. This report reads the row (nobody rung yet),
    the key-press handler claims Lakshmi a blink later, then this report writes: without the re-read the
    row would end as done but "ringing" for ever."""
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
    # A telecaller was rung and their own report has not come (it may never): this report says whether
    # the two sides were joined. Measured 1 Dec 2026: talked -> bridged true; nobody picked up -> false.
    connect = row.get("connect_status")
    if connect == CONNECT_RINGING:
        joined = (payload.get("disconnect_info") or {}).get("bridged") is True
        connect = update["connect_status"] = CONNECT_ANSWERED if joined else CONNECT_MISSED
    # Compare-and-set: only the state we just read may be overwritten, so a repeat changes nothing.
    query = db.table(CALLS).update(update).eq("id", row["id"]).eq("tenant_id", row["tenant_id"])
    query = query.eq("hangup_reason", reason) if placeholder else query.eq("status", DIALING)
    seen = row.get("connect_status")
    query = query.is_("connect_status", "null") if seen is None else query.eq("connect_status", seen)
    if not query.execute().data:
        return None

    if result == INTERESTED and connect != CONNECT_ANSWERED:  # they already talked to a telecaller: no call-back
        put_in_callback_list(db, row)
    return True


def put_in_callback_list(db, row: dict) -> None:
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
            db.table("leads").select("assigned_to, segment, call_status, converted_at")
            .eq("id", lead_id).eq("tenant_id", tenant_id).maybe_single().execute()
        )
        found = (lead.data if lead else None) or {}
        if found and not found.get("assigned_to"):
            maybe_assign_lead(lead_id, tenant_id, found.get("segment"), None, reason="bulk_call_interested")
        # A call-back now really exists, so the lead says so. The same rule as a telecaller's own
        # "call back later" (routes/follow_ups.py): a closed or converted customer keeps their status.
        # Last on purpose: the label is the least important write here, so it must not block the others.
        if found and found.get("call_status") not in CLOSED_LEAD_STATUSES and not found.get("converted_at"):
            db.table("leads").update({"call_status": "callback"}).eq("id", lead_id).eq("tenant_id", tenant_id).execute()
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
        # "new", not "callback": at this moment nobody knows whether they will talk to a telecaller.
        # put_in_callback_list sets "callback" if and when a call-back is really made.
        new = {"phone": f"+{phone}", "source": "manual", "score": score, "segment": segment,
               "tenant_id": tenant_id, "call_status": "new"}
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
