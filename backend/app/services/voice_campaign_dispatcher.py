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
    CONNECT_RINGING, DIALING, DONE, HEALTH, INTERESTED, NO_ANSWER, ON_CALLBACK, ON_CONNECT, QUEUED, RUNNING, SCHEDULED, STOPPED,
    ENDED_NO_REPORT_AFTER, KEY_STOP, LIVE_ENDED, STUCK_AFTER, STUCK_AFTER_CONNECT, get_bulk_calls_config, is_blocked, key_action, month_start_utc, phone_forms, within_calling_hours,
)

from app.services.voice_campaign_results import classify, mark_do_not_call, put_in_callback_list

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
    health = _Health(db, stamp)
    for campaign, row in _take_turns(db, campaigns, free):
        try:
            started += await _dial(db, campaign, row, stamp, health)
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
_BROKEN_SETTING_STATUS = {401, 403}             # of those, the ones a person must fix (429 and "unreachable" pass by themselves)
_THIS_NUMBER_STATUS = {400, 404, 422}           # Piopiy looked at this one number and said no


class _Health:
    """The one voice_dispatch_health row: is Bulk Calls blocked by a broken setting? Read at most once per
    pass. Any trouble reading or writing it is logged (exception type only) and never breaks the pass.
    Example: the token breaks at 10:00 -> blocked_since 10:00, kept by the 10:01 and 10:02 passes; the first
    call that goes out after the fix clears it."""

    def __init__(self, db, stamp: str):
        self.db, self.stamp = db, stamp
        self._set: bool | None = None  # None = not read yet (or unreadable): never assume

    def _is_set(self) -> bool | None:
        if self._set is None:
            try:
                rows = self.db.table(HEALTH).select("blocked_since").eq("id", 1).execute().data or []
                self._set = bool(rows and rows[0].get("blocked_since"))
            except Exception as exc:
                logger.warning("bulk calls: health row unreadable (%s)", type(exc).__name__)
        return self._set

    def blocked(self, reason: str) -> None:
        """A broken setting stopped a call from being sent. Keeps the first blocked_since."""
        try:
            table = self.db.table
            if self._is_set() is not True:  # compare-and-set on NULL: the first time stays the first time
                first = table(HEALTH).update({"blocked_since": self.stamp, "reason": reason, "updated_at": self.stamp}
                                             ).eq("id", 1).is_("blocked_since", "null").execute().data
                if first:
                    self._set = True
                    return
            table(HEALTH).update({"reason": reason, "updated_at": self.stamp}).eq("id", 1).execute()
            self._set = True
        except Exception as exc:
            logger.warning("bulk calls: health row not written (%s)", type(exc).__name__)

    def clear(self) -> None:
        """A call request went out: calls are flowing. Writes only when the row says blocked."""
        if self._is_set() is not True:
            return
        try:
            self.db.table(HEALTH).update({"blocked_since": None, "reason": None, "updated_at": self.stamp}
                                         ).eq("id", 1).execute()
            self._set = False
        except Exception as exc:
            logger.warning("bulk calls: health row not cleared (%s)", type(exc).__name__)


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
    """Close calls that will never send their report. Three rules, on the handful of rows still 'dialing':
      - Piopiy said "ended" over ENDED_NO_REPORT_AFTER ago (a live event): the call is over for certain.
      - 'dialing' for over STUCK_AFTER: it never sent anything.
      - one joined to a telecaller may talk for 15 minutes, so without an "ended" it waits
        STUCK_AFTER_CONNECT (Ravi, 10 min in: kept).
    A key that means "I want a person" on this campaign keeps its meaning; anything else -> unanswered."""
    live = (db.table(CALLS)
            .select("id, tenant_id, campaign_id, lead_id, phone, name, digits, connect_status, dialed_at, "
                    "live_status, live_ended_at")
            .eq("status", DIALING).execute().data or [])
    stuck = [row for row in live if _is_stuck(row, now)]
    if not stuck:
        return
    campaigns = _campaigns_of(db, [row for row in stuck if row.get("digits")])
    for row in stuck:
        connect = row.get("connect_status")
        # A saved key that asks for a person proves they answered and want a call. Losing the report must
        # not lose them: Ravi pressed 1, Lakshmi did not pick up, the report never came -> still
        # interested, and still in the call-back list (unless they did talk).
        campaign = campaigns.get((row["campaign_id"], row["tenant_id"]))
        wants_a_person = classify("answered", row.get("digits"), campaign) == INTERESTED
        update = {"status": CALL_DONE, "result": INTERESTED if wants_a_person else NO_ANSWER,
                  "hangup_reason": "no_report", "ended_at": now.isoformat()}
        if connect == CONNECT_RINGING:
            update["connect_status"] = CONNECT_MISSED  # nobody told us they talked
        closed = (db.table(CALLS).update(update).eq("id", row["id"]).eq("tenant_id", row["tenant_id"])
                  .eq("status", DIALING).execute().data)  # status filter: a report landing at the same instant wins
        if closed and wants_a_person and connect != CONNECT_ANSWERED:
            put_in_callback_list(db, row)
        # The last chance for "press 9 to stop" when both the key press's write and the report were lost.
        if closed and campaign and key_action(campaign, row.get("digits")) == KEY_STOP:
            mark_do_not_call(db, row)


