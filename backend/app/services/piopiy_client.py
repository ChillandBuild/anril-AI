"""Ask TeleCMI Piopiy to place one Bulk Calls call. (CHUB click-to-call lives in telecmi_client.py.)

One request per call. Piopiy answers at once with a request id and "call_queued"; what happened on
the call comes back later on the addresses in routes/voice_campaign_hooks.py.

Example: AstroTamil's campaign calls Lakshmi.
  we send   caller_id 917948568665, to_number 919840011223, the recording's address,
            "after a key press, tell https://<our api>/api/v1/voice-campaigns/hooks/<secret>/keypress?row=<row id>"
            and the tag vc_row=<row id> (it comes back on the call report)
  we get    {"request": "2286a39f-…", "message": "call_queued"}

Measured on real calls, 30 Nov 2026:
  - the body below is accepted; the recording must be a web address Piopiy can download (8 kHz WAV proven)
  - a typed sentence for Piopiy to speak (prompt type "say") dropped the call, so only a file is used
  - a separate "play" step before the prompt never played, so the recording is ONE file that ends
    with "press 1 if interested"
  - Piopiy checks the body's shape before the token, so a 400 says nothing about the token
On a laptop (`make dev-backend`, OUTBOUND_MODE=dry_run) the outbound guard answers instead of Piopiy.
"""
from __future__ import annotations

import logging
import re
import uuid

import httpx

from app.config import settings
from app.services.voice_campaign_common import (
    AI_MAX_SECONDS_MIN, CONNECT_MAX_CALL_SECONDS, CONNECT_RING_SECONDS, PHONE_RE, clean_contact_values,
)

logger = logging.getLogger(__name__)

CALL_URL = "https://rest.piopiy.com/v3/voice/pcmo/call"
AGENT_CALL_URL = "https://rest.piopiy.com/v3/voice/agent/call"  # alias /v3/voice/ai/call
AI_AGENT_DOWN = "ai_agent_not_running"  # PiopiyError.detail: no AI program took the call
HOOKS_PATH = "/api/v1/voice-campaigns/hooks"
MIN_SECRET_CHARS = 32      # same floor as routes/voice_campaign_hooks.py checks
RING_SECONDS = 30          # how long the phone rings before "no answer"
MAX_CALL_SECONDS = 180     # a 2-minute recording, one replay, and time to press the key
WAIT_FOR_KEY_SECONDS = 8   # silence after the recording before it is replayed once
# Temporary (9 Dec 2026 test): calls to the Bulk Calls number dropped after one ring with no reason from Piopiy.
# Off = the call-back reply has no param tag step, to see whether param is the step Piopiy refuses. Its cost: that
# call's end report does not name our row, so its talk time is not saved. Back to True once the test is read.
INBOUND_TAG_STEP = False
# Piopiy's "record" step (doc.piopiy.com/piopiy-voice/docs/pcmo-actions/record): recording starts here and runs
# until hang-up, so as the FIRST step it catches the message, the key press and any live talk after a press of 1.
# Dual = the two sides on separate channels, which the call AI needs to tell the telecaller from the lead.
RECORD_STEP = {"action": "record", "format": "mp3", "channels": "dual"}
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


