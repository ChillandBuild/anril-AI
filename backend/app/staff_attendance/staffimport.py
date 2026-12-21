"""Adding staff in bulk or in one line, with the same checks everywhere:
  Excel (.xlsx) or .csv file: on the Staff page (preview with what is wrong per line, then confirm) and on WhatsApp (the
  employer sends the file as a document → summary → "Yes, add").
  One typed line on WhatsApp: "Ravi 9876543210 Chennai branch" or "Meena, 98765 43210, Sales, 9:30-6:30".
Nothing is saved until the person confirms; then each one goes through admin.add_staff, exactly like a person typed into the
Staff page. Columns: Name, Phone, Branch, Team, Shift, Joined, Salary, Weekly off."""
import csv
import io
import re

from app.staff_attendance import audit, clock, db, sheets, shifts, weeklyoff
from app.staff_attendance.clock import num
from app.staff_attendance.flows import parse_date, parse_range

MAX_ROWS = 1000


def as_text(v) -> str:
    """A cell as text: 9876543210 → "9876543210", empty → "" """
    return "" if v is None else num(v)


def _one_line(v) -> str:
    return re.sub(r"\s+", " ", as_text(v)).strip()


def show_phone(p: str | None) -> str:
    return f"+{p[:-10]} {p[-10:-5]} {p[-5:]}" if p and len(p) > 10 else p or ""


def clean_team(v) -> str:
    return _one_line(v)[:40]


# ---------- reading the values ----------

def norm_phone(v) -> str | None:
    """ "98765 43210", "+91-98765-43210", "09876543210", "+91 098765 43210", 919876543210 → "919876543210".
    A 10-digit number starting 6 to 9 is taken as Indian; 91 + such a number is Indian too. Any other country only when
    written with + or 00 ("+44 20 7946 0958"). Letters are refused: "... ext 2", and "9.87654321E+09" (a CSV saved by Excel
    lost the digits)."""
    s = as_text(v).strip()
    if any(c.isalpha() for c in s):
        return None
    d = re.sub("[^0-9]", "", s).removeprefix("00")
    if len(d) == 13 and d.startswith("910"):  # +91 0 98765 43210: the 0 after 91 is dropped
        d = "91" + d[3:]
    if len(d) == 11 and d.startswith("0"):
        d = d[1:]
    if re.fullmatch("(91)?[6-9][0-9]{9}", d):
        return d if len(d) == 12 else "91" + d
    return d if s.startswith(("+", "00")) and 11 <= len(d) <= 15 and not d.startswith("0") else None


_BARE_RANGE = re.compile(r"([0-9]{1,2})(?:[:.]([0-9]{2}))?\s*(?:-|–|—|to)\s*([0-9]{1,2})(?:[:.]([0-9]{2}))?", re.I)


def parse_shift_range(s: str) -> dict | None:
    """ "9:30-6:30" (a day shift: morning → evening), "10 am - 7 pm", "22:00-06:00" → {"from", "to"} """
    r = parse_range(s)
    if "from" in r:
        return None if r["from"] == r["to"] else r
    m = _BARE_RANGE.fullmatch(s.strip()) if r["error"] == "ampm" else None
    if not m:
        return None
    h1, m1, h2, m2 = (int(x or 0) for x in m.groups())
    if h1 > 12 or h2 > 12 or m1 > 59 or m2 > 59:
        return None
    start = f"{h1:02}:{m1:02}"  # no AM / PM: the start is in the morning (12 = noon), the end the first such time after it
    morning, evening = f"{h2 % 12:02}:{m2:02}", f"{h2 % 12 + 12:02}:{m2:02}"
    end = morning if morning > start else evening
    return None if end == start else {"from": start, "to": end}


def _words(s) -> str:
    """For comparing office names: "Chennai Branch" = "chennai"."""
    s = re.sub(r"\b(branch|office)\b", " ", as_text(s).lower(), flags=re.ASCII)
    return re.sub(r"[^a-z0-9\u0b80-\u0bff]+", " ", s).strip()


def find_branch(company: dict, text, branch_id: int | None = None) -> dict:
    """An office by name ("Chennai", "chennai branch") → {"branch"}, {"field": True} for field staff, {"error"}, or {} when
    empty. branch_id: a branch manager may only use theirs."""
    wanted = _words(text)
    if not wanted:
        return {}
    if wanted in ("field", "field staff"):
        return {"field": True}
    offices = db.branches(company["id"])
    b = next((x for x in offices if _words(x["name"]) == wanted), None)
    if not b:
        known = f" (offices: {', '.join(x['name'] for x in offices)})" if offices else ""
        return {"error": f'No office called "{as_text(text).strip()}"{known}'}
    if branch_id and b["id"] != branch_id:
        return {"error": "You can only add staff to your own office"}
    return {"branch": b}


