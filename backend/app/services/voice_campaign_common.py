"""Bulk Calls (Call IQ > Bulk Calls): the names every part of the feature shares.

Tables (migration 357, live name 355_voice_campaigns): voice_campaigns, voice_campaign_calls.
Live connect (migration 360): a press of 1 can ring a free telecaller's mobile and join the two.

Who owns what:
  piopiy_client.py             ask Piopiy to place one call
  voice_campaign_dispatcher.py decide which queued call goes next (4 at a time, account-wide)
  voice_campaign_results.py    turn Piopiy's key-press + call-report messages into a result
  voice_campaign_connect.py    live connect: which telecaller is free to be rung
  routes/voice_campaigns.py    what the client's screen calls
  routes/voice_campaign_hooks.py  what Piopiy calls

Per-client switch lives in app_settings under the key 'bulk_calls' (JSON), set by an operator:
  {"enabled": true, "caller_id": "917948568665", "monthly_answered_cap": 2000}
Example: AstroTamil has enabled=true and its own TeleCMI number; a client without the row sees the
tab switched off and cannot create a campaign.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.config_dynamic import get_setting, get_setting_strict
from app.services.call_rules import now_ist, within_calling_hours as _rules_within

logger = logging.getLogger(__name__)

CAMPAIGNS = "voice_campaigns"
CALLS = "voice_campaign_calls"
BATCHES = "voice_campaign_batches"   # each list of people that entered a campaign (migration 370)
AUDIO_BUCKET = "voice-campaign-audio"
SETTINGS_KEY = "bulk_calls"

# voice_campaigns.status
DRAFT, RUNNING, STOPPED, DONE = "draft", "running", "stopped", "done"
SCHEDULED = "scheduled"  # migration 361: created, waiting for voice_campaigns.scheduled_for
# voice_campaign_calls.status
QUEUED, DIALING, CALL_DONE, CANCELLED = "queued", "dialing", "done", "cancelled"
# voice_campaign_calls.result
INTERESTED, NOT_INTERESTED, NO_ANSWER = "interested", "not_interested", "no_answer"

# Live connect (migration 360). voice_campaigns.on_interested: what a press of 1 does.
#   callback = the person lands in the telecaller call-back list (the only behaviour before 360)
#   connect  = the call stays up and a free telecaller's mobile rings; nobody free or nobody picks up -> callback
ON_CALLBACK, ON_CONNECT = "callback", "connect"
# voice_campaign_calls.connect_status: empty until a 1 is pressed on a 'connect' campaign.
# Example (AstroTamil, "New year offer"): Ravi presses 1 -> 'ringing' (Lakshmi's mobile rings) ->
# 'answered' (they talked) or 'missed' (20 s, nobody picked up). 'none_free' = no telecaller could be rung.
CONNECT_RINGING, CONNECT_ANSWERED, CONNECT_MISSED, CONNECT_NONE_FREE = "ringing", "answered", "missed", "none_free"
CONNECT_LIVE = (CONNECT_RINGING, CONNECT_ANSWERED)  # the telecaller's line is in use: a second Piopiy call
CONNECT_RING_SECONDS = 20          # how long the telecaller's mobile rings (measured 1 Dec 2026: obeyed exactly)
CONNECT_MAX_CALL_SECONDS = 900     # whole call on a 'connect' campaign: recording + up to ~14 min of talk

# Migration 361. Tables next to the two above.
RECORDINGS = "voice_recordings"        # a client's saved recordings (upload once, pick in any campaign)
HEALTH = "voice_dispatch_health"       # ONE row for the whole account: are calls going out?
INBOUND_CALLS = "voice_inbound_calls"  # migration 387: calls a customer made TO a Bulk Calls number
# How a call-back started: the front of its note (follow_up_jobs.message_preview) on the Interested page.
PRESSED_ONE = "Pressed 1"     # pressed 1 on a call we placed
CALLED_BACK = "Called back"   # rang the Bulk Calls number back (voice_inbound, migration 387)
# voice_campaigns.key_actions: what keys OTHER than 1 do. Key 1 always follows on_interested.
# Example: {"2": "callback", "9": "stop"} -> Meena presses 2: call-back list. Arun presses 9: never phoned again.
KEY_CONNECT, KEY_CALLBACK, KEY_STOP = "connect", "callback", "stop"
KEY_ACTIONS = (KEY_CONNECT, KEY_CALLBACK, KEY_STOP)
# voice_campaign_calls.live_status, from Piopiy's live events for the person's side. Forward only.
LIVE_RINGING, LIVE_ANSWERED, LIVE_ENDED = "ringing", "answered", "ended"
LIVE_ORDER = {None: 0, LIVE_RINGING: 1, LIVE_ANSWERED: 2, LIVE_ENDED: 3}
# Piopiy said "ended" but the report never came: close the call after this long instead of STUCK_AFTER.
ENDED_NO_REPORT_AFTER = timedelta(minutes=2)
MAX_CONTACT_VALUES = 5                 # extra columns kept per person from an uploaded file
_VALUE_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,29}$")  # Piopiy's rule for a variable name, capped at 30
RESERVED_VALUE_KEYS = ("vc_row", "vc_leg", "vc_in")  # our own tags on a call: a file column may not replace them

# Migration 362: the AI agent. voice_campaigns.mode: how a call starts. on_interested 'ai': press 1 hands the
# person to the AI. Example: "Pongal offer" (mode ai) talks from the first second; "New year offer" (mode
# recording, on_interested ai) plays the recording and a press of 1 joins Ravi to the AI.
MODE_RECORDING, MODE_AI = "recording", "ai"
ON_AI = "ai"
KEY_AI = "ai"                          # what key 1 means on a campaign whose on_interested is 'ai'
AI_CALLS = "voice_ai_calls"            # one row per AI conversation: the meter and the transcript
# voice_campaigns.ai_settings.handover / on_ai_down (the client picks per campaign)
HANDOVER_WARM, HANDOVER_BLIND = "warm", "blind"
AI_DOWN_PAUSE, AI_DOWN_RECORDING, AI_DOWN_TELECALLER, AI_DOWN_SECOND = "pause", "recording", "telecaller", "second_agent"
AI_DOWN_CHOICES = (AI_DOWN_PAUSE, AI_DOWN_RECORDING, AI_DOWN_TELECALLER, AI_DOWN_SECOND)
AI_MAX_SECONDS_DEFAULT, AI_MAX_SECONDS_MIN, AI_MAX_SECONDS_MAX = 300, 60, 900
DEFAULT_AI_MONTHLY_MINUTES_CAP = 500
# voice_campaign_calls.call_kind: what was really placed (an AI-down fallback can differ from the mode)
KIND_RECORDING, KIND_AI, KIND_TELECALLER = "recording", "ai", "telecaller"
# The client's Call AI page (app_settings, JSON), separate from the WhatsApp setup so a calls-only client
# can use it. Example: {"about": "AstroTamil: horoscope reports...", "products": "Marriage match Rs 499",
# "questions": "Q: Is it in Tamil? A: Yes", "tone": "warm, respectful, Tanglish", "never": "never promise
# results", "voice": "Kore", "transcript": "full"}
CALL_AI_PROFILE_KEY = "call_ai_profile"
TRANSCRIPT_FULL, TRANSCRIPT_SUMMARY, TRANSCRIPT_NONE = "full", "summary", "none"
TRANSCRIPT_CHOICES = (TRANSCRIPT_FULL, TRANSCRIPT_SUMMARY, TRANSCRIPT_NONE)
CALL_AI_TEXT_FIELDS = {"about": 1500, "products": 3000, "questions": 4000, "tone": 600, "never": 800}
DEFAULT_AI_VOICE = "Kore"
# Every prebuilt voice Gemini's live audio models offer (Prem: "any voice the provider offers").
AI_VOICES = ("Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede", "Callirrhoe", "Autonoe",
             "Enceladus", "Iapetus", "Umbriel", "Algieba", "Despina", "Erinome", "Algenib", "Rasalgethi",
             "Laomedeia", "Achernar", "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird", "Zubenelgenubi",
             "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat")

IST = timezone(timedelta(hours=5, minutes=30))
SECONDS_PER_CALL_ESTIMATE = 45     # for the "about 22 min" line on the confirm step
# A call may ring 30 s and then run 180 s (piopiy_client.RING_SECONDS + MAX_CALL_SECONDS). Sweeping sooner
# would free the line of a call that is still live and let a 5th one start.
STUCK_AFTER = timedelta(minutes=5)  # a call 'dialing' longer than this never sent its report
# A call joined to a telecaller may legitimately run CONNECT_MAX_CALL_SECONDS (15 min): give it 20.
STUCK_AFTER_CONNECT = timedelta(minutes=20)
DEFAULT_MONTHLY_ANSWERED_CAP = 2000

PHONE_RE = re.compile(r"^[1-9][0-9]{6,15}$")        # any full number: used for the caller id (can be a landline)
INDIA_MOBILE_RE = re.compile(r"^91[6-9][0-9]{9}$")  # the only numbers we phone: one shared account pays for every call


@dataclass(frozen=True)
class BulkCallsConfig:
    enabled: bool
    caller_id: str | None
    monthly_answered_cap: int
    ai_enabled: bool = False                       # operator-only (migration 362); never on while Bulk Calls is off
    ai_monthly_minutes_cap: int = DEFAULT_AI_MONTHLY_MINUTES_CAP


def get_bulk_calls_config(tenant_id: str, strict: bool = False) -> BulkCallsConfig:
    """This client's Bulk Calls switch. Missing or broken setting = switched off.
    strict=True raises SettingReadError when the database could not be read, so the dispatcher can
    skip a pass instead of treating a hiccup as "switched off" and cancelling a running campaign."""
    raw = (get_setting_strict if strict else get_setting)(SETTINGS_KEY, tenant_id=tenant_id)
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        logger.warning("bulk_calls setting is not valid JSON for tenant %s", tenant_id)
        data = {}
    if not isinstance(data, dict):
        data = {}
    caller_digits = re.sub(r"\D", "", str(data.get("caller_id") or ""))
    caller_id = caller_digits if PHONE_RE.match(caller_digits) else None
    cap = _int_or(data.get("monthly_answered_cap"), DEFAULT_MONTHLY_ANSWERED_CAP)
    ai_cap = _int_or(data.get("ai_monthly_minutes_cap"), DEFAULT_AI_MONTHLY_MINUTES_CAP)
    enabled = bool(data.get("enabled")) and caller_id is not None
    return BulkCallsConfig(
        enabled=enabled,
        caller_id=caller_id,
        monthly_answered_cap=max(cap, 0),
        ai_enabled=enabled and data.get("ai_enabled") is True,
        ai_monthly_minutes_cap=max(ai_cap, 0),
    )


def _int_or(value, default: int) -> int:
    """A whole number from a setting, or the default when it is missing or not a number. Example: "600" -> 600."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