def _is_stuck(row: dict, now: datetime) -> bool:
    if row.get("live_status") == LIVE_ENDED and _older_than(row.get("live_ended_at"), now, ENDED_NO_REPORT_AFTER):
        return True  # the person's side is over, so a joined call is over too
    if not _older_than(row.get("dialed_at"), now, STUCK_AFTER):
        return False
    return row.get("connect_status") not in CONNECT_LIVE or _older_than(row.get("dialed_at"), now, STUCK_AFTER_CONNECT)


def _campaigns_of(db, rows: list[dict]) -> dict:
    """{(campaign id, tenant id): key settings} for the rows whose key press has to be read. Keyed with the
    tenant so a row can only ever be judged by its own client's campaign."""
    ids = sorted({row["campaign_id"] for row in rows})
    if not ids:
        return {}
    try:
        found = db.table(CAMPAIGNS).select("id, tenant_id, on_interested, key_actions").in_("id", ids).execute().data or []
    except Exception as exc:  # then only key 1 counts, the rule before migration 361
        logger.warning("bulk calls: campaign keys unreadable for the sweep (%s)", type(exc).__name__)
        return {}
    return {(c["id"], c["tenant_id"]): c for c in found}


def _older_than(stamp: str | None, now: datetime, age) -> bool:
    """True when `stamp` (an ISO time from the database) is more than `age` before `now`."""
    try:
        return datetime.fromisoformat(stamp) < now - age
    except (TypeError, ValueError):
        return True  # unreadable time: treat it as old rather than hold a line forever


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


def _start_due(db, scheduled: list[dict], now: datetime) -> list[dict]:
    """Start the scheduled campaigns whose time has come. Returns the ones this pass started.
    Outside calling hours nothing starts: the campaign stays scheduled for the next pass inside hours.
    The update only matches while the status is still 'scheduled', so two passes cannot both start it
    (and a Stop pressed at the same instant stands).
    Example: "Pongal offer" for Monday 10:00 IST: the 09:59 pass leaves it, the 10:00 pass sets it running."""
    if not scheduled or not within_calling_hours(now):
        return []
    started = []
    for campaign in scheduled:
        try:
            if datetime.fromisoformat(campaign["scheduled_for"]) > now:
                continue
            begun = db.table(CAMPAIGNS).update({"status": RUNNING, "started_at": now.isoformat()}
                                               ).eq("id", campaign["id"]).eq("tenant_id", campaign["tenant_id"]
                                                                              ).eq("status", SCHEDULED).execute().data
            if begun:
                started.append({**campaign, "status": RUNNING, "started_at": now.isoformat()})
                logger.info("voice campaign %s: scheduled start, now running", campaign["id"])
        except Exception as exc:  # one campaign's trouble must not stop the others; type only, never the message
            logger.warning("voice campaign %s: scheduled start failed (%s)", campaign.get("id"), type(exc).__name__)
    return started


def _review_campaigns(db, now: datetime) -> list[dict]:
    """Start due scheduled campaigns, then stop or finish running ones that should not go on.
    Returns the ones still running. One read covers both (most minutes nothing is scheduled or running)."""
    rows = (db.table(CAMPAIGNS).select("*").in_("status", [RUNNING, SCHEDULED]).order("started_at")
            .execute().data or [])
    running = [c for c in rows if c.get("status") == RUNNING]
    running += _start_due(db, [c for c in rows if c.get("status") == SCHEDULED], now)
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
                      .gt("billed_seconds", 0).gte("ended_at", month_start_utc(now)))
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


async def _dial(db, campaign: dict, row: dict, stamp: str, health: _Health | None = None) -> int:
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
    if row.get("contact_values"):
        extra["values"] = row["contact_values"]  # Ravi's {"city": "Madurai"} rides along as call variables
    try:
        request_id = await piopiy_client.start_call(
            caller_id=campaign["caller_id"], to_number=row["phone"],
            audio_url=campaign["audio_url"], call_row_id=row["id"], **extra)
    except piopiy_client.PiopiyError as err:
        logger.warning("Piopiy did not take the call to ...%s: %s %s", last4, err.status, err.detail)
        if err.detail in _NOT_SENT or err.status in _NOT_SENT_STATUS:
            _hand_back(db, row)  # nobody was phoned: this person keeps their place in the queue
            if health and (err.detail == "not_configured" or err.status in _BROKEN_SETTING_STATUS):
                health.blocked("not_configured" if err.detail == "not_configured" else f"http_{err.status}")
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
    if health:
        health.clear()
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
