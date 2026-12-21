"""Salary for one month, worked out from the attendance days. Owner and HR only.
  Daily rate = monthly salary ÷ days in the month
  Paid days  = present days + paid leave + holidays + weekly offs      (half day = 0.5)
  Not paid   = absent days + unpaid leave (a loss-of-pay type, or leave taken beyond the balance)
  Overtime   = hours worked beyond the shift × (daily rate ÷ shift hours). Worked = net of breaks; shift hours = the
               shift minus its unpaid break; a day's extra counts only from the company's minimum (days.overtime_of).
  Extra pay  = daily rate × (weekly offs worked × company.offday_pay_x + holidays worked × company.holiday_pay_x)
               (0 to 3, default 1; a day worked less than half its shift counts as half)
  Salary     = daily rate × paid days + overtime + extra pay
Only the days a person worked here count (joined / last working day); a leaver gets a line up to their last day.
Flexible shift: less than half the hours needed = half day (0.5 present + 0.5 absent); overtime = beyond the hours needed."""
from app.staff_attendance import clock, days, db, leave

_COUNTED = ("present", "paid_leave", "unpaid_leave", "holidays", "weekly_offs", "absent", "overtime_sec", "off_worked", "hol_worked")


def month_salary(company: dict, month: str, branch_id: int | None = None, staff_id: int | None = None) -> dict:
    dim = clock.days_in_month(month)
    from_day, to_day = f"{month}-01", f"{month}-{dim}"
    today = clock.today()
    rows = days.build_days(company, from_day, to_day, branch_id, staff_id)
    away = {r["staff"]["id"]: r["staff"] for r in rows if r["leave"]}
    with db.scope(), db.crew(away):
        unpaid = {sid: leave.lop_days(company, s, month[:4]) for sid, s in away.items()}  # day → days of loss of pay
    by = {}
    for r in rows:
        s = r["staff"]
        a = by.setdefault(s["id"], {"staff": s, "shift_sec": r["shift_sec"], **dict.fromkeys(_COUNTED, 0)})
        _count(a, r, unpaid.get(s["id"], {}).get(r["day"], 0), today)
    return {"month": month, "from": from_day, "to": to_day, "days_in_month": dim, "counted_to": min(to_day, today),
            "rows": [_pay(company, a, dim) for a in by.values()]}


def _count(a: dict, r: dict, lop: float, today: str) -> None:
    """Add one day to a person's month."""
    lv, came = r["leave"], r["first_in"]

    def on_leave(n):
        a["unpaid_leave"] += min(n, lop)
        a["paid_leave"] += n - min(n, lop)

    a["overtime_sec"] += r["overtime_sec"]
    if r["holiday"] or r["weekly_off"]:  # paid anyway; working it earns extra pay (less than half the shift = half)
        a["holidays" if r["holiday"] else "weekly_offs"] += 1
        if came:
            a["hol_worked" if r["holiday"] else "off_worked"] += 1 if r["worked_sec"] >= r["shift_sec"] / 2 else 0.5
    elif came and lv and lv["half_day"]:
        a["present"] += 0.5
        on_leave(0.5)
    elif came and r["short_hours"] and r["worked_sec"] < r["need_sec"] / 2:  # flexible: under half the hours
        a["present"] += 0.5
        a["absent"] += 0.5
    elif came:
        a["present"] += 1
    elif lv:  # on leave and did not come
        on_leave(0.5 if lv["half_day"] else 1)
        if lv["half_day"] and r["day"] < today:
            a["absent"] += 0.5  # the other half of the day
    elif r["status"] == "Absent":  # "Not yet" (shift later today) is not counted
        a["absent"] += 1


