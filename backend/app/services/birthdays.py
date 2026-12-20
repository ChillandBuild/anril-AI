"""The customer's birthday (leads.birthday, migration 410), read from what staff type, a CSV column, or an
ad / WhatsApp form answer. Feeds the journeys start "It's their birthday" (journey_starts.scan_birthdays)."""
import re
from datetime import date, datetime

_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y")
# Meta's own date of birth question answers MM/DD/YYYY; only its forms read month first.
_MONTH_FIRST = ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y")
_KEYS = {"dateofbirth", "dob", "birthday", "birthdate"}


def _today() -> date:
    return date.today()


def parse(value, month_first: bool = False) -> date | None:
    """A real past date from 1900 on, or None (empty, unreadable, impossible or in the future).
    month_first: 03/07/1990 is 7 March (Meta Instant Forms); otherwise it is 3 July."""
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        found = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()[:10] if re.match(r"\d{4}-\d{2}-\d{2}T", value.strip()) else value.strip()
        found = None
        for fmt in (_MONTH_FIRST if month_first else _FORMATS):
            try:
                found = datetime.strptime(text, fmt).date()
                break
            except ValueError:
                continue
    else:
        return None
    if not found or found.year < 1900 or found > _today():
        return None
    return found


def from_answers(answers: dict | None, month_first: bool = False) -> date | None:
    """The birthday among a form's answers: a question named date of birth / DOB / birthday / birth date."""
    for key, val in (answers or {}).items():
        if re.sub(r"[^a-z]", "", str(key).lower()) in _KEYS:
            if isinstance(val, (list, tuple)):
                val = val[0] if val else None
            found = parse(val, month_first)
            if found:
                return found
    return None
