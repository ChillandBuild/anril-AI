"""Bulk Calls dispatcher: decides which queued call starts next.

Piopiy lets our WHOLE account hold only settings.piopiy_max_concurrent calls (default 4) at once,
all clients together. Call results arrive later by webhook (voice_campaign_results.py).

Example: AstroTamil starts a campaign for 118 leads at 7:00 pm IST. Another client already has
1 call in flight. A pass finds 4 - 1 = 3 free lines and starts the 3 oldest queued AstroTamil
rows. Each later pass fills whatever lines the finished calls freed, until the 118 are done.
If a second campaign is running too, the two take turns: A, B, A, B.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from app.config import settings
from app.config_dynamic import SettingReadError
from app.db.supabase import get_supabase
from app.services.voice_campaign_common import (
    CALLS, CAMPAIGNS, CALL_DONE, CANCELLED, CONNECT_ANSWERED, CONNECT_LIVE, CONNECT_MAX_CALL_SECONDS, CONNECT_MISSED,
    CONNECT_RINGING, DIALING, DONE, INTERESTED, IST, NO_ANSWER, ON_CALLBACK, ON_CONNECT, QUEUED, RUNNING, STOPPED, STUCK_AFTER, STUCK_AFTER_CONNECT,
    get_bulk_calls_config, is_blocked, phone_forms, within_calling_hours,
)

from app.services.voice_campaign_results import classify, put_in_callback_list

logger = logging.getLogger(__name__)

_LOCK = asyncio.Lock()  # one pass at a time inside this process


async def dispatch_once(now: datetime | None = None) -> int:
    """One pass. Returns how many calls were started."""
    if _LOCK.locked():
        return 0
    async with _LOCK:
        return await _pass(now or datetime.now(timezone.utc))


async def _pass(now: datetime) -> int:
    db, stamp = get_supabase(), now.isoformat()
    _sweep_stuck(db, now)
    campaigns = _review_campaigns(db, now)
    if not campaigns or not within_calling_hours(now):
        return 0
    free = settings.piopiy_max_concurrent - _in_flight(db)
    if free <= 0:
        return 0
    started = 0
    for campaign, row in _take_turns(db, campaigns, free):
        try:
            started += await _dial(db, campaign, row, stamp)
        except _StopPass as stop:
            logger.warning("bulk calls: pass stopped early (%s); the next pass tries again", stop)
            break
    return started


class _StopPass(Exception):
    """Piopiy is not taking calls right now (down, busy, or our key is wrong). Trying the next
    person would fail the same way, so the pass ends and the queue waits for the next one."""


# What a refusal tells us about THIS person vs about Piopiy as a whole.
_NOT_SENT = {"not_configured", "unreachable"}   # no call was placed, for sure
_NOT_SENT_STATUS = {401, 403, 429}              # wrong key / no credit / all lines busy: same
_THIS_NUMBER_STATUS = {400, 404, 422}           # Piopiy looked at this one number and said no


def _count(query) -> int:
    return query.limit(1).execute().count or 0


def _in_flight(db) -> int:
    """Piopiy lines in use right now, all clients together. A call joined to a telecaller uses a second
    line (the telecaller's mobile is its own call). Example: 3 dialing, one joined -> 4 lines."""
    dialing = _count(db.table(CALLS).select("id", count="exact").eq("status", DIALING))
    joined = _count(db.table(CALLS).select("id", count="exact").eq("status", DIALING)
                    .in_("connect_status", list(CONNECT_LIVE)))
    return dialing + joined


def _sweep_stuck(db, now: datetime) -> None:
    """A call 'dialing' for over STUCK_AFTER never sent its report: close it. Nobody pressed 1 -> unanswered.
    One joined to a telecaller may legitimately talk for 15 minutes, so it waits STUCK_AFTER_CONNECT
    (Ravi, 10 min in: kept)."""
    cutoff = (now - STUCK_AFTER).isoformat()
    stuck = (db.table(CALLS).select("id, tenant_id, campaign_id, lead_id, phone, name, digits, connect_status, dialed_at")
             .eq("status", DIALING).lt("dialed_at", cutoff).execute().data or [])
    for row in stuck:
        connect = row.get("connect_status")
        if connect in CONNECT_LIVE and not _older_than(row.get("dialed_at"), now, STUCK_AFTER_CONNECT):
            continue
        # A saved press of 1 proves the person answered and wants a call. Losing the report must not lose
        # them: Ravi pressed 1, Lakshmi did not pick up, the report never came -> still interested, and
        # still in the call-back list (unless they did talk).
        pressed_1 = classify("answered", row.get("digits")) == INTERESTED
        update = {"status": CALL_DONE, "result": INTERESTED if pressed_1 else NO_ANSWER,
                  "hangup_reason": "no_report", "ended_at": now.isoformat()}
        if connect == CONNECT_RINGING:
            update["connect_status"] = CONNECT_MISSED  # nobody told us they talked
        closed = (db.table(CALLS).update(update).eq("id", row["id"]).eq("tenant_id", row["tenant_id"])
                  .eq("status", DIALING).execute().data)  # status filter: a report landing at the same instant wins
        if closed and pressed_1 and connect != CONNECT_ANSWERED:
            put_in_callback_list(db, row)


def _older_than(stamp: str | None, now: datetime, age) -> bool:
    """True when `stamp` (an ISO time from the database) is more than `age` before `now`."""
    try:
        return datetime.fromisoformat(stamp) < now - age
    except (TypeError, ValueError):
        return True  # unreadable time: treat it as old rather than hold a line forever


def _month_start_utc(now: datetime) -> str:
    """First instant of this month in India time, as a UTC ISO string."""
    local = now.astimezone(IST)
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()


def _stop(db, campaign: dict, reason: str, now: datetime) -> None:
    tenant = campaign["tenant_id"]
    stopped = db.table(CAMPAIGNS).update(
        {"status": STOPPED, "stop_reason": reason, "finished_at": now.isoformat()}
    ).eq("id", campaign["id"]).eq("tenant_id", tenant).eq("status", RUNNING).execute().data
    if not stopped:
        return  # the client pressed Stop at the same instant: their stop stands
    db.table(CALLS).update({"status": CANCELLED}).eq("campaign_id", campaign["id"]).eq(
        "tenant_id", tenant).eq("status", QUEUED).execute()
    logger.info("voice campaign %s stopped: %s", campaign["id"], reason)


def _review_campaigns(db, now: datetime) -> list[dict]:
    """Stop or finish running campaigns that should not go on. Returns the ones still running."""
    running = db.table(CAMPAIGNS).select("*").eq("status", RUNNING).order("started_at").execute().data or []
    alive = []
    for campaign in running:
        try:
            if _review_one(db, campaign, now):
                alive.append(campaign)
        except SettingReadError:
            # The database hiccuped. "Could not read the switch" is not "switched off": leave the
            # campaign as it is and start nothing for it until the next pass.
            logger.warning("voice campaign %s: settings unreadable, skipped this pass", campaign["id"])
        except Exception:  # one client's trouble must not stop every other client's calls
            logger.exception("voice campaign %s: review failed, skipped this pass", campaign["id"])
    return alive


def _review_one(db, campaign: dict, now: datetime) -> bool:
    """Stop or finish this campaign if it should not go on. True when it should keep dialling."""
    tenant, cid = campaign["tenant_id"], campaign["id"]
    config = get_bulk_calls_config(tenant, strict=True)
    if not config.enabled:
        _stop(db, campaign, "switched_off", now)
        return False
    answered = _count(db.table(CALLS).select("id", count="exact").eq("tenant_id", tenant)
                      .gt("billed_seconds", 0).gte("ended_at", _month_start_utc(now)))
    if answered >= config.monthly_answered_cap:
        _stop(db, campaign, "monthly_cap", now)
        return False
    left = _count(db.table(CALLS).select("id", count="exact").eq("campaign_id", cid)
                  .eq("tenant_id", tenant).in_("status", [QUEUED, DIALING]))
    if left == 0:
        db.table(CAMPAIGNS).update({"status": DONE, "finished_at": now.isoformat()}
                                   ).eq("id", cid).eq("tenant_id", tenant).eq("status", RUNNING).execute()
        return False
    return True


def _take_turns(db, campaigns: list[dict], free: int) -> list[tuple[dict, dict]]:
    """One queued row from each campaign in turn, oldest first inside a campaign, up to `free` rows."""
    queues = []
    for campaign in campaigns:
        rows = (db.table(CALLS).select("*").eq("campaign_id", campaign["id"]).eq("tenant_id", campaign["tenant_id"])
                .eq("status", QUEUED).order("created_at").limit(free).execute().data or [])
        if rows:
            queues.append((campaign, rows))
    chosen: list[tuple[dict, dict]] = []
    while queues and len(chosen) < free:
        for campaign, rows in list(queues):
            if len(chosen) >= free:
                break
            chosen.append((campaign, rows.pop(0)))
            if not rows:
                queues.remove((campaign, rows))
    return chosen


async def _dial(db, campaign: dict, row: dict, stamp: str) -> int:
    """Claim one row, ask Piopiy to call it. Returns 1 if the call started, else 0.
    Raises only _StopPass, when the failure is about Piopiy and not about this person."""
    from app.services import piopiy_client

    tenant = row["tenant_id"]
    try:
        # The list was filtered when the campaign was created, maybe days ago. Someone who said
        # stop since then must not be phoned: look again right before dialling.
        if _said_stop(db, row):
            db.table(CALLS).update({"status": CANCELLED, "hangup_reason": "do_not_call"}).eq("id", row["id"]).eq(
                "tenant_id", tenant).eq("status", QUEUED).execute()
            return 0
        claimed = db.table(CALLS).update({"status": DIALING, "dialed_at": stamp}).eq("id", row["id"]).eq(
            "tenant_id", tenant).eq("status", QUEUED).execute().data
        if not claimed:
            return 0  # someone else took it
        # _LOCK covers one server. During a deploy two run side by side and both can see the same
        # free lines, so count again now that our claim is in: over the limit, the row goes back.
        if _in_flight(db) > settings.piopiy_max_concurrent:
            _hand_back(db, row)
            return 0
    except Exception:
        logger.exception("voice call claim failed for row %s", row["id"])
        return 0

    last4 = row["phone"][-4:]
    # A 'connect' campaign keeps the call up for the telecaller's talk: allow 15 minutes, not 3.
    # A missing key (old rows) means callback, which keeps the default.
    extra = {"max_seconds": CONNECT_MAX_CALL_SECONDS} if campaign.get("on_interested", ON_CALLBACK) == ON_CONNECT else {}
    try:
        request_id = await piopiy_client.start_call(
            caller_id=campaign["caller_id"], to_number=row["phone"],
            audio_url=campaign["audio_url"], call_row_id=row["id"], **extra)
    except piopiy_client.PiopiyError as err:
        logger.warning("Piopiy did not take the call to ...%s: %s %s", last4, err.status, err.detail)
        if err.detail in _NOT_SENT or err.status in _NOT_SENT_STATUS:
            _hand_back(db, row)  # nobody was phoned: this person keeps their place in the queue
            raise _StopPass(f"{err.status} {err.detail}") from None
        _fail(db, row, f"start_failed:{err.status}", stamp)
        if err.detail == "bad_input" or err.status in _THIS_NUMBER_STATUS:
            return 0  # only this number is the problem: carry on with the next person
        # Unclear (a timeout, a 5xx): the call may have been placed, so never retry this person
        # ourselves, and do not burn through the rest of the list while Piopiy is unwell.
        raise _StopPass(f"{err.status} {err.detail}") from None
    except Exception:
        logger.warning("Piopiy call to ...%s failed unexpectedly", last4, exc_info=True)
        _fail(db, row, "start_failed:error", stamp)
        raise _StopPass("unexpected error") from None
    try:  # the call IS placed: failing to note its id must not mark it failed
        db.table(CALLS).update({"piopiy_request_id": request_id}).eq("id", row["id"]).eq("tenant_id", tenant).execute()
    except Exception:
        logger.exception("voice call %s: could not save the Piopiy request id", row["id"])
    return 1


def _hand_back(db, row: dict) -> None:
    """Our claim is undone: dialing -> queued. Never raises (the stuck sweep is the safety net)."""
    try:
        db.table(CALLS).update({"status": QUEUED, "dialed_at": None}).eq("id", row["id"]).eq(
            "tenant_id", row["tenant_id"]).eq("status", DIALING).execute()
    except Exception:
        logger.exception("could not hand voice call %s back to the queue", row["id"])


def _said_stop(db, row: dict) -> bool:
    """True when this tenant has a lead with this number marked do-not-call or opted out.
    Deleted leads count too: deleting a lead does not un-say "do not call me"."""
    leads = (db.table("leads").select("do_not_call, opted_out, call_status").eq("tenant_id", row["tenant_id"])
             .in_("phone", phone_forms(row["phone"])).execute().data or [])
    return any(is_blocked(lead) for lead in leads)


def _fail(db, row: dict, reason: str, stamp: str) -> None:
    try:
        db.table(CALLS).update(
            {"status": CALL_DONE, "result": NO_ANSWER, "hangup_reason": reason, "ended_at": stamp}
        ).eq("id", row["id"]).eq("tenant_id", row["tenant_id"]).eq("status", DIALING).execute()
    except Exception:
        logger.exception("could not mark voice call %s failed", row["id"])
