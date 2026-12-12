"""The client's whole SMS account read from Bulk9, for SMS their own app sent with the API key (those
never pass through Anril): counts per Indian day, and why the app's SMS failed.

Bulk9's summary gives one total per date range, so the daily charts ask once per day.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.services import bulk9_client
from app.services.bulk9_client import Bulk9Error, Bulk9Timeout
from app.services.sms_delivery import _is_uuid, classify

logger = logging.getLogger(__name__)

AT_ONCE = 5  # Bulk9 documents no rate limit; 30 days at 5 at once took ~4 s without a refusal (12 Dec 2026)
KEEP_SECONDS = 3600
MAX_KEPT = 5000
LOG_DAYS = 3  # the most Bulk9's log covers in one call
LOG_LIMIT = 1000
MAX_LOG_PAGES = 5  # per 3-day call, so a very busy client can't hold the dashboard for minutes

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


def _from_app(udf1: Any) -> bool:
    """Anril tags its own sends in udf1 (the message row id, or "otp:<id>"); anything else is the client's app.
    Same rule as isAnrilTag() in the frontend's apiLogs.ts."""
    tag = str(udf1 or "").strip()
    return not (_is_uuid(tag) or tag.lower().startswith("otp:"))


def _sent_at(row: dict[str, Any]) -> str | None:
    try:
        seconds = int(row.get("sent_timestamp") or 0)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat() if seconds > 0 else None


async def app_failures(api_key: str, d_from: date, d_to: date) -> dict[str, Any]:
    """{"reasons": [{"reason", "count", "last_at"}], "partial"}: why the app's SMS failed, most common first.
    `reason` is Bulk9's own text ("" when it gave none). `partial` = some SMS couldn't be read."""
    found: dict[str, dict[str, Any]] = {}

    async def read(start: date, end: date) -> bool:
        """Adds one window's failures to `found`. False when part of it could not be read."""
        for page in range(1, MAX_LOG_PAGES + 1):
            try:
                body = await bulk9_client.sms_logs(api_key, date_from=start.isoformat(), date_to=end.isoformat(),
                                                   page=page, limit=LOG_LIMIT)
            except (Bulk9Error, Bulk9Timeout) as e:
                logger.warning("Bulk9 log read failed for %s to %s: %s", start, end, e)
                return False
            for row in bulk9_client.report_rows(body):
                if classify(row.get("status")) != "failed" or not _from_app(row.get("udf1")):
                    continue
                reason = str(row.get("status_description") or row.get("failure_reason") or row.get("description") or "").strip()
                group = found.setdefault(reason, {"reason": reason, "count": 0, "last_at": None})
                group["count"] += 1
                group["last_at"] = max(filter(None, (group["last_at"], _sent_at(row))), default=None)
            if not bulk9_client.has_more_logs(body, page, LOG_LIMIT):
                return True
        return False

    starts = [d_from + timedelta(days=i) for i in range(0, (d_to - d_from).days + 1, LOG_DAYS)]
    complete = await asyncio.gather(*(read(s, min(s + timedelta(days=LOG_DAYS - 1), d_to)) for s in starts))
    return {"reasons": sorted(found.values(), key=lambda g: -g["count"]), "partial": not all(complete)}
