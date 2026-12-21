"""Everything the Staff Attendance page can change, and the employer's WhatsApp menu with it: marks, staff, shifts, offices,
leave, holidays, logins, settings. (The files people download are in excel.py.)

ctx: who does it (access.Ctx). f: the form, a dict of texts. An action answers None when it is done, else the text to show.
The route checks ctx.can(...); every action still looks its row up in ctx's own company, and a branch manager only reaches
their own office. Each change is one line in the change log."""
import re

from app.staff_attendance import (
    approval, audit, clock, db, drive, leave, netaddr, officeqr, requests, selfies, shifts, staffimport, wa, weeklyoff, welcome,
)
from app.staff_attendance.access import ROLE_NAME, Ctx
from app.staff_attendance.clock import is_day, num

SETTING_NAME = {
    "selfie_on": "Selfie", "wifi_check_on": "Office WiFi check", "late_grace_min": "Late after (minutes)",
    "remind_out_min": "Check-out reminder (minutes)", "forgot_out_min": "Forgot check-out (minutes)",
    "summary_to": "Summary numbers", "summary_morning": "Morning summary time", "summary_evening": "Evening summary time",
    "leave_to": "Company leave approver", "owner_to": "Top approver", "two_level": "Approval levels (1 = one, 2 = Manager → HR)",
    "permission_max_min": "Longest permission (minutes)", "keep_selfie_days": "Keep selfies (days)", "surprise_on": "Surprise checks",
    "surprise_per_day": "Surprise checks per shift", "surprise_answer_min": "Minutes to answer a surprise check",
    "alerts_on": "Instant alerts", "alert_to": "Alert numbers", "refuse_outside": "Refuse check-ins surely outside the office",
    "wa_number": "Attendance WhatsApp number (for the QR)", "staff_salary_on": "Staff see their own salary on WhatsApp",
    "weekly_on": "Monday weekly alert", "weekly_bm_on": "Weekly alert to branch managers", "daily_bm_on": "Daily summary to branch managers",
    "weekly_late_n": "Weekly alert: late times", "weekly_absent_n": "Weekly alert: absent days", "weekly_flag_n": "Weekly alert: flagged days",
    "weekly_missed_n": "Weekly alert: surprise checks missed", "weekly_short_n": "Weekly alert: short-hours days",
    "weekly_off": "Company weekly off", "overtime_min_min": "Overtime counts from (minutes)",
    "offday_pay_x": "Weekly off worked: extra × day's pay", "holiday_pay_x": "Holiday worked: extra × day's pay",
    "default_shift_id": "Default shift", "staff_dash_on": "Staff dashboard login", "leave_on": "Leave: staff apply",
    "permission_on": "Permission requests", "correction_on": "Correction requests", "other_requests_on": 'Other requests ("Raise a request")',
    "breaks_on": "Break button", "overtime_on": "Overtime", "salary_on": "Salary (page, files, WhatsApp)",
}
# The switches (Features ON / OFF, here and on WhatsApp; each office's QR is "qr:<office id>")
FEATURES = {
    "surprise": "surprise_on", "selfie": "selfie_on", "salary": "staff_salary_on", "weekly": "weekly_on", "alerts": "alerts_on",
    "wifi": "wifi_check_on", "refuse": "refuse_outside", "twolevel": "two_level", "dash": "staff_dash_on", "weeklybm": "weekly_bm_on",
    "dailybm": "daily_bm_on",
    # on the page only: the WhatsApp list is full
    "leave": "leave_on", "permission": "permission_on", "correction": "correction_on", "requests": "other_requests_on",
    "breaks": "breaks_on", "overtime": "overtime_on", "payroll": "salary_on",
}


# ---------- reading the form ----------

def _text(f: dict, key: str, empty: str = "") -> str:
    return (f.get(key) or empty).strip()


def _id(f: dict, key: str = "id") -> int:
    return int(clock.number(f.get(key)))


def _typed(text: str | None) -> float | None:
    """The number in a field, empty = 0, None = not a number."""
    try:
        x = float((text or "").strip() or 0)
    except ValueError:
        return None
    return _whole(x) if abs(x) < float("inf") else None


def _whole(x: float) -> float:
    return int(x) if x == int(x) else x


def _between(f: dict, key: str, lo: int, hi: int) -> float:
    return _whole(min(hi, max(lo, clock.number(f.get(key)))))


def _phone(text: str | None) -> str | None:
    """"98765 43210" → "919876543210": WhatsApp knows people by the full number only. Another country's needs its code typed."""
    digits = re.sub(r"[^0-9]", "", text or "")
    return staffimport.norm_phone(text) or (digits if 10 <= len(digits) <= 15 else None)


def _numbers(f: dict, key: str) -> str:
    return ",".join(p for p in map(_phone, (f.get(key) or "").split(",")) if p)


def _on_earth(lat, lng) -> bool:
    return lat is not None and lng is not None and abs(lat) <= 90 and abs(lng) <= 180


def _point(f: dict) -> tuple[float, float] | None:
    """ "11.0168, 76.9558" """
    lat, lng = ([_typed(x) for x in (f.get("latlng") or "").split(",")] + [None])[:2]
    return (lat, lng) if _on_earth(lat, lng) else None


def _radius(f: dict) -> float:
    return _whole(min(5000, max(30, clock.number(f.get("radius_m")) or 150)))


def _ips(f: dict) -> list[str] | None:
    """The owner's list of office internet addresses ([] = none); None when one of them is not an address."""
    ips = [ip.strip() for ip in (f.get("office_ips") or "").split(",") if ip.strip()]
    return ips if all(netaddr.parse(ip) for ip in ips) else None