def find_shift(company: dict, text) -> dict:
    """A shift by name ("General", "night") or times ("9:30-6:30": the fixed shift with those times, made on save if new)
    → {"shift_id", "label"} | {"shift_start", "shift_end", "label"} | {"error"} | {} when empty"""
    typed = as_text(text).strip()
    if not typed:
        return {}
    known = db.shifts(company["id"])
    sh = next((x for x in known if x["name"].lower() == typed.lower()), None)
    if sh:
        return {"shift_id": sh["id"], "label": _shift_label(sh)}
    r = parse_shift_range(typed)
    if not r:
        names = f" (shifts: {', '.join(x['name'] for x in known)})" if known else ""
        return {"error": f'No shift called "{typed}"{names}'}
    same = next((x for x in known if (x["kind"], x["start_time"], x["end_time"]) == ("fixed", r["from"], r["to"])), None)
    return {"shift_start": r["from"], "shift_end": r["to"],
            "label": _shift_label(same) if same else f"{r['from']}–{r['to']} (a new shift)"}


def _shift_label(sh: dict) -> str:
    return f"{sh['name']} ({shifts.shape(sh)['label']})"


def _read_date(v) -> dict:
    """An Excel date (a number of days), or typed: "2026-11-01", "1/11/2026" (day first), "1 Nov 2026"."""
    if v is None or v == "":
        return {}
    day = parse_date(v, clock.today()) if isinstance(v, str) else sheets.excel_date(v)
    return {"day": day} if day else {"error": f'Joined date "{as_text(v)}" not understood (use e.g. 2026-11-01 or 1/11/2026)'}


def _read_salary(v) -> dict:
    if v is None or v == "":
        return {}
    typed = re.sub(r"rs\.?|inr|₹|,|\s", "", as_text(v), flags=re.I) or "0"
    amount = float(typed) if re.fullmatch(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)(e[+-]?[0-9]+)?", typed, re.I) else -1
    return {"amount": clock.half_up(amount)} if 0 <= amount < 1e8 else {"error": f'Salary "{as_text(v)}" is not a number'}


def _read_off(v) -> dict:
    """ "Sun", "Sat, Sun", "Sunday + 2nd and 4th Saturday", "alternate Saturday from 2026-12-05", "none" → {"rule"}.
    Empty → "default" = the person's shift rule, else the company's."""
    typed = as_text(v).strip()
    if not typed:
        return {"rule": "default"}
    r = weeklyoff.parse(typed, today=clock.today(), allow_default=True)
    if "error" in r:
        return {"error": re.sub(r" \(e\.g\..*\)$", " (use e.g. Sun or Sat, Sun or Sunday + 2nd Saturday)", r["error"])}
    return r


def _off_text(company: dict, rule: str) -> str:
    """How a rule reads in the preview: "Sunday + 2nd Saturday", or "company rule (Sunday)"."""
    if rule != "default":
        return weeklyoff.describe(rule)
    usual = company["weekly_off"]
    return f"company rule ({weeklyoff.describe('Sun' if usual is None else usual)})"


# ---------- files ----------

def parse_csv(text: str) -> list[list[str]]:
    """As Excel saves it: quotes, commas (or ; / tab in some languages), a BOM, CRLF."""
    text = text.removeprefix("\ufeff")
    separator = max(",;\t", key=text.split("\n")[0].count)
    return [[cell.strip() for cell in row] or [""] for row in csv.reader(io.StringIO(text, newline=""), delimiter=separator)]


def read_file(data: bytes, filename: str = "") -> dict:
    """→ {"rows"} | {"error"}"""
    if len(data) > sheets.MAX_FILE:
        return {"error": "The file is too big (more than 5 MB)."}
    is_zip = data.startswith(b"PK\x03\x04")
    name = filename.lower()
    if name.endswith(".xls") and not is_zip:
        return {"error": 'This is an old Excel file (.xls). Open it in Excel and "Save as" .xlsx, then send it again.'}
    try:
        if is_zip:
            return {"rows": sheets.read(data)}
        if name.endswith((".csv", ".txt")) or not name:
            return {"rows": parse_csv(data.decode("utf-8", "replace"))}
    except Exception:  # whatever is wrong inside a file someone made elsewhere, the answer is the same
        return {"error": "This file could not be read. Please save it as Excel (.xlsx) and try again."}
    return {"error": "Please send an Excel file (.xlsx) or a .csv file."}