def _pay(company: dict, a: dict, dim: int) -> dict:
    salary = a["staff"]["monthly_salary"]
    paid_days = a["present"] + a["paid_leave"] + a["holidays"] + a["weekly_offs"]
    shift_hours, overtime_hours = a["shift_sec"] / 3600, a["overtime_sec"] / 3600
    out = {**a, "paid_days": paid_days, "not_paid": a["absent"] + a["unpaid_leave"], "shift_hours": shift_hours,
           "overtime_hours": overtime_hours, "salary": salary, "daily_rate": None, "overtime_pay": None, "extra_pay": None, "total": None}
    if salary is not None:
        rate = out["daily_rate"] = salary / dim
        out["overtime_pay"] = overtime_hours * (rate / shift_hours)
        out["extra_pay"] = rate * (a["off_worked"] * company["offday_pay_x"] + a["hol_worked"] * company["holiday_pay_x"])
        out["total"] = rate * paid_days + out["overtime_pay"] + out["extra_pay"]
    return out


_MONEY = {"Monthly salary", "Daily rate", "Overtime pay", "Extra pay (off day / holiday work)", "Salary"}
_HEAD = ["Name", "WhatsApp", "Office", "Joined", "Last working day", "Monthly salary", "Days in month", "Daily rate", "Present days", "Paid leave",
         "Holidays", "Weekly offs", "Paid days", "Absent days", "Unpaid leave", "Not paid days", "Shift hours", "Overtime hours", "Overtime pay",
         "Weekly offs worked", "Holidays worked", "Extra pay (off day / holiday work)", "Salary", "Team"]


def _round2(x: float | None) -> float | str:
    return "" if x is None else clock.half_up(x * 100) / 100


def salary_sheet(company: dict, month: str, show_phone, branch_id: int | None = None, staff_ids: set | None = None) -> dict:
    """The salary file: a title, the formula, then one row per person. `money` marks the columns with the ₹ format.
    show_phone(phone) → how a number is written; branch_id: one office; staff_ids: only these people (one team), None = everyone."""
    m = month_salary(company, month, branch_id)
    ot = company["overtime_on"] != 0  # switched off: no overtime columns (and none paid: days.overtime_of gives 0)
    keep = [i for i, h in enumerate(_HEAD) if ot or not h.startswith("Overtime")]
    rows = []
    for r in m["rows"]:
        s = r["staff"]
        if staff_ids is not None and s["id"] not in staff_ids:
            continue
        office = "Field staff" if s["field_staff"] else s["branch_name"] or ""
        row = [s["name"], show_phone(s["phone"]), office, s["joined_on"] or "", s["left_on"] or "", _round2(r["salary"]),
               m["days_in_month"], _round2(r["daily_rate"]), r["present"], r["paid_leave"], r["holidays"], r["weekly_offs"], r["paid_days"],
               r["absent"], r["unpaid_leave"], r["not_paid"], _round2(r["shift_hours"]), _round2(r["overtime_hours"]), _round2(r["overtime_pay"]),
               r["off_worked"], r["hol_worked"], _round2(r["extra_pay"]), _round2(r["total"]), s["team"] or ""]
        rows.append([row[i] for i in keep])
    head = [_HEAD[i] for i in keep]
    counted = f" · attendance counted up to {m['counted_to']}" if m["counted_to"] < m["to"] else ""
    least = f", from {company['overtime_min_min']} min a day" if company["overtime_min_min"] else ""
    overtime = f"Overtime = hours beyond shift (net of breaks{least}) × (daily rate ÷ shift hours)" if ot else "No overtime (switched off)"
    return {
        "title": f"Salary for {month} ({m['days_in_month']} days){counted}",
        "note": "Daily rate = monthly salary ÷ days in month · Paid days = present + paid leave + holidays + weekly offs (half day = 0.5)"
                f" · Unpaid leave = a loss-of-pay type or leave beyond the yearly balance · {overtime}"
                f" · Extra pay = daily rate × (weekly offs worked × {clock.num(company['offday_pay_x'])}"
                f" + holidays worked × {clock.num(company['holiday_pay_x'])})"
                f" · Salary = daily rate × paid days{' + overtime' if ot else ''} + extra pay",
        "head": head, "rows": rows, "money": [h in _MONEY for h in head],
    }
