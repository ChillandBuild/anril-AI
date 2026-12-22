"""Every query of Staff Attendance. Each one is limited to one company: company_id (`cid`) is always the first argument.
Rows are plain dicts with the column names. Yes / no columns are 0 / 1. ORDER BY name COLLATE "C" = the same order on
every machine; lists without a natural order are by id.

Say it in SQL here and nowhere else in the package; pg.py runs it."""
import json
import time

from app.staff_attendance.pg import (  # noqa: F401  (tx, scope, serial, crew: the rest of the package uses db.tx ...)
    col, count, crew, for_person, hit, insert, one, rows, run, scope, serial, tx, val,
)

SETTINGS = {
    "selfie_on", "wifi_check_on", "late_grace_min", "remind_out_min", "forgot_out_min", "summary_to", "summary_morning",
    "summary_evening", "leave_to", "owner_to", "keep_selfie_days", "drive_refresh_token", "drive_email",
    "drive_root_id", "surprise_on", "surprise_per_day", "surprise_answer_min", "alerts_on", "alert_to", "refuse_outside",
    "wa_number", "offday_pay_x", "holiday_pay_x", "default_shift_id", "two_level", "permission_max_min", "staff_salary_on",
    "weekly_on", "weekly_late_n", "weekly_absent_n", "weekly_flag_n", "weekly_missed_n", "weekly_short_n", "weekly_off",
    "overtime_min_min", "staff_dash_on", "weekly_bm_on", "daily_bm_on", "leave_on", "permission_on", "correction_on",
    "other_requests_on", "breaks_on", "overtime_on", "salary_on",
}
DEFAULT_LEAVE_TYPES = [  # name, days a year, carried forward at most, paid, kind
    ("Casual leave", 12, 0, 1, "leave"), ("Sick leave", 6, 0, 1, "leave"), ("Earned leave", 15, 30, 1, "leave"),
    ("Comp-off", 0, 0, 1, "comp_off"), ("Loss of pay", 0, 0, 0, "leave"),
]
REQUEST_SELECT = """SELECT r.*, s.name AS staff_name, s.phone, s.branch_id, s.level AS staff_level
    FROM requests r JOIN staff s ON s.id = r.staff_id"""
SURPRISE_SELECT = """SELECT c.*, s.name AS staff_name, s.phone, s.branch_id, b.name AS branch_name FROM surprise_checks c
    JOIN staff s ON s.id = c.staff_id LEFT JOIN branches b ON b.id = s.branch_id"""
STAFF_SELECT = "SELECT s.*, b.name AS branch_name FROM staff s LEFT JOIN branches b ON b.id = s.branch_id"
MARK_SELECT = """SELECT m.*, s.name AS staff_name, s.phone, s.shift_start, s.shift_end, s.branch_id, b.name AS branch_name
    FROM marks m JOIN staff s ON s.id = m.staff_id LEFT JOIN branches b ON b.id = s.branch_id"""
LEAVE_SELECT = """SELECT l.*, s.name AS staff_name, s.phone, s.branch_id, s.level AS staff_level
    FROM leaves l JOIN staff s ON s.id = l.staff_id"""


def _in_branch(branch_id: int | None) -> str:
    """None = every office; a number limits to that one (branch managers)."""
    return f" AND s.branch_id = {int(branch_id)}" if branch_id else ""


def _sets(patch: dict) -> str:
    """Column names come from our own code, never from a request."""
    if not all(k.isidentifier() for k in patch):
        raise ValueError("not a column name")
    return ", ".join(f"{k} = %s" for k in patch)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


# ---------- companies: one per client of Anril who has Staff Attendance ----------

def companies() -> list[dict]:
    return rows("SELECT * FROM companies ORDER BY id")


def company_by_id(cid: int) -> dict | None:
    return one("SELECT * FROM companies WHERE id = %s", cid)


def company_by_tenant(tenant_id: str) -> dict | None:
    return one("SELECT * FROM companies WHERE tenant_id = %s", tenant_id)


