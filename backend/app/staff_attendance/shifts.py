"""Shifts. The company makes named shifts once; one is the default, and a person uses it unless given another. Editing a
shift changes everyone on it.
  FIXED:    start, end (end earlier than start = night shift), half-day split time (empty = middle), late grace.
  FLEXIBLE: hours needed per day, optional "come in between" window. Late only after the window ends (no window = never
            late). Less than the hours = "Short hours"; less than half = half day in salary. Overtime = beyond the hours.
Several check-ins / check-outs a day are allowed: worked = all in→out pairs added up; late = first check-in.
Break rule per shift: none · fixed (N unpaid minutes, deducted when not marked) · marked (staff tap Break start / end; N =
minutes allowed, 0 = no limit). A fixed shift's hours needed = its length minus N.

times()             the ONE place that turns a shift + a day (+ half-day leave) into clock times: don't read staff.shift_*
planner() / plan()  which shift a person works on a DAY: the roster for that day, else their own shift and weekly-off rule
day_at()            which work day a time belongs to, with the roster (night shifts too)"""
import re

from app.staff_attendance import clock, db, weeklyoff
from app.staff_attendance.clock import DAY, add_days, half_up, num, number, unix_at

HHMM = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def middle(start: str, end: str) -> str:
    s, e = _minutes(start), _minutes(end)
    m = half_up((s + e + (DAY // 60 if e <= s else 0)) / 2) % 1440
    return f"{m // 60:02}:{m % 60:02}"


def shape(row: dict) -> dict:
    """A row of `shifts` → the fields the rest of the package uses."""
    flexible = row.get("kind") == "flexible"
    start, end = row.get("start_time") or "09:30", row.get("end_time") or "18:30"
    grace, mode = row.get("grace_min"), row.get("break_mode")
    sh = {
        "id": row.get("id"), "name": row.get("name") or "", "flexible": flexible, "start": start, "end": end,
        "split": None if flexible else row.get("split_time") or middle(start, end), "split_set": bool(row.get("split_time")),
        "grace": 10 if grace is None else grace, "hours_needed": (row.get("hours_needed") or 8) if flexible else None,
        "win_start": (row.get("window_start") or None) if flexible else None,
        "win_end": (row.get("window_end") or None) if flexible else None,
        "weekly_off": row.get("weekly_off"),  # None = the company's rule
        "break_mode": mode if mode in ("fixed", "marked") else "none", "break_min": row.get("break_min") or 0,
    }
    if flexible:
        window = f" (come {sh['win_start']}–{sh['win_end']})" if sh["win_start"] and sh["win_end"] else ""
        sh["label"] = f"Flexible {num(sh['hours_needed'])} h{window}"
    else:
        sh["label"] = f"{start}–{end}{' 🌙' if clock.is_night_shift(start, end) else ''}"
    return sh


def _own_times(staff: dict, grace: int | None) -> dict:
    return shape({"kind": "fixed", "start_time": staff.get("shift_start"), "end_time": staff.get("shift_end"), "grace_min": grace})


def of(cid: int, staff: dict) -> dict:
    """The person's shift: their own, else the company default, else (a company without any) the times on their row."""
    row = (staff["shift_id"] and db.shift(cid, staff["shift_id"])) or db.default_shift(cid)
    return shape(row) if row else _own_times(staff, (db.company_by_id(cid) or {}).get("late_grace_min"))


def _start_clock(sh: dict) -> str:
    return (sh["win_start"] or "00:00") if sh["flexible"] else sh["start"]


def day_for(sh: dict, t: int) -> str:
    """Which work day a check-in at t belongs to (night shift after midnight = yesterday's shift)."""
    return clock.shift_day_for(t, _start_clock(sh))


def rule_of(company: dict, staff: dict, sh: dict) -> str:
    """The weekly-off rule on a person's usual plan: their own, else their shift's, else the company's."""
    own, usually = staff.get("weekly_off"), company.get("weekly_off")
    if own != "default":
        return "Sun" if own is None else own
    if sh["weekly_off"] is not None:
        return sh["weekly_off"]
    return "Sun" if usually is None else usually


def planner(company: dict | int, from_day: str, to_day: str, staff: dict | None = None):
    """A function (staff, day) → {"sh", "off", "rostered"} for the days from..to. The roster row for that day wins (a shift,
    or Off); otherwise their own shift and weekly-off rule. On a roster "Off" day sh is their usual shift (for off-day work).
    Everything is read ONCE here (roster, every shift, the default): the function it returns asks the database nothing, so a
    month for 200 people is 3 queries, not one per person per day."""
    if not isinstance(company, dict):
        company = db.company_by_id(company)
    cid = company["id"]
    found = db.roster_of(staff["id"], cid, from_day, to_day) if staff else db.roster_between(cid, from_day, to_day)
    roster = {(r["staff_id"], r["day"]): r for r in found}
    shapes = {row["id"]: shape(row) for row in db.shifts(cid, True)}
    standard = db.default_shift(cid)
    bases: dict[int, dict] = {}

    def on(person: dict, day: str) -> dict:
        base = bases.get(person["id"])
        if base is None:
            base = bases[person["id"]] = shapes.get(person["shift_id"]) or (
                shape(standard) if standard else _own_times(person, company.get("late_grace_min")))
        r = roster.get((person["id"], day))
        if r:
            return {"sh": base if r["off"] else shapes.get(r["shift_id"]) or base, "off": bool(r["off"]), "rostered": True}
        return {"sh": base, "off": weeklyoff.is_off(rule_of(company, person, base), day), "rostered": False}

    return on


def usual(company: dict, staff: dict, day: str) -> dict:
    """The plan without the roster (what the roster page shows as "usual")."""
    sh = of(company["id"], staff)
    return {"sh": sh, "off": weeklyoff.is_off(rule_of(company, staff, sh), day), "rostered": False}


def plan(company: dict, staff: dict, day: str) -> dict:
    return planner(company, day, day)(staff, day)


def day_at(company: dict, staff: dict, t: int) -> str:
    """Which work day a time belongs to, with the roster: yesterday's shift or today's, whichever starts closer to t (a night
    shift checked out at 6 AM is yesterday's; a person on nights yesterday and days today is judged by each)."""
    today = clock.ist(t)["day"]
    yesterday = add_days(today, -1)
    on = planner(company, yesterday, today)
    last, this = on(staff, yesterday)["sh"], on(staff, today)["sh"]
    last_start, this_start = unix_at(yesterday, _start_clock(last)), unix_at(today, _start_clock(this))
    # still inside yesterday's night shift (e.g. 05:00 after a 22:00–06:00 night, with a day shift rostered today)
    if not last["flexible"] and clock.is_night_shift(last["start"], last["end"]) and last_start <= t < unix_at(today, last["end"]):
        return yesterday
    return yesterday if abs(t - last_start) < abs(t - this_start) else today


def times(sh: dict, day: str, *, leave: dict | None = None, first_in: int | None = None, permissions: list[dict] = ()) -> dict:
    """Clock times of one work day.
      leave:       an approved leave on that day (half-day leave moves late / early to the split time and halves the hours)
      first_in:    their first check-in that day (flexible: the reminder and the end of the day count from it)
      permissions: approved permission by the hour [{"from", "to"}] (unix, requests.permission_times): one that covers the
                   start moves "late" (and "not in yet") to its end; one that reaches the end moves "left early" to its start
    → start_at, end_at  the shift (flexible: window start or midnight → first check-in + hours)
      due_by            from this time a person who has not come is "not in yet" / absent
      late_from         late minutes are counted from here (None = never late); late when more than grace_sec past it
      early_before      leaving before this (minus grace) is "Left early" (None = never: flexible uses Short hours instead)
      need_sec          hours to work (flexible) / shift length (fixed); half-day leave = half
      shift_sec         a full day's length, for overtime"""
    half = (leave.get("half") or "whole") if leave and leave.get("half_day") else None  # older half-day leave has no half recorded
    r = _flexible_times(sh, day, half, first_in) if sh["flexible"] else _fixed_times(sh, day, half)
    for p in permissions:
        if r["late_from"] is not None and p["from"] <= r["late_from"] + r["grace_sec"] and p["to"] > r["late_from"]:
            r["late_from"], r["due_by"] = p["to"], max(r["due_by"], p["to"])
        if r["early_before"] is not None and p["to"] >= r["early_before"] - r["grace_sec"] and p["from"] < r["early_before"]:
            r["early_before"] = p["from"]
    return r


def _flexible_times(sh: dict, day: str, half: str | None, first_in: int | None) -> dict:
    need = half_up(sh["hours_needed"] * 3600)
    opens = _start_clock(sh)
    start_at = unix_at(day, opens)
    late_from = due_by = None
    if sh["win_end"]:
        late_from = unix_at(day, sh["win_end"]) + (DAY if sh["win_end"] <= opens else 0)
        if half == "first":  # morning off: may come half the hours later
            late_from += need // 2
        due_by = late_from
    else:
        due_by = unix_at(day, "24:00")
    need_sec = need // 2 if half else need
    begins = max(start_at, due_by) if first_in is None else first_in
    return {"start_at": start_at, "end_at": begins + need_sec, "due_by": due_by, "late_from": late_from, "grace_sec": 0,
            "early_before": None, "need_sec": need_sec, "shift_sec": need, "split_at": None, "flexible": True}


def _fixed_times(sh: dict, day: str, half: str | None) -> dict:
    start_at, end_at, split_at = (unix_at(day, sh[k]) for k in ("start", "end", "split"))
    if end_at <= start_at:
        end_at += DAY
    if split_at < start_at:
        split_at += DAY
    if split_at > end_at:
        split_at = (start_at + end_at) // 2
    length = end_at - start_at
    if sh["break_mode"] != "none":  # an unpaid break is not work time
        length -= min(sh["break_min"] * 60, length // 2)
    r = {"start_at": start_at, "end_at": end_at, "due_by": start_at, "late_from": start_at, "grace_sec": sh["grace"] * 60,
         "early_before": end_at, "need_sec": length, "shift_sec": length, "split_at": split_at, "flexible": False}
    if half == "first":  # morning off: late counted from the split (no break in a half day)
        r |= {"late_from": split_at, "due_by": split_at, "need_sec": end_at - split_at}
    elif half == "second":  # afternoon off: leaving after the split is fine
        r |= {"early_before": split_at, "need_sec": split_at - start_at}
    elif half == "whole":
        r["need_sec"] = length // 2
    return r


def late_minutes(tm: dict, first_in: int | None) -> int:
    if tm["late_from"] is None or first_in is None:
        return 0
    return max(0, half_up((first_in - tm["late_from"]) / 60))


def is_late(tm: dict, first_in: int | None) -> bool:
    return tm["late_from"] is not None and first_in is not None and first_in - tm["late_from"] > tm["grace_sec"]


def from_form(f: dict, today: str | None = None) -> dict:
    """Form values → {"shift": what db.save_shift takes} or {"error": text}."""
    def text(key: str) -> str:
        return str(f.get(key) or "").strip()

    def whole(key: str, most: int) -> int:
        return min(most, max(0, half_up(number(f.get(key)))))

    name = text("name")[:40]
    if not name:
        return {"error": "Give the shift a name, e.g. General or Night."}
    weekly_off = None  # = the company's rule
    if text("weekly_off"):
        rule = weeklyoff.parse(text("weekly_off"), today=today)
        if "error" in rule:
            return rule
        weekly_off = rule["rule"]
    mode = f.get("break_mode") if f.get("break_mode") in ("fixed", "marked") else "none"
    break_min = 0 if mode == "none" else whole("break_min", 240)
    if mode == "fixed" and not break_min:
        return {"error": "A fixed break needs its minutes, e.g. 30 or 60."}
    kind = "flexible" if f.get("kind") == "flexible" else "fixed"
    found = _flexible_fields(text, number(f.get("hours_needed"))) if kind == "flexible" else _fixed_fields(text, whole("grace_min", 120))
    if "error" in found:
        return found
    return {"shift": {"name": name, "kind": kind, **found, "weekly_off": weekly_off, "break_mode": mode, "break_min": break_min}}


def _fixed_fields(text, grace: int) -> dict:
    start, end, split = text("start_time"), text("end_time"), text("split_time")
    if not HHMM.match(start) or not HHMM.match(end) or start == end:
        return {"error": "Shift start and end must be times, and not the same."}
    if split:
        if not HHMM.match(split):
            return {"error": "Half-day split must be a time, or empty for the middle of the shift."}
        into, length = ((_minutes(x) - _minutes(start)) % 1440 for x in (split, end))
        if not 0 < into < length:
            return {"error": "The half-day split must be inside the shift."}
    return {"start_time": start, "end_time": end, "split_time": split or None, "grace_min": grace}


def _flexible_fields(text, hours: float) -> dict:
    if not 1 <= hours <= 16:
        return {"error": "Hours needed per day must be between 1 and 16."}
    opens, closes = text("window_start"), text("window_end")
    if (opens or closes) and not (HHMM.match(opens) and HHMM.match(closes) and opens < closes):
        return {"error": '"Come in between" needs both times, the first earlier (or leave both empty).'}
    return {"hours_needed": half_up(hours * 4) / 4, "window_start": opens or None, "window_end": closes or None, "grace_min": 0}


def break_label(sh: dict) -> str:
    """One line for people: "30 min unpaid break" / "break marked by staff (60 min allowed)"."""
    if sh["break_mode"] == "fixed":
        return f"{sh['break_min']} min unpaid break"
    if sh["break_mode"] == "marked":
        return "break marked by staff" + (f" ({sh['break_min']} min allowed)" if sh["break_min"] else "")
    return ""