_POINT_WRONG = "Please paste the map point like 11.0168, 76.9558."
_IPS_WRONG = 'The WiFi address looks wrong. Use "Use my current address" from the office WiFi.'
_PHONE_WRONG = "Please type the full number with country code, e.g. 919876543210."


# ---------- who sees what ----------

def view_branch(ctx: Ctx) -> int | None:
    """The office a list is about: a branch manager's own; Owner / HR the one they picked, None = every office."""
    return ctx.branch_id or ctx.view or None


def _mine(ctx: Ctx, row: dict | None) -> bool:
    """A staff member, mark, leave or request this person may touch."""
    return bool(row) and (not ctx.branch_id or row["branch_id"] == ctx.branch_id)


def _staff(ctx: Ctx, staff_id: int) -> dict | None:
    st = db.staff_by_id(ctx.company["id"], staff_id)
    return st if _mine(ctx, st) else None


def team_filter(ctx: Ctx) -> list[str]:
    """The teams to pick from."""
    return db.teams(ctx.company["id"], view_branch(ctx))


def team_ids(ctx: Ctx, team: str) -> set[int] | None:
    """The staff ids of one team; None = no team picked: everyone."""
    if not team:
        return None
    return {s["id"] for s in db.staff_list(ctx.company["id"], False, view_branch(ctx)) if s["team"] == team}


def _log(ctx: Ctx, what: str, target: str = "", old="", new="") -> None:
    audit.log(ctx.company["id"], ctx.by, what, target, old, new)


# ---------- marks ----------

def review(ctx: Ctx, f: dict) -> str | None:
    m, decision = db.mark(ctx.company["id"], _id(f)), f.get("d")
    if not _mine(ctx, m):
        return "Check-in not found."
    if approval.is_self(ctx.company, db.staff_by_id(ctx.company["id"], m["staff_id"]), user=ctx.user):
        return "Your own check-in is reviewed by someone else."
    if decision in ("approved", "rejected") and m["review"] not in ("needs_review", decision):  # a screen opened before
        return f"Already {m['review']} by {m['reviewed_by'] or 'someone else'}."
    if decision in ("approved", "rejected") and m["review"] != decision:
        db.review_mark(ctx.company["id"], m["id"], decision, ctx.by, clock.now())
        _log(ctx, f"Check-{m['kind']} reviewed",
             f"{m['staff_name']} · {m['shift_day']} {clock.nice(m['at'])}{' · ' + m['flags'] if m['flags'] else ''}", m["review"], decision)
    return None


def selfie_bytes(ctx: Ctx, mark_id: int) -> bytes | None:
    m = db.mark(ctx.company["id"], mark_id)
    return selfies.load(ctx.company, m) if _mine(ctx, m) else None


# ---------- salary ----------

def salary_month(ctx: Ctx, f: dict) -> str | None:
    """Mark a month as final (do = "final": from then on staff may see it) or open it again ("reopen")."""
    if not ctx.can("salary"):
        return "Only the owner or HR can do this."
    cid, month = ctx.company["id"], f.get("month")
    if not clock.is_month(month):
        return "Pick the month first."
    if f.get("do") == "reopen":
        if db.reopen_salary(cid, month):
            _log(ctx, "Salary month reopened", clock.month_name(month), "final", "not final")
        return None
    if month >= clock.today()[:7]:
        return "Only a month that has ended can be marked final."
    if db.finalise_salary(cid, month, ctx.by, clock.now()):
        _log(ctx, "Salary month finalised", clock.month_name(month), "not final", "final")
    return None


# ---------- staff ----------

def gone(s: dict) -> bool:
    """Removed, or their last working day is over. Someone added back then joins again on a NEW date: db keeps the time they
    worked before (staff_periods), and the time away is not absent."""
    return not s["active"] or bool(s["left_on"] and s["left_on"] < clock.today())


def _who(s: dict) -> str:
    return f"{s['name']} ({wa.show_phone(s['phone'])})"


def _staff_line(cid: int, s: dict) -> str:
    """A person in the change log."""
    more = [("field", s["field_staff"]), (f"team {s['team']}", s["team"]),
            (f"joined {s['joined_on']}", s["joined_on"]), ("removed", not s["active"])]
    return " · ".join([s["name"], shifts.of(cid, s)["name"], f"off {weeklyoff.describe(s['weekly_off'])}",
                       s["level"], *(text for text, on in more if on)])


def _shift_picked(cid: int, f: dict) -> dict:
    """What db.add_staff takes: one of the company's shifts (empty = the usual one), or start + end times = the fixed shift
    with those times (Excel import). Nothing sent = {}."""
    if "shift_id" in f:
        shift_id = _id(f, "shift_id") or None
        found = db.shift(cid, shift_id) if shift_id else None
        return {"shift_id": shift_id} if not shift_id or found and found["active"] else {"error": "Shift not found."}
    start, end = f.get("shift_start") or "", f.get("shift_end") or ""
    if not start and not end:
        return {}
    if not shifts.HHMM.match(start) or not shifts.HHMM.match(end) or start == end:
        return {"error": "Please set the shift start and end times."}
    return {"shift_start": start, "shift_end": end}


