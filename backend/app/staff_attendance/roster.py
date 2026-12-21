"""Weekly roster for rotating shifts: people × Monday to Sunday, each cell = their usual plan (empty), a shift, or Off.
Owner / HR set anyone; a branch manager only their own branch's people. "Copy last week" repeats last week's cells, and the
week can be filled from Excel (the template = this week's grid).
A cell overrides the person's shift AND weekly off for that day: shifts.planner reads it, so day status, late, short hours,
overtime, surprise checks, reminders, summaries, salary (off-day pay) and leave days all follow it. Every changed cell is in
the change log."""
import re

from app.staff_attendance import audit, clock, db, sheets, shifts, staffimport
from app.staff_attendance.admin import view_branch
from app.staff_attendance.clock import add_days, long_day, weekday_of


def monday(day: str | None) -> str:
    """The Monday of the week a day is in (not a day = this week)."""
    day = day if clock.is_day(day) else clock.today()
    return add_days(day, -((clock.WEEK.index(weekday_of(day)) - 1) % 7))


def _week(mon: str) -> list[str]:
    return [add_days(mon, i) for i in range(7)]


def _people(ctx, mon: str, office: int | None) -> list[dict]:
    """Everyone working that week at that office (None = all), by name whatever the capitals.
    Showing, the template and "copy last week" take the office picked at the top (view_branch); saving cells and an upload
    take ctx.branch_id: they name their people themselves, and the page keeps unsaved cells across offices."""
    found = db.staff_between(ctx.company["id"], mon, add_days(mon, 6), office)
    return sorted((s for s in found if s["active"] or (s["left_on"] and s["left_on"] >= mon)),
                  key=lambda s: (s["name"].casefold(), s["name"].swapcase()))


def _cells(cid: int, from_day: str, to_day: str) -> dict[tuple[int, str], str]:
    """(staff id, day) → "off" | "<shift id>"; not there = their usual plan."""
    return {(r["staff_id"], r["day"]): "off" if r["off"] else str(r["shift_id"] or "")
            for r in db.roster_between(cid, from_day, to_day)}


def _name_of(value: str, names: dict[str, str]) -> str:
    return "usual" if value == "" else "Off" if value == "off" else names.get(value) or f"shift {value}"


# ---------- changing ----------

def _apply(ctx, changes: list[tuple[dict, str, str]], how: str = "") -> dict:
    """changes = [(staff, day, value)]. Checks every value first; nothing is saved if one is wrong. Logged per cell.
    The same few queries however many cells change (a week of 500 people = 3,500 cells), in one transaction."""
    cid = ctx.company["id"]
    known = {str(sh["id"]): sh for sh in db.shifts(cid, True)}
    for staff, _, value in changes:
        if ctx.branch_id and staff["branch_id"] != ctx.branch_id:
            return {"error": "You can only set the roster for your own branch."}
        if value not in ("", "off") and not (value in known and known[value]["active"]):
            return {"error": "Shift not found."}
    names = {key: sh["name"] for key, sh in known.items()}
    days = [day for _, day, _ in changes]
    cells, lines = {}, []
    with db.tx(cid):
        now = _cells(cid, min(days), max(days)) if days else {}
        for staff, day, value in changes:
            before = now.get((staff["id"], day), "")  # as it was before this save, also for a cell named twice
            if before == value:
                continue
            cells[(staff["id"], day)] = {"off": True} if value == "off" else {"shift_id": int(value)} if value else None
            lines.append((f"Roster changed{how}", f"{staff['name']} · {weekday_of(day)} {day}", _name_of(before, names),
                          _name_of(value, names)))
        db.set_rosters(cid, cells, ctx.by, clock.now())
        audit.log_all(cid, ctx.by, lines)
    return {"changed": len(lines)}


