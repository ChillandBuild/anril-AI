"""India time, days, and distance. Times are unix seconds; days are "YYYY-MM-DD" and clock times "HH:MM", India time."""
import math
import re
import time
from datetime import date, datetime, timedelta, timezone

IST = 19800  # +05:30 in seconds
DAY = 86400
WEEK = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_ZONE = timezone(timedelta(seconds=IST))


def now() -> int:
    """The one clock of this package (tests replace it): always call it as clock.now()."""
    return int(time.time())


def ist(t: int) -> dict:
    d = datetime.fromtimestamp(t, _ZONE)
    return {"day": d.strftime("%Y-%m-%d"), "hour": d.hour, "minute": d.minute, "weekday": WEEK[d.isoweekday() % 7],
            "hhmm": d.strftime("%H:%M")}


def today() -> str:
    return ist(now())["day"]


def nice(t: int) -> str:
    """ "09:02 AM" """
    return datetime.fromtimestamp(t, _ZONE).strftime("%I:%M %p")


def unix_at(day: str, hhmm: str) -> int:
    """The unix time of HH:MM India time on a day. "24:00" and later roll into the next day."""
    y, m, d = (int(x) for x in day.split("-"))
    h, mi = (int(x) for x in hhmm.split(":"))
    return int(datetime(y, m, d, tzinfo=_ZONE).timestamp()) + h * 3600 + mi * 60


def add_days(day: str, n: int) -> str:
    try:
        return (date.fromisoformat(day) + timedelta(days=n)).isoformat()
    except OverflowError:  # a typed date in the year 9999
        return day


def is_day(value) -> bool:
    """A real calendar date "YYYY-MM-DD". Use it for every date that comes from a request or a WhatsApp answer."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def is_month(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value))


def weekday_of(day: str) -> str:
    return WEEK[date.fromisoformat(day).isoweekday() % 7]


def is_night_shift(start: str, end: str) -> bool:
    return end <= start  # 22:00 to 06:00


def shift_day_for(t: int, start: str) -> str:
    """Which work day a check-in at `t` belongs to: the shift (yesterday's or today's) whose start is closest.
    Night shift 22:00: a check-in at 00:30 belongs to YESTERDAY's shift. Day shift: always today."""
    this_day = ist(t)["day"]
    yesterday = add_days(this_day, -1)
    return yesterday if abs(t - unix_at(yesterday, start)) < abs(t - unix_at(this_day, start)) else this_day


def distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> int:
    """Metres between two points (haversine)."""
    rad = math.pi / 180
    a = (math.sin((lat2 - lat1) * rad / 2) ** 2
         + math.cos(lat1 * rad) * math.cos(lat2 * rad) * math.sin((lng2 - lng1) * rad / 2) ** 2)
    return math.floor(2 * 6371000 * math.asin(math.sqrt(a)) + 0.5)


def long_day(day: str) -> str:
    """ "2026-11-23" → "23 Nov 2026" """
    return f"{int(day[8:])} {MONTHS[int(day[5:7]) - 1]} {day[:4]}"


def month_name(month: str) -> str:
    """ "2026-11" → "Nov 2026" """
    return f"{MONTHS[int(month[5:7]) - 1]} {month[:4]}"


def days_in_month(month: str) -> int:
    y, m = int(month[:4]), int(month[5:7])
    return (date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)).day


def pretty_distance(m: float | None) -> str:
    if m is None:
        return ""
    return f"{fixed(m / 1000, 1)} km" if m >= 1000 else f"{num(m)} m"


def hours(sec: float) -> str:
    return fixed(sec / 3600, 2)


def hm(sec: float) -> str:
    """ "9 h 4 min" · "45 min" · "8 h" """
    m = half_up(max(0, sec) / 60)
    h, r = divmod(m, 60)
    return f"{h} h {r} min" if h and r else f"{h} h" if h else f"{r} min"


# ---------- numbers as text ----------

def half_up(x: float) -> int:
    """2.5 → 3 (Python's own round gives 2): salaries, hours and distances are rounded the way people expect."""
    return math.floor(x + 0.5)


def fixed(x: float, digits: int) -> str:
    """12.345 → "12.35" with exactly that many decimals."""
    from decimal import ROUND_HALF_UP, Decimal
    return str(Decimal(x).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def num(x: float) -> str:
    """12.0 → "12", 1.5 → "1.5"."""
    return str(int(x)) if isinstance(x, float) and x.is_integer() else str(x)


def number(value) -> float:
    """What was typed into a number field or sent by a phone; anything that is not a number = 0."""
    try:
        x = float(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return x if math.isfinite(x) else 0