def _off_picked(f: dict, was: dict | None) -> dict:
    """{"rule"} or {"error"}. Typed as people write it ("Sat, Sun"), or as one field per day (off_Sun ...). Empty = the company /
    shift rule for someone new, unchanged for an update ("default" sets it back to the company / shift rule)."""
    if "weekly_off" not in f:
        return {"rule": ",".join(d for d in clock.WEEK if f.get(f"off_{d}"))}
    typed = _text(f, "weekly_off")
    if typed:
        return weeklyoff.parse(typed, today=clock.today(), allow_default=True)
    return {"rule": was["weekly_off"] if was else "default"}


def add_staff(ctx: Ctx, f: dict) -> str | None:
    """Add a person, or change the one with that number. Someone new (or added back) who has not agreed yet gets the welcome
    message; how it went is added to ctx.welcomes ("sent" / "failed")."""
    company, cid = ctx.company, ctx.company["id"]
    phone, name = _phone(f.get("phone")), _text(f, "name")
    if not phone:
        return _PHONE_WRONG
    if not name:
        return "Please type a name."
    was, branch_id = db.staff_by_phone_any(cid, phone), _id(f, "branch_id") or None
    if ctx.branch_id:  # a branch manager: their own office only, and never someone from another office
        if branch_id and branch_id != ctx.branch_id:
            return "You can only add staff to your own office."
        branch_id = ctx.branch_id
        if was and was["branch_id"] != ctx.branch_id:
            return "This number belongs to someone at another office. Ask the owner or HR."
    if branch_id and not db.branch(cid, branch_id):
        return "Office not found."
    shift = _shift_picked(cid, f)
    if "error" in shift:
        return shift["error"]
    joined = _text(f, "joined_on")
    if joined and not is_day(joined):
        return "The joined date looks wrong."
    level = f.get("level") if f.get("level") in ("staff", "branch_manager", "hr") else "staff"
    if ctx.branch_id and level == "hr" and not (was and was["level"] == "hr"):
        level = "staff"  # a branch manager can't put someone's leave straight to the owner (one who is HR level stays so)
    salary_text = _text(f, "monthly_salary") if ctx.can("salary") else ""
    pay = _typed(salary_text)
    if pay is None or not 0 <= pay < 1e8:
        return "Monthly salary must be a number, e.g. 18000."
    off = _off_picked(f, was)
    if "error" in off:
        return off["error"]

    person = {"phone": phone, "name": name, "branch_id": branch_id, "level": level, "field_staff": f.get("field_staff") == "1",
              "weekly_off": off["rule"], **shift}
    if joined or not was or gone(was):  # empty = today for a new (or returning) person, unchanged for an update
        person["joined_on"] = joined or clock.today()
    if "team" in f:  # not sent = unchanged
        person["team"] = staffimport.clean_team(f["team"])
    with db.tx(cid):  # the person, their salary and the log: all or nothing
        db.add_staff(cid, person)
        saved = db.staff_by_phone_any(cid, phone)
        before, after = _staff_line(cid, was) if was else "", _staff_line(cid, saved)
        if before != after:
            _log(ctx, "Staff changed" if was else "Staff added", _who(saved), before, after)
        old_pay = was["monthly_salary"] if was else None
        if salary_text and pay != old_pay:
            db.set_staff(cid, saved["id"], {"monthly_salary": pay})
            _log(ctx, "Salary changed", _who(saved), old_pay, pay)
    if (not was or not was["active"] or was["left_on"]) and not saved["consent_at"]:
        if ctx.later is None:
            ctx.welcomes.append(welcome.send(company, saved, ctx.by))
        else:
            db.set_staff(cid, saved["id"], {"welcome": "sending", "welcome_at": clock.now()})
            ctx.later.append(saved)
    return None


def resend_welcome(ctx: Ctx, f: dict) -> str | None:
    """The welcome + consent message again, e.g. once Meta approved the template."""
    s = _staff(ctx, _id(f))
    if not s or not s["active"]:
        return "Person not found."
    if s["consent_at"]:
        return f"{s['name']} has already agreed."
    if welcome.send(ctx.company, s, ctx.by) == "sent":
        return None
    return f"The welcome could not be sent to {s['name']}. Ask them to send Hi to the attendance number."


def remove_staff(ctx: Ctx, staff_id: int, last_day: str | None = None) -> str | None:
    """From their last working day (default today): they can check in up to it, after it the bot treats them as an unknown
    number. Records and selfies stay."""
    st = _staff(ctx, staff_id)
    if not st:
        return "Person not found."
    last = last_day if is_day(last_day) else clock.today()
    db.set_staff_left(ctx.company["id"], st["id"], last, clock.today())
    _log(ctx, "Staff removed", st["name"], "active", f"last working day {last}")
    return None


def staff_active(ctx: Ctx, f: dict) -> str | None:
    """on = "1": keep someone who was leaving, or add back someone who left (joined_on). Else remove them (last_day)."""
    cid, st = ctx.company["id"], _staff(ctx, _id(f))
    if not st:
        return "Person not found."
    if f.get("on") != "1":
        return remove_staff(ctx, st["id"], f.get("last_day"))
    if not gone(st):
        db.set_staff_active(cid, st["id"], True)  # still working: their last working day is cleared
        _log(ctx, "Staff kept", st["name"], f"last day {st['left_on']}" if st["left_on"] else "active", "active")
        return None
    joined = f["joined_on"] if is_day(f.get("joined_on")) else clock.today()
    if st["left_on"] and joined <= st["left_on"]:
        return f"The new joined date must be after their last working day ({st['left_on']})."
    db.rejoin(cid, st["id"], joined)
    _log(ctx, "Staff added back", st["name"], f"last day {st['left_on']}" if st["left_on"] else "removed", f"joined again {joined}")
    return None