def template(company: dict) -> bytes:
    """The file people download and fill in: the headings and two sample rows."""
    offices, usual = db.branches(company["id"]), db.default_shift(company["id"])
    office = offices[0]["name"] if offices else "Main office"
    heads = ["Name", "Phone", "Branch", "Team", "Shift", "Joined", "Salary", "Weekly off"]
    return sheets.write([{"sheet": "Staff", "freeze_rows": 1, "rows": [
        [{"v": head, "s": "bold"} for head in heads],
        ["Ravi Kumar", "9876543210", office, "Sales", "9:30-6:30", "2026-12-01", 18000, "Sun"],
        ["Meena", "919876543211", office, "Support", usual["name"] if usual else "General", "", "", "Sat, Sun"],
    ]}])


# ---------- checking the rows ----------

COLUMNS = {
    "name": ["name", "staff name", "employee name", "full name", "employee"],
    "phone": ["phone", "whatsapp", "whatsapp number", "whatsapp no", "mobile", "mobile number", "mobile no", "phone number",
              "phone no", "number", "contact", "contact number"],
    "branch": ["branch", "office", "location", "branch office", "site"],
    "team": ["team", "department", "dept", "team department", "department team"],
    "shift": ["shift", "shift time", "shift timing", "timing", "timings", "work time"],
    "joined": ["joined", "joined on", "joining date", "date of joining", "doj", "join date", "joining"],
    "salary": ["salary", "monthly salary", "salary per month", "monthly pay", "pay"],
    "off": ["weekly off", "week off", "off day", "weekly holiday", "off"],
}
_COLUMN = {heading: key for key, headings in COLUMNS.items() for heading in headings}


def _headings(row: list) -> dict[str, int]:
    """Which column is what: {"name": 0, "phone": 1, ...}. A heading twice: the first one counts."""
    found: dict[str, int] = {}
    for i, cell in enumerate(row):
        key = _COLUMN.get(_one_line(re.sub("[^a-z ]", " ", as_text(cell).lower())))
        if key:
            found.setdefault(key, i)
    return found


def check(ctx, rows: list[list]) -> dict:
    """rows (from read_file) → {"people": [{"line", "name", "phone", "errors", "again", "f", "team", "office", "shift",
    "joined", "salary", "off"}]}, with "error" too when nobody can be read. f is ready for admin.add_staff; again = removed or
    leaving, so added back. A person with errors is never saved."""
    found = [_headings(row) for row in rows[:10]]
    at = next((i for i, columns in enumerate(found) if {"name", "phone"} <= columns.keys()), None)
    if at is None:
        return {"people": [], "error": "The first row must have the column names: Name and Phone (and if you like Branch, Team, "
                                       "Shift, Joined, Salary, Weekly off). Download the template to see how."}
    lines = [(i, row) for i, row in enumerate(rows[at + 1:], at + 2) if any(as_text(v).strip() for v in row)]
    if len(lines) > MAX_ROWS:
        return {"people": [], "error": f"The file has {len(lines)} people. Please send at most {MAX_ROWS} at a time."}
    with db.scope():
        everyone = {s["phone"]: s for s in db.staff_list(ctx.company["id"])}  # once, not a question per line
        seen: dict[str, int] = {}
        return {"people": [_person(ctx, line, {k: row[c] for k, c in found[at].items() if c < len(row)}, everyone, seen)
                           for line, row in lines]}