class PiopiyError(Exception):
    """Piopiy did not take the call. status is the HTTP status (0 = we never got an answer)."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"piopiy {status}: {detail}")
        self.status = status
        self.detail = detail


def hook_url(kind: str) -> str:
    """The address Piopiy calls for 'keypress', 'cdr' or 'notify'. Holds the secret: never log it."""
    return f"{(settings.public_base_url or '').rstrip('/')}{HOOKS_PATH}/{settings.piopiy_webhook_secret}/{kind}"


def build_connect_step(*, caller_id: str, to_number: str, call_row_id: str, tag: str = "vc_row") -> dict:
    """The step that rings a telecaller's mobile and joins the live call to it. Sent as the reply to the
    key-press message (proven on real calls, 1 Dec 2026: the second phone rings about 1.5 s later).
    Piopiy treats the telecaller's side as a second call ("leg b") with its own report; whatever is in
    `metadata` comes back as that report's `variables`, which is how the report finds our row.
    Example: Ravi pressed 1 -> ring Lakshmi on 919840011223 for 20 s, showing AstroTamil's number.
    tag "vc_in" instead of "vc_row": the call is one a customer made to us (voice_inbound, migration 387)."""
    return {
        "action": "connect",
        "params": {
            "caller_id": caller_id,
            "strategy": "sequential",
            "options": {"ring_timeout_sec": CONNECT_RING_SECONDS},
            "metadata": {tag: call_row_id, "vc_leg": "b"},
        },
        "endpoints": [{"type": "pstn", "number": to_number}],
    }


def _recorded(pipeline: list[dict]) -> list[dict]:
    """The call's steps, with the record step in front when PIOPIY_RECORD_CALLS is on."""
    return [RECORD_STEP, *pipeline] if settings.piopiy_record_calls else pipeline


def _call_options(max_seconds: int) -> dict:
    """Off: "record": False exactly as before. On: no "record" option at all, so only the documented record
    step asks. options.record = true (8 Dec 2026) was accepted and recorded nothing: it is not in the docs."""
    options = {"max_duration_sec": max_seconds, "ring_timeout_sec": RING_SECONDS}
    return options if settings.piopiy_record_calls else {**options, "record": False}


def build_call_body(*, caller_id: str, to_number: str, audio_url: str, call_row_id: str,
                    max_seconds: int = MAX_CALL_SECONDS, values: dict | None = None) -> dict:
    """The request body. `values` are the person's extra columns from the uploaded file; they ride along
    as call variables and our own vc_row tag always wins.
    Example: values {"city": "Madurai"} -> variables {"city": "Madurai", "vc_row": "<row id>"}."""
    return {
        "caller_id": caller_id,
        "to_number": to_number,
        "app_id": settings.piopiy_app_id,
        "pipeline": _recorded([{
            "action": "play_get_input",
            "prompt": {"type": "file", "file_name": audio_url},
            "input": ["dtmf"],
            "dtmf": {"max_digits": 1, "first_digit_timeout": WAIT_FOR_KEY_SECONDS},
            "retries": {"max": 1},
            "on_result": {"type": "url", "url": f"{hook_url('keypress')}?row={call_row_id}"},
        }]),
        "options": _call_options(max_seconds),
        "variables": {**(clean_contact_values(values) or {}), "vc_row": call_row_id},
    }


def build_inbound_steps(*, audio_url: str, row_id: str | None, greeting_url: str | None) -> list[dict]:
    """What Piopiy plays when a customer calls a Bulk Calls number back (the reply to the Answer URL, migration 387).
    param tags the call so its report finds our row; then the record step (when PIOPIY_RECORD_CALLS is on),
    the client's call-back greeting, and the campaign recording waiting for one key.
    Example: Ravi rings back -> [param vc_in=<row>, play "thanks-for-calling.mp3", play_get_input "pongal.mp3"].
    No row (a caller we cannot save, a landline) -> no param, and the key-press address carries no row.
    Unproven (8 Dec 2026): a separate play step before the prompt never played on 30 Nov, before the account was
    activated. The 9 Dec test call decides; if it still does not play, the two files are joined instead."""
    keypress = f"{hook_url('inbound-keypress')}?row={row_id}" if row_id else hook_url("inbound-keypress")
    steps = [{"action": "param", "data": {"vc_in": row_id}}] if row_id and INBOUND_TAG_STEP else []
    steps += _recorded(
        ([{"action": "play", "file_name": greeting_url}] if greeting_url else [])
        + [{
            "action": "play_get_input",
            "prompt": {"type": "file", "file_name": audio_url},
            "input": ["dtmf"],
            "dtmf": {"max_digits": 1, "first_digit_timeout": WAIT_FOR_KEY_SECONDS},
            "retries": {"max": 1},
            "on_result": {"type": "url", "url": keypress},
        }])
    return steps