def set_team(ctx: Ctx, f: dict) -> str | None:
    st = _staff(ctx, _id(f))
    if not st:
        return "Person not found."
    team = staffimport.clean_team(f.get("team"))
    if team != (st["team"] or ""):
        db.set_staff(ctx.company["id"], st["id"], {"team": team or None})
        _log(ctx, "Team changed", _who(st), st["team"], team)
    return None


# ---------- shifts ----------

def _shift_line(row: dict) -> str:
    sh = shifts.shape(row)
    fixed = "" if sh["flexible"] else f" · split {sh['split']} · late after {sh['grace']} min"
    off = "company rule" if row["weekly_off"] is None else weeklyoff.describe(row["weekly_off"])
    return f"{row['name']} · {sh['label']}{fixed} · break {shifts.break_label(sh) or 'none'} · weekly off {off}"


def save_shift(ctx: Ctx, f: dict) -> str | None:
    """Add one (no id) or change one: everyone on it changes with it."""
    r = shifts.from_form(f, clock.today())
    if "error" in r:
        return r["error"]
    shift_id = _id(f) or None
    before = db.shift(ctx.company["id"], shift_id) if shift_id else None
    if shift_id and not before:
        return "Shift not found."
    db.save_shift(ctx.company["id"], {**r["shift"], "id": shift_id})
    _log(ctx, "Shift changed" if before else "Shift added", r["shift"]["name"], _shift_line(before) if before else "",
         _shift_line({**(before or {}), **r["shift"]}))
    return None


def set_default_shift(ctx: Ctx, f: dict) -> str | None:
    cid = ctx.company["id"]
    sh = db.shift(cid, _id(f))
    if not sh or not sh["active"]:
        return "Shift not found."
    before = db.default_shift(cid)
    db.save_settings(cid, {"default_shift_id": sh["id"]})
    _log(ctx, "Default shift changed", "", before["name"] if before else "", sh["name"])
    return None


def remove_shift(ctx: Ctx, f: dict) -> str | None:
    sh = db.shift(ctx.company["id"], _id(f))
    if not sh:
        return "Shift not found."
    if not db.remove_shift(ctx.company["id"], sh["id"]):
        return f'"{sh["name"]}" is the default or still has people on it. Move them to another shift first.'
    _log(ctx, "Shift removed", sh["name"], shifts.shape(sh)["label"], "")
    return None


# ---------- offices ----------

def _office(ctx: Ctx, f: dict, key: str = "id") -> dict | None:
    return db.branch(ctx.company["id"], _id(f, key))


def office_name(cid: int, branch_id: int | None) -> str:
    b = db.branch(cid, branch_id) if branch_id else None
    return b["name"] if b else ""


def add_branch(ctx: Ctx, f: dict) -> str | None:
    if not ctx.can("offices"):
        return "Offices are added by the owner."
    point, ips = _point(f), _ips(f)
    if not point:
        return _POINT_WRONG
    if ips is None:
        return _IPS_WRONG
    (lat, lng), radius, name = point, _radius(f), _text(f, "name", "Office")
    db.add_branch(ctx.company["id"], {"name": name, "lat": lat, "lng": lng, "radius_m": radius, "office_ips": ",".join(ips),
                                      "leave_to": _numbers(f, "leave_to")})
    _log(ctx, "Office added", name, "", f"{lat}, {lng} · {radius} m · {','.join(ips) or 'no WiFi address'}")
    return None


def delete_branch(ctx: Ctx, f: dict) -> str | None:
    """Its staff stay, without an office."""
    b = _office(ctx, f)
    if not b:
        return "Office not found."
    db.delete_branch(ctx.company["id"], b["id"])
    _log(ctx, "Office deleted", b["name"], f"{b['lat']}, {b['lng']}", "")
    return None


def set_branch_point(ctx: Ctx, branch_id: int, lat: float, lng: float) -> str | None:
    """The office's own map point (its first circle) from a WhatsApp location pin."""
    if not ctx.can("offices"):
        return "Office locations are set by the owner."
    b = db.branch(ctx.company["id"], branch_id)
    if not b:
        return "Office not found."
    if not _on_earth(lat, lng):
        return "That location could not be read."
    db.set_branch(ctx.company["id"], b["id"], {"lat": lat, "lng": lng})
    _log(ctx, "Office location changed", b["name"], f"{b['lat']}, {b['lng']}", f"{num(lat)}, {num(lng)} (WhatsApp location)")
    return None


def set_branch_radius(ctx: Ctx, f: dict) -> str | None:
    b, radius = _office(ctx, f), _radius(f)
    if not b:
        return "Office not found."
    if radius != b["radius_m"]:
        db.set_branch(ctx.company["id"], b["id"], {"radius_m": radius})
        _log(ctx, "Office circle changed", b["name"], f"{b['radius_m']} m", f"{radius} m")
    return None


def set_branch_ips(ctx: Ctx, f: dict) -> str | None:
    """The internet provider gave the office a new address: changed in place, staff and circles stay. Empty = none."""
    b, ips = _office(ctx, f), _ips(f)
    if not b:
        return "Office not found."
    if ips is None:
        return _IPS_WRONG
    new = ",".join(ips)
    if new != b["office_ips"]:
        db.set_branch(ctx.company["id"], b["id"], {"office_ips": new})
        _log(ctx, "Office WiFi address changed", b["name"], b["office_ips"] or "no WiFi address", new or "no WiFi address")
    return None


