"""The one "Messages go out" setting: when AUTOMATIC messages (follow-ups, reminders, offers) may go.

Stored per business in app_settings key `message_hours` as JSON:
    {"on": bool, "days": [0..6, Mon=0], "start": "HH:MM", "end": "HH:MM"}
Replies, OTPs and messages the owner schedules do not read this.

Rules (decided 2026-12-07, tested in tests/test_message_hours.py):
- IST only (Asia/Kolkata, UTC+5:30, fixed). There is no per-business timezone.
- Start is inclusive, end is exclusive: 09:00-21:00 allows 09:00 and refuses 21:00.
- end < start is an overnight window that crosses midnight (20:00-02:00).
- Days are the days the window STARTS on. For an overnight window the early-morning tail
  (00:00-02:00) belongs to the day before: with Mon on and Tue off, Tue 01:00 is allowed
  (Monday's window), Mon 01:00 is not (Sunday's window).
- on == False means no quiet hours: always allowed.
- Reading never raises: bad or missing JSON gives the default.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
SETTING_KEY = "message_hours"
_HHMM = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


def default_hours() -> dict:
    return {"on": True, "days": [0, 1, 2, 3, 4, 5, 6], "start": "09:00", "end": "21:00"}


def validate_message_hours(h: object) -> str | None:
    """None when the shape is a usable setting, else the reason (used by PUT for a 422)."""
    if not isinstance(h, dict):
        return "Message hours must be an object"
    if not isinstance(h.get("on"), bool):
        return "'on' must be true or false"
    days, start, end = h.get("days"), h.get("start"), h.get("end")
    if not (isinstance(start, str) and _HHMM.match(start)) or not (isinstance(end, str) and _HHMM.match(end)):
        return "Times must be HH:MM between 00:00 and 23:59"
    if not isinstance(days, list) or any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6 for d in days):
        return "Days must be numbers from 0 (Mon) to 6 (Sun)"
    if h["on"]:
        if not days:
            return "Pick at least one day"
        if start == end:
            return "Start and end can't be the same"
    return None


def normalize(h: dict) -> dict:
    return {"on": h["on"], "days": sorted(set(h["days"])), "start": h["start"], "end": h["end"]}


def parse_message_hours(raw: object) -> dict:
    """Stored value (JSON text, dict or None) to a valid setting; anything unusable is the default."""
    try:
        data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (ValueError, TypeError):
        return default_hours()
    if validate_message_hours(data) is not None:
        return default_hours()
    return normalize(data)


def get_message_hours(db, tenant_id: str) -> dict:
    """This business's setting. Never raises: a failed read or bad row is the default."""
    try:
        row = (
            db.table("app_settings").select("value")
            .eq("tenant_id", tenant_id).eq("key", SETTING_KEY)
            .maybe_single().execute()
        )
        raw = row.data["value"] if row and row.data else None
    except Exception:
        return default_hours()
    return parse_message_hours(raw) if raw is not None else default_hours()


def _hm(s: str) -> time:
    return time(int(s[:2]), int(s[3:]))


def _ist(now: datetime | None) -> datetime:
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(IST)


def may_send_now(hours: dict, now: datetime | None = None) -> bool:
    if not hours.get("on", True):
        return True
    local = _ist(now)
    start, end, t = _hm(hours["start"]), _hm(hours["end"]), local.time()
    days = hours["days"]
    if start < end:
        return local.weekday() in days and start <= t < end
    if t >= start:  # overnight window, evening part: started today
        return local.weekday() in days
    if t < end:  # overnight window, morning tail: started yesterday
        return (local.weekday() - 1) % 7 in days
    return False


def next_send_time(hours: dict, now: datetime | None = None) -> datetime:
    """The next moment may_send_now is True, as an aware UTC datetime (now itself if allowed)."""
    local = _ist(now)
    if may_send_now(hours, local):
        return local.astimezone(timezone.utc)
    start = _hm(hours["start"])
    for offset in range(0, 9):
        day = local.date() + timedelta(days=offset)
        candidate = datetime.combine(day, start, tzinfo=IST)
        if candidate > local and day.weekday() in hours["days"]:
            return candidate.astimezone(timezone.utc)
    return local.astimezone(timezone.utc)  # unreachable for a valid setting (>=1 day)