BULK_CALLS_FEATURE = "bulk_calls"


def with_bulk_calls_feature(features: list[str], tenant_id: str) -> list[str]:
    """/team/me's feature list plus "bulk_calls" when this client's switch is on, so the Call IQ menu shows the
    row only to clients the Anril team turned it on for. Display only: every route still checks the switch.
    A settings read that fails leaves the row hidden rather than failing /team/me (every page load uses it)."""
    out = [f for f in features if f != BULK_CALLS_FEATURE]
    try:
        config = get_bulk_calls_config(tenant_id)
    except Exception:
        logger.warning("bulk_calls switch unreadable for /team/me, tenant %s", tenant_id, exc_info=True)
        return out
    if config.enabled and config.caller_id:
        out.append(BULK_CALLS_FEATURE)
    return out


def normalize_phone(value: str) -> str | None:
    """'+91 98400 11223' -> '919840011223'. A bare 10-digit Indian mobile gets 91 in front.
    Returns None for anything that is not an Indian mobile: '2125551234' would otherwise be dialled
    as country 212 (Morocco) on the one Piopiy account Anril pays for."""
    digits = re.sub(r"\D", "", value or "").lstrip("0")
    if len(digits) == 10 and digits[0] in "6789":
        digits = "91" + digits
    return digits if INDIA_MOBILE_RE.match(digits) else None