def forget_office_net(ctx: Ctx, f: dict) -> str | None:
    """Remove an address the app learned for an office (officenet.py): the owner thinks it is wrong."""
    cid = ctx.company["id"]
    if n := db.office_net(cid, _id(f)):
        db.delete_office_net(cid, n["id"])
        _log(ctx, "Learned office WiFi address removed", office_name(cid, n["branch_id"]), n["net"], "")
    return None


def add_circle(ctx: Ctx, f: dict) -> str | None:
    """A second building, a gate, a parking place: one more circle of the same office."""
    b, point = _office(ctx, f, "branch_id"), _point(f)
    if not b:
        return "Office not found."
    if not point:
        return _POINT_WRONG
    (lat, lng), radius, name = point, _radius(f), _text(f, "name")[:40]
    db.add_circle(ctx.company["id"], {"branch_id": b["id"], "name": name, "lat": lat, "lng": lng, "radius_m": radius})
    _log(ctx, "Office circle added", f"{b['name']}{' · ' + name if name else ''}", "", f"{lat}, {lng} · {radius} m")
    return None


def delete_circle(ctx: Ctx, f: dict) -> str | None:
    cid = ctx.company["id"]
    if c := db.circle(cid, _id(f)):
        office = office_name(cid, c["branch_id"])
        db.delete_circle(cid, c["id"])
        _log(ctx, "Office circle deleted", f"{office}{' · ' + c['name'] if c['name'] else ''}", f"{c['lat']}, {c['lng']} · {c['radius_m']} m", "")
    return None


def _set_qr(ctx: Ctx, b: dict | None, on: bool) -> str | None:
    if not b:
        return "Office not found."
    if bool(b["qr_on"]) != on:
        db.set_branch(ctx.company["id"], b["id"], {"qr_on": int(on)})
        old, new = ("off", "on") if on else ("on", "off")
        _log(ctx, f"Office QR turned {new}", b["name"], old, new)
    return None


def set_branch_qr(ctx: Ctx, f: dict) -> str | None:
    return _set_qr(ctx, _office(ctx, f), f.get("on") == "1")


def new_screen_link(ctx: Ctx, f: dict) -> str | None:
    """A new link for the office's QR screen; the old one stops working at once."""
    b = _office(ctx, f)
    if not b:
        return "Office not found."
    officeqr.new_screen_link(ctx.company, b)
    _log(ctx, "Office screen link renewed", b["name"], "", "old link stopped")
    return None


# ---------- leave and requests ----------

def pending_items(ctx: Ctx) -> list[dict]:
    """Everything waiting that this person can see (a branch manager: their office only), oldest first.
    key: "l:<id>" / "r:<id>" · how: "final", "first" (of two steps) or None: they can't decide it (own: it is about themself,
    else it waits for HR's final OK)"""
    company, cid, branch_id = ctx.company, ctx.company["id"], view_branch(ctx)
    with db.scope():
        waiting, asked = db.leaves(cid, status="pending", branch_id=branch_id), db.requests(cid, status="pending", branch_id=branch_id)
        people = db.staff_by_ids(cid, {x["staff_id"] for x in waiting + asked})
        with db.crew({lv["staff_id"] for lv in waiting}):
            items = [_leave_item(company, lv, people[lv["staff_id"]]) for lv in waiting]
        items += [{"key": f"r:{r['id']}", "row": r, "staff": people[r["staff_id"]], "type": requests.KIND_NAME[r["kind"]],
                   "when": requests.when(r), "reason": r["reason"], "bal": "-", "at": r["requested_at"]} for r in asked]
        for it in items:
            it["own"] = approval.is_self(company, it["staff"], user=ctx.user)
            it["how"] = None if it["own"] else approval.mode(company, it["staff"], it["row"], role=ctx.user["role"])
    return sorted(items, key=lambda it: it["at"])


def _leave_item(company: dict, lv: dict, st: dict) -> dict:
    days = leave.leave_days(company, st, lv)
    return {"key": f"l:{lv['id']}", "row": lv, "staff": st, "type": lv["type"], "when": f"{leave.dates(lv)} ({leave.day_word(days)})",
            "reason": lv["reason"], "bal": leave.balance_line(company, st, lv) or "-", "at": lv["requested_at"]}


def add_leave(ctx: Ctx, f: dict) -> str | None:
    """Leave put in for someone: approved at once."""
    company, cid = ctx.company, ctx.company["id"]
    first, last = f.get("from_day"), f.get("to_day")
    if not is_day(first) or not is_day(last) or last < first:
        return "Please pick the leave dates (To must be on or after From)."
    st = _staff(ctx, _id(f, "staff_id"))
    if not st:
        return "Person not found."
    if approval.is_self(company, st, user=ctx.user):
        return "You can't add (approved) leave for yourself. Ask for it on WhatsApp, or another Owner / HR login adds it."
    if ctx.user["role"] == "branch_manager" and st["level"] != "staff":  # the same rule as approval.mode
        return f"{st['name']}'s leave is approved by HR or the owner. Ask them to add it."
    if db.leave_overlap(cid, st["id"], first, last):
        return f"{st['name']} already has leave asked or approved on these dates."
    types, t = leave.type_names(company), clock.now()
    db.add_leave(cid, {
        "staff_id": st["id"], "from_day": first, "to_day": last, "half_day": f.get("half") in ("first", "second") and first == last,
        "half": f.get("half"), "type": f["type"] if f.get("type") in types else types[0], "reason": (f.get("reason") or "")[:200],
        "status": "approved", "source": "admin", "requested_at": t, "decided_by": ctx.by, "decided_at": t})
    _log(ctx, "Leave added in panel", f"{st['name']} · {first}{'' if first == last else f' to {last}'}", "", "approved")
    return None


