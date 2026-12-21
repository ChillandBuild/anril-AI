"""Bulk Calls: the addresses TeleCMI Piopiy calls. No login: Piopiy cannot sign in.

  POST /api/v1/voice-campaigns/hooks/<secret>/keypress?row=<our call row id>   someone pressed a key
  POST /api/v1/voice-campaigns/hooks/<secret>/cdr                              a call ended (the report)
       a call joined to a telecaller sends TWO reports: the person's side and the telecaller's side ("leg b")
  POST /api/v1/voice-campaigns/hooks/<secret>/notify                           ringing / answered / ended (live state)
  POST /api/v1/voice-campaigns/hooks/<secret>/debug                            Piopiy's own error details (log only)
  POST /api/v1/voice-campaigns/hooks/<secret>/answer                           a customer calls a Bulk Calls number
  POST /api/v1/voice-campaigns/hooks/<secret>/inbound-keypress?row=<row id>    ...and presses a key (migration 387)

Piopiy signs nothing and sends no secret header (measured 30 Nov 2026), so the long random word in
the path (env PIOPIY_WEBHOOK_SECRET) is the only proof a message is from Piopiy. A wrong word gets a
plain 404. The tenant is never read from the message: it comes from our own row, and
services/voice_campaign_results drops a message whose phone number does not match that row.

The cdr and notify addresses are set once, account-wide, in the Piopiy dashboard
(Settings > Developer > Webhooks, types "Call Report" and "Call Notification"; on 7 Dec 2026 only
Call Report was set). The debug address goes in the Piopiy app's "Debug URL", the answer address in its
"Answer URL". The keypress addresses travel inside each call's steps (services/piopiy_client.py).
"""
from __future__ import annotations

import hmac
import json
import logging
import re

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from app.config import settings
from app.services import piopiy_client, voice_campaign_results, voice_inbound

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_BODY_BYTES = 64 * 1024  # the largest real report measured was about 1.6 KB
AI_LEG = "ai"  # vc_leg on the step that joins a call to our AI agent (piopiy_client.build_agent_join_step)
HANG_UP = [{"action": "hangup"}]  # what Piopiy does after a key press, unless a telecaller is to be rung
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


MIN_SECRET_CHARS = piopiy_client.MIN_SECRET_CHARS  # the word in the path is the only lock: a short one is no lock
# and the one-time token of a Staff Attendance link (routes/attendance_public.py)
_SECRET_IN_PATH = re.compile(r"(/voice-campaigns/hooks/|/public/attendance/(?:check|leave|me/open|screen)/)[^/?\s]+")


def hide_secret(path: str) -> str:
    """'/api/v1/voice-campaigns/hooks/<secret>/cdr' -> '/api/v1/voice-campaigns/hooks/***/cdr', the same for attendance links.
    Used wherever a request path is written down (access log, error log, slow-query log)."""
    return _SECRET_IN_PATH.sub(r"\1***", path)


class _HideSecretInAccessLog(logging.Filter):
    """uvicorn writes every request path to its access log, secret included. Rewrite it first."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(hide_secret(a) if isinstance(a, str) else a for a in record.args)
        return True


logging.getLogger("uvicorn.access").addFilter(_HideSecretInAccessLog())


def _check_secret(secret: str) -> None:
    configured = settings.piopiy_webhook_secret
    if not configured or len(configured) < MIN_SECRET_CHARS:
        raise HTTPException(status_code=404, detail="Not found")  # not set, or too short to trust
    if not hmac.compare_digest(secret.encode(), configured.encode()):
        raise HTTPException(status_code=404, detail="Not found")


async def _read_capped(request: Request) -> bytes:
    """The body, or 413. Size is checked on the bytes actually read."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Body too large")
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Body too large")
    return raw


async def _read_object(request: Request) -> dict:
    """The body as a JSON object, or a 4xx."""
    raw = await _read_capped(request)
    try:
        data = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON")
    return data


async def _kick_dispatcher() -> None:
    """A line just became free: start the next queued call now instead of waiting for the minute tick."""
    try:
        from app.services import voice_campaign_dispatcher
        await voice_campaign_dispatcher.dispatch_once()
    except Exception as exc:
        logger.warning("bulk calls: dispatcher kick failed: %s", exc)


@router.post("/{secret}/keypress")
async def piopiy_keypress(secret: str, request: Request, background_tasks: BackgroundTasks):
    """Someone pressed a key. The reply is what Piopiy does next: ring a telecaller (a 'connect' campaign
    with someone free) or hang up. Whatever goes wrong on our side, the reply ends the call cleanly."""
    _check_secret(secret)
    payload = await _read_object(request)
    row_id = request.query_params.get("row") or ""
    steps = None
    if _UUID_RE.fullmatch(row_id):
        try:
            steps = await run_in_threadpool(
                voice_campaign_results.handle_keypress, row_id, payload, later=background_tasks.add_task)
        except Exception as exc:
            # The type only: a database error message can quote the whole row, phone numbers included.
            logger.warning("bulk call %s: key press not saved: %s", row_id, type(exc).__name__)
    return JSONResponse(steps or HANG_UP, background=background_tasks)


