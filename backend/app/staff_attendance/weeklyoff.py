"""Weekly-off rules, stored as short tokens, comma separated:
  Sun            every Sunday
  Sat2           the 2nd Saturday of the month (1 to 5): "Sun,Sat2,Sat4" = Sunday + 2nd and 4th Saturday
  Sat/2026-12-05 alternate Saturdays: that date is off, then every 2 weeks before and after it
  ""             no weekly off
  default        (a person only) use their shift's rule, else the company's (shifts.rule_of)"""
import re
from datetime import date

from app.staff_attendance.clock import WEEK, add_days, is_day, long_day, weekday_of

DAY_NAMES = dict(zip(WEEK, ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]))
_TOKEN = re.compile(r"(Sun|Mon|Tue|Wed|Thu|Fri|Sat)(?:([1-5])|/([0-9]{4}-[0-9]{2}-[0-9]{2}))?")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/-]\d{1,2}[/-]\d{4}\b", re.ASCII)
_ORD = {"1st": 1, "first": 1, "2nd": 2, "second": 2, "3rd": 3, "third": 3, "4th": 4, "fourth": 4, "5th": 5, "fifth": 5}
_ORD_NAME = ["", "1st", "2nd", "3rd", "4th", "5th"]
_NONE = {"", "none", "no", "nil", "-", "no weekly off"}
_DEFAULT = {"default", "company", "company rule", "shift rule", "company / shift rule", "same as company"}
_FILLER = set("and every each of the month on from starting off week weekly day days in a".split())
_ALTERNATE = {"alternate", "alternative", "alt", "alternating"}


def _norm(rules: list[str]) -> str:
    """In a fixed order (Sun first; every week, then nth, then alternate), so the same rule is always the same text."""
    return ",".join(sorted(set(rules), key=lambda r: (WEEK.index(r[:3]), len(r), r)))


def tokens(rule: str | None) -> list[str]:
    return [x.strip() for x in (rule or "").split(",") if x.strip()]


def is_off(rule: str | None, day: str) -> bool:
    """Is `day` off under this rule? ("default" must be resolved before; it is never off by itself.)"""
    for token in tokens(rule):
        m = _TOKEN.fullmatch(token)
        if not m or m[1] != weekday_of(day):
            continue
        if m[2]:
            off = (int(day[8:]) + 6) // 7 == int(m[2])
        elif m[3]:
            off = (date.fromisoformat(day) - date.fromisoformat(m[3])).days // 7 % 2 == 0
        else:
            off = True
        if off:
            return True
    return False


def describe(rule: str | None) -> str:
    """What people read: "Sunday + 2nd & 4th Saturday", "alternate Saturdays (off 5 Dec 2026)", "none"."""
    if rule == "default":
        return "company / shift rule"
    every, nth, alternate = [], {}, []
    for token in tokens(rule):
        m = _TOKEN.fullmatch(token)
        if not m:
            continue
        name = DAY_NAMES[m[1]]
        if m[2]:
            nth.setdefault(name, []).append(int(m[2]))
        elif m[3]:
            alternate.append(f"alternate {name}s (off {long_day(m[3])})")
        else:
            every.append(name)
    nths = [f"{' & '.join(_ORD_NAME[n] for n in sorted(ns))} {name}" for name, ns in nth.items()]
    return " + ".join(every + nths + alternate) or "none"


def parse(text, *, today: str | None = None, allow_default: bool = False) -> dict:
    """What a person typed (panel, Excel, WhatsApp) → {"rule": stored rule} or {"error": text}.
      "Sun" · "Sat, Sun" · "Sunday + 2nd Saturday" · "2nd and 4th Saturday" · "alternate Saturday from 2026-12-05" · "none"
      "alternate Saturdays" with no date: the first such day from `today` on is off.
      allow_default: "default" / "company" = use the shift's / company's rule (people only)."""
    raw = ("" if text is None else str(text)).strip()
    lower = raw.lower()
    if lower in _NONE:
        return {"rule": ""}
    if lower in _DEFAULT:
        return {"rule": "default"} if allow_default else {"error": f'Weekly off "{raw}" not understood'}
    stored = [_TOKEN.fullmatch(x) for x in tokens(raw)]
    if stored and all(stored):  # already in the stored form (also old values like "Sat,Sun")
        bad = next((m for m in stored if m[3] and (not is_day(m[3]) or weekday_of(m[3]) != m[1])), None)
        if bad:
            return {"error": f'Weekly off "{bad[0]}": the date must be a {DAY_NAMES[bad[1]]}'}
        return {"rule": _norm([m[0] for m in stored])}
    return _from_words(raw, lower, today)


def _from_words(raw: str, lower: str, today: str | None) -> dict:
    anchor = None
    for found in _DATE.findall(lower):
        m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", found)
        anchor = f"{m[3]}-{m[2]:0>2}-{m[1]:0>2}" if m else found
        if not is_day(anchor):
            return {"error": f'Weekly off "{raw}": the date {found} is not a real date'}
    out, nths, alternate = [], [], False
    for word in re.split(r"[\s,+&]+", _DATE.sub(" ", lower).replace("every other", "alternate")):
        if not word or word in _FILLER:
            continue
        if word in _ALTERNATE:
            alternate = True
            continue
        if word in _ORD:
            nths.append(_ORD[word])
            continue
        stem = word.removesuffix("s")
        wd = next((d for d in WEEK if len(word) >= 3 and d.lower() == word[:3] and DAY_NAMES[d].lower().startswith(stem)), None)
        if not wd:
            return {"error": f'Weekly off "{raw}" not understood (e.g. Sun · Sat, Sun · Sunday + 2nd and 4th Saturday · '
                             "alternate Saturday from 2026-12-05)"}
        if alternate:
            if anchor and weekday_of(anchor) != wd:
                return {"error": f'Weekly off "{raw}": {long_day(anchor)} is not a {DAY_NAMES[wd]}'}
            first = anchor or today or "2026-01-01"
            while weekday_of(first) != wd:
                first = add_days(first, 1)
            out.append(f"{wd}/{first}")
        else:
            out += [f"{wd}{n}" for n in nths] or [wd]
        nths, alternate = [], False
    if nths or alternate:
        return {"error": f'Weekly off "{raw}": say which day, e.g. 2nd Saturday'}
    return {"rule": _norm(out)}
