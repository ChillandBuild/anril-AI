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

import json
import logging
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.db.supabase import get_supabase
from app.services.assignment import _assign_to
from app.services.call_wrapup import CLOSED_LEAD_STATUSES
from app.services.notify import notify_user
from app.services.piopiy_client import _UUID_RE, build_agent_join_step, build_connect_step
from app.services.segmentation import new_lead_score_and_segment
from app.services.voice_campaign_common import (
    CALL_DONE, CALLS, CAMPAIGNS, CONNECT_ANSWERED, CONNECT_MISSED, CONNECT_NONE_FREE, CONNECT_RINGING, DIALING,
    INTERESTED, KEY_AI, KEY_CALLBACK, KEY_CONNECT, KEY_STOP, LIVE_ENDED, LIVE_ORDER, LIVE_RINGING, NO_ANSWER, NOT_INTERESTED,
    CALLED_BACK, PHONE_RE, PRESSED_ONE, get_bulk_calls_config, key_action, month_start_utc, normalize_phone,
    phone_forms,
)
from app.services.voice_campaign_connect import pick_free_telecaller

logger = logging.getLogger(__name__)

_CONNECT_TRIES = 3  # telecallers asked for one press of 1 (each try is about half a second of silence)
NO_REPORT = "no_report"  # hangup_reason the dispatcher writes when a call never sent its report
START_FAILED = "start_failed"  # …and the start of the one it writes when asking Piopiy went wrong
PIOPIY_ERROR = "piopiy_error"  # hangup_reason when Piopiy itself ended an answered call (dropped_by_piopiy)
_ROW_FIELDS = ("id, campaign_id, tenant_id, lead_id, phone, name, status, result, digits, hangup_reason, "
               "connect_status, connect_phone, connect_call_id, live_status, piopiy_call_id, ai_verdict, call_kind")
_CAMPAIGN_FIELDS = "on_interested, caller_id, key_actions"
_AUTO_NOTES = (PRESSED_ONE, CALLED_BACK)


def classify(report_status: str | None, digits: str | None, campaign: dict | None = None,
             ai_verdict: str | None = None) -> str:
    """The one rule. Example: ('answered', '1') -> interested; ('answered', None) -> not_interested;
    ('unanswered', '1') -> no_answer (a key press without an answered call cannot be real).
    With the campaign, its other keys count too: key_actions {"2": "callback", "9": "stop"} makes
    ('answered', '2') interested and ('answered', '9') not_interested."""
    if (report_status or "").strip().lower() != "answered":
        return NO_ANSWER
    # The AI agent judged the talk against the campaign's own "interested" rule (migration 362): that wins over
    # a key press. Example: Ravi pressed 1, then told the AI "no, I asked by mistake" -> not_interested.
    if ai_verdict in (INTERESTED, NOT_INTERESTED):
        return ai_verdict
    # A press of 1 handed to the AI (KEY_AI) with no verdict (the AI was down or the call dropped) still
    # asked for a person, so it counts as interested and lands in the call-back list.
    # Interested = the key asks for a person: ring a telecaller now, or the call-back list. With no campaign
    # given only key 1 counts, which is the rule every campaign had before migration 361.
    return INTERESTED if key_action(campaign, digits) in (KEY_CONNECT, KEY_CALLBACK, KEY_AI) else NOT_INTERESTED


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
    run = later or (lambda job: job())
    try:
        campaign = _campaign_of(db, row)
        action = key_action(campaign, row.get("digits"))
        if action == KEY_STOP:  # "press 9 to stop these calls"
            run(lambda: mark_do_not_call(db, row))
            return None
        if action == KEY_AI:
            return _start_ai(db, row)
        return _start_connect(db, row, campaign, run)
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
    if (row["status"] == CALL_DONE and row.get("result") == NOT_INTERESTED
            and classify("answered", digits, _campaign_of(db, row)) == INTERESTED):
        changed = (
            db.table(CALLS).update({"result": INTERESTED})
            .eq("id", row["id"]).eq("tenant_id", row["tenant_id"]).eq("result", NOT_INTERESTED).execute()
        )
        if changed.data:
            put_in_callback_list(db, row)
    return row


def _start_connect(db, row: dict, campaign: dict, later) -> list[dict] | None:
    """Ring ONE free telecaller for a person who just pressed 1. None = hang up; the report that follows
    then makes the usual call-back, because the row says nobody talked to them."""
    if row["status"] != DIALING or row.get("connect_status"):
        return None
    tenant_id = row["tenant_id"]
    # Key 1 on a 'connect' campaign, or another key the campaign mapped to "connect".
    if key_action(campaign, row.get("digits")) != KEY_CONNECT or not PHONE_RE.match(campaign.get("caller_id") or ""):
        return None
    telecaller = claim_free_telecaller(db, row, later)
    if not telecaller:
        return None
    return [build_connect_step(caller_id=campaign["caller_id"], to_number=telecaller["phone"], call_row_id=row["id"])]


