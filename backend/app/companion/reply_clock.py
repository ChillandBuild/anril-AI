"""The local calendar and time used to ground a companion reply."""
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


CLOCK_FLAG = "ANRIL_REPLY_CLOCK_ENABLED"   # off (the production default): card characters keep main's date line


def clock_enabled() -> bool:
    return os.getenv(CLOCK_FLAG, "").strip().lower() in ("1", "true", "yes", "on")


def _calendar_day(day: date) -> str:
    return f"{day:%A}, {day.day} {day:%B %Y}"


def reply_clock(now: datetime, timezone: str) -> str:
    """Render the reply's clock for an aware instant and a valid IANA timezone."""
    if now.utcoffset() is None:
        raise ValueError("reply_clock requires an aware datetime")
    local = now.astimezone(ZoneInfo(timezone))
    today = local.date()
    first = today.replace(day=1)
    last_month = first - timedelta(days=1)
    next_month = first + timedelta(days=31)
    return (
        f"[TODAY]\nToday is {_calendar_day(today)}. "
        f"Local time is {local:%H:%M} in {timezone} (UTC offset {local:%z}). "
        f"Yesterday was {_calendar_day(today - timedelta(days=1))}. "
        f"Tomorrow is {_calendar_day(today + timedelta(days=1))}. "
        f"Last month is {last_month:%B %Y}. This month is {today:%B %Y}. "
        f"Next month is {next_month:%B %Y}. "
        "Use this clock for relative dates in the current message. "
        "When a memory or message supplies its own time reference, use that reference. "
        "If the intended date, time, or reference is unclear, keep it uncertain or ask."
    )
