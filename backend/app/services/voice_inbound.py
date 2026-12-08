"""Bulk Calls: a customer calls the Bulk Calls number back (migration 387).

Example: Ravi missed Astro Tamil's "Pongal offer" call at 10:05 and rings 917948568665 at 13:20.
  13:20:00  Piopiy asks our Answer URL what to do ({"from": Ravi, "to": 917948568665})   -> answer()
            917948568665 is Astro Tamil's (app_settings 'bulk_calls'); the last campaign that rang Ravi from it
            is Pongal. One voice_inbound_calls row is saved and Ravi goes on the Interested call-back list.
            Piopiy plays Astro Tamil's call-back greeting, then the Pongal recording.
  13:20:40  Ravi presses a key                                                            -> handle_keypress()
            It means what it meant on Pongal: 1 on a 'connect' campaign rings a free telecaller; the stop key
            marks him do-not-call and cancels the call-back. Anything else: hang up (he is already on the list).
  13:21:05  The call report, tagged vc_in=<row id>                                       -> record_report()
Meena, never called, hears Astro Tamil's newest campaign and becomes a new lead.

Piopiy signs nothing (routes/voice_campaign_hooks.py): the business comes from the number that was dialled,
never from the message, and a key press or report must carry the row's own phone number.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

from app.db.supabase import get_supabase
from app.services.piopiy_client import build_connect_step, build_inbound_steps
from app.services.voice_campaign_common import (
    CALLED_BACK, CALLS, CAMPAIGNS, INBOUND_CALLS, KEY_CONNECT, KEY_STOP, PHONE_RE, RECORDINGS, SETTINGS_KEY, is_blocked,
    key_action, normalize_phone, phone_forms,
)
from app.services.voice_campaign_connect import pick_free_telecaller
from app.services.voice_campaign_results import (
    _give_lead_to, _int, _money, _text, mark_do_not_call, put_in_callback_list,
)

logger = logging.getLogger(__name__)

ANSWERED, DONE = "answered", "done"  # voice_inbound_calls.status
_CAMPAIGN_COLUMNS = "id, tenant_id, name, audio_url, caller_id, on_interested, key_actions, deleted_at, created_at"
_ROW_COLUMNS = "id, tenant_id, campaign_id, lead_id, phone, status, digits, connect_phone, connect_cost_inr"
_CALLED_LOOKBACK = 20   # the person's newest call rows looked at to find the campaign that rang them
_NEWEST_LOOKBACK = 50   # a client's newest campaigns looked at to find one with a recording
MAX_CALL_RUPEES = 500   # no real incoming call costs this much: a bigger bill is a forged or broken report


def answer(payload: dict, *, later=None) -> list[dict] | None:
    """The steps Piopiy runs for an incoming call, or None for "hang up" (a number no client uses for Bulk Calls,
    Bulk Calls off, no campaign with a recording, a stranger on a number two clients share).
    `later` runs the call-back work after the reply is sent: the caller hears silence until Piopiy has an answer."""
    db = get_supabase()
    run = later or (lambda job: job())
    number = re.sub(r"\D", "", str(payload.get("to") or ""))
    if not PHONE_RE.match(number):
        return None
    tenant_ids = tenants_for_caller_id(db, number)
    if not tenant_ids:
        return None
    caller = normalize_phone(str(payload.get("from") or ""))
    campaign = pick_campaign(db, tenant_ids, caller, number)
    if not campaign:
        return None
    row, new = _save_row(db, campaign, caller, payload) if caller else (None, False)
    if new:  # a retried Answer message for the same call reuses its row and makes no second call-back
        run(lambda: _put_on_callback_list(db, row))
    return build_inbound_steps(audio_url=campaign["audio_url"], row_id=row["id"] if row else None,
                               greeting_url=greeting_url(db, campaign["tenant_id"]))


def tenants_for_caller_id(db, number: str) -> list[str]:
    """Every client whose Bulk Calls is on with this caller id. Usually one; two only if an operator gave two
    clients the same number (operator.py warns about that)."""
    rows = db.table("app_settings").select("tenant_id, value").eq("key", SETTINGS_KEY).execute().data or []
    found = []
    for r in rows:
        try:
            data = json.loads(r.get("value") or "{}")
        except (TypeError, ValueError):
            continue
        if (isinstance(data, dict) and data.get("enabled") is True and r.get("tenant_id")
                and re.sub(r"\D", "", str(data.get("caller_id") or "")) == number):
            found.append(r["tenant_id"])
    return found


def pick_campaign(db, tenant_ids: list[str], caller: str | None, number: str) -> dict | None:
    """The campaign whose recording the caller hears: the newest one that rang them from this number, else the
    newest one of the client that rang them, else (nobody rang them) the newest one of the ONLY client using this
    number. Example: Pongal rang Ravi today, New year rang him on 2 Dec -> Pongal, though New year is newer."""
    if caller:
        called = (db.table(CALLS).select("campaign_id, tenant_id, dialed_at").eq("phone", caller)
                  .in_("tenant_id", tenant_ids).order("dialed_at", desc=True, nullsfirst=False)
                  .limit(_CALLED_LOOKBACK).execute().data or [])
        called = [c for c in called if c.get("dialed_at")]   # a queued row never rang them
        if called:
            ids = list(dict.fromkeys(c["campaign_id"] for c in called))
            playable = {c["id"]: c for c in _playable(db.table(CAMPAIGNS).select(_CAMPAIGN_COLUMNS)
                                                      .in_("id", ids).in_("tenant_id", tenant_ids), number)}
            for c in called:
                if c["campaign_id"] in playable:
                    return playable[c["campaign_id"]]
            return _newest(db, called[0]["tenant_id"], number)
    if len(tenant_ids) != 1:
        return None  # a shared number and a stranger: nothing says whose customer they are
    return _newest(db, tenant_ids[0], number)


def _newest(db, tenant_id: str, number: str) -> dict | None:
    query = (db.table(CAMPAIGNS).select(_CAMPAIGN_COLUMNS).eq("tenant_id", tenant_id)
             .order("created_at", desc=True).limit(_NEWEST_LOOKBACK))
    found = _playable(query, number)
    return found[0] if found else None


def _playable(query, number: str) -> list[dict]:
    """Campaigns from this number that are not deleted and have a recording (an AI campaign has none)."""
    return [c for c in (query.execute().data or [])
            if c.get("caller_id") == number and not c.get("deleted_at")
            and str(c.get("audio_url") or "").startswith("https://")]


def greeting_url(db, tenant_id: str) -> str | None:
    """The client's call-back greeting: the ONE saved recording they marked (migration 387), or None."""
    rows = (db.table(RECORDINGS).select("audio_url").eq("tenant_id", tenant_id).eq("callback_greeting", True)
            .is_("deleted_at", "null").limit(1).execute().data or [])
    url = str((rows[0] if rows else {}).get("audio_url") or "")
    return url if url.startswith("https://") else None