def save(ctx, f: dict) -> dict:
    """The grid posted back: f["week"], and per person per day c_<staff id>_<day> = "" | "off" | shift id (not there = as it is).
    → {"changed": n} | {"error"}"""
    mon = monday(f.get("week"))
    keys = [(s, day, f"c_{s['id']}_{day}") for s in _people(ctx, mon, ctx.branch_id) for day in _week(mon)]
    return _apply(ctx, [(s, day, str(f[key] or "").strip()) for s, day, key in keys if key in f])


def copy_last_week(ctx, f: dict) -> dict:
    """This week's cells = last week's (an empty cell last week clears this week's), for the office picked at the top."""
    mon = monday(f.get("week"))
    last = _cells(ctx.company["id"], add_days(mon, -7), add_days(mon, -1))
    changes = [(s, day, last.get((s["id"], add_days(day, -7)), "")) for s in _people(ctx, mon, view_branch(ctx))
               for day in _week(mon)]
    return _apply(ctx, changes, " (copied from last week)")


# ---------- Excel ----------

def template(ctx, week: str | None) -> bytes:
    """This week's grid of the office picked at the top: Name, Phone, then one column per day (shift name, Off, or empty = usual)."""
    cid, mon = ctx.company["id"], monday(week)
    days = _week(mon)
    cells = _cells(cid, mon, days[-1])
    names = {str(sh["id"]): sh["name"] for sh in db.shifts(cid, True)}
    values = {key: _name_of(value, names) for key, value in cells.items() if value}
    return sheets.write([{"sheet": f"Roster {mon}", "freeze_rows": 3, "rows": [
        [{"v": f"{ctx.company['name']} · Weekly roster from {long_day(mon)}", "s": "bold"}],
        ["Each day: a shift name, Off, or empty = their usual shift and weekly off. Shifts: "
         + ", ".join(sh["name"] for sh in db.shifts(cid))],
        [{"v": head, "s": "bold"} for head in ["Name", "Phone", *(f"{weekday_of(day)} {day}" for day in days)]],
        *([s["name"], s["phone"], *(values.get((s["id"], day), "") for day in days)] for s in _people(ctx, mon, view_branch(ctx))),
    ]}])


def import_file(ctx, data: bytes, filename: str, week: str | None) -> dict:
    """A roster in the template's shape (.xlsx / .csv) → {"changed": n}, or {"error"} listing every problem (nothing saved)."""
    read = staffimport.read_file(data, filename)
    if "error" in read:
        return read
    mon = monday(week)
    rows = [[staffimport.as_text(cell) for cell in row] for row in read["rows"]]
    heads = [[cell.strip() for cell in row] for row in rows]
    at = next((i for i, head in enumerate(heads) if any(h.lower() == "phone" for h in head)), None)
    if at is None:
        return {"error": "The file needs a Phone column and one column per day (download the template for this week)."}
    head = heads[at]
    phone_at = [h.lower() for h in head].index("phone")
    columns = {day: c for day in _week(mon) if (c := _column_of(head, day)) is not None}
    by_phone = {s["phone"]: s for s in _people(ctx, mon, ctx.branch_id)}
    by_name = {}
    for sh in db.shifts(ctx.company["id"]):
        by_name.setdefault(sh["name"].lower(), str(sh["id"]))
    problems, changes = [], []
    for line, row in enumerate(rows[at + 1:], at + 2):
        if not any(cell.strip() for cell in row):
            continue
        typed = dict(enumerate(row))
        phone = typed.get(phone_at, "")
        staff = by_phone.get(staffimport.norm_phone(phone))
        if not staff:
            problems.append(f'Line {line}: no {"one in your branch" if ctx.branch_id else "staff member"} with phone "{phone}"')
            continue
        for day, column in columns.items():
            text = typed.get(column, "").strip()
            value = _typed_value(text, by_name)
            if value is None:
                problems.append(f'Line {line}, {weekday_of(day)}: no shift called "{text}"')
            else:
                changes.append((staff, day, value))
    if problems:
        more = f" · and {len(problems) - 10} more" if len(problems) > 10 else ""
        return {"error": f"Nothing was saved. Please fix: {' · '.join(problems[:10])}{more}"}
    if not columns:
        return {"error": 'No day columns found (e.g. "Mon 2026-12-07"). Download the template for this week.'}
    return _apply(ctx, changes, " (Excel)")