def _start_ai(db, row: dict) -> list[dict] | None:
    """Press 1 on a campaign that hands it to the AI: join the live call to our AI agent. None (hang up, and the
    report makes the usual call-back, because key 1 still means "I want a person") when the operator switched
    the AI off, this month's AI minutes are used up, or no agent is set up.
    Example: Ravi presses 1 on "Diwali recording" -> [connect to agent 7c1e...]; the AI greets him by name."""
    from app.services.voice_ai_meter import minutes_used
    agent_id = settings.piopiy_ai_agent_id or ""
    if row["status"] != DIALING or not _UUID_RE.match(agent_id):
        return None
    config = get_bulk_calls_config(row["tenant_id"])
    if not config.ai_enabled:
        return None
    if minutes_used(db, row["tenant_id"], month_start_utc(datetime.now(timezone.utc))) >= config.ai_monthly_minutes_cap:
        logger.info("bulk call %s: AI minutes used up this month, press of 1 goes to the call-back list", row["id"])
        return None
    return [build_agent_join_step(agent_id=agent_id, call_row_id=row["id"])]


def claim_free_telecaller(db, row: dict, later) -> dict | None:
    """Claim ONE free telecaller for this live call (the lead's own one first) and return them, or None after
    noting 'none_free'. Shared by a press of 1 and the AI agent's "hand to a person" (migration 362).
    The claim is the row's connect_status 'ringing' + connect_caller_id; the database allows one live call
    per telecaller (unique index, migration 360), so two calls can never take the same person."""
    tenant_id = row["tenant_id"]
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
    return telecaller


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
    campaign = _campaign_of(db, row) if row.get("digits") else None  # no key pressed: nothing to look up
    # Piopiy cut the call itself before anything was heard: no answer, so "Call again" redials them.
    dropped = not row.get("digits") and not row.get("ai_verdict") and dropped_by_piopiy(payload, row_id=row["id"])
    result = NO_ANSWER if dropped else classify(payload.get("status"), row.get("digits"), campaign, row.get("ai_verdict"))
    update = {
        "status": CALL_DONE,
        "result": result,
        "piopiy_call_id": _text(payload.get("call_id"), 80),
        "billed_seconds": _int(voice.get("billed_sec")),
        "cost_inr": _money(voice.get("billed_amount")),
        "hangup_reason": PIOPIY_ERROR if dropped
        else _text((payload.get("disconnect_info") or {}).get("reason_code"), 80) or "unknown",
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
    # The second chance for "press 9 to stop": the key press may have saved the digit and then lost the
    # do-not-call write (a database blip, a restart). Doing it twice changes nothing.
    if campaign and key_action(campaign, row.get("digits")) == KEY_STOP:
        mark_do_not_call(db, row)
    return True


def dropped_by_piopiy(payload: dict, *, row_id: str) -> bool:
    """True when the report carries a non-empty application_error: Piopiy itself ended the call.
    Measured 3 Dec 2026: a record step on an account without recording -> answered, cut 0.04 s later,
    reason UNKNOWN, application_error set (Piopiy's dashboard: "Recording not enabled"). The text is
    logged (cut to 200) so the next unknown error can be read in our own logs."""
    error = payload.get("application_error")
    if not error:
        return False
    text = error if isinstance(error, str) else json.dumps(error, default=str)
    logger.warning("bulk call %s: Piopiy application error %s", row_id, text[:200])
    return True


def put_in_callback_list(db, row: dict, *, calls_table: str = CALLS, event: str = PRESSED_ONE) -> None:
    """Put this person in the client's telecaller call-back list (the same follow_up_jobs row a
    telecaller's own "call back later" makes). Never raises: the call result is already saved.
    calls_table: where the row lives (an incoming call's row is in voice_inbound_calls); event: the note's start.
    Example: Ravi rang back -> note "Called back on the bulk call: Pongal offer"."""
    tenant_id = row["tenant_id"]
    try:
        lead_id = row.get("lead_id") or _find_or_create_lead(db, row, calls_table)
        if not lead_id:
            return
        campaign = (
            db.table(CAMPAIGNS).select("name, interested_assign")
            .eq("id", row["campaign_id"]).eq("tenant_id", tenant_id).maybe_single().execute()
        )
        found_campaign = (campaign.data if campaign else None) or {}
        name = found_campaign.get("name")
        now = datetime.now(timezone.utc).isoformat()
        tag = {
            "voice_campaign_id": row["campaign_id"], "pressed_one_at": now, "scheduled_for": now,
            "message_preview": f"{event} on the bulk call: {name or 'campaign'}"[:200],
        }
        pending = (
            db.table("follow_up_jobs").select("id, message_preview")
            .eq("tenant_id", tenant_id).eq("lead_id", lead_id)
            .eq("cadence", "callback").eq("status", "pending").limit(1).execute()
        )
        if pending.data:
            # An older call-back already waits: this press pulls it to now (and rearms its alerts), no second row.
            old_note = pending.data[0].get("message_preview") or ""
            if old_note and not old_note.startswith(_AUTO_NOTES):  # keep the telecaller's own note
                tag["message_preview"] = f"{tag['message_preview']} · {old_note}"[:200]
            db.table("follow_up_jobs").update({
                **tag, "due_notified_at": None, "claimable_notified_at": None, "late_alerted_at": None,
                "reminder_notified_at": None,
            }).eq("id", pending.data[0]["id"]).eq("tenant_id", tenant_id).execute()
        else:
            db.table("follow_up_jobs").insert({
                "lead_id": lead_id, "tenant_id": tenant_id, "channel": "phone", "cadence": "callback",
                "status": "pending", **tag,
            }).execute()

        lead = (
            db.table("leads").select("assigned_to, segment, call_status, converted_at, blocked_at")
            .eq("id", lead_id).eq("tenant_id", tenant_id).maybe_single().execute()
        )
        found = (lead.data if lead else None) or {}
        # Only the CAMPAIGN decides (never the client's general auto-assign switch): "shared" leaves
        # them in the pool for any telecaller; "auto" gives them to a free one, or leaves them waiting.
        if found and not found.get("assigned_to") and found_campaign.get("interested_assign") == "auto":
            _give_to_free_telecaller(db, row, lead_id, found, name, event)
        elif found and found.get("assigned_to"):
            _tell_owner(db, row, lead_id, found, name, event)  # Ravi is already Kumar's: Kumar hears it at once
        # A call-back now really exists, so the lead says so. The same rule as a telecaller's own
        # "call back later" (routes/follow_ups.py): a closed or converted customer keeps their status.
        # Last on purpose: the label is the least important write here, so it must not block the others.
        # An older call-back already existed: its own path set the label, so it is left as it was.
        if (found and not pending.data and found.get("call_status") not in CLOSED_LEAD_STATUSES
                and not found.get("converted_at")):
            db.table("leads").update({"call_status": "callback"}).eq("id", lead_id).eq("tenant_id", tenant_id).execute()
    except Exception as exc:  # the result must survive a failed hand-off
        logger.warning("bulk call %s: could not create the call-back for tenant %s: %s", row["id"], tenant_id, exc)


def _give_to_free_telecaller(db, row: dict, lead_id: str, lead: dict, campaign_name: str | None,
                             event: str = PRESSED_ONE) -> None:
    """Campaign set to "give automatically": hand Ravi to a free telecaller and tell them. Nobody free
    (night, everyone on break or busy) -> nothing happens and he waits in the pool. Never raises."""
    tenant_id = row["tenant_id"]
    try:
        telecaller = pick_free_telecaller(db, tenant_id)
        if not telecaller:
            return
        if not _assign_to(db, lead_id, tenant_id, telecaller, reason="bulk_call_interested",
                          method="free_now", notify=False):
            return  # someone else got him first
        _notify_pressed_one(db, row, lead_id, lead, telecaller.get("user_id"), campaign_name, event)
    except Exception as exc:
        logger.warning("bulk call %s: could not give the interested lead to a telecaller: %s", row["id"], exc)


def _tell_owner(db, row: dict, lead_id: str, lead: dict, campaign_name: str | None, event: str = PRESSED_ONE) -> None:
    """Ravi already belongs to Kumar (any campaign setting): the pool alerts skip owned people, so Kumar is
    told here, at once. Never raises."""
    try:
        caller = (
            db.table("callers").select("user_id").eq("id", lead["assigned_to"])
            .eq("tenant_id", row["tenant_id"]).maybe_single().execute()
        )
        _notify_pressed_one(db, row, lead_id, lead, ((caller.data if caller else None) or {}).get("user_id"),
                            campaign_name, event)
    except Exception as exc:
        logger.warning("bulk call %s: could not tell the owner about the press of 1: %s", row["id"], exc)


def _notify_pressed_one(db, row: dict, lead_id: str, lead: dict, user_id: str | None, campaign_name: str | None,
                        event: str = PRESSED_ONE) -> None:
    """Bell + push to the telecaller who now owns Ravi. A blocked person never alerts the team (same as _assign_to).
    Example: "Ravi pressed 1 on Pongal offer. Call now." / "Ravi called back on Pongal offer. Call now." """
    if lead.get("blocked_at") or not user_id:
        return
    who = row.get("name") or "A customer"
    did = event[0].lower() + event[1:]
    notify_user(
        row["tenant_id"], user_id, "bulk_interested_assigned", f"{who} {did}",
        f"{who} {did} on {campaign_name or 'a bulk call'}. Call now. [lead_id:{lead_id}]",
        db=db, push_url="/dashboard/call-iq/bulk-calls/interested",
    )


def _find_or_create_lead(db, row: dict, calls_table: str = CALLS) -> str | None:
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
        db.table(calls_table).update({"lead_id": lead_id}).eq("id", row["id"]).eq("tenant_id", tenant_id).execute()
    return lead_id


def _campaign_of(db, row: dict) -> dict:
    """The few campaign settings a key press depends on. Always this tenant's own campaign."""
    found = (db.table(CAMPAIGNS).select(_CAMPAIGN_FIELDS)
             .eq("id", row["campaign_id"]).eq("tenant_id", row["tenant_id"]).maybe_single().execute())
    return (found.data if found else None) or {}


def mark_do_not_call(db, row: dict, calls_table: str = CALLS) -> None:
    """The person pressed the campaign's "stop calling me" key. Sets the lead's do_not_call flag, the one
    every calling screen already obeys (is_blocked), so no campaign, telecaller or follow-up phones them again.
    Someone from an uploaded file who is not a lead yet becomes one first, or the block would have nowhere
    to live. Never raises: the call result is saved either way."""
    try:
        lead_id = row.get("lead_id") or _find_or_create_lead(db, row, calls_table)
        if lead_id:
            db.table("leads").update({"do_not_call": True}).eq("id", lead_id).eq("tenant_id", row["tenant_id"]).execute()
    except Exception as exc:
        logger.warning("bulk call %s: could not mark do-not-call: %s", row["id"], type(exc).__name__)


def record_live_event(row_id: str, payload: dict) -> bool:
    """One of Piopiy's live messages for the PERSON's side of a call: ringing, answered or ended.
    Saves how far the call has got (forward only: a late 'ringing' never undoes 'answered') and Piopiy's
    id for the call, which is otherwise unknown until the call is over. It never closes a call and never
    sets a result: the report does that. Returns True when something was saved.
    Example: Ravi's phone starts ringing -> live_status 'ringing', ringing_at 10:02:10, piopiy_call_id saved."""
    status = str(payload.get("status") or "").strip().lower()
    if status not in LIVE_ORDER or str(payload.get("leg") or "a").strip().lower() != "a":
        return False
    db = get_supabase()
    row = _load_row(db, row_id)
    if not row or row["status"] != DIALING or not _same_phone(row, payload):
        return False
    seen = row.get("live_status")
    if LIVE_ORDER[status] <= LIVE_ORDER.get(seen, 0):
        return False
    update = {"live_status": status}
    call_id = _text(payload.get("call_id"), 80)
    if call_id and not row.get("piopiy_call_id"):
        update["piopiy_call_id"] = call_id
    if status == LIVE_RINGING:
        update["ringing_at"] = _event_time(payload)
    elif status == LIVE_ENDED:
        update["live_ended_at"] = _event_time(payload)
    # Compare-and-set on the state we read: two events landing together cannot move the call backwards.
    query = (db.table(CALLS).update(update).eq("id", row["id"]).eq("tenant_id", row["tenant_id"])
             .eq("status", DIALING))
    query = query.is_("live_status", "null") if seen is None else query.eq("live_status", seen)
    return bool(query.execute().data)


_EVENT_CLOCK_SLACK = timedelta(minutes=10)


def _event_time(payload: dict) -> str:
    """Piopiy stamps a live message in milliseconds. A missing or silly value, or one over 10 minutes away
    from our own clock, becomes "now": the stuck sweep closes a call 2 minutes after live_ended_at, so a
    forged "ended in 1970" must not be able to close a call that is still going on."""
    now = datetime.now(timezone.utc)
    try:
        stamped = datetime.fromtimestamp(int(payload.get("timestamp_utc_ms")) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return now.isoformat()
    return (stamped if abs(now - stamped) <= _EVENT_CLOCK_SLACK else now).isoformat()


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