def decide_leave(ctx: Ctx, f: dict) -> str | None:
    lv = db.leave_by_id(ctx.company["id"], _id(f))
    if not _mine(ctx, lv):
        return "Leave not found."
    r = leave.decide(ctx.company, lv["id"], f.get("d") == "approved", ctx.by, role=ctx.user["role"], user=ctx.user)
    return None if r["ok"] else r["message"]


def cancel_leave(ctx: Ctx, f: dict) -> str | None:
    """Never deleted: the row stays, with the reason."""
    lv = db.leave_by_id(ctx.company["id"], _id(f))
    if not _mine(ctx, lv):
        return "Leave not found."
    reason = _text(f, "reason")[:200]
    if len(reason) < 3:
        return "Write why the leave is cancelled (it is kept in the list and the change log)."
    whose = db.staff_by_id(ctx.company["id"], lv["staff_id"])
    if approval.is_self(ctx.company, whose, user=ctx.user):
        return "This is your own leave: someone else must cancel it."
    if ctx.branch_id and whose and whose["level"] != "staff":  # as for adding and deciding their leave
        return "Only the owner or HR can cancel this person's leave."
    r = leave.cancel_by_admin(ctx.company, lv["id"], ctx.by, reason)
    return None if r["ok"] else r["message"]


def decide_request(ctx: Ctx, f: dict) -> str | None:
    r = db.request_by_id(ctx.company["id"], _id(f))
    if not _mine(ctx, r):
        return "Request not found."
    done = requests.decide(ctx.company, r["id"], f.get("d") == "approved", ctx.by, role=ctx.user["role"], user=ctx.user)
    return None if done["ok"] else done["message"]


def approve_all(ctx: Ctx, f: dict) -> dict:
    """Exactly the items the page showed with an Approve button (items = "l:12,r:5"), each decided and logged as if tapped one
    by one, plus one line in the change log for all of them."""
    keys = [k for k in (f.get("items") or "").split(",") if re.fullmatch(r"[lr]:[0-9]+", k)][:300]
    done = 0
    for k in keys:
        decide = decide_leave if k[0] == "l" else decide_request
        done += decide(ctx, {"id": k[2:], "d": "approved"}) is None
    if done:
        _log(ctx, f"Bulk approved {done} request{'s' if done > 1 else ''}", "Leave & requests", "pending", "approved")
    return {"done": done, "skipped": len(keys) - done}


def _type_line(t: dict) -> str:
    kind = "comp-off" if t["kind"] == "comp_off" else f"{num(t['per_year']) if t['per_year'] else 'no limit'} a year, carry {num(t['carry_max'])}"
    return f"{t['name']}: {kind}, {'paid' if t['paid'] else 'loss of pay'}, {'on' if t['active'] else 'off'}"


def save_leave_type(ctx: Ctx, f: dict) -> str | None:
    """Add or change one. Never deleted (old leave keeps its type): switch it off instead."""
    cid, name, type_id = ctx.company["id"], _text(f, "name")[:40], _id(f) or None
    if not name:
        return "Give the leave type a name."
    old = db.leave_type_by_id(cid, type_id) if type_id else None
    if type_id and not old:
        return "Leave type not found."
    other = db.leave_type(cid, name)
    if other and other["id"] != type_id:
        return f'There is already a leave type called "{name}".'
    comp_off = f.get("kind") == "comp_off"  # earned by working an off day: no days a year
    t = {"id": type_id, "name": name, "kind": "comp_off" if comp_off else "leave", "paid": int(f.get("paid") != "0"),
         "active": int(f.get("active") != "0"), "per_year": 0 if comp_off else _between(f, "per_year", 0, 365),
         "carry_max": 0 if comp_off else _between(f, "carry_max", 0, 365)}
    if old and old["name"] != name:
        db.rename_leaves(cid, old["name"], name)
    db.save_leave_type(cid, t)
    _log(ctx, "Leave type changed" if old else "Leave type added", name, _type_line(old) if old else "", _type_line(t))
    return None


# ---------- holidays ----------

def add_holiday(ctx: Ctx, f: dict) -> str | None:
    if not ctx.can("holidays"):
        return "Holidays are added by the owner or HR."
    if not is_day(f.get("day")):
        return "Please pick the holiday date."
    name = _text(f, "name", "Holiday")[:40]
    db.add_holiday(ctx.company["id"], f["day"], name)
    _log(ctx, "Holiday added", f["day"], "", name)
    return None


def delete_holiday(ctx: Ctx, f: dict) -> str | None:
    h = db.holiday(ctx.company["id"], f.get("day"))
    if not h:
        return "Holiday not found."
    db.delete_holiday(ctx.company["id"], h["day"])
    _log(ctx, "Holiday deleted", h["day"], h["name"], "")
    return None


# ---------- logins: who may see and approve, on this page (an Anril team member) or on WhatsApp (their number), or both ----------

def own_staff(company: dict, user: dict) -> dict | None:
    """A login's own staff record: the one it is linked to, else the staff member with its WhatsApp number."""
    linked = db.staff_by_id(company["id"], user["staff_id"]) if user["staff_id"] else None
    return linked or (db.staff_by_phone(company["id"], user["phone"]) if user["phone"] else None)