def _column_of(head: list[str], day: str) -> int | None:
    """The heading with this date in it, or one without any number that starts with the weekday ("Monday")."""
    weekday = weekday_of(day).lower()
    return next((i for i, h in enumerate(head) if day in h or (not re.search("[0-9]", h) and h.lower().startswith(weekday))), None)


def _typed_value(text: str, by_name: dict[str, str]) -> str | None:
    if not text:
        return ""
    return "off" if text.lower() in ("off", "weekly off", "leave off") else by_name.get(text.lower())


# ---------- the screen ----------

def view(ctx, week: str | None, q: dict | None = None) -> dict:
    """The week's grid for the Roster page, of the office picked at the top (view_branch). q filters who is shown: "team",
    "search" (part of a name or phone).
      days    [{"day", "label": "Mon 11 Mar", "holiday": name or None, "off": how many are off, "set": cells set here}]
      people  [{"id", "name", "phone", "branch", "team", "cells": [...]}]; a cell, in the order of days:
              {"day", "value": "" | "off" | "<shift id>" (what save() takes), "usual": "General" / "Off", "plan": what counts}
      shifts  to pick from; can_set: this login may change it; own_branch_only: a branch manager"""
    q = q or {}
    cid, mon = ctx.company["id"], monday(week)
    days = _week(mon)
    with db.scope():
        everyone = _people(ctx, mon, view_branch(ctx))
        people = [s for s in everyone if _shown(s, q)]
        cells = _cells(cid, mon, days[-1])
        names = {str(sh["id"]): sh["name"] for sh in db.shifts(cid, True)}
        holidays = {h["day"]: h["name"] for h in db.holidays(cid)}

        def cell(staff: dict, day: str) -> dict:
            value, plan = cells.get((staff["id"], day), ""), shifts.usual(ctx.company, staff, day)
            usual = "Off" if plan["off"] else plan["sh"]["name"] or plan["sh"]["label"]
            return {"day": day, "value": value, "usual": usual, "plan": _name_of(value, names) if value else usual}

        grid = [{"id": s["id"], "name": s["name"], "phone": s["phone"], "branch": s["branch_name"] or "", "team": s["team"] or "",
                 "cells": [cell(s, day) for day in days]} for s in people]
        return {
            "week": mon, "to": days[-1], "title": f"{long_day(mon)} – {long_day(days[-1])}",
            "last_week": add_days(mon, -7), "next_week": add_days(mon, 7),
            "days": [{"day": day, "label": f"{weekday_of(day)} {long_day(day)[:-5]}", "holiday": holidays.get(day),
                      "off": sum(p["cells"][i]["plan"] == "Off" for p in grid),
                      "set": sum(p["cells"][i]["value"] != "" for p in grid)}
                     for i, day in enumerate(days)],
            "people": grid,
            "shifts": [{"id": sh["id"], "name": sh["name"], "label": shifts.shape(sh)["label"]} for sh in db.shifts(cid)],
            "teams": sorted({s["team"] for s in everyone if s["team"]}, key=lambda t: (t.lower(), t)),
            "totals": {"people": len(grid), "of": len(everyone), "set": sum(c["value"] != "" for p in grid for c in p["cells"])},
            "can_set": ctx.can("roster"), "own_branch_only": bool(ctx.branch_id),
        }


def _shown(staff: dict, q: dict) -> bool:
    search = str(q.get("search") or "").strip().lower()
    return ((not q.get("team") or staff["team"] == q["team"])
            and (search in staff["name"].lower() or search in staff["phone"]))