def _person(ctx, line: int, cells: dict, everyone: dict[str, dict], seen: dict[str, int]) -> dict:
    company = ctx.company
    name = _one_line(cells.get("name"))[:60]
    phone = norm_phone(cells.get("phone"))
    problems, again = _phone_problems(ctx, cells.get("phone"), phone, everyone.get(phone), seen.setdefault(phone, line), line)
    office = find_branch(company, cells.get("branch"), ctx.branch_id)
    shift = find_shift(company, cells.get("shift"))
    joined = _read_date(cells.get("joined"))
    salary = _read_salary(cells.get("salary")) if ctx.can("salary") else {}
    off = _read_off(cells.get("off"))
    team = clean_team(cells.get("team"))
    f = {"name": name, "phone": phone or "", "level": "staff", "field_staff": "1" if "field" in office else "0", "team": team}
    if "branch" in office:
        f["branch_id"] = str(office["branch"]["id"])
    if "shift_id" in shift:
        f["shift_id"] = str(shift["shift_id"])
    if "shift_start" in shift:
        f |= {"shift_start": shift["shift_start"], "shift_end": shift["shift_end"]}
    if "day" in joined:
        f["joined_on"] = joined["day"]
    if "amount" in salary:
        f["monthly_salary"] = str(salary["amount"])
    if "rule" in off:
        f["weekly_off"] = off["rule"]
    own = db.branch(company["id"], ctx.branch_id) if ctx.branch_id else None
    return {
        "line": line, "name": name, "phone": phone,
        "errors": [*([] if name else ["Name is empty"]), *problems,
                   *(x["error"] for x in (office, shift, joined, salary, off) if "error" in x)],
        "again": again, "f": f, "team": team,
        "office": "Field staff" if "field" in office else (office.get("branch") or own or {}).get("name", ""),
        "shift": shift.get("label", ""), "joined": joined.get("day", ""), "salary": salary.get("amount"),
        "off": _off_text(company, off["rule"]) if "rule" in off else "",
    }


def _phone_problems(ctx, typed, phone: str | None, was: dict | None, first_line: int, line: int) -> tuple[list[str], bool]:
    """(what is wrong with it, someone who was here before)"""
    if not phone:
        shown = as_text(typed)
        return [f'Phone "{shown}" looks wrong (10 digits, or with country code)' if shown.strip() else "Phone is empty"], False
    problems = [f"Same phone as line {first_line}"] if first_line != line else []
    if ctx.branch_id and was and was["branch_id"] != ctx.branch_id:
        return [*problems, "This number belongs to someone at another office (ask the owner or HR)"], False
    if was and was["active"] and not was["left_on"]:
        return [*problems, f"Already on staff as {was['name']}"], False
    return problems, bool(was)


def save(ctx, people: list[dict], source: str = "Excel") -> dict:
    """The people without errors, each through admin.add_staff. → {"added": n, "failed": [{"line", "name", "error"}]}"""
    from app.staff_attendance.admin import add_staff  # here, not at the top: admin.py also uses this file
    good = [p for p in people if not p["errors"]]
    answers = [(p, add_staff(ctx, p["f"])) for p in good]
    failed = [{"line": p["line"], "name": p["name"], "error": error} for p, error in answers if error]
    added = len(good) - len(failed)
    if added:
        audit.log(ctx.company["id"], ctx.by, f"Staff imported ({added})", source, "",
                  f"{added} added{f', {len(failed)} not added' if failed else ''}")
    return {"added": added, "failed": failed}


# ---------- one typed line (WhatsApp "Add staff") ----------

_PHONE_IN = re.compile(r"\+?[0-9][0-9\s-]{8,17}[0-9]")
_CLOCK = r"[0-9]{1,2}(?:[:.][0-9]{2})?\s*(?:am|pm)?"
_RANGE_IN = re.compile(rf"{_CLOCK}\s*(?:-|–|—|\bto\b)\s*{_CLOCK}", re.I)
# "joined 5 Jan" / "from 2026-12-07" anywhere in the line: the joined date (someone added back: their NEW joined date)
_JOINED_IN = re.compile(
    r"(?:^|[\s,])(?:joined|joining|joins|rejoined|rejoins|from)\s+([0-9]{4}-[0-9]{1,2}-[0-9]{1,2}|"
    r"[0-9]{1,2}[/.-][0-9]{1,2}(?:[/.-][0-9]{2,4})?|[0-9]{1,2}\s+[a-z]{3,9}(?:\s+[0-9]{4})?|"
    r"[a-z]{3,9}\s+[0-9]{1,2}(?:\s+[0-9]{4})?|today|tomorrow)(?=[\s,]|\Z)", re.I)