def _save_row(db, campaign: dict, caller: str, payload: dict) -> tuple[dict | None, bool]:
    """The incoming call's row, and whether it is new. Piopiy may send the same call twice (a slow reply): the
    second gets the first one's row (unique index on piopiy_uuid). A failed write still plays the recording:
    the caller must not hear silence."""
    tenant_id = campaign["tenant_id"]
    piopiy_uuid = _text(payload.get("uuid") or payload.get("call_id"), 80)
    try:
        if piopiy_uuid:
            seen = (db.table(INBOUND_CALLS).select(_ROW_COLUMNS).eq("tenant_id", tenant_id)
                    .eq("piopiy_uuid", piopiy_uuid).limit(1).execute().data or [])
            if seen:
                return seen[0], False
        saved = db.table(INBOUND_CALLS).insert({
            "tenant_id": tenant_id, "campaign_id": campaign["id"], "phone": caller, "status": ANSWERED,
            "connect_cost_inr": 0, "piopiy_uuid": piopiy_uuid,
        }).execute().data
        return (saved[0], True) if saved else (None, False)
    except Exception as exc:  # the type only: a database error can quote the phone number
        logger.warning("bulk calls: incoming call not saved for tenant %s: %s", tenant_id, type(exc).__name__)
        return None, False


def _put_on_callback_list(db, row: dict) -> None:
    """The call-back, made as soon as they ring: it must not wait for a report that may never find the row.
    Someone who asked never to be called hears the recording but gets no call-back. Never raises."""
    try:
        leads = (db.table("leads").select("id, do_not_call, opted_out, call_status").eq("tenant_id", row["tenant_id"])
                 .in_("phone", phone_forms(row["phone"])).is_("deleted_at", "null").limit(1).execute().data or [])
        lead = leads[0] if leads else None
        if lead and is_blocked(lead):
            return
        if lead:
            db.table(INBOUND_CALLS).update({"lead_id": lead["id"]}).eq("id", row["id"]) \
                .eq("tenant_id", row["tenant_id"]).execute()
        put_in_callback_list(db, {**row, "lead_id": lead["id"] if lead else None},
                             calls_table=INBOUND_CALLS, event=CALLED_BACK)
    except Exception as exc:
        logger.warning("bulk calls: incoming call %s got no call-back: %s", row["id"], type(exc).__name__)