async def start_call(*, caller_id: str, to_number: str, audio_url: str, call_row_id: str,
                     max_seconds: int = MAX_CALL_SECONDS, values: dict | None = None) -> str:
    """Place one call. Returns Piopiy's request id. Raises PiopiyError; never retries.
    max_seconds caps the whole call: 180 for a plain campaign, CONNECT_MAX_CALL_SECONDS (900) when a
    press of 1 joins the person to a telecaller, so the talk is not cut at 3 minutes.
    values: the person's extra columns (voice_campaign_calls.contact_values), sent as call variables."""
    _check_ready()
    if not (PHONE_RE.match(caller_id or "") and PHONE_RE.match(to_number or "")
            and (audio_url or "").startswith("https://") and _UUID_RE.match(call_row_id or "")):
        raise PiopiyError(0, "bad_input")

    if not (MAX_CALL_SECONDS <= max_seconds <= CONNECT_MAX_CALL_SECONDS):
        raise PiopiyError(0, "bad_input")

    body = build_call_body(caller_id=caller_id, to_number=to_number, audio_url=audio_url, call_row_id=call_row_id,
                           max_seconds=max_seconds, values=values)
    return await _post(CALL_URL, body, call_row_id)


# ---------------------------------------------------------------- the AI agent (migration 362)

def build_agent_call_body(*, caller_id: str, to_number: str, agent_id: str, call_row_id: str,
                          max_seconds: int, values: dict | None = None) -> dict:
    """An AI-agent call: Piopiy rings the person and hands the answered call to our AI program (the worker
    registered for `agent_id`). Piopiy refuses any field not listed here (measured 1 Dec 2026).
    Example: Ravi, "Pongal offer", 5 minutes -> variables {"city": "Madurai", "vc_row": "<row id>"}."""
    return {
        "caller_id": caller_id,
        "to_number": to_number,
        "agent_id": agent_id,
        "variables": {**(clean_contact_values(values) or {}), "vc_row": call_row_id},
        "options": {"max_duration_sec": max_seconds, "ring_timeout_sec": RING_SECONDS},
    }


def build_agent_join_step(*, agent_id: str, call_row_id: str) -> dict:
    """The reply to a press of 1 on a campaign that hands it to the AI: join the live call to our AI agent.
    Piopiy's own SDK rules list an endpoint of type "agent"; no example of it on a real call yet (slice A7)."""
    return {
        "action": "connect",
        "params": {"metadata": {"vc_row": call_row_id, "vc_leg": "ai"}},
        "endpoints": [{"type": "agent", "id": agent_id}],
    }


def build_telecaller_call_body(*, caller_id: str, to_number: str, telecaller_number: str, call_row_id: str,
                               values: dict | None = None) -> dict:
    """The "AI is down: ring a telecaller" choice: call the person with no recording and join them straight to
    the telecaller Anril already claimed. Same connect step a press of 1 uses, here as the call's only step."""
    return {
        "caller_id": caller_id,
        "to_number": to_number,
        "app_id": settings.piopiy_app_id,
        "pipeline": _recorded([build_connect_step(caller_id=caller_id, to_number=telecaller_number,
                                                  call_row_id=call_row_id)]),
        "options": _call_options(CONNECT_MAX_CALL_SECONDS),
        "variables": {**(clean_contact_values(values) or {}), "vc_row": call_row_id},
    }


