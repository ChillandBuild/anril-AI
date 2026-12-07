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
    WAIT_AFTER_HOURS, next_calling_start, pick_waiting_reason,
    AI_DOWN_RECORDING, AI_DOWN_SECOND, AI_DOWN_TELECALLER, AI_MAX_SECONDS_DEFAULT, KEY_AI, KIND_AI, KIND_RECORDING,
    KIND_TELECALLER, MODE_AI, ON_AI,
)

from app.services.call_rules import get_rules
from app.services.voice_ai_meter import minutes_used as ai_minutes_used
from app.services.voice_campaign_results import (
    claim_free_telecaller, classify, mark_do_not_call, put_in_callback_list,
)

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
    rules_of = _rules_reader(db)  # each client's calling hours, read once per pass
    campaigns = [c for c in _review_campaigns(db, now, rules_of)
                 if within_calling_hours(rules_of(c["tenant_id"]), now)]  # a client outside its own hours is skipped
    if not campaigns:
        return 0
    free = settings.piopiy_max_concurrent - _in_flight(db)
    if free <= 0:
        return 0
    started = 0
    health = _Health(db, stamp)
    paused: set[str] = set()  # AI campaigns whose AI is down and whose choice is "pause": skipped this pass
    for campaign, row in _take_turns(db, campaigns, free):
        if campaign["id"] in paused:
            continue
        try:
            started += await _dial(db, campaign, row, stamp, health, paused)
        except _StopPass as stop:
            logger.warning("bulk calls: pass stopped early (%s); the next pass tries again", stop)
            break
    return started


def _rules_reader(db):
    """tenant id -> that client's call rules, read from the database the first time and remembered for the rest
    of the pass, so a client with 500 queued leads costs one read, not 500."""
    cache: dict[str, dict] = {}

    def rules_of(tenant_id: str) -> dict:
        if tenant_id not in cache:
            cache[tenant_id] = get_rules(db, tenant_id)
        return cache[tenant_id]
    return rules_of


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


def waiting_reason(db, tenant_id: str, our_side: bool, now: datetime | None = None) -> dict | None:
    """Why this client's calls are held right now: {"reason": ..., "resumes_at": ISO or None}, or None.
    our_side: the route's _is_paused (the health row, blocked over 2 minutes, so a blip is not shown).
    The screen asks, so it is worked out on read and never stored: at 9:00 am the next refresh finds nothing.
    A failed read counts as "not that reason", so the results page always loads.
    Example: 9:16 pm IST, hours 9 am-9 pm -> {"reason": "after_hours", "resumes_at": "2026-12-03T09:00:00+05:30"}."""
    now = now or datetime.now(timezone.utc)
    resumes = next_calling_start(get_rules(db, tenant_id), now)
    lines_busy = False
    try:
        lines_busy = _in_flight(db) >= settings.piopiy_max_concurrent
    except Exception as exc:
        logger.warning("bulk calls: line count unreadable for the waiting reason (%s)", type(exc).__name__)
    reason = pick_waiting_reason(resumes is not None, our_side, lines_busy)
    if reason is None:
        return None
    return {"reason": reason, "resumes_at": resumes.isoformat() if reason == WAIT_AFTER_HOURS else None}


def _sweep_stuck(db, now: datetime) -> None:
    """Close calls that will never send their report. Three rules, on the handful of rows still 'dialing':
      - Piopiy said "ended" over ENDED_NO_REPORT_AFTER ago (a live event): the call is over for certain.
      - 'dialing' for over STUCK_AFTER: it never sent anything.
      - one joined to a telecaller may talk for 15 minutes, so without an "ended" it waits
        STUCK_AFTER_CONNECT (Ravi, 10 min in: kept).
    A key that means "I want a person" on this campaign keeps its meaning; anything else -> unanswered."""
    live = (db.table(CALLS)
            .select("id, tenant_id, campaign_id, lead_id, phone, name, digits, connect_status, dialed_at, "
                    "live_status, live_ended_at, call_kind, ai_verdict")
            .eq("status", DIALING).execute().data or [])
    # Only rows past the short wait (or already ended) can be stuck; read the key settings of those with a key.
    maybe = [row for row in live if _is_stuck(row, now, long_call=False)]
    if not maybe:
        return
    campaigns = _campaigns_of(db, [row for row in maybe if row.get("digits")])
    stuck = [row for row in maybe
             if _is_stuck(row, now, long_call=_long_call(row, campaigns.get((row["campaign_id"], row["tenant_id"]))))]
    if not stuck:
        return
    for row in stuck:
        connect = row.get("connect_status")
        # A saved key that asks for a person proves they answered and want a call. Losing the report must
        # not lose them: Ravi pressed 1, Lakshmi did not pick up, the report never came -> still
        # interested, and still in the call-back list (unless they did talk).
        campaign = campaigns.get((row["campaign_id"], row["tenant_id"]))
        wants_a_person = classify("answered", row.get("digits"), campaign, row.get("ai_verdict")) == INTERESTED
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