def _login(ctx: Ctx, f: dict, old: dict) -> dict:
    """The login as the form makes it (a field not sent stays as it is), or {"error"}. old: {} for a new one."""
    cid, others = ctx.company["id"], [u for u in db.users(ctx.company["id"]) if u["id"] != old.get("id")]
    name = _text(f, "name")[:60] if "name" in f else old.get("name")
    phone = _text(f, "phone") if "phone" in f else old.get("phone")
    role = f.get("role") if f.get("role") in ROLE_NAME else old.get("role", "hr")
    anril_id = old["anril_user_id"] if old else f.get("anril_user_id") or None
    branch_id = (_id(f, "branch_id") if "branch_id" in f else old.get("branch_id")) if role == "branch_manager" else None
    if not name:
        return {"error": "Please type a name."}
    if phone:
        phone = _phone(phone)
        if not phone:
            return {"error": _PHONE_WRONG}
    if not anril_id and not phone:
        return {"error": "Pick a team member or give a WhatsApp number."}
    if role == "owner" and anril_id and any(u["role"] == "owner" and u["anril_user_id"] for u in others):
        return {"error": "The Owner here is your business's own Anril login, and there is only one. Pick HR or Branch manager."}
    same = next((u for u in others if (anril_id and u["anril_user_id"] == anril_id) or (phone and u["phone"] == phone)), None)
    if same:
        what = "This team member" if anril_id and same["anril_user_id"] == anril_id else f"The number +{phone}"
        return {"error": f"{what} is already in the list as {same['name']}{'' if same['active'] else ' (switched off: switch them on again)'}."}
    if role == "branch_manager" and not db.branch(cid, branch_id):
        return {"error": "Pick the branch for a branch manager."}
    return {"name": name, "role": role, "branch_id": branch_id, "phone": phone or "", "anril_user_id": anril_id}


def _login_line(ctx: Ctx, u: dict) -> str:
    parts = (u["name"], ROLE_NAME[u["role"]], office_name(ctx.company["id"], u["branch_id"]),
             f"+{u['phone']}" if u["phone"] else "no WhatsApp number")
    return " · ".join(p for p in parts if p)


def add_user(ctx: Ctx, f: dict) -> str | None:
    """anril_user_id: the route has checked it is a member of this client's own team."""
    cid, staff_id = ctx.company["id"], _id(f, "staff_id") or None
    with db.tx(cid):  # two at once: the second sees the first
        u = _login(ctx, f, {})
        if "error" in u:
            return u["error"]
        if staff_id and not db.staff_by_id(cid, staff_id):
            return "Person not found."
        db.add_user(cid, {**u, "staff_id": staff_id})
        _log(ctx, "Login added", u["name"], "", ROLE_NAME[u["role"]])
    return None


def _other_login(ctx: Ctx, f: dict) -> dict | None:
    return next((u for u in db.users(ctx.company["id"]) if u["id"] == _id(f) and u["id"] != ctx.user["id"]), None)


_OWNER_STAYS = "This is the owner's Anril login: it always stays on, as Owner."


def anril_owner(u: dict) -> bool:
    return u["role"] == "owner" and bool(u["anril_user_id"])


def update_user(ctx: Ctx, f: dict) -> str | None:
    """Name, role, office or WhatsApp number of someone else; of themself only the WhatsApp number (the owner starts without
    one). Anril's owner stays the Owner."""
    cid = ctx.company["id"]
    if _id(f) == ctx.user["id"]:
        f = {key: f[key] for key in ("id", "phone") if key in f}
    with db.tx(cid):
        old = next((u for u in db.users(cid) if u["id"] == _id(f)), None)
        if not old:
            return "Login not found."
        u = _login(ctx, f, old)
        if "error" in u:
            return u["error"]
        if anril_owner(old) and u["role"] != "owner":
            return _OWNER_STAYS
        before, after = _login_line(ctx, old), _login_line(ctx, u)
        if before != after:
            db.update_user(cid, old["id"], u)
            _log(ctx, "Login changed", old["name"], before, after)
    return None


def user_active(ctx: Ctx, f: dict) -> str | None:
    """on = "1": back on; else off: no page and no employer menu for them."""
    u, on = _other_login(ctx, f), f.get("on") == "1"
    if not u:
        return "Login not found (you can't switch off your own)."
    if not on and anril_owner(u):
        return _OWNER_STAYS
    db.update_user(ctx.company["id"], u["id"], {"active": int(on)})
    _log(ctx, "Login added back" if on else "Login removed", u["name"])
    return None


def link_user_staff(ctx: Ctx, f: dict) -> str | None:
    """Which staff member a login is: so nobody approves their own leave. Empty = none."""
    cid, staff_id = ctx.company["id"], _id(f, "staff_id")
    u = next((u for u in db.users(cid) if u["id"] == _id(f)), None)
    if not u:
        return "Login not found."
    st = db.staff_by_id(cid, staff_id) if staff_id else None
    if staff_id and not st:
        return "Person not found."
    before = db.staff_by_id(cid, u["staff_id"]) if u["staff_id"] else None
    db.update_user(cid, u["id"], {"staff_id": st["id"] if st else None})
    _log(ctx, "Login staff record set", u["name"], before["name"] if before else "", st["name"] if st else "")
    return None


# ---------- switches and settings ----------