def phone_forms(phone: str) -> list[str]:
    """Every way leads.phone may hold the number on a call row. '919840011223' ->
    ['+919840011223', '919840011223', '9840011223'] (routes/upload.py saves the first form)."""
    return [f"+{phone}", phone, phone[2:]]


def is_blocked(lead: dict) -> bool:
    """A lead we must never phone. Three flags mean it, set by different screens: do_not_call
    (migration 102, what telecalling and follow-ups check), call_status 'dnc', and opted_out (said stop)."""
    return bool(lead.get("do_not_call")) or bool(lead.get("opted_out")) or lead.get("call_status") == "dnc"


# Bulk AI calls never dial outside 9 am-9 pm India time, whatever the business's own calling hours say
# (security review 2026-12-07: hours switched off let the dispatcher dial at 3 am on the shared line).
BULK_EARLIEST = "09:00"
BULK_LATEST = "21:00"


def bulk_window(rules: dict) -> tuple[str, str]:
    """The (start, end) HH:MM window bulk calls use: the business's calling hours cut to 9 am-9 pm.
    Hours off, or hours wholly outside 9-9, -> 9 am-9 pm. Example: 06:00-23:30 -> ("09:00", "21:00");
    10:00-18:00 -> ("10:00", "18:00")."""
    if not rules["calling_hours_on"]:
        return BULK_EARLIEST, BULK_LATEST
    start = max(rules["calling_start"], BULK_EARLIEST)
    end = min(rules["calling_end"], BULK_LATEST)
    return (start, end) if start < end else (BULK_EARLIEST, BULK_LATEST)


