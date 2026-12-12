"""Bulk9's own SMS counts for one client, one Indian day at a time.

Bulk9's summary gives one total per date range, so the daily charts ask once per day. This is the
only per-day source that includes SMS the client's own app sent with the API key.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from datetime import date, timedelta
from typing import Any

from app.services import bulk9_client
from app.services.bulk9_client import Bulk9Error, Bulk9Timeout

logger = logging.getLogger(__name__)

AT_ONCE = 5  # Bulk9 documents no rate limit; 30 days at 5 at once took ~4 s without a refusal (12 Dec 2026)
KEEP_SECONDS = 3600
MAX_KEPT = 5000

# (key fingerprint, day) -> (when read, Bulk9's reply). Finished days only.
_kept: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}


def clear() -> None:
    _kept.clear()


async def account_daily(api_key: str, days: list[date], *, today: date) -> list[dict[str, Any]]:
    """[{"day": "2026-12-11", "bulk9": <Bulk9's reply> or None}], in the order asked.

    None means Bulk9 did not give that day's counts. It is never turned into 0: the chart would
    then claim nothing was sent.
    """
    # The fingerprint, not the key, so the key itself never sits in a long-lived dict.
    who = hashlib.sha256(api_key.encode()).hexdigest()
    gate = asyncio.Semaphore(AT_ONCE)

    async def one(day: date) -> dict[str, Any]:
        iso = day.isoformat()
        hit = _kept.get((who, iso))
        if hit and time.monotonic() - hit[0] < KEEP_SECONDS:
            return {"day": iso, "bulk9": hit[1]}
        try:
            async with gate:
                body = await bulk9_client.sms_summary(api_key, date_from=iso, date_to=iso)
        except (Bulk9Error, Bulk9Timeout) as e:
            logger.warning("Bulk9 daily count failed for %s: %s", iso, e)
            return {"day": iso, "bulk9": None}
        if not isinstance(body.get("data"), dict):
            return {"day": iso, "bulk9": None}
        # Yesterday can still change: a night-held SMS is delivered after 10 AM the next day.
        if day < today - timedelta(days=1):
            if len(_kept) >= MAX_KEPT:
                _kept.clear()
            _kept[(who, iso)] = (time.monotonic(), body)
        return {"day": iso, "bulk9": body}

    return list(await asyncio.gather(*(one(d) for d in days)))