def set_feature(ctx: Ctx, key: str, on: bool) -> str | None:
    """One switch of FEATURES, or "qr:<office id>". ctx.company is fresh afterwards."""
    if not ctx.can("features"):
        return "Only the owner or HR can switch features on or off."
    cid = ctx.company["id"]
    if qr := re.fullmatch(r"qr:([0-9]+)", key):
        return _set_qr(ctx, db.branch(cid, int(qr[1])), on)
    if key not in FEATURES:
        return "Unknown feature."
    column = FEATURES[key]
    before = db.company_by_id(cid)[column]
    if before != on:
        db.save_settings(cid, {column: int(on)})
        _log(ctx, "Setting changed", SETTING_NAME[column], before, int(on))
    ctx.company = db.company_by_id(cid)
    return None


def drive_connected(ctx: Ctx, email: str) -> None:
    """The company's Google Drive was just connected (drive.finish_connect gives the address)."""
    _log(ctx, "Google Drive connected", email)


def disconnect_drive(ctx: Ctx, f: dict | None = None) -> str | None:
    """New selfies stay in our own storage."""
    drive.disconnect(ctx.company["id"])
    _log(ctx, "Google Drive disconnected", ctx.company["drive_email"])
    return None


_SWITCHES = ("surprise_on", "refuse_outside", "alerts_on", "selfie_on", "wifi_check_on", "staff_salary_on", "two_level", "weekly_on",
             "weekly_bm_on", "daily_bm_on", "leave_on", "permission_on", "correction_on", "other_requests_on", "breaks_on",
             "overtime_on", "salary_on")
_KEPT = ("surprise_per_day", "surprise_answer_min", "alert_to", "offday_pay_x", "holiday_pay_x", "overtime_min_min", "remind_out_min",
         "forgot_out_min", "summary_to", "summary_morning", "summary_evening", "leave_to", "owner_to", "permission_max_min",
         "weekly_late_n", "weekly_absent_n", "weekly_flag_n", "weekly_missed_n", "weekly_short_n", "keep_selfie_days")


def save_settings(ctx: Ctx, f: dict) -> str | None:
    """The settings form. Each value that changed is one line in the change log."""
    cid = ctx.company["id"]
    before = db.company_by_id(cid)
    if f.get("partial") == "1":  # the dashboard sends only what was changed: the rest stays as it is now
        f = {**{k: ("1" if before[k] else "0") for k in _SWITCHES},
             **{k: "" if before[k] is None else str(num(before[k])) for k in _KEPT}, **f}
    if not all(shifts.HHMM.match(f.get(k) or "") for k in ("summary_morning", "summary_evening")):
        return "Please set both summary times."

    def switch(key):
        if f.get(key) is None and key not in ("selfie_on", "wifi_check_on"):  # these two are ticks: not sent = off
            return before[key]
        return int(f.get(key) == "1")

    def number(key, lo, hi):  # empty = as it was
        return _between(f, key, lo, hi) if f.get(key) else before[key]

    def times_pay(key):  # 0 to 3, two decimals
        return _whole(min(3, max(0, clock.half_up(clock.number(f.get(key)) * 100) / 100))) if f.get(key) else before[key]

    def phones(key):
        return before[key] if f.get(key) is None else _numbers(f, key)

    weekly_off = before["weekly_off"]
    if f.get("weekly_off") is not None:
        rule = weeklyoff.parse(_text(f, "weekly_off") or "none", today=clock.today())
        if "error" in rule:
            return rule["error"]
        weekly_off = rule["rule"]
    keep_days = _typed(f.get("keep_selfie_days"))
    patch = {
        "surprise_on": switch("surprise_on"), "surprise_per_day": number("surprise_per_day", 1, 3),
        "surprise_answer_min": number("surprise_answer_min", 2, 30), "refuse_outside": switch("refuse_outside"),
        "wa_number": phones("wa_number").split(",")[0], "alerts_on": switch("alerts_on"), "alert_to": phones("alert_to"),
        "selfie_on": switch("selfie_on"), "wifi_check_on": switch("wifi_check_on"), "staff_salary_on": switch("staff_salary_on"),
        "offday_pay_x": times_pay("offday_pay_x"), "holiday_pay_x": times_pay("holiday_pay_x"),
        "weekly_off": weekly_off, "overtime_min_min": number("overtime_min_min", 0, 240),
        "remind_out_min": _between(f, "remind_out_min", 0, 600), "forgot_out_min": _between(f, "forgot_out_min", 30, 900),
        "summary_to": _numbers(f, "summary_to"), "summary_morning": f["summary_morning"], "summary_evening": f["summary_evening"],
        "leave_to": _numbers(f, "leave_to"), "owner_to": _numbers(f, "owner_to"),
        "two_level": switch("two_level"), "permission_max_min": number("permission_max_min", 15, 480),
        "weekly_on": switch("weekly_on"), "weekly_bm_on": switch("weekly_bm_on"), "daily_bm_on": switch("daily_bm_on"),
        "weekly_late_n": number("weekly_late_n", 1, 7), "weekly_absent_n": number("weekly_absent_n", 1, 7),
        "weekly_flag_n": number("weekly_flag_n", 1, 7), "weekly_missed_n": number("weekly_missed_n", 1, 20),
        "weekly_short_n": number("weekly_short_n", 1, 7),
        **{k: switch(k) for k in ("leave_on", "permission_on", "correction_on", "other_requests_on", "breaks_on", "overtime_on", "salary_on")},
        "keep_selfie_days": keep_days if keep_days in (0, 90, 180, 365, 730) else 365,
    }
    db.save_settings(cid, patch)
    for key, value in patch.items():
        if value != before[key]:
            _log(ctx, "Setting changed", SETTING_NAME[key], before[key], value)
    return None
