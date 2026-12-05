"""Human-facing dates for CSV exports: "25 Nov 2026" (no leading zero, fixed English month names)."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

_IST = ZoneInfo("Asia/Kolkata")

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def csv_date(value) -> str:
    """A date, datetime or ISO 'YYYY-MM-DD...' string as '25 Nov 2026'. Empty or unreadable input comes back as given."""
    if not value:
        return ""
    if isinstance(value, str):
        try:
            # A timestamp is a moment: read its day in India. A bare date is that day.
            value = (datetime.fromisoformat(value.replace("Z", "+00:00")) if len(value) > 10
                     else date.fromisoformat(value))
        except ValueError:
            return value
    if isinstance(value, datetime):
        value = (value.astimezone(_IST) if value.tzinfo else value).date()
    return f"{value.day} {_MONTHS[value.month - 1]} {value.year}"