def add_company(tenant_id: str, name: str, phone_number_id: str) -> int:
    """With its first shift and the standard leave types. All or nothing."""
    with tx("companies"):
        cid = insert("INSERT INTO companies (name, phone_number_id, tenant_id) VALUES (%s,%s,%s)",
                     name, phone_number_id, tenant_id)
        shift_id = insert("INSERT INTO shifts (company_id, name, start_time, end_time) VALUES (%s, 'General', '09:30', '18:30')", cid)
        run("UPDATE companies SET default_shift_id = %s WHERE id = %s", shift_id, cid)
        for i, (type_name, per_year, carry, paid, kind) in enumerate(DEFAULT_LEAVE_TYPES):
            run("INSERT INTO leave_types (company_id, name, per_year, carry_max, paid, kind, sort) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                cid, type_name, per_year, carry, paid, kind, i)
        return cid


def set_company(cid: int, patch: dict) -> None:
    """Name, number and status: set from Anril's own record of the client (the switch), never from the panel."""
    if set(patch) - {"name", "phone_number_id", "status"}:
        raise ValueError("not one of the fields Anril sets")
    if patch:
        run(f"UPDATE companies SET {_sets(patch)} WHERE id = %s", *patch.values(), cid)


def save_settings(cid: int, settings: dict) -> None:
    patch = {k: v for k, v in settings.items() if k in SETTINGS}
    if patch:
        run(f"UPDATE companies SET {_sets(patch)} WHERE id = %s", *patch.values(), cid)


def set_templates_status(cid: int, status: dict, reasons: dict) -> None:
    run("UPDATE companies SET templates_status = %s, templates_reasons = %s WHERE id = %s", _json(status), _json(reasons), cid)


def set_templates_check(cid: int, status: dict | None, reasons: dict | None, at: int, error: str) -> None:
    """Meta's review read back; a failed read (status None) keeps what we knew and saves only the time and the error."""
    if status is None:
        run("UPDATE companies SET templates_checked_at = %s, templates_check_error = %s WHERE id = %s", at, error, cid)
    else:
        run("""UPDATE companies SET templates_status = %s, templates_reasons = %s, templates_checked_at = %s,
            templates_check_error = %s WHERE id = %s""", _json(status), _json(reasons or {}), at, error, cid)


# ---------- users: who may see and approve, as Owner / HR / Branch manager ----------
# anril_user_id: their Anril login; empty = they only use WhatsApp.

def user_by_id(uid: int) -> dict | None:
    return one("SELECT * FROM users WHERE id = %s AND active = 1", uid)


def user_by_login(cid: int, anril_user_id: str) -> dict | None:
    """Also one switched off: check `active`."""
    return one("SELECT * FROM users WHERE company_id = %s AND anril_user_id = %s", cid, anril_user_id)


def users(cid: int) -> list[dict]:
    return rows("""SELECT u.*, b.name AS branch_name FROM users u LEFT JOIN branches b ON b.id = u.branch_id
        WHERE u.company_id = %s ORDER BY u.active DESC, u.role COLLATE "C", u.name COLLATE "C", u.id""", cid)


def user_by_phone(cid: int, phone: str) -> dict | None:
    return one("SELECT * FROM users WHERE company_id = %s AND phone = %s AND active = 1 AND phone != '' ORDER BY id", cid, phone)


def add_user(cid: int, u: dict) -> int:
    return insert("""INSERT INTO users (company_id, name, anril_user_id, role, branch_id, phone, staff_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        cid, u["name"], u.get("anril_user_id") or None, u["role"], u.get("branch_id") or None, u.get("phone") or "", u.get("staff_id") or None)


def update_user(cid: int, uid: int, patch: dict) -> None:
    if set(patch) - {"name", "role", "branch_id", "phone", "staff_id", "active", "anril_user_id"}:
        raise ValueError("not a field of a login")
    run(f"UPDATE users SET {_sets(patch)} WHERE company_id = %s AND id = %s", *patch.values(), cid, uid)


# ---------- offices ----------

def branches(cid: int, branch_id: int | None = None) -> list[dict]:
    only = f" AND id = {int(branch_id)}" if branch_id else ""
    return rows(f'SELECT * FROM branches WHERE company_id = %s{only} ORDER BY name COLLATE "C", id', cid)


def branch(cid: int, bid: int) -> dict | None:
    return one("SELECT * FROM branches WHERE company_id = %s AND id = %s", cid, bid)


def add_branch(cid: int, b: dict) -> int:
    """The only way an office is made: radius 150 m unless given (the manager's rule)."""
    radius = b.get("radius_m")
    return insert("INSERT INTO branches (company_id, name, lat, lng, radius_m, office_ips, leave_to) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                  cid, b["name"], b["lat"], b["lng"], 150 if radius is None else radius, b.get("office_ips") or "", b.get("leave_to") or "")


def branch_any_company(bid: int) -> dict | None:
    """The office screen link only: the caller checks the link's secret."""
    return one("SELECT * FROM branches WHERE id = %s", bid)


def set_branch(cid: int, bid: int, patch: dict) -> None:
    if set(patch) - {"qr_secret", "qr_on", "lat", "lng", "radius_m", "office_ips", "leave_to", "name"}:
        raise ValueError("not a field of an office")
    run(f"UPDATE branches SET {_sets(patch)} WHERE company_id = %s AND id = %s", *patch.values(), cid, bid)


def delete_branch(cid: int, bid: int) -> None:
    with tx(cid):
        run("UPDATE staff SET branch_id = NULL WHERE company_id = %s AND branch_id = %s", cid, bid)
        run("DELETE FROM office_circles WHERE company_id = %s AND branch_id = %s", cid, bid)
        run("DELETE FROM office_nets WHERE company_id = %s AND branch_id = %s", cid, bid)
        run("DELETE FROM branches WHERE company_id = %s AND id = %s", cid, bid)


# internet addresses learned from check-ins (officenet.py); the owner's own list is branches.office_ips

def office_nets(cid: int, bid: int) -> list[dict]:
    return rows("SELECT * FROM office_nets WHERE company_id = %s AND branch_id = %s ORDER BY learned_at, id", cid, bid)


def all_office_nets(cid: int) -> list[dict]:
    return rows("SELECT * FROM office_nets WHERE company_id = %s ORDER BY learned_at, id", cid)


def office_net(cid: int, net_id: int) -> dict | None:
    return one("SELECT * FROM office_nets WHERE company_id = %s AND id = %s", cid, net_id)


def add_office_net(cid: int, bid: int, net: str, t: int, staff_n: int) -> None:
    run("""INSERT INTO office_nets (company_id, branch_id, net, learned_at, last_seen_at, staff_n) VALUES (%s,%s,%s,%s,%s,%s)
        ON CONFLICT (branch_id, net) DO UPDATE SET last_seen_at = excluded.last_seen_at""", cid, bid, net, t, t, staff_n)


def touch_office_net(cid: int, net_id: int, t: int) -> None:
    run("UPDATE office_nets SET last_seen_at = %s WHERE company_id = %s AND id = %s AND last_seen_at < %s", t, cid, net_id, t)


def delete_office_net(cid: int, net_id: int) -> None:
    run("DELETE FROM office_nets WHERE company_id = %s AND id = %s", cid, net_id)


def stale_office_nets(before: int) -> list[dict]:
    return rows("""SELECT n.*, b.name AS branch_name FROM office_nets n LEFT JOIN branches b ON b.id = n.branch_id
        WHERE n.last_seen_at < %s ORDER BY n.id""", before)


def wifi_hit_staff(cid: int, since: int) -> list[int]:
    """Who had a mark since `since` that matched their office's list (so the old address is still in use)."""
    return col("SELECT DISTINCT staff_id FROM marks WHERE company_id = %s AND at >= %s AND wifi_ok = 1", cid, since)


def wifi_only_misses(cid: int, since: int) -> list[dict]:
    """Marks whose ONLY problem was the office WiFi (so GPS surely inside), still waiting for a decision."""
    return rows("""SELECT id, staff_id, kind, shift_day, ip, at FROM marks WHERE company_id = %s AND at >= %s AND wifi_ok = 0
        AND flags = 'Not on office WiFi' AND review = 'needs_review' AND ip IS NOT NULL ORDER BY at, id""", cid, since)


def not_office_ips(cid: int, since: int) -> list[str]:
    """Addresses that are NOT one office's own, so never learned as one: marks of this company outside the office, and
    marks of ANY other company (a wrong proxy setting makes every visitor show the proxy's address)."""
    return col("""SELECT DISTINCT ip FROM marks WHERE at >= %s AND ip IS NOT NULL AND (company_id != %s
        OR status = 'Outside office' OR review = 'rejected' OR (flags LIKE '%% from %%' AND flags NOT LIKE '%%Location not clear%%'))""",
        since, cid)


def circles(cid: int, bid: int) -> list[dict]:
    return rows("SELECT * FROM office_circles WHERE company_id = %s AND branch_id = %s ORDER BY id", cid, bid)


def all_circles(cid: int) -> list[dict]:
    return rows("SELECT * FROM office_circles WHERE company_id = %s ORDER BY id", cid)


def circle(cid: int, circle_id: int) -> dict | None:
    return one("SELECT * FROM office_circles WHERE company_id = %s AND id = %s", cid, circle_id)


def add_circle(cid: int, c: dict) -> int:
    return insert("INSERT INTO office_circles (company_id, branch_id, name, lat, lng, radius_m) VALUES (%s,%s,%s,%s,%s,%s)",
                  cid, c["branch_id"], c.get("name") or "", c["lat"], c["lng"], c["radius_m"])


def delete_circle(cid: int, circle_id: int) -> None:
    run("DELETE FROM office_circles WHERE company_id = %s AND id = %s", cid, circle_id)


# ---------- staff ----------

def staff_by_phone(cid: int, phone: str) -> dict | None:
    return one("SELECT * FROM staff WHERE company_id = %s AND phone = %s AND active = 1", cid, phone)


def staff_by_phone_any(cid: int, phone: str) -> dict | None:
    """Removed people too."""
    return one("SELECT * FROM staff WHERE company_id = %s AND phone = %s", cid, phone)


def staff_by_id(cid: int, sid: int) -> dict | None:
    return one("SELECT * FROM staff WHERE company_id = %s AND id = %s", cid, sid)


def staff_by_ids(cid: int, ids) -> dict[int, dict]:
    """{id: the same row as staff_by_id}, in one query."""
    return {s["id"]: s for s in rows("SELECT * FROM staff WHERE company_id = %s AND id = ANY(%s)", cid, sorted(ids))}


def staff_list(cid: int, active_only: bool = False, branch_id: int | None = None) -> list[dict]:
    active = " AND s.active = 1" if active_only else ""
    return rows(f'{STAFF_SELECT} WHERE s.company_id = %s{active}{_in_branch(branch_id)} ORDER BY s.active DESC, s.name COLLATE "C", s.id', cid)


def add_staff(cid: int, s: dict) -> None:
    """Add someone, or update the person with that phone. All or nothing.
    s["shift_id"]: a shift (None = the company's usual one). Or shift_start + shift_end: the fixed shift with those times
    (made if new). Neither: a new person gets the usual one, an update keeps theirs. Adding a removed person back clears
    their last working day. Language and consent count only for a new row: an update keeps what the person chose."""
    with tx(cid):
        before = one("SELECT id, shift_id, joined_on, left_on, active, team FROM staff WHERE company_id = %s AND phone = %s", cid, s["phone"])
        shift_id = before["shift_id"] if before else None
        if "shift_id" in s:
            shift_id = s["shift_id"] or None
        elif s.get("shift_start") and s.get("shift_end"):
            shift_id = shift_for_times(cid, s["shift_start"], s["shift_end"])
        company = company_by_id(cid)
        if shift_id and company and shift_id == company["default_shift_id"]:
            shift_id = None
        joined = (s["joined_on"] or None) if "joined_on" in s else before["joined_on"] if before else None
        team = (s["team"] or None) if "team" in s else before["team"] if before else None  # not given = unchanged
        if before and joined:
            close_period(cid, before, joined)
        weekly_off = s.get("weekly_off")
        run("""INSERT INTO staff (company_id, phone, name, branch_id, level, field_staff, shift_start, shift_end, weekly_off,
                shift_id, joined_on, team, lang, consent_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (company_id, phone) DO UPDATE SET name = excluded.name, branch_id = excluded.branch_id,
                level = excluded.level, field_staff = excluded.field_staff, weekly_off = excluded.weekly_off,
                shift_id = excluded.shift_id, joined_on = excluded.joined_on, team = excluded.team, active = 1, left_on = NULL""",
            cid, s["phone"], s["name"], s.get("branch_id") or None, s.get("level") or "staff", 1 if s.get("field_staff") else 0,
            s.get("shift_start") or "09:30", s.get("shift_end") or "18:30", "Sun" if weekly_off is None else weekly_off,
            shift_id, joined, team, s.get("lang") or None, s.get("consent_at") or None)


def set_staff(cid: int, sid: int, patch: dict) -> None:
    if set(patch) - {"lang", "consent_at", "welcome", "welcome_at", "team", "monthly_salary", "last_msg_at", "drive_folder_id"}:
        raise ValueError("not a field set this way")
    run(f"UPDATE staff SET {_sets(patch)} WHERE company_id = %s AND id = %s", *patch.values(), cid, sid)


def teams(cid: int, branch_id: int | None = None) -> list[str]:
    """The teams in use, active staff only."""
    return col(f"""SELECT s.team FROM staff s WHERE s.company_id = %s AND s.active = 1 AND s.team IS NOT NULL AND s.team != ''
        {_in_branch(branch_id)} GROUP BY s.team ORDER BY lower(s.team) COLLATE "C", s.team COLLATE "C" """, cid)


def close_period(cid: int, before: dict, joined: str | None) -> bool:
    """Someone who left joins again on `joined`: the time they worked before is kept in staff_periods, so their old days
    still count and the days between are not rows at all (not absent). before: their staff row."""
    if not joined:
        return False
    end = before["left_on"]
    if not end and before["active"]:
        return False  # still working: an update, not a re-join
    if not end:  # removed before last working days existed
        end = val("SELECT MAX(shift_day) AS d FROM marks WHERE company_id = %s AND staff_id = %s AND kind = 'in'", cid, before["id"])
    if not end or end >= joined:
        return False
    run("INSERT INTO staff_periods (company_id, staff_id, joined_on, left_on) VALUES (%s,%s,%s,%s)", cid, before["id"], before["joined_on"] or None, end)
    return True


def rejoin(cid: int, sid: int, joined: str) -> bool:
    with tx(cid):
        before = one("SELECT id, joined_on, left_on, active FROM staff WHERE company_id = %s AND id = %s", cid, sid)
        if not before:
            return False
        close_period(cid, before, joined)
        run("UPDATE staff SET active = 1, left_on = NULL, joined_on = %s WHERE company_id = %s AND id = %s", joined, cid, sid)
        return True


def staff_periods(cid: int) -> list[dict]:
    return rows("SELECT * FROM staff_periods WHERE company_id = %s ORDER BY staff_id, joined_on NULLS FIRST, id", cid)


def set_staff_active(cid: int, sid: int, on: bool) -> None:
    run(f"UPDATE staff SET active = %s{', left_on = NULL' if on else ''} WHERE company_id = %s AND id = %s", 1 if on else 0, cid, sid)


def set_staff_left(cid: int, sid: int, last_day: str, today: str) -> None:
    """They stay active (can check in) up to their last working day; the jobs switch them off after it."""
    run("UPDATE staff SET left_on = %s, active = %s WHERE company_id = %s AND id = %s", last_day, 1 if last_day >= today else 0, cid, sid)


def end_leavers(today: str) -> int:
    return count("UPDATE staff SET active = 0 WHERE active = 1 AND left_on IS NOT NULL AND left_on < %s", today)


def staff_between(cid: int, from_day: str, to_day: str, branch_id: int | None = None) -> list[dict]:
    """Everyone who worked here for at least one day of the range: also people who left in or after it."""
    return rows(f"""{STAFF_SELECT} WHERE s.company_id = %s AND (((s.active = 1 OR s.left_on >= %s)
        AND (s.joined_on IS NULL OR s.joined_on <= %s)) OR EXISTS (SELECT 1 FROM staff_periods p WHERE p.company_id = s.company_id
        AND p.staff_id = s.id AND p.left_on >= %s AND (p.joined_on IS NULL OR p.joined_on <= %s))){_in_branch(branch_id)}
        ORDER BY s.name COLLATE "C", s.id""", cid, from_day, to_day, from_day, to_day)


def stuck_welcomes(before: int) -> list[dict]:
    return rows("""SELECT id, company_id, name, phone FROM staff WHERE welcome = 'sending'
        AND (welcome_at IS NULL OR welcome_at < %s) ORDER BY id""", before)


# ---------- salary months ----------

def salary_month(cid: int, month: str) -> dict | None:
    return one("SELECT * FROM salary_months WHERE company_id = %s AND month = %s", cid, month)


def salary_months(cid: int) -> list[dict]:
    return rows("SELECT * FROM salary_months WHERE company_id = %s ORDER BY month DESC", cid)


def finalise_salary(cid: int, month: str, by: str, at: int) -> int:
    return count("INSERT INTO salary_months (company_id, month, finalised_at, finalised_by) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                 cid, month, at, by)


def reopen_salary(cid: int, month: str) -> int:
    return count("DELETE FROM salary_months WHERE company_id = %s AND month = %s", cid, month)


# ---------- shifts ----------

def shifts(cid: int, everything: bool = False) -> list[dict]:
    active = "" if everything else " AND sh.active = 1"
    return rows(f"""SELECT sh.*, (SELECT COUNT(*) FROM staff s WHERE s.company_id = sh.company_id AND s.active = 1
            AND COALESCE(s.shift_id, c.default_shift_id) = sh.id) AS people FROM shifts sh JOIN companies c ON c.id = sh.company_id
        WHERE sh.company_id = %s{active} ORDER BY (sh.id = c.default_shift_id) IS TRUE DESC, sh.name COLLATE "C", sh.id""", cid)


def shift(cid: int, shift_id: int) -> dict | None:
    return one("SELECT * FROM shifts WHERE company_id = %s AND id = %s", cid, shift_id)


def default_shift(cid: int) -> dict | None:
    return one("SELECT sh.* FROM shifts sh JOIN companies c ON c.default_shift_id = sh.id WHERE c.id = %s", cid)


def save_shift(cid: int, sh: dict) -> int:
    grace = sh.get("grace_min")
    values = {
        "name": sh["name"], "kind": sh["kind"], "start_time": sh.get("start_time") or "09:30", "end_time": sh.get("end_time") or "18:30",
        "split_time": sh.get("split_time") or None, "grace_min": 10 if grace is None else grace, "hours_needed": sh.get("hours_needed"),
        "window_start": sh.get("window_start") or None, "window_end": sh.get("window_end") or None, "weekly_off": sh.get("weekly_off"),
        "break_mode": sh.get("break_mode") or "none", "break_min": sh.get("break_min") or 0,
    }
    if sh.get("id"):
        run(f"UPDATE shifts SET {_sets(values)}, active = 1 WHERE company_id = %s AND id = %s", *values.values(), cid, sh["id"])
        return sh["id"]
    return insert(f"INSERT INTO shifts (company_id, {', '.join(values)}) VALUES (%s{',%s' * len(values)})", cid, *values.values())


def remove_shift(cid: int, shift_id: int) -> bool:
    """Only when nobody (active) is on it and it is not the usual one."""
    return hit("""UPDATE shifts SET active = 0 WHERE company_id = %s AND id = %s AND id != (SELECT default_shift_id FROM companies WHERE id = %s)
        AND NOT EXISTS (SELECT 1 FROM staff WHERE company_id = %s AND shift_id = %s AND active = 1)""", cid, shift_id, cid, cid, shift_id)


def shift_for_times(cid: int, start: str, end: str) -> int:
    found = one("""SELECT id FROM shifts WHERE company_id = %s AND kind = 'fixed' AND active = 1 AND start_time = %s AND end_time = %s
        ORDER BY id LIMIT 1""", cid, start, end)
    if found:
        return found["id"]
    company = company_by_id(cid)
    return insert("INSERT INTO shifts (company_id, name, start_time, end_time, grace_min) VALUES (%s,%s,%s,%s,%s)",
                  cid, f"{start}–{end}", start, end, company["late_grace_min"] if company else 10)


# ---------- holidays ----------

def holidays(cid: int) -> list[dict]:
    return rows("SELECT * FROM holidays WHERE company_id = %s ORDER BY day", cid)


def holiday(cid: int, day: str) -> dict | None:
    return next((h for h in holidays(cid) if h["day"] == day), None)  # the list is read once per request (scope)


def add_holiday(cid: int, day: str, name: str) -> None:
    run("INSERT INTO holidays (company_id, day, name) VALUES (%s,%s,%s) ON CONFLICT (company_id, day) DO UPDATE SET name = excluded.name",
        cid, day, name)


def delete_holiday(cid: int, day: str) -> None:
    run("DELETE FROM holidays WHERE company_id = %s AND day = %s", cid, day)


# ---------- leave ----------

def leave_by_id(cid: int, lid: int) -> dict | None:
    return one(f"{LEAVE_SELECT} WHERE l.company_id = %s AND l.id = %s", cid, lid)


def leave_on(cid: int, sid: int, day: str) -> dict | None:
    """The first by id when two overlap (two half days)."""
    return one("""SELECT * FROM leaves WHERE company_id = %s AND staff_id = %s AND status = 'approved' AND %s BETWEEN from_day AND to_day
        ORDER BY id LIMIT 1""", cid, sid, day)


def approved_leaves_between(cid: int, from_day: str, to_day: str) -> list[dict]:
    return rows("SELECT * FROM leaves WHERE company_id = %s AND status = 'approved' AND from_day <= %s AND to_day >= %s ORDER BY id",
                cid, to_day, from_day)


def approved_leaves_of(sid: int, cid: int, from_day: str, to_day: str) -> list[dict]:
    """One person's. Inside db.crew(ids) it is asked once for all of them; so are check_in_days and roster_of."""
    return for_person("leaves", lambda ids, c, f, t: rows("""SELECT * FROM leaves WHERE company_id = %s AND staff_id = ANY(%s)
        AND status = 'approved' AND from_day <= %s AND to_day >= %s ORDER BY id""", c, ids, t, f), sid, cid, from_day, to_day)


def leave_overlap(cid: int, sid: int, from_day: str, to_day: str) -> dict | None:
    return one("""SELECT * FROM leaves WHERE company_id = %s AND staff_id = %s AND status IN ('pending','approved')
        AND from_day <= %s AND to_day >= %s ORDER BY id""", cid, sid, to_day, from_day)


def leaves(cid: int, status: str | None = None, staff_id: int | None = None, branch_id: int | None = None,
           from_day: str | None = None, to_day: str | None = None) -> list[dict]:
    sql, args = f"{LEAVE_SELECT} WHERE l.company_id = %s{_in_branch(branch_id)}", [cid]
    for part, value in ((" AND l.status = %s", status), (" AND l.staff_id = %s", staff_id),
                        (" AND l.to_day >= %s", from_day), (" AND l.from_day <= %s", to_day)):
        if value:
            sql += part
            args.append(value)
    return rows(sql + " ORDER BY l.from_day DESC, l.id DESC", *args)


def pending_leaves_all() -> list[dict]:
    return rows(f"{LEAVE_SELECT} WHERE l.status = 'pending' ORDER BY l.id")


def add_leave(cid: int, lv: dict) -> int:
    half = lv.get("half") if lv.get("half_day") and lv.get("half") in ("first", "second") else None
    return insert("""INSERT INTO leaves (company_id, staff_id, from_day, to_day, half_day, half, type, reason, status, source,
        requested_at, decided_by, decided_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        cid, lv["staff_id"], lv["from_day"], lv["to_day"], 1 if lv.get("half_day") else 0, half, lv.get("type") or "Casual leave",
        lv.get("reason") or "", lv.get("status") or "pending", lv.get("source") or "whatsapp", lv["requested_at"],
        lv.get("decided_by") or None, lv.get("decided_at") or None)


def decide_leave(cid: int, lid: int, status: str, by: str, at: int) -> bool:
    """Only a PENDING leave can be decided, so two approvers tapping at once can't both win."""
    return hit("UPDATE leaves SET status = %s, decided_by = %s, decided_at = %s WHERE company_id = %s AND id = %s AND status = 'pending'",
               status, by, at, cid, lid)


def mark_leave_reminded(cid: int, lid: int) -> bool:
    return hit("UPDATE leaves SET reminded = 1 WHERE company_id = %s AND id = %s AND reminded = 0", cid, lid)


def escalate_leave(cid: int, lid: int, by: str) -> bool:
    """Two approval levels: the first approved, now waiting for the second."""
    return hit("""UPDATE leaves SET level = 2, first_by = %s, reminded = 0 WHERE company_id = %s AND id = %s
        AND status = 'pending' AND level = 1""", by, cid, lid)


def cancel_leave(cid: int, lid: int, by: str, at: int, reason: str) -> bool:
    """Leave is never deleted: the row stays with who, when and why."""
    return hit("""UPDATE leaves SET status = 'cancelled', cancelled_by = %s, cancelled_at = %s, cancel_reason = %s
        WHERE company_id = %s AND id = %s AND status IN ('pending','approved')""", by, at, reason, cid, lid)


def leave_types(cid: int, everything: bool = False) -> list[dict]:
    return rows(f"SELECT * FROM leave_types WHERE company_id = %s{'' if everything else ' AND active = 1'} ORDER BY sort, id", cid)


def leave_type(cid: int, name: str) -> dict | None:
    return one("SELECT * FROM leave_types WHERE company_id = %s AND name = %s", cid, name)


def leave_type_by_id(cid: int, type_id: int) -> dict | None:
    return one("SELECT * FROM leave_types WHERE company_id = %s AND id = %s", cid, type_id)


def save_leave_type(cid: int, t: dict) -> int:
    """paid / active count as yes unless they are given as 0 or False."""
    values = {
        "name": t["name"], "per_year": t.get("per_year") or 0, "carry_max": t.get("carry_max") or 0,
        "paid": 0 if t.get("paid", 1) == 0 else 1, "kind": "comp_off" if t.get("kind") == "comp_off" else "leave",
        "active": 0 if t.get("active", 1) == 0 else 1,
    }
    old = leave_type_by_id(cid, t["id"]) if t.get("id") else leave_type(cid, t["name"])
    if old:
        run(f"UPDATE leave_types SET {_sets(values)} WHERE company_id = %s AND id = %s", *values.values(), cid, old["id"])
        return old["id"]
    last = val("SELECT MAX(sort) AS m FROM leave_types WHERE company_id = %s", cid)
    return insert(f"INSERT INTO leave_types ({', '.join(values)}, company_id, sort) VALUES ({'%s,' * len(values)}%s,%s)",
                  *values.values(), cid, 0 if last is None else last + 1)


def rename_leaves(cid: int, old: str, new: str) -> None:
    run("UPDATE leaves SET type = %s WHERE company_id = %s AND type = %s", new, cid, old)


def check_in_days(sid: int, cid: int, from_day: str, to_day: str) -> list[dict]:
    """The days a person checked in (not rejected): {day, offwork}. offwork: a check-in was stored "Off-day work"."""
    return for_person("check_ins", lambda ids, c, f, t: rows("""SELECT staff_id, shift_day AS day,
            MAX(CASE WHEN status = 'Off-day work' THEN 1 ELSE 0 END) AS offwork FROM marks WHERE company_id = %s AND staff_id = ANY(%s)
            AND kind = 'in' AND review != 'rejected' AND shift_day BETWEEN %s AND %s GROUP BY staff_id, shift_day ORDER BY shift_day""",
            c, ids, f, t), sid, cid, from_day, to_day)


# ---------- requests: permission by the hour, correction, other ----------

def add_request(cid: int, r: dict) -> int:
    return insert("""INSERT INTO requests (company_id, staff_id, kind, day, from_time, to_time, reason, status, requested_at, decided_by,
        decided_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", cid, r["staff_id"], r["kind"], r["day"], r.get("from_time") or None,
        r.get("to_time") or None, r.get("reason") or "", r.get("status") or "pending", r["requested_at"], r.get("decided_by") or None,
        r.get("decided_at") or None)


def request_by_id(cid: int, rid: int) -> dict | None:
    return one(f"{REQUEST_SELECT} WHERE r.company_id = %s AND r.id = %s", cid, rid)


def requests(cid: int, status: str | None = None, staff_id: int | None = None, branch_id: int | None = None, kind: str | None = None,
             from_day: str | None = None, to_day: str | None = None) -> list[dict]:
    sql, args = f"{REQUEST_SELECT} WHERE r.company_id = %s", [cid]
    for part, value in ((" AND r.status = %s", status), (" AND r.staff_id = %s", staff_id), (" AND r.kind = %s", kind),
                        (" AND r.day >= %s", from_day), (" AND r.day <= %s", to_day)):
        if value:
            sql += part
            args.append(value)
    return rows(sql + _in_branch(branch_id) + " ORDER BY r.day DESC, r.id DESC", *args)


def pending_requests_all() -> list[dict]:
    return rows(f"{REQUEST_SELECT} WHERE r.status = 'pending' ORDER BY r.id")


def decide_request(cid: int, rid: int, status: str, by: str, at: int) -> bool:
    return hit("UPDATE requests SET status = %s, decided_by = %s, decided_at = %s WHERE company_id = %s AND id = %s AND status = 'pending'",
               status, by, at, cid, rid)


def escalate_request(cid: int, rid: int, by: str) -> bool:
    return hit("""UPDATE requests SET level = 2, first_by = %s, reminded = 0 WHERE company_id = %s AND id = %s
        AND status = 'pending' AND level = 1""", by, cid, rid)


def mark_request_reminded(cid: int, rid: int) -> bool:
    return hit("UPDATE requests SET reminded = 1 WHERE company_id = %s AND id = %s AND reminded = 0", cid, rid)


def permissions_on(cid: int, sid: int, day: str) -> list[dict]:
    return rows("""SELECT * FROM requests WHERE company_id = %s AND staff_id = %s AND kind = 'permission' AND status = 'approved'
        AND day = %s ORDER BY from_time, id""", cid, sid, day)


def approved_permissions_between(cid: int, from_day: str, to_day: str) -> list[dict]:
    return rows("""SELECT * FROM requests WHERE company_id = %s AND kind = 'permission' AND status = 'approved'
        AND day BETWEEN %s AND %s ORDER BY from_time, id""", cid, from_day, to_day)


# ---------- marks: one row per check-in and per check-out ----------

MARK_COLUMNS = ("staff_id", "kind", "shift_day", "at", "in_mark_id", "selfie_file", "lat", "lng", "accuracy_m", "distance_m", "ip",
                "wifi_ok", "status", "flags", "review", "qr_ok", "gps_readings")


def add_mark(cid: int, m: dict) -> int:
    row = {**m, "flags": m.get("flags") or "", "review": m.get("review") or "ok"}
    return insert(f"INSERT INTO marks (company_id, {', '.join(MARK_COLUMNS)}) VALUES (%s{',%s' * len(MARK_COLUMNS)})",
                  cid, *(row.get(c) for c in MARK_COLUMNS))


def mark(cid: int, mid: int) -> dict | None:
    return one(f"{MARK_SELECT} WHERE m.company_id = %s AND m.id = %s", cid, mid)


def claim_out_reminder(cid: int, mid: int) -> bool:
    return hit("UPDATE marks SET reminded = 1 WHERE company_id = %s AND id = %s AND reminded = 0", cid, mid)


def update_mark(cid: int, mid: int, patch: dict) -> None:
    run(f"UPDATE marks SET {_sets(patch)} WHERE company_id = %s AND id = %s", *patch.values(), cid, mid)


def open_check_in(cid: int, sid: int, now: int) -> dict | None:
    """Their check-in of the last 20 hours that has no check-out yet."""
    return one("""SELECT * FROM marks WHERE company_id = %s AND staff_id = %s AND kind = 'in' AND review != 'rejected'
        AND closed = 0 AND at > %s ORDER BY at DESC, id DESC LIMIT 1""", cid, sid, now - 72000)


def same_point_other_day(cid: int, sid: int, lat: float, lng: float, day: str) -> str | None:
    """The exact same GPS point on ANOTHER work day (fake-GPS apps repeat one point)."""
    return val("""SELECT shift_day FROM marks WHERE company_id = %s AND staff_id = %s AND lat = %s AND lng = %s AND shift_day != %s
        ORDER BY at DESC, id DESC LIMIT 1""", cid, sid, lat, lng, day)


def marks_of_day(cid: int, sid: int, day: str) -> list[dict]:
    return rows("SELECT * FROM marks WHERE company_id = %s AND staff_id = %s AND shift_day = %s ORDER BY at, id", cid, sid, day)


def last_mark(cid: int, sid: int) -> dict | None:
    return one("SELECT * FROM marks WHERE company_id = %s AND staff_id = %s ORDER BY at DESC, id DESC LIMIT 1", cid, sid)


def open_check_ins_all() -> list[dict]:
    """Check-ins without a check-out, of every company."""
    return rows(f"{MARK_SELECT} WHERE m.kind = 'in' AND m.closed = 0 AND m.review != 'rejected' ORDER BY m.id")


def marks_between(cid: int, from_day: str, to_day: str, branch_id: int | None = None, staff_id: int | None = None) -> list[dict]:
    only = f" AND m.staff_id = {int(staff_id)}" if staff_id else ""
    return rows(f"{MARK_SELECT} WHERE m.company_id = %s AND m.shift_day BETWEEN %s AND %s{_in_branch(branch_id)}{only} ORDER BY m.at DESC, m.id DESC",
                cid, from_day, to_day)


def review_mark(cid: int, mid: int, decision: str, by: str, at: int) -> None:
    run("UPDATE marks SET review = %s, reviewed_by = %s, reviewed_at = %s WHERE company_id = %s AND id = %s", decision, by, at, cid, mid)


def selfies_to_upload(cid: int, limit: int = 20) -> list[dict]:
    """Waiting for the company's own Google Drive."""
    return rows("""SELECT * FROM marks WHERE company_id = %s AND selfie_file IS NOT NULL AND drive_file_id IS NULL AND selfie_deleted = 0
        ORDER BY at, id LIMIT %s""", cid, limit)


def selfies_to_delete(cid: int, before: int, limit: int = 50) -> list[dict]:
    return rows("""SELECT * FROM marks WHERE company_id = %s AND selfie_deleted = 0 AND (selfie_file IS NOT NULL OR drive_file_id IS NOT NULL)
        AND at < %s ORDER BY at, id LIMIT %s""", cid, before, limit)


def first_mark_day(cid: int) -> str | None:
    return val("SELECT MIN(shift_day) AS d FROM marks WHERE company_id = %s", cid)


# ---------- one-time links ----------

def add_link(token: str, cid: int, sid: int, kind: str, expires_at: int, qr_ok: bool = False) -> None:
    run("INSERT INTO links (token, company_id, staff_id, kind, expires_at, qr_ok) VALUES (%s,%s,%s,%s,%s,%s)",
        token, cid, sid, kind, expires_at, 1 if qr_ok else 0)


def link(token: str) -> dict | None:
    return one("SELECT * FROM links WHERE token = %s", token)


def use_link(token: str, at: int) -> bool:
    """True = ours: the second tap of the same link gets False."""
    return hit("UPDATE links SET used_at = %s WHERE token = %s AND used_at IS NULL", at, token)


def open_link(token: str, at: int) -> None:
    run("UPDATE links SET opened_at = %s WHERE token = %s AND opened_at IS NULL AND used_at IS NULL", at, token)


# ---------- Google Drive folders: one per person, a month folder inside each ----------

def staff_month_folder(cid: int, sid: int, month: str) -> str | None:
    return val("SELECT folder_id FROM drive_staff_months WHERE company_id = %s AND staff_id = %s AND month = %s", cid, sid, month)


def save_staff_month_folder(cid: int, sid: int, month: str, folder_id: str) -> None:
    run("""INSERT INTO drive_staff_months (company_id, staff_id, month, folder_id) VALUES (%s,%s,%s,%s)
        ON CONFLICT (company_id, staff_id, month) DO UPDATE SET folder_id = excluded.folder_id""", cid, sid, month, folder_id)


def forget_staff_month_folder(cid: int, sid: int, month: str) -> None:
    run("DELETE FROM drive_staff_months WHERE company_id = %s AND staff_id = %s AND month = %s", cid, sid, month)


def forget_staff_drive_folders(cid: int, sid: int) -> None:
    run("DELETE FROM drive_staff_months WHERE company_id = %s AND staff_id = %s", cid, sid)
    run("UPDATE staff SET drive_folder_id = NULL WHERE company_id = %s AND id = %s", cid, sid)


def clear_drive_folders(cid: int) -> None:
    """A new Google account = new folders."""
    run("DELETE FROM drive_staff_months WHERE company_id = %s", cid)
    run("UPDATE staff SET drive_folder_id = NULL WHERE company_id = %s", cid)


# ---------- change log (add only: there is no update or delete on purpose) ----------

def log_change(cid: int, at: int, who: str, what: str, target: str, old: str, new: str) -> None:
    run("INSERT INTO change_log (company_id, at, who, what, target, old_value, new_value) VALUES (%s,%s,%s,%s,%s,%s,%s)",
        cid, at, who, what, target, old, new)


def log_changes(cid: int, at: int, who: str, lines: list[tuple[str, str, str, str]]) -> None:
    """Many lines (what, target, old, new) by one person in one query, in this order."""
    if lines:
        run("""INSERT INTO change_log (company_id, at, who, what, target, old_value, new_value)
            SELECT %s, %s, %s, t.what, t.target, t.old, t.new FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[])
                WITH ORDINALITY AS t(what, target, old, new, n) ORDER BY t.n""",
            cid, at, who, *([line[i] for line in lines] for i in range(4)))


def changes(cid: int, limit: int = 300) -> list[dict]:
    return rows("SELECT * FROM change_log WHERE company_id = %s ORDER BY at DESC, id DESC LIMIT %s", cid, limit)


def changes_between(cid: int, from_at: int, to_at: int) -> list[dict]:
    return rows("SELECT * FROM change_log WHERE company_id = %s AND at >= %s AND at < %s ORDER BY at, id LIMIT 50000", cid, from_at, to_at)


# ---------- WhatsApp's 24-hour window, messages seen, summaries sent ----------

def touch_contact(cid: int, phone: str, at: int) -> None:
    run("""INSERT INTO contacts (company_id, phone, last_msg_at) VALUES (%s,%s,%s)
        ON CONFLICT (company_id, phone) DO UPDATE SET last_msg_at = excluded.last_msg_at""", cid, phone, at)


def contact_last_msg(cid: int, phone: str) -> int:
    return val("SELECT last_msg_at FROM contacts WHERE company_id = %s AND phone = %s", cid, phone) or 0


def already_seen(msg_id: str) -> bool:
    """True only when the id was there before. Any error is raised, never taken for "seen": a message is not lost quietly."""
    return not hit("INSERT INTO seen_messages (msg_id) VALUES (%s) ON CONFLICT DO NOTHING", msg_id)


def summary_sent(cid: int, day: str, slot: str) -> bool:
    """False = ours to send (and now marked as sent)."""
    return not hit("INSERT INTO summaries_sent (company_id, day, slot) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", cid, day, slot)


# ---------- surprise checks ----------

def add_surprise(cid: int, c: dict) -> int:
    return insert("INSERT INTO surprise_checks (company_id, staff_id, shift_day, due_at) VALUES (%s,%s,%s,%s)",
                  cid, c["staff_id"], c["shift_day"], c["due_at"])


def surprise_count(cid: int, sid: int, shift_day: str) -> int:
    return val("SELECT COUNT(*) AS n FROM surprise_checks WHERE company_id = %s AND staff_id = %s AND shift_day = %s", cid, sid, shift_day)


def surprises_due(t: int) -> list[dict]:
    return rows("SELECT * FROM surprise_checks WHERE status = 'scheduled' AND due_at <= %s ORDER BY due_at, id", t)


def surprises_expired(t: int) -> list[dict]:
    return rows("SELECT * FROM surprise_checks WHERE status = 'sent' AND expires_at < %s ORDER BY expires_at, id", t)


def surprise_by_token(token: str) -> dict | None:
    return one("SELECT * FROM surprise_checks WHERE token = %s", token)


def update_surprise(cid: int, check_id: int, patch: dict) -> None:
    run(f"UPDATE surprise_checks SET {_sets(patch)} WHERE company_id = %s AND id = %s", *patch.values(), cid, check_id)


def claim_surprise(cid: int, check_id: int, patch: dict) -> bool:
    """The send of a check still 'scheduled': True = ours to send."""
    return hit(f"UPDATE surprise_checks SET {_sets(patch)} WHERE company_id = %s AND id = %s AND status = 'scheduled'",
               *patch.values(), cid, check_id)


def close_surprise(cid: int, check_id: int, patch: dict) -> bool:
    """Only a check still waiting can be answered or closed: an answer and the deadline can't both win."""
    return hit(f"UPDATE surprise_checks SET {_sets(patch)} WHERE company_id = %s AND id = %s AND status = 'sent'",
               *patch.values(), cid, check_id)


def surprises_between(cid: int, from_day: str, to_day: str, branch_id: int | None = None) -> list[dict]:
    return rows(f"""{SURPRISE_SELECT} WHERE c.company_id = %s AND c.shift_day BETWEEN %s AND %s{_in_branch(branch_id)}
        ORDER BY c.due_at DESC, c.id DESC""", cid, from_day, to_day)


# ---------- conversation steps on WhatsApp: one open conversation per person ----------

def chat(cid: int, phone: str) -> dict | None:
    row = one("SELECT * FROM chats WHERE company_id = %s AND phone = %s", cid, phone)
    return {**row, "data": json.loads(row["data"] or "{}")} if row else None


def set_chat(cid: int, phone: str, flow: str, step: str, data: dict | None, at: int) -> None:
    run("""INSERT INTO chats (company_id, phone, flow, step, data, at) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (company_id, phone)
        DO UPDATE SET flow = excluded.flow, step = excluded.step, data = excluded.data, at = excluded.at""",
        cid, phone, flow, step, _json(data or {}), at)


def end_chat(cid: int, phone: str) -> None:
    run("DELETE FROM chats WHERE company_id = %s AND phone = %s", cid, phone)


# ---------- breaks ----------

def open_break(cid: int, sid: int, in_mark_id: int) -> dict | None:
    """The break running in THIS check-in: one left open by someone who never checked out does not carry into another day."""
    return one("""SELECT * FROM breaks WHERE company_id = %s AND staff_id = %s AND in_mark_id = %s AND end_at IS NULL
        ORDER BY start_at DESC, id DESC LIMIT 1""", cid, sid, in_mark_id)


def add_break(cid: int, b: dict) -> int:
    return insert("INSERT INTO breaks (company_id, staff_id, shift_day, in_mark_id, start_at) VALUES (%s,%s,%s,%s,%s)",
                  cid, b["staff_id"], b["shift_day"], b.get("in_mark_id"), b["start_at"])


def end_break(cid: int, break_id: int, at: int, by: str) -> bool:
    return hit("UPDATE breaks SET end_at = %s, ended_by = %s WHERE company_id = %s AND id = %s AND end_at IS NULL", at, by, cid, break_id)


def breaks_between(cid: int, from_day: str, to_day: str, staff_id: int | None = None) -> list[dict]:
    only = f" AND staff_id = {int(staff_id)}" if staff_id else ""
    return rows(f"SELECT * FROM breaks WHERE company_id = %s AND shift_day BETWEEN %s AND %s{only} ORDER BY start_at, id",
                cid, from_day, to_day)


# ---------- weekly roster: a row only where a day differs from the person's usual plan ----------

def roster_of(sid: int, cid: int, from_day: str, to_day: str) -> list[dict]:
    return for_person("roster", lambda ids, c, f, t: rows("""SELECT * FROM roster WHERE company_id = %s AND staff_id = ANY(%s)
        AND day BETWEEN %s AND %s ORDER BY day""", c, ids, f, t), sid, cid, from_day, to_day)


def roster_between(cid: int, from_day: str, to_day: str) -> list[dict]:
    return rows("SELECT * FROM roster WHERE company_id = %s AND day BETWEEN %s AND %s ORDER BY day, staff_id", cid, from_day, to_day)


def set_roster(cid: int, sid: int, day: str, value: dict | None, by: str, at: int) -> None:
    """value: None = their usual plan · {"shift_id": n} · {"off": True}"""
    if not value:
        run("DELETE FROM roster WHERE company_id = %s AND staff_id = %s AND day = %s", cid, sid, day)
        return
    off = bool(value.get("off"))
    run("""INSERT INTO roster (company_id, staff_id, day, shift_id, off, set_by, set_at) VALUES (%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (company_id, staff_id, day) DO UPDATE SET shift_id = excluded.shift_id, off = excluded.off,
            set_by = excluded.set_by, set_at = excluded.set_at""",
        cid, sid, day, None if off else value.get("shift_id"), 1 if off else 0, by, at)


def set_rosters(cid: int, cells: dict[tuple[int, str], dict | None], by: str, at: int) -> None:
    """Many cells at once, each as set_roster takes it: {(staff id, day): value}. Two queries however many cells."""
    gone = [key for key, value in cells.items() if not value]
    kept = [(sid, day, 1 if value.get("off") else 0, value.get("shift_id")) for (sid, day), value in cells.items() if value]
    if gone:
        run("""DELETE FROM roster r USING unnest(%s::int[], %s::text[]) AS t(sid, day)
            WHERE r.company_id = %s AND r.staff_id = t.sid AND r.day = t.day""", [k[0] for k in gone], [k[1] for k in gone], cid)
    if kept:
        run("""INSERT INTO roster (company_id, staff_id, day, shift_id, off, set_by, set_at)
            SELECT %s, t.sid, t.day, t.shift_id, t.off, %s, %s
            FROM unnest(%s::int[], %s::text[], %s::int[], %s::int[]) AS t(sid, day, shift_id, off)
            ON CONFLICT (company_id, staff_id, day) DO UPDATE SET shift_id = excluded.shift_id, off = excluded.off,
                set_by = excluded.set_by, set_at = excluded.set_at""",
            cid, by, at, [k[0] for k in kept], [k[1] for k in kept], [None if k[2] else k[3] for k in kept], [k[2] for k in kept])


# ---------- daily clean-up and once-a-day marks ----------

def prune_old(links_before: int, contacts_before: int) -> dict:
    """Old links, message ids seen (Meta repeats a message for days, not weeks) and long silent contacts."""
    return {
        "links": count("DELETE FROM links WHERE expires_at < %s", links_before),
        "seen": count("DELETE FROM seen_messages WHERE at < %s", int(time.time()) - 7 * 86400),
        "contacts": count("DELETE FROM contacts WHERE last_msg_at < %s", contacts_before),
    }


def prune_chats(before: int) -> int:
    """A staff file waiting for "Yes" keeps names, phones and salaries in chats.data, so it must not stay there."""
    return count("DELETE FROM chats WHERE at < %s", before)


def kv_claim(key: str, value: str) -> bool:
    """Set the value; True only if it was not already that value (e.g. a day: the first one that day)."""
    return hit("""INSERT INTO server_kv (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = excluded.value
        WHERE server_kv.value IS DISTINCT FROM excluded.value""", key, str(value))