def within_calling_hours(rules: dict, now: datetime | None = None) -> bool:
    """True when a bulk call may start now: inside bulk_window (India time, end exclusive).
    Example: hours 10:00-18:00, 6:30 pm -> False; hours off, 3 am -> False."""
    start, end = bulk_window(rules)
    return _rules_within({"calling_start": start, "calling_end": end}, now)


def next_calling_start(rules: dict, now: datetime | None = None) -> datetime | None:
    """When calls may next go out, or None when they may go out right now.
    Examples (hours 9 am-9 pm, IST): 2 Dec 9:16 pm -> 3 Dec 9:00 am; 3 Dec 12:30 am -> 3 Dec 9:00 am; 3:00 pm -> None."""
    if within_calling_hours(rules, now):
        return None
    local = now_ist(now)
    start = datetime.strptime(bulk_window(rules)[0], "%H:%M").time()
    day = local.date() if local.time() < start else local.date() + timedelta(days=1)
    return datetime.combine(day, start, tzinfo=IST)


def _clock_label(hhmm: str) -> str:
    h, m = (int(x) for x in hhmm.split(":"))
    suffix = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12} {suffix}" if m == 0 else f"{h12}:{m:02d} {suffix}"


def calling_hours_label(rules: dict) -> str:
    """The bulk-call hours as a client reads them. Examples: "9 am to 9 pm", "10:30 am to 6 pm"."""
    start, end = bulk_window(rules)
    return f"{_clock_label(start)} to {_clock_label(end)}"


# Why a running campaign is not dialing anyone right now (the results card shows it).
WAIT_AFTER_HOURS = "after_hours"   # outside this business's calling hours (India time): the dispatcher holds its calls
WAIT_OUR_SIDE = "our_side"         # voice_dispatch_health: a broken setting has stopped calls for over 2 minutes
WAIT_LINES_BUSY = "lines_busy"     # all Piopiy lines are in use, by any client


def pick_waiting_reason(after_hours: bool, our_side: bool, lines_busy: bool) -> str | None:
    """The ONE reason the client sees when several hold their calls at once, or None when nothing does.
    Order: the clock first (it holds every call anyway and is the only one with a sure end time), then our
    side (the client can do nothing), then busy lines (over in a minute or two).
    Example: 9:16 pm and Piopiy also refusing calls -> after_hours (calls resume at that business's own start time)."""
    if after_hours:
        return WAIT_AFTER_HOURS
    if our_side:
        return WAIT_OUR_SIDE
    return WAIT_LINES_BUSY if lines_busy else None


