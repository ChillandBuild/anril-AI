"""One call from start to finish, without any Pipecat: fetch the session from Anril, run the conversation,
and ALWAYS post the meter once at the end, even when the conversation blew up.

Example: Ravi's call arrives with variables {"vc_row": "<uuid>"} -> session -> converse() talks to Ravi -> meter posted."""
from __future__ import annotations

import logging
import os
import re

from anril import AnrilClient, AnrilError, CallOver
from config import Config, scrub
from meter import Meter
from tools import CallTools

logger = logging.getLogger("voice-agent.session")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


async def _hang_up(control, reason: str) -> None:
    try:
        await control.hangup(reason=reason)
    except Exception as exc:
        logger.info("hangup (%s) failed: %s", reason, type(exc).__name__)


async def handle_call(call, cfg: Config, converse, control, anril: AnrilClient | None = None) -> None:
    """converse(session, control, anril, meter, tools) runs the live conversation and may raise."""
    row = str((call.variables or {}).get("vc_row") or "").strip()
    if not _UUID.match(row):
        logger.warning("call %s has no usable vc_row: hanging up", call.call_id)
        await _hang_up(control, "no_vc_row")
        return
    anril = anril or AnrilClient(cfg.api_url, cfg.secret)
    try:
        try:
            session = await anril.post("session", row, {"agent": cfg.role})
        except (CallOver, AnrilError) as exc:
            logger.warning("call %s (row %s): no session (%s): hanging up", call.call_id, row, exc)
            await _hang_up(control, "not_served")
            return
        key = session.get("gemini_api_key") or ""
        meter = Meter(keep_text=session.get("transcript") != "none")
        tools = CallTools(anril, control, {**session, "row": row}, meter)
        try:
            await converse(session, control, anril, meter, tools)
        except Exception as exc:  # any failure: say so in the meter, never leak a secret
            meter.fail(scrub(f"{type(exc).__name__}: {exc}", key, cfg.secret, os.environ.get("PIOPIY_TOKEN", "")))
            logger.error("call %s failed: %s", call.call_id, meter.failure_reason)
        finally:
            await _finish(anril, control, tools, meter, row, session, cfg)
    finally:
        await anril.close()


async def _finish(anril, control, tools, meter, row, session, cfg) -> None:
    """Settle any transfer, then post the meter. Each step is guarded so one failure cannot skip the next."""
    try:
        await tools.settle_transfer()
    except Exception as exc:
        logger.warning("settle transfer: %s", type(exc).__name__)
    report = meter.report(session.get("transcript") or "none", cfg.model)
    try:
        await anril.post("usage", row, report)
        logger.info("call %s: meter posted (%ss, failed=%s)", row, report["seconds"], report["failed"])
    except (CallOver, AnrilError) as exc:
        logger.error("call %s: meter NOT saved: %s", row, exc)
