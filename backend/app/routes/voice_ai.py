"""Bulk Calls AI agent: the door our AI program (voice-agent/, a Render worker) uses to talk to Anril
about one live call. Rules live in services/voice_ai_session.py; this file only checks the caller.

  POST /api/v1/voice-ai/session/<row>        start: script, voice, the client's Gemini key
  POST /api/v1/voice-ai/ask/<row>            {"question": "..."}        -> {"facts": "..."}
  POST /api/v1/voice-ai/handover/<row>       claim a free telecaller    -> {"ok": true, "to_number": ...}
  POST /api/v1/voice-ai/handover-done/<row>  {"completed": true|false}
  POST /api/v1/voice-ai/note/<row>           {"text": "2 reports, Madurai"}
  POST /api/v1/voice-ai/stop/<row>           "don't call me again"
  POST /api/v1/voice-ai/result/<row>         {"interested": true, "reason": "wants it for his son"}
  POST /api/v1/voice-ai/usage/<row>          the meter and transcript, once per conversation

Who may call: only our program, which sends "Authorization: Bearer <VOICE_AI_SECRET>". The secret is in a
header, not the address (unlike the Piopiy hooks, which cannot send headers), so it never lands in an access
log. Anything wrong (no secret, a short one, a wrong one, a row that is not a live AI call) is a plain 404,
so a stranger learns nothing. The tenant is never read from the request: it comes from our own call row.
"""
from __future__ import annotations

import hmac
import json
import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.config import settings
from app.db.supabase import get_supabase
from app.services import piopiy_client, voice_ai_session
from app.services.voice_ai_session import NotServed

logger = logging.getLogger(__name__)

MIN_SECRET_CHARS = piopiy_client.MIN_SECRET_CHARS
MAX_USAGE_BYTES = 256 * 1024  # 200 transcript turns of 500 characters fit with room to spare
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
PREFIX = "/api/v1/voice-ai"


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not found")


def _configured_secrets() -> list[str]:
    """VOICE_AI_SECRET may hold two values, comma separated, while the secret is being changed: set
    "new,old" here, move the program to "new", then drop "old". A value under 32 characters counts as none."""
    return [v.strip() for v in (settings.voice_ai_secret or "").split(",") if len(v.strip()) >= MIN_SECRET_CHARS]


def secret_ok(authorization: str | None) -> bool:
    scheme, _, given = (authorization or "").partition(" ")
    given = given.strip()
    if scheme.lower() != "bearer" or not given:
        return False
    found = False
    for configured in _configured_secrets():  # compare against every value: the time taken says nothing
        found |= hmac.compare_digest(given.encode(), configured.encode())
    return found


def check_secret(request: Request) -> None:
    """Second lock, after VoiceAiGate (kept so the router is never open if the gate is left out)."""
    if not secret_ok(request.headers.get("authorization")):
        raise _not_found()


class VoiceAiGate:
    """Checks the secret BEFORE anything reads the body, so a stranger gets a plain 404 without the server
    reading what they sent, and refuses a body declared bigger than MAX_USAGE_BYTES. Every answer on these
    addresses gets Cache-Control: no-store (the session carries a key, handover a phone number).
    Plain ASGI, so it runs ahead of FastAPI's body parsing."""

    def __init__(self, app, prefix: str = PREFIX):
        self.app, self.prefix = app, prefix

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith(self.prefix):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        if not secret_ok(headers.get("authorization")):
            return await _plain(send, 404, b'{"detail":"Not found"}')
        declared = headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_USAGE_BYTES:
            return await _plain(send, 413, b'{"detail":"Body too large"}')

        async def send_no_store(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*(message.get("headers") or []), (b"cache-control", b"no-store")]
            await send(message)

        return await self.app(scope, receive, send_no_store)


async def _plain(send, status: int, body: bytes) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": body})


router = APIRouter(dependencies=[Depends(check_secret)])


def _row_id(row: str) -> str:
    if not _UUID_RE.match(row):
        raise _not_found()
    return row.lower()


async def _serve(fn, *args):
    """Run one blocking service call off the event loop; a row we will not serve is a 404."""
    try:
        return await run_in_threadpool(fn, get_supabase(), *args)
    except NotServed:
        raise _not_found()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SessionIn(_Strict):
    agent: str = Field(default="primary", pattern="^(primary|second)$")


class AskIn(_Strict):
    question: str = Field(default="", max_length=1000)


class HandoverDoneIn(_Strict):
    completed: bool


class NoteIn(_Strict):
    text: str = Field(max_length=2000)


class ResultIn(_Strict):
    interested: bool
    reason: str = Field(default="", max_length=1000)


@router.post("/session/{row}")
async def session(row: str, payload: SessionIn):
    """Example: Ravi's row on "Pongal offer" -> his script, voice Kore, max 300 s, AstroTamil's Gemini key."""
    return await _serve(voice_ai_session.start_session, _row_id(row), payload.agent)  # no-store: VoiceAiGate


@router.post("/ask/{row}")
async def ask(row: str, payload: AskIn):
    row_id = _row_id(row)
    try:
        facts = await voice_ai_session.ask(get_supabase(), row_id, payload.question)  # its DB reads run off-loop
    except NotServed:
        raise _not_found()
    return {"facts": facts}


@router.post("/handover/{row}")
async def handover(row: str):
    return await _serve(voice_ai_session.hand_to_person, _row_id(row))


@router.post("/handover-done/{row}")
async def handover_done(row: str, payload: HandoverDoneIn):
    return {"ok": await _serve(voice_ai_session.handover_done, _row_id(row), payload.completed)}


@router.post("/note/{row}")
async def note(row: str, payload: NoteIn):
    return {"ok": await _serve(voice_ai_session.note, _row_id(row), payload.text)}


@router.post("/stop/{row}")
async def stop(row: str):
    return {"ok": await _serve(voice_ai_session.stop, _row_id(row))}


@router.post("/result/{row}")
async def result(row: str, payload: ResultIn):
    return {"ok": await _serve(voice_ai_session.set_verdict, _row_id(row), payload.interested, payload.reason)}


@router.post("/usage/{row}")
async def usage(row: str, request: Request):
    """The meter, sent once when the conversation ends. The body is checked field by field in end()."""
    row_id = _row_id(row)
    raw = bytearray()
    async for chunk in request.stream():  # counted as it arrives: a body with no length header is capped too
        raw.extend(chunk)
        if len(raw) > MAX_USAGE_BYTES:
            raise HTTPException(status_code=413, detail="Body too large")
    try:
        report = json.loads(bytes(raw))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    if not isinstance(report, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON")
    return {"ok": await _serve(voice_ai_session.end, row_id, report)}
