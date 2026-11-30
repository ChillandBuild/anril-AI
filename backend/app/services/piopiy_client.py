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
from app.services.voice_campaign_common import PHONE_RE

logger = logging.getLogger(__name__)

CALL_URL = "https://rest.piopiy.com/v3/voice/pcmo/call"
HOOKS_PATH = "/api/v1/voice-campaigns/hooks"
MIN_SECRET_CHARS = 32      # same floor as routes/voice_campaign_hooks.py checks
RING_SECONDS = 30          # how long the phone rings before "no answer"
MAX_CALL_SECONDS = 180     # a 2-minute recording, one replay, and time to press the key
WAIT_FOR_KEY_SECONDS = 8   # silence after the recording before it is replayed once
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


def build_call_body(*, caller_id: str, to_number: str, audio_url: str, call_row_id: str) -> dict:
    return {
        "caller_id": caller_id,
        "to_number": to_number,
        "app_id": settings.piopiy_app_id,
        "pipeline": [{
            "action": "play_get_input",
            "prompt": {"type": "file", "file_name": audio_url},
            "input": ["dtmf"],
            "dtmf": {"max_digits": 1, "first_digit_timeout": WAIT_FOR_KEY_SECONDS},
            "retries": {"max": 1},
            "on_result": {"type": "url", "url": f"{hook_url('keypress')}?row={call_row_id}"},
        }],
        "options": {"max_duration_sec": MAX_CALL_SECONDS, "ring_timeout_sec": RING_SECONDS, "record": False},
        "variables": {"vc_row": call_row_id},
    }


async def start_call(*, caller_id: str, to_number: str, audio_url: str, call_row_id: str) -> str:
    """Place one call. Returns Piopiy's request id. Raises PiopiyError; never retries."""
    if not (settings.piopiy_token and settings.piopiy_app_id and settings.public_base_url
            and len(settings.piopiy_webhook_secret or "") >= MIN_SECRET_CHARS):
        raise PiopiyError(0, "not_configured")  # a short secret counts as none: its hooks would 404 anyway
    if not (PHONE_RE.match(caller_id or "") and PHONE_RE.match(to_number or "")
            and (audio_url or "").startswith("https://") and _UUID_RE.match(call_row_id or "")):
        raise PiopiyError(0, "bad_input")

    body = build_call_body(caller_id=caller_id, to_number=to_number, audio_url=audio_url, call_row_id=call_row_id)
    headers = {"Authorization": f"Bearer {settings.piopiy_token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(CALL_URL, json=body, headers=headers)
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        # We never reached Piopiy, so no call was placed: the caller may safely try this person again.
        logger.warning("piopiy: unreachable for call row %s (%s)", call_row_id, type(exc).__name__)
        raise PiopiyError(0, "unreachable") from None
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
        raise PiopiyError(response.status_code, str(data.get("error") or data.get("message") or "refused")[:80])
    request_id = data.get("request")
    if not request_id:
        raise PiopiyError(response.status_code, "no_request_id")
    return str(request_id)[:80]