def _is_stuck(row: dict, now: datetime, long_call: bool) -> bool:
    if row.get("live_status") == LIVE_ENDED and _older_than(row.get("live_ended_at"), now, ENDED_NO_REPORT_AFTER):
        return True  # the person's side is over, so a joined call is over too
    if not _older_than(row.get("dialed_at"), now, STUCK_AFTER):
        return False
    return not long_call or _older_than(row.get("dialed_at"), now, STUCK_AFTER_CONNECT)


def _long_call(row: dict, campaign: dict | None) -> bool:
    """A call that may rightly talk past STUCK_AFTER: joined to a telecaller, an AI conversation (up to 15 min),
    or a recording call whose press of 1 went to the AI. Ravi, 7 min into a talk with the AI: kept."""
    return (row.get("connect_status") in CONNECT_LIVE or row.get("call_kind") in (KIND_AI, KIND_TELECALLER)
            or key_action(campaign, row.get("digits")) == KEY_AI)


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


def _start_due(db, scheduled: list[dict], now: datetime, rules_of) -> list[dict]:
    """Start the scheduled campaigns whose time has come. Returns the ones this pass started.
    Outside its own client's calling hours a campaign does not start: it stays scheduled for the next pass inside hours.
    The update only matches while the status is still 'scheduled', so two passes cannot both start it
    (and a Stop pressed at the same instant stands).
    Example: "Pongal offer" for Monday 10:00 IST: the 09:59 pass leaves it, the 10:00 pass sets it running."""
    started = []
    for campaign in scheduled:
        try:
            if datetime.fromisoformat(campaign["scheduled_for"]) > now:
                continue
            if not within_calling_hours(rules_of(campaign["tenant_id"]), now):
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


def _review_campaigns(db, now: datetime, rules_of) -> list[dict]:
    """Start due scheduled campaigns, then stop or finish running ones that should not go on.
    Returns the ones still running. One read covers both (most minutes nothing is scheduled or running)."""
    rows = (db.table(CAMPAIGNS).select("*").in_("status", [RUNNING, SCHEDULED]).order("started_at")
            .execute().data or [])
    running = [c for c in rows if c.get("status") == RUNNING]
    running += _start_due(db, [c for c in rows if c.get("status") == SCHEDULED], now, rules_of)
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
    if campaign.get("mode") == MODE_AI:  # a recording campaign whose press of 1 goes to the AI keeps dialling:
        if not config.ai_enabled:        # its presses fall back to the call-back list (voice_campaign_results)
            _stop(db, campaign, "ai_switched_off", now)
            return False
        if ai_minutes_used(db, tenant, month_start_utc(now)) >= config.ai_monthly_minutes_cap:
            _stop(db, campaign, "ai_monthly_cap", now)
            return False
    left = _count(db.table(CALLS).select("id", count="exact").eq("campaign_id", cid)
                  .eq("tenant_id", tenant).in_("status", [QUEUED, DIALING]))
    if left == 0:
        db.table(CAMPAIGNS).update({"status": DONE, "finished_at": now.isoformat()}
                                   ).eq("id", cid).eq("tenant_id", tenant).eq("status", RUNNING).execute()
        # "+ Add numbers" may have queued people between the count and the update: open it again for them
        # (the next pass dials them; a Stop pressed meanwhile stands, as the update only reopens a done one).
        late = _count(db.table(CALLS).select("id", count="exact").eq("campaign_id", cid)
                      .eq("tenant_id", tenant).eq("status", QUEUED))
        if late:
            db.table(CAMPAIGNS).update({"status": RUNNING, "finished_at": None}
                                       ).eq("id", cid).eq("tenant_id", tenant).eq("status", DONE).execute()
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


async def _dial(db, campaign: dict, row: dict, stamp: str, health: _Health | None = None,
                paused: set | None = None) -> int:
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
    try:
        request_id, kind = await _place(db, campaign, row)
    except _AiPaused:
        _hand_back(db, row)  # nobody was phoned: Ravi keeps his place for when the AI is back
        _mark_ai_paused(db, campaign, True)
        if paused is not None:
            paused.add(campaign["id"])
        return 0
    except _NotPlaced as gave_up:
        _close_unplaced(db, row, gave_up.reason, stamp)
        return 0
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
    if kind == KIND_AI and campaign.get("stop_reason") == AI_PAUSED:
        _mark_ai_paused(db, campaign, False)  # the AI took a call again: the banner goes
    try:  # the call IS placed: failing to note its id must not mark it failed
        db.table(CALLS).update({"piopiy_request_id": request_id, "call_kind": kind}).eq("id", row["id"]).eq(
            "tenant_id", tenant).execute()
    except Exception:
        logger.exception("voice call %s: could not save the Piopiy request id", row["id"])
    return 1


# ---------------------------------------------------------------- what is placed (migration 362)

AI_PAUSED = "ai_paused"  # voice_campaigns.stop_reason while a RUNNING campaign waits for the AI to come back


class _AiPaused(Exception):
    """No AI program took the call and the campaign's choice is "pause and retry"."""