def handle_keypress(row_id: str, payload: dict, *, later=None) -> list[dict] | None:
    """A key pressed during an incoming call. It means what it meant on the campaign (key_action, the same rule
    as the calls we place). Returns the steps to run (ring a telecaller), or None for "hang up". The first key
    wins. Example: Ravi presses 1 on Pongal (a 'connect' campaign), Lakshmi is free -> ring Lakshmi."""
    db = get_supabase()
    run = later or (lambda job: job())
    row = _load(db, row_id)
    digits = str(payload.get("digits") or payload.get("dtmf") or "").strip()[:8]
    if not row or not digits or row.get("digits") or not _same_person(row, payload):
        return None
    won = (db.table(INBOUND_CALLS).update({"digits": digits}).eq("id", row["id"]).eq("tenant_id", row["tenant_id"])
           .is_("digits", "null").execute().data)
    if not won:
        return None  # a repeat of the same press
    campaign = _campaign(db, row)
    action = key_action(campaign, digits)
    if action == KEY_STOP:
        run(lambda: _stop_calling(db, row))
        return None
    if action == KEY_CONNECT:
        return _ring_telecaller(db, row, campaign, run)
    return None  # 1 on a call-back or AI campaign, or a key with no meaning: already on the call-back list


def _ring_telecaller(db, row: dict, campaign: dict, later) -> list[dict] | None:
    """Ring ONE free telecaller (the lead's own one first). Nobody free -> hang up; the call-back already exists.
    The telecaller is not marked busy for the calls Anril places: a rare overlap rings her twice, never more."""
    try:
        lead = None
        if row.get("lead_id"):
            found = (db.table("leads").select("assigned_to").eq("id", row["lead_id"])
                     .eq("tenant_id", row["tenant_id"]).maybe_single().execute())
            lead = found.data if found else None
        owner = (lead or {}).get("assigned_to")
        telecaller = pick_free_telecaller(db, row["tenant_id"], prefer_caller_id=owner)
        if not telecaller or not PHONE_RE.match(str(campaign.get("caller_id") or "")):
            return None
        claimed = (db.table(INBOUND_CALLS).update({"connect_phone": telecaller["phone"]}).eq("id", row["id"])
                   .eq("tenant_id", row["tenant_id"]).is_("connect_phone", "null").execute().data)
        if not claimed:
            return None
        if row.get("lead_id") and not owner:
            later(lambda: _give_lead_to(db, row["lead_id"], row["tenant_id"], telecaller, row["id"]))
        return [build_connect_step(caller_id=campaign["caller_id"], to_number=telecaller["phone"],
                                   call_row_id=row["id"], tag="vc_in")]
    except Exception as exc:
        logger.warning("bulk calls: incoming call %s, telecaller not rung: %s", row["id"], type(exc).__name__)
        return None