def parse_line(ctx, line: str) -> dict:
    """ "Ravi 9876543210 Chennai branch" · "Meena, 98765 43210, Sales, 9:30-6:30" · "Arun Kumar +91 98765 43212 night field"
    → {"person"} (as check() gives it, "errors" included) | {"error"} when there is no phone or name at all"""
    text = re.sub(r"^\s*add( staff)?(\s*[:-]\s*|\s+)", "", line, flags=re.I).strip()
    joined = _JOINED_IN.search(text)
    if joined:
        text = re.sub(r"\s*,\s*(?=,|\Z)", "", f"{text[:joined.start()]} {text[joined.end():]}").strip()
    found = next((m for m in _PHONE_IN.finditer(text) if norm_phone(m[0])), None)
    if not found:
        return {"error": "I could not find a WhatsApp number in that. Type the name and the 10-digit number, "
                         "e.g. *Ravi 9876543210 Chennai*."}
    before, after = text[:found.start()], text[found.end():]
    with_commas = bool(re.search(r"[,;\n]", text))
    if with_commas:  # "Meena, 98765 43210, Sales, 9:30-6:30": the name is the first piece
        name, *parts = [x.strip() for x in re.split(r"[,;\n]+", f"{before},{after}") if x.strip()] or [""]
    else:  # "Ravi 9876543210 Chennai branch": the name is before the number
        name, parts = before, [after.strip()]
    name = _one_line(name)[:60]
    if not name:
        return {"error": "Please put the name first, e.g. *Ravi 9876543210 Chennai*."}
    fields = {"field": False, "branch": "", "shift": ""}
    with db.scope():
        left = [_take(ctx.company, part, fields, loose=i > 0 or not with_commas) for i, part in enumerate(parts)]
        team = " ".join(x for x in left if x)
        office = "Field" if fields["field"] else fields["branch"]
        row = [name, norm_phone(found[0]), office, team, fields["shift"], joined[1] if joined else ""]
        return {"person": check(ctx, [["Name", "Phone", "Branch", "Team", "Shift", "Joined"], row])["people"][0]}


def _take(company: dict, part: str, fields: dict, loose: bool) -> str:
    """One piece that is not the name: an office, a shift or "field" goes into fields. → what is left of it (the team)
    loose (all but the first piece after the name in a line with commas): "field" and a shift name may be any of the words,
    else only the whole piece."""
    left = part
    times = _RANGE_IN.search(left)
    if times and parse_shift_range(times[0]):
        fields["shift"] = times[0]
        left = f"{left[:times.start()]} {left[times.end():]}".strip()
    if re.fullmatch("field( staff)?", left, re.I) or loose and re.search(r"(^|\s)field( staff)?(\s|\Z)", left, re.I):
        fields["field"] = True
        left = _one_line(re.sub(r"(^|\s)field( staff)?(?=\s|\Z)", " ", left, flags=re.I))
    if left and not fields["branch"]:
        left = _take_office(company, left, fields)
    if not left:
        return ""
    known = db.shifts(company["id"])
    if loose and not fields["shift"]:
        for sh in sorted(known, key=lambda x: -len(x["name"])):
            shorter, hits = re.subn(rf"(^|\s){re.escape(sh['name'])}(?=\s|\Z)", " ", left, count=1, flags=re.I)
            if hits:
                fields["shift"], left = sh["name"], _one_line(shorter)
                break
        if not left:
            return ""
    sh = next((x for x in known if x["name"].lower() == left.lower()), None)
    if sh and not fields["shift"]:
        fields["shift"] = sh["name"]
        return ""
    if not fields["branch"] and re.search(r"\b(branch|office)\b", part, re.I):  # an office we don't have: shown as an error
        fields["branch"] = part
        return ""
    return left


def _take_office(company: dict, text: str, fields: dict) -> str:
    """An office name inside the words ("Chennai branch", "sales chennai") is taken out, the rest stays as typed."""
    typed = [(word, plain) for word in text.split() if (plain := _words(word))]
    offices = [(b["name"], _words(b["name"]).split()) for b in db.branches(company["id"])]
    for name, wanted in sorted(offices, key=lambda x: -len(x[1])):
        at = next((i for i in range(len(typed)) if [plain for _, plain in typed[i:i + len(wanted)]] == wanted), None)
        if wanted and at is not None:
            fields["branch"] = name
            return " ".join(word for word, _ in typed[:at] + typed[at + len(wanted):])
    return text


def describe(p: dict) -> str:
    """How a person reads back on WhatsApp before "Yes, add". Someone added back after leaving joins again on a NEW date
    (default today): their earlier days stay, the time away is not absent."""
    lines = [f"Name: {p['name']}", f"WhatsApp: {show_phone(p['phone'])}", f"Office: {p['office'] or 'First office'}",
             p["team"] and f"Team: {p['team']}", f"Shift: {p['shift'] or 'Default shift'}", f"Weekly off: {p['off']}"]
    if p["again"]:
        lines.append(f"Joined again: {p['joined'] or clock.today()} (worked here before: those days are kept, the time away is not "
                     "absent. Another date: add e.g. *joined 5 Jan* to the line)")
    elif p["joined"]:
        lines.append(f"Joined: {p['joined']}")
    return "\n".join(line for line in lines if line)