class _NotPlaced(Exception):
    """Nothing was placed and nothing will be: the person goes to the call-back list."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _ai_settings(campaign: dict) -> dict:
    return campaign.get("ai_settings") if isinstance(campaign.get("ai_settings"), dict) else {}


def _recording_seconds(campaign: dict) -> int:
    """How long a recording call may run. Plain: 3 min. A press of 1 joined to a telecaller: 15 min.
    A press of 1 handed to the AI: 3 min + the AI's own limit (Pongal offer, 5 min AI -> 8 min), at most 15."""
    from app.services import piopiy_client
    on_interested = campaign.get("on_interested", ON_CALLBACK)
    if on_interested == ON_CONNECT:
        return CONNECT_MAX_CALL_SECONDS
    if on_interested == ON_AI:
        ai_seconds = int(_ai_settings(campaign).get("max_seconds") or AI_MAX_SECONDS_DEFAULT)
        return min(CONNECT_MAX_CALL_SECONDS, piopiy_client.MAX_CALL_SECONDS + ai_seconds)
    return piopiy_client.MAX_CALL_SECONDS


async def _place(db, campaign: dict, row: dict) -> tuple[str, str]:
    """Ask Piopiy for this person's call. Returns (request id, what was placed: recording | ai | telecaller).
    An AI campaign whose AI is not running follows its "if the AI is down" choice. Example, "Pongal offer"
    with choice "recording": agent not running -> Ravi gets today's recording call instead (call_kind
    'recording'). Raises PiopiyError like start_call, _AiPaused or _NotPlaced."""
    from app.services import piopiy_client as pc
    extra = {"values": row["contact_values"]} if row.get("contact_values") else {}  # {"city": "Madurai"}
    who = {"caller_id": campaign["caller_id"], "to_number": row["phone"], "call_row_id": row["id"]}
    if campaign.get("mode") != MODE_AI:
        return await pc.start_call(**who, audio_url=campaign["audio_url"],
                                   max_seconds=_recording_seconds(campaign), **extra), KIND_RECORDING

    ai = _ai_settings(campaign)
    choice = ai.get("on_ai_down")
    agents = [settings.piopiy_ai_agent_id]
    if choice == AI_DOWN_SECOND:
        agents.append(settings.piopiy_ai_second_agent_id)
    for agent_id in agents:
        try:
            return await pc.start_agent_call(**who, agent_id=agent_id, **extra,
                                             max_seconds=int(ai.get("max_seconds") or AI_MAX_SECONDS_DEFAULT)), KIND_AI
        except pc.PiopiyError as err:
            if err.detail != pc.AI_AGENT_DOWN:
                raise
            logger.warning("bulk calls: AI agent not running for campaign %s", campaign["id"])

    if choice == AI_DOWN_RECORDING and campaign.get("audio_url"):
        return await pc.start_call(**who, audio_url=campaign["audio_url"], max_seconds=_recording_seconds(campaign),
                                   **extra), KIND_RECORDING
    if choice == AI_DOWN_TELECALLER:
        telecaller = claim_free_telecaller(db, {**row, "status": DIALING}, lambda job: job())
        if not telecaller:
            raise _NotPlaced("ai_down_none_free")
        try:
            return await pc.start_telecaller_call(**who, telecaller_number=telecaller["phone"], **extra), KIND_TELECALLER
        except pc.PiopiyError:
            _release_telecaller(db, row)  # nobody is on that line: Lakshmi must not stay "busy"
            raise
    raise _AiPaused()


def _release_telecaller(db, row: dict) -> None:
    try:
        db.table(CALLS).update({"connect_status": None, "connect_caller_id": None, "connect_phone": None,
                                "connect_started_at": None}).eq("id", row["id"]).eq("tenant_id", row["tenant_id"]
                                                                                    ).eq("connect_status", CONNECT_RINGING).execute()
    except Exception:
        logger.exception("voice call %s: could not free the telecaller claim", row["id"])


def _close_unplaced(db, row: dict, reason: str, stamp: str) -> None:
    """The AI was down and no telecaller was free: nobody was phoned, so the person goes to the call-back list."""
    try:
        closed = db.table(CALLS).update(
            {"status": CALL_DONE, "result": NO_ANSWER, "hangup_reason": reason, "ended_at": stamp}
        ).eq("id", row["id"]).eq("tenant_id", row["tenant_id"]).eq("status", DIALING).execute().data
        if closed:
            put_in_callback_list(db, row)
    except Exception:
        logger.exception("voice call %s: could not close the call that was not placed", row["id"])


def _mark_ai_paused(db, campaign: dict, on: bool) -> None:
    """The "AI calls are paused" banner: stop_reason 'ai_paused' on a campaign that is still RUNNING (it is
    tried again every pass). Cleared by the first AI call that goes out. Never raises."""
    try:
        query = db.table(CAMPAIGNS).update({"stop_reason": AI_PAUSED if on else None}).eq(
            "id", campaign["id"]).eq("tenant_id", campaign["tenant_id"]).eq("status", RUNNING)
        query = query.is_("stop_reason", "null") if on else query.eq("stop_reason", AI_PAUSED)
        query.execute()
    except Exception as exc:
        logger.warning("voice campaign %s: AI paused note not written (%s)", campaign["id"], type(exc).__name__)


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
