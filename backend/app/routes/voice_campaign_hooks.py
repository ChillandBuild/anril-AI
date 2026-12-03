"""Bulk Calls: the addresses TeleCMI Piopiy calls. No login: Piopiy cannot sign in.

  POST /api/v1/voice-campaigns/hooks/<secret>/keypress?row=<our call row id>   someone pressed a key
  POST /api/v1/voice-campaigns/hooks/<secret>/cdr                              a call ended (the report)
       a call joined to a telecaller sends TWO reports: the person's side and the telecaller's side ("leg b")
  POST /api/v1/voice-campaigns/hooks/<secret>/notify                           ringing / answered / ended (live state)

Piopiy signs nothing and sends no secret header (measured 30 Nov 2026), so the long random word in
the path (env PIOPIY_WEBHOOK_SECRET) is the only proof a message is from Piopiy. A wrong word gets a
plain 404. The tenant is never read from the message: it comes from our own row, and
services/voice_campaign_results drops a message whose phone number does not match that row.

The cdr and notify addresses are set once, account-wide, in the Piopiy dashboard
(Settings > Developer > Webhooks, types "CDR" and "Notify"). The keypress address travels inside
each call request (services/piopiy_client.py).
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
from app.services import piopiy_client, voice_campaign_results

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_BODY_BYTES = 64 * 1024  # the largest real report measured was about 1.6 KB
AI_LEG = "ai"  # vc_leg on the step that joins a call to our AI agent (piopiy_client.build_agent_join_step)
HANG_UP = [{"action": "hangup"}]  # what Piopiy does after a key press, unless a telecaller is to be rung
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


MIN_SECRET_CHARS = piopiy_client.MIN_SECRET_CHARS  # the word in the path is the only lock: a short one is no lock
_SECRET_IN_PATH = re.compile(r"(/voice-campaigns/hooks/)[^/?\s]+")


def hide_secret(path: str) -> str:
    """'/api/v1/voice-campaigns/hooks/<secret>/cdr' -> '/api/v1/voice-campaigns/hooks/***/cdr'.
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


async def _read_object(request: Request) -> dict:
    """The body as a JSON object, or a 4xx. Size is checked on the bytes actually read."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Body too large")
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Body too large")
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


@router.post("/{secret}/cdr")
async def piopiy_call_report(secret: str, request: Request, background_tasks: BackgroundTasks):
    """A call ended. Reports for calls that are not ours (no row id in the tag) are accepted and ignored."""
    _check_secret(secret)
    payload = await _read_object(request)
    variables = payload.get("variables")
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
    if settings.piopiy_record_calls:
        # Temporary (plan Task 1, removed in Task 2): Piopiy's docs don't name the report's recording field,
        # so the first recorded test call shows us where the link is.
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