_RECORDING_KEY_RE = re.compile(r"record|file", re.I)


def report_recording_hint(payload: dict) -> dict:
    """Every top-level key name, plus the values of keys that look like a recording (cut to 200 characters).
    Other values stay out: they hold phone numbers. Example: {"to": "9198...", "record_url": "https://..."}
    -> {"keys": ["record_url", "to"], "record_url": "https://..."}."""
    hint: dict = {"keys": sorted(str(k) for k in payload)}
    for key, value in payload.items():
        if _RECORDING_KEY_RE.search(str(key)):
            hint[str(key)] = (value if isinstance(value, str) else json.dumps(value))[:200]
    return hint


@router.post("/{secret}/answer")
async def piopiy_answer(secret: str, request: Request, background_tasks: BackgroundTasks):
    """Someone rang a Bulk Calls number (Piopiy's "Answer URL"). The reply is what they hear: the client's
    greeting and a campaign recording (services/voice_inbound.py). Whatever goes wrong on our side: hang up."""
    _check_secret(secret)
    payload = await _read_object(request)
    steps = None
    try:
        steps = await run_in_threadpool(voice_inbound.answer, payload, later=background_tasks.add_task)
    except Exception as exc:
        # The type only: a database error message can quote the whole row, phone numbers included.
        logger.warning("bulk calls: incoming call not answered: %s", type(exc).__name__)
    return JSONResponse(steps or HANG_UP, background=background_tasks)


@router.post("/{secret}/inbound-keypress")
async def piopiy_inbound_keypress(secret: str, request: Request, background_tasks: BackgroundTasks):
    """A key pressed during an incoming call: ring a telecaller, or hang up."""
    _check_secret(secret)
    payload = await _read_object(request)
    row_id = request.query_params.get("row") or ""
    steps = None
    if _UUID_RE.fullmatch(row_id):
        try:
            steps = await run_in_threadpool(voice_inbound.handle_keypress, row_id, payload,
                                            later=background_tasks.add_task)
        except Exception as exc:
            logger.warning("bulk calls: incoming call %s, key press not saved: %s", row_id, type(exc).__name__)
    return JSONResponse(steps or HANG_UP, background=background_tasks)


@router.post("/{secret}/cdr")
async def piopiy_call_report(secret: str, request: Request, background_tasks: BackgroundTasks):
    """A call ended. Reports for calls that are not ours (no row id in the tag) are accepted and ignored."""
    _check_secret(secret)
    payload = await _read_object(request)
    variables = payload.get("variables")
    inbound_id = str(variables.get("vc_in") or "") if isinstance(variables, dict) else ""
    if _UUID_RE.fullmatch(inbound_id):  # a call a customer made to us (migration 387), either side
        saved = await run_in_threadpool(voice_inbound.record_report, inbound_id, payload)
        logger.info("bulk calls: incoming call %s report leg=%s saved=%s", inbound_id, payload.get("leg"), saved)
        logger.info("bulk calls: incoming call %s recording hint %s", inbound_id,
                    json.dumps(report_recording_hint(payload)))
        return {"ok": True}
    row_id = str(variables.get("vc_row") or "") if isinstance(variables, dict) else ""
    if not _UUID_RE.fullmatch(row_id):
        return {"ok": True}
    if variables.get("vc_leg") == AI_LEG:
        return {"ok": True}  # the AI agent's own side of a press-1 join: the person's report decides (migration 362)
    # The telecaller's side of a joined call carries the tag we put on the connect step (vc_leg "b").
    telecaller_side = variables.get("vc_leg") == "b" or str(payload.get("leg") or "").lower() == "b"
    record = voice_campaign_results.record_connect_report if telecaller_side else voice_campaign_results.record_report
    saved = await run_in_threadpool(record, row_id, payload)
    logger.info("bulk call %s: report side=%s status=%s saved=%s", row_id,
                "telecaller" if telecaller_side else "person", payload.get("status"), saved)
    # Recording is the Piopiy app's own setting, so any report may carry the link; Piopiy's docs don't name the
    # field, so the first report that has one shows where it is.
    logger.info("bulk call %s: recording hint %s", row_id, json.dumps(report_recording_hint(payload)))
    if saved:
        background_tasks.add_task(_kick_dispatcher)
    return {"ok": True}