def estimate_minutes(people: int, at_a_time: int) -> int:
    """How long a campaign takes. Example: 118 people, 4 at a time -> 22 minutes."""
    if people <= 0:
        return 0
    return max(1, round(people * SECONDS_PER_CALL_ESTIMATE / max(at_a_time, 1) / 60))


def clean_contact_values(raw) -> dict | None:
    """Extra values for one person, made safe to store and to send to Piopiy as call variables.
    Keeps at most MAX_CONTACT_VALUES pairs; a key must be a plain name ('city', 'amount_due'); a value is
    cut to 100 characters; our own tags (vc_row, vc_leg) can never be replaced. Nothing usable -> None.
    Example: {"city": " Madurai ", "amount due": "1200", "vc_row": "x"} -> {"city": "Madurai"}."""
    if not isinstance(raw, dict):
        return None
    clean: dict[str, str] = {}
    for key, value in raw.items():
        if len(clean) >= MAX_CONTACT_VALUES:
            break
        if not isinstance(key, str) or not _VALUE_KEY_RE.match(key) or key in RESERVED_VALUE_KEYS:
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            continue
        text = str(value).strip()[:100]
        if text:
            clean[key] = text
    return clean or None


def clean_key_actions(raw) -> dict | None:
    """voice_campaigns.key_actions made safe: single keys 0, 2-9 (never 1) mapped to a known action.
    Example: {"2": "callback", "9": "stop", "1": "stop", "x": "callback"} -> {"2": "callback", "9": "stop"}."""
    if not isinstance(raw, dict):
        return None
    clean = {key: action for key, action in raw.items()
             if isinstance(key, str) and len(key) == 1 and key in "023456789" and action in KEY_ACTIONS}
    return clean or None


def key_action(campaign: dict | None, digits: str | None) -> str | None:
    """What the pressed key means on this campaign: 'connect', 'callback', 'stop', 'ai', or None (no meaning).
    Key 1 follows on_interested ('ai' since migration 362); other keys follow key_actions.
    Example (on_interested 'connect', key_actions {"2": "callback", "9": "stop"}):
      "1" -> 'connect'   "2" -> 'callback'   "9" -> 'stop'   "5" -> None   None -> None"""
    digit = (digits or "").strip()
    if digit == "1":
        on_interested = (campaign or {}).get("on_interested")
        return {ON_CONNECT: KEY_CONNECT, ON_AI: KEY_AI}.get(on_interested, KEY_CALLBACK)
    return (clean_key_actions((campaign or {}).get("key_actions")) or {}).get(digit)


def clean_call_ai_profile(raw) -> dict:
    """The Call AI page's settings made safe: every text field present (trimmed, capped), a known voice and a
    known transcript choice. Example: {"about": "  AstroTamil  ", "voice": "Bogus"} ->
    {"about": "AstroTamil", "products": "", ..., "voice": "Kore", "transcript": "summary"}."""
    data = raw if isinstance(raw, dict) else {}
    clean = {key: str(data.get(key) or "").strip()[:limit] for key, limit in CALL_AI_TEXT_FIELDS.items()}
    clean["voice"] = data.get("voice") if data.get("voice") in AI_VOICES else DEFAULT_AI_VOICE
    clean["transcript"] = data.get("transcript") if data.get("transcript") in TRANSCRIPT_CHOICES else TRANSCRIPT_SUMMARY
    return clean


def get_call_ai_profile(tenant_id: str) -> dict:
    """This client's Call AI page, cleaned. A missing or broken setting reads as an empty page."""
    raw = get_setting(CALL_AI_PROFILE_KEY, tenant_id=tenant_id)
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        logger.warning("call_ai_profile setting is not valid JSON for tenant %s", tenant_id)
        data = {}
    return clean_call_ai_profile(data)


def month_start_utc(now: datetime) -> str:
    """First instant of this month in India time, as a UTC ISO string: where "this month" starts for the
    monthly limit and the usage tiles. Example: 1 Dec 2026 18:00 IST -> '2026-11-30T18:30:00+00:00'."""
    local = now.astimezone(IST)
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