async def start_agent_call(*, caller_id: str, to_number: str, agent_id: str | None, call_row_id: str,
                           max_seconds: int, values: dict | None = None) -> str:
    """Place one AI-agent call. Raises PiopiyError(..., AI_AGENT_DOWN) when no AI program is there to take it
    (no agent id set, or Piopiy answers that the agent is not running): the dispatcher then runs the
    campaign's "if the AI is down" choice."""
    _check_ready()
    if not _UUID_RE.match(agent_id or ""):
        raise PiopiyError(0, AI_AGENT_DOWN)
    if not (PHONE_RE.match(caller_id or "") and PHONE_RE.match(to_number or "") and _UUID_RE.match(call_row_id or "")
            and AI_MAX_SECONDS_MIN <= max_seconds <= CONNECT_MAX_CALL_SECONDS):
        raise PiopiyError(0, "bad_input")
    body = build_agent_call_body(caller_id=caller_id, to_number=to_number, agent_id=agent_id,
                                 call_row_id=call_row_id, max_seconds=max_seconds, values=values)
    return await _post(AGENT_CALL_URL, body, call_row_id)


async def start_telecaller_call(*, caller_id: str, to_number: str, telecaller_number: str, call_row_id: str,
                                values: dict | None = None) -> str:
    _check_ready()
    if not (PHONE_RE.match(caller_id or "") and PHONE_RE.match(to_number or "")
            and PHONE_RE.match(telecaller_number or "") and _UUID_RE.match(call_row_id or "")):
        raise PiopiyError(0, "bad_input")
    body = build_telecaller_call_body(caller_id=caller_id, to_number=to_number, telecaller_number=telecaller_number,
                                      call_row_id=call_row_id, values=values)
    return await _post(CALL_URL, body, call_row_id)


# ---------------------------------------------------------------- sending

def _check_ready() -> None:
    if not (settings.piopiy_token and settings.piopiy_app_id and settings.public_base_url
            and len(settings.piopiy_webhook_secret or "") >= MIN_SECRET_CHARS):
        raise PiopiyError(0, "not_configured")  # a short secret counts as none: its hooks would 404 anyway


async def _post(url: str, body: dict, call_row_id: str) -> str:
    """Send one call request. Returns Piopiy's request id or raises PiopiyError; never retries."""
    headers = {"Authorization": f"Bearer {settings.piopiy_token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(url, json=body, headers=headers)
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        # We never reached Piopiy, so no call was placed: the caller may safely try this person again.
        logger.warning("piopiy: unreachable for call row %s (%s)", call_row_id, type(exc).__name__)
        raise PiopiyError(0, "unreachable") from None
    except (httpx.LocalProtocolError, httpx.UnsupportedProtocol, httpx.InvalidURL) as exc:
        # The request could not even be built, so nothing left this server and no call was placed. It is
        # a broken setting (1 Dec 2026: a line break in the token made an Authorization header that cannot
        # be sent), so it gets the label of a missing one: the person goes back in the queue and the pass
        # stops. Must sit above httpx.HTTPError: the first two are kinds of it and would be read as "sent".
        logger.warning("piopiy: request could not be built for call row %s (%s), check the Piopiy settings",
                       call_row_id, type(exc).__name__)
        raise PiopiyError(0, "not_configured") from None
    except httpx.HTTPError as exc:
        # Sent, but no reply came back: Piopiy may or may not have placed the call.
        logger.warning("piopiy: no answer for call row %s (%s)", call_row_id, type(exc).__name__)
        raise PiopiyError(0, "network") from None

    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise PiopiyError(response.status_code, "bad_reply")
    if data.get("dry_run") is True:
        return f"DRYRUN-{uuid.uuid4().hex}"
    if response.status_code >= 300:
        said = str(data.get("error") or data.get("message") or "refused")
        if "agent_not_running" in said.lower().replace(" ", "_"):
            raise PiopiyError(response.status_code, AI_AGENT_DOWN)  # our AI program is not connected
        raise PiopiyError(response.status_code, said[:80])
    request_id = data.get("request")
    if not request_id:
        raise PiopiyError(response.status_code, "no_request_id")
    return str(request_id)[:80]
