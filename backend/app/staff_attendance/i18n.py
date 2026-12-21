"""Staff-facing text in English and Tamil (picked on the first Hi, changed under Menu > Language).

    t(lang, key, **values)   the text; a key missing in Tamil falls back to English
    of(staff)                a t() for that person's language (not picked yet = English)

Everything a STAFF member reads comes from here: WhatsApp replies, alerts sent to them, the check-in and leave pages.
What owners, managers and approvers read stays English."""
import re

from app.staff_attendance.clock import num
from app.staff_attendance.texts_en import TEXTS as EN
from app.staff_attendance.texts_ta import TEXTS as TA

LANGS = {"en": "English", "ta": "தமிழ்"}


def lang_of(staff: dict | None = None) -> str:
    return "ta" if (staff or {}).get("lang") == "ta" else "en"


def t(lang: str, key: str, **values) -> str:
    text = (TA.get(key) if lang == "ta" else None) or EN.get(key)
    if text is None:
        return key  # a key nobody wrote: the tests catch it
    if callable(text):
        return text(**values)
    return re.sub(r"\{(\w+)\}", lambda m: m[0] if values.get(m[1]) is None else num(values[m[1]]), text)


def of(staff: dict | None):
    lang = lang_of(staff)
    return lambda key, **values: t(lang, key, **values)


# A mark's status and flags are STORED in English (the panel, the change log, exports and summaries read them as they are).
# Staff see them translated; a word nobody mapped stays as stored.
MARK_STATUS = {"Present": "ms.present", "Late": "ms.late", "Field": "ms.field", "Off-day work": "ms.offwork", "Left early": "ms.early",
               "Outside office": "ms.outside", "Rejected": "ms.rejected"}
FLAG_RULES = [  # the wording of checkin.py, jobs.py, requests.py; the specific ones before the general "<distance> from <office>"
    (r"No location", "mf.noLoc"), (r"Weak location \(±(?P<m>\d+) m\)", "mf.weak"), (r"No office location saved", "mf.noOffice"),
    (r"Location not clear: (?P<d>.+?) from (?P<office>.+), GPS ±(?P<m>\d+) m", "mf.unclear"), (r"Not on office WiFi", "mf.wifi"),
    (r"Same GPS point as on (?P<day>.+)", "mf.sameGps"), (r"Office QR not scanned", "mf.qr"), (r"Photo could not be read", "mf.photo"),
    (r"Photo could not be saved", "mf.photoLost"),
    (r"Checked out after the deadline", "mf.lateOut"), (r"Check out without check in", "mf.outNoIn"), (r"Forgot check-out", "mf.forgot"),
    (r"Correction approved by (?P<by>.+)", "mf.fix"), (r"Permission (?P<time>.+?) approved by (?P<by>.+)", "mf.perm"),
    (r"(?P<d>[\d.]+ k?m) from (?P<office>.+)", "mf.far"),
]


def status_word(lang: str, status: str | None) -> str:
    """A leave's or request's status (stored: pending, approved, rejected, cancelled) inside a sentence."""
    return t(lang, f"st.{status}") if f"st.{status}" in EN else status or ""


def mark_status(lang: str, status: str | None) -> str:
    return t(lang, MARK_STATUS[status]) if status in MARK_STATUS else status or ""


def flags_text(lang: str, flags: str | None) -> str:
    def one(flag: str) -> str:
        for pattern, key in FLAG_RULES:
            if m := re.fullmatch(pattern, flag):
                return t(lang, key, **m.groupdict())
        return flag
    return " · ".join(one(f) for f in (flags or "").split(" · ") if f)