def _stop_calling(db, row: dict) -> None:
    """The campaign's stop key: never phoned again, and the call-back this call made is cancelled."""
    mark_do_not_call(db, row, INBOUND_CALLS)
    try:
        lead_id = row.get("lead_id") or (_load(db, row["id"]) or {}).get("lead_id")
        if lead_id:
            db.table("follow_up_jobs").update({"status": "canceled"}).eq("tenant_id", row["tenant_id"]) \
                .eq("lead_id", lead_id).eq("voice_campaign_id", row["campaign_id"]).eq("status", "pending").execute()
    except Exception as exc:
        logger.warning("bulk calls: incoming call %s, call-back not cancelled: %s", row["id"], type(exc).__name__)


def record_report(row_id: str, payload: dict) -> bool:
    """The call report for an incoming call (tagged vc_in). The caller's side closes the row with its seconds and
    rupees; the telecaller's side (leg b) adds what ringing her cost. Each lands once: True only the first time."""
    db = get_supabase()
    row = _load(db, row_id)
    if not row:
        return False
    voice = (payload.get("billing") or {}).get("voice") or {}
    variables = payload.get("variables") if isinstance(payload.get("variables"), dict) else {}
    # The telecaller's side: Piopiy's leg, or the tag we put on the connect step (same rule as the calls we place).
    if str(payload.get("leg") or "").strip().lower() == "b" or variables.get("vc_leg") == "b":
        phone = re.sub(r"\D", "", str(payload.get("to") or ""))
        if not row.get("connect_phone") or phone != row["connect_phone"] or float(row.get("connect_cost_inr") or 0):
            return False
        cost = min(_money(voice.get("billed_amount")), MAX_CALL_RUPEES)
        return bool(db.table(INBOUND_CALLS).update({"connect_cost_inr": cost}).eq("id", row["id"])
                    .eq("tenant_id", row["tenant_id"]).eq("connect_cost_inr", 0).execute().data)
    if not _same_person(row, payload):
        return False
    end = ((payload.get("timestamps") or {}).get("end") or {}).get("utc_iso")
    update = {"status": DONE, "billed_seconds": _int(voice.get("billed_sec")),
              "cost_inr": min(_money(voice.get("billed_amount")), MAX_CALL_RUPEES),
              "ended_at": _text(end, 40) or datetime.now(timezone.utc).isoformat()}
    return bool(db.table(INBOUND_CALLS).update(update).eq("id", row["id"]).eq("tenant_id", row["tenant_id"])
                .eq("status", ANSWERED).execute().data)


def _load(db, row_id: str) -> dict | None:
    found = db.table(INBOUND_CALLS).select(_ROW_COLUMNS).eq("id", row_id).maybe_single().execute()
    return found.data if found and found.data else None


def _campaign(db, row: dict) -> dict:
    found = (db.table(CAMPAIGNS).select("on_interested, caller_id, key_actions").eq("id", row["campaign_id"])
             .eq("tenant_id", row["tenant_id"]).maybe_single().execute())
    return (found.data if found else None) or {}


def _same_person(row: dict, payload: dict) -> bool:
    """The caller's number must be the row's. On an incoming call the caller is "from"; "to" is accepted too,
    because Piopiy's key-press message for incoming calls is not documented."""
    if row["phone"] in (normalize_phone(str(payload.get("from") or "")), normalize_phone(str(payload.get("to") or ""))):
        return True
    logger.warning("bulk calls: incoming call %s, message for a different phone number dropped", row["id"])
    return False