@router.post("/{secret}/notify")
async def piopiy_notify(secret: str, request: Request):
    """Ringing / answered / ended for the person's side: shown live on the results page, and the only way
    to learn Piopiy's id for a call before it is over. The report alone still decides the result, so a
    message we cannot save is dropped quietly: answering with an error would only make Piopiy send it again."""
    _check_secret(secret)
    payload = await _read_object(request)
    variables = payload.get("variables")
    row_id = str(variables.get("vc_row") or "") if isinstance(variables, dict) else ""
    if _UUID_RE.fullmatch(row_id) and variables.get("vc_leg") not in ("b", AI_LEG):  # other sides: not the person
        try:
            await run_in_threadpool(voice_campaign_results.record_live_event, row_id, payload)
        except Exception as exc:
            # The type only: a database error message can quote the whole row, phone numbers included.
            logger.warning("bulk call %s: live event not saved: %s", row_id, type(exc).__name__)
    return {"ok": True}


# ---- the app's "Debug URL" -------------------------------------------------------------------------
# Piopiy does not document what it sends there, and it may quote our own request back: the keypress
# address (with the secret word), phone numbers and the person's columns from the uploaded file.
_DEBUG_LINE_CHARS = 4000
_DEBUG_VALUE_CHARS = 200
_DEBUG_MAX_DEPTH = 8
_HIDDEN = "[hidden]"
_PERSONAL_KEYS = {"variables", "contact_values", "metadata"}  # only our two tags are shown from these
_OUR_TAGS = {"vc_row", "vc_leg", "vc_in"}
_SECRET_KEY_RE = re.compile(r"token|secret|authorization|password|api_?key|cookie", re.I)
_PHONE_LIKE_RE = re.compile(r"\d{7,}|\d{5}[ -]\d{5}|\d{3}[ -]\d{3}[ -]\d{4}")
_PERSONAL_WORD_RE = re.compile("|".join(_PERSONAL_KEYS), re.I)
# Our request quoted inside plain text (an error sentence, a cut echo, form data): nothing after the word is kept.
_QUOTED_PERSONAL_RE = re.compile(rf"((?:{_PERSONAL_WORD_RE.pattern})(?=\s*[^\w\s])).*", re.I | re.S)


def _clean_text(text: str) -> str:
    """Blank secrets and phone-like numbers. Always before cutting to length: half a secret is not recognised."""
    text = hide_secret(_QUOTED_PERSONAL_RE.sub(r"\1 [hidden]", text))
    for secret in (settings.piopiy_webhook_secret, settings.piopiy_token):
        if secret and secret.strip():
            text = text.replace(secret.strip(), _HIDDEN)
    return _PHONE_LIKE_RE.sub("[number]", text)


def _as_json(text: str):
    """The parsed object or list, or None when the text is not one."""
    if not text.lstrip().startswith(("{", "[")):
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _clean(value, depth: int = 0, personal: bool = False):
    if depth > _DEBUG_MAX_DEPTH:
        return "..."
    if isinstance(value, dict):
        cleaned = {}
        # A validator's complaint names the field in one entry and quotes its value in another.
        about_personal = any(isinstance(v, str) and _PERSONAL_WORD_RE.search(v) for v in value.values())
        for key, item in value.items():
            name = _clean_text(key)[:60]
            if _SECRET_KEY_RE.search(key) or (about_personal and key in ("data", "value")):
                cleaned[name] = _HIDDEN
            elif key in _OUR_TAGS:
                cleaned[name] = item if _UUID_RE.fullmatch(str(item)) else _clean(item, depth + 1)
            else:
                cleaned[name] = _clean(item, depth + 1, personal or bool(_PERSONAL_WORD_RE.search(key)))
        return cleaned
    if isinstance(value, list):
        return [_clean(item, depth + 1, personal) for item in value[:50]]
    if isinstance(value, str):
        quoted = _as_json(value)  # a request body quoted inside a text field
        if quoted is not None:
            return _clean(quoted, depth + 1, personal)
        return _HIDDEN if personal else _clean_text(value)[:_DEBUG_VALUE_CHARS]
    if personal:
        return _HIDDEN
    return "[number]" if _PHONE_LIKE_RE.search(str(value)) else value


def debug_summary(raw: bytes, content_type: str | None) -> str:
    """One safe log line. Example: {"error": "INVALID_PCMO_SCHEMA", "to_number": "919840011223"}
    -> {"type": "application/json", "bytes": 62, "body": {"error": "INVALID_PCMO_SCHEMA", "to_number": "[number]"}}."""
    text = raw.decode("utf-8", "replace")
    data = _as_json(text)
    body = _clean_text(text)[:_DEBUG_VALUE_CHARS] if data is None else _clean(data)
    line = {"type": (content_type or "")[:60], "bytes": len(raw), "body": body}
    safe = json.dumps(line, ensure_ascii=False).encode("utf-8", "replace").decode("utf-8")  # a broken character
    return safe[:_DEBUG_LINE_CHARS]


@router.post("/{secret}/debug")
async def piopiy_debug(secret: str, request: Request):
    """Whatever Piopiy sends to the app's "Debug URL" is written to our log, cleaned, and answered ok.
    Nothing is saved and no call is touched."""
    _check_secret(secret)
    raw = await _read_capped(request)
    logger.info("piopiy debug %s", debug_summary(raw, request.headers.get("content-type")))
    return {"ok": True}
