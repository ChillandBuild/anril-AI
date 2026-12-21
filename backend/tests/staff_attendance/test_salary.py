"""The salary file on a real, empty Postgres: ₹28,000 a month in Feb 2027 (28 days, Sundays off) = ₹1,000 a day, a 9 hour
shift 09:30–18:30. Each test changes one thing in a month worked in full."""
from types import SimpleNamespace

import pytest

from app.staff_attendance import clock, days, db, salary
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")

MONTH = "2027-02"
SUNDAYS = {7, 14, 21, 28}


class Company:
    def __init__(self):
        self.id = db.add_company("tenant-a", "Asha Traders", "PN_A")

    row = property(lambda self: db.company_by_id(self.id))

    def add(self, name="Asha", pay=28000, joined="2026-06-01", **more) -> int:
        phone = f"9198000{sum(map(ord, name)):05}"
        db.add_staff(self.id, {"phone": phone, "name": name, "joined_on": joined, **more})
        sid = db.staff_by_phone(self.id, phone)["id"]
        db.set_staff(self.id, sid, {"monthly_salary": pay})
        return sid

    def work(self, sid, day: int, start="09:30", end="18:30") -> None:
        shift_day = f"{MONTH}-{day:02}"
        mark = {"staff_id": sid, "shift_day": shift_day, "status": "Present"}
        came = db.add_mark(self.id, {**mark, "kind": "in", "at": clock.unix_at(shift_day, start)})
        db.add_mark(self.id, {**mark, "kind": "out", "at": clock.unix_at(shift_day, end), "in_mark_id": came})
        db.update_mark(self.id, came, {"closed": 1})

    def work_all(self, sid, but=(), first=1, last=28) -> None:
        for day in range(first, last + 1):
            if day not in SUNDAYS and day not in but:
                self.work(sid, day)

    def leave(self, sid, first: int, last=None, kind="Casual leave", **more) -> None:
        db.add_leave(self.id, {"staff_id": sid, "from_day": f"{MONTH}-{first:02}", "to_day": f"{MONTH}-{last or first:02}", "type": kind,
                               "status": "approved", "source": "admin", "requested_at": 1, **more})

    def sheet(self, **more) -> dict:
        return salary.salary_sheet(self.row, MONTH, lambda phone: f"+{phone}", **more)

    def line(self, name="Asha") -> dict:
        """One person's row of the file, {column: value}."""
        sheet = self.sheet()
        return next(dict(zip(sheet["head"], row)) for row in sheet["rows"] if row[0] == name)


@pytest.fixture
def co(monkeypatch):
    pgtest.start()
    pgtest.empty()
    monkeypatch.setattr(clock, "now", lambda: clock.unix_at("2027-03-02", "10:00"))
    return Company()


def counted(line: dict) -> dict:
    """The day columns that are not zero, and the salary."""
    names = {"Present days": "present", "Paid leave": "paid_leave", "Holidays": "holidays", "Weekly offs": "offs", "Absent days": "absent",
             "Unpaid leave": "unpaid", "Paid days": "paid", "Not paid days": "not_paid", "Weekly offs worked": "off_worked",
             "Holidays worked": "holiday_worked", "Extra pay (off day / holiday work)": "extra", "Salary": "salary"}
    return {short: line[column] for column, short in names.items() if line[column]}


def test_a_full_month_and_an_absent_day(co):
    co.work_all(co.add())
    co.work_all(co.add("Bala"), but={10})
    assert counted(co.line()) == {"present": 24, "offs": 4, "paid": 28, "salary": 28000}
    assert counted(co.line("Bala")) == {"present": 23, "offs": 4, "paid": 27, "absent": 1, "not_paid": 1, "salary": 27000}
    assert (co.line()["Daily rate"], co.line()["Days in month"], co.line()["Shift hours"]) == (1000, 28, 9)


def test_unpaid_leave_is_a_loss_of_pay_type_or_leave_beyond_the_balance(co):
    db.save_leave_type(co.id, {**db.leave_type(co.id, "Casual leave"), "per_year": 1, "carry_max": 0})
    a, b = co.add(joined="2027-01-01"), co.add("Bala", joined="2027-01-01")
    co.work_all(a, but={2, 3})
    co.leave(a, 2, 3, "Loss of pay")
    co.work_all(b, but={5, 6, 8})
    co.leave(b, 5, 8)  # Fri, Sat, (Sunday), Mon: 3 days of leave, 1 in the balance
    assert counted(co.line()) == {"present": 22, "offs": 4, "unpaid": 2, "paid": 26, "not_paid": 2, "salary": 26000}
    assert counted(co.line("Bala")) == {"present": 21, "paid_leave": 1, "offs": 4, "unpaid": 2, "paid": 26, "not_paid": 2, "salary": 26000}


def test_half_day_leave(co):
    came, away, unpaid = co.add(), co.add("Bala"), co.add("Chitra")
    for sid in (came, away, unpaid):
        co.work_all(sid, but={10})
        co.leave(sid, 10, kind="Loss of pay" if sid == unpaid else "Casual leave", half_day=1, half="first")
    co.work(came, 10, "14:00")
    co.work(unpaid, 10, "14:00")
    assert counted(co.line()) == {"present": 23.5, "paid_leave": 0.5, "offs": 4, "paid": 28, "salary": 28000}
    # did not come for the other half either
    assert counted(co.line("Bala")) == {"present": 23, "paid_leave": 0.5, "offs": 4, "absent": 0.5, "paid": 27.5, "not_paid": 0.5, "salary": 27500}
    assert counted(co.line("Chitra")) == {"present": 23.5, "offs": 4, "unpaid": 0.5, "paid": 27.5, "not_paid": 0.5, "salary": 27500}


@pytest.mark.parametrize("times, end, worked, extra", [(2, "18:30", 1, 2000), (1, "18:30", 1, 1000), (0, "18:30", 1, 0), (2, "13:00", 0.5, 1000)])
def test_a_weekly_off_worked_pays_the_company_s_times(co, times, end, worked, extra):
    db.save_settings(co.id, {"offday_pay_x": times, "holiday_pay_x": 3})
    sid = co.add()
    co.work_all(sid)
    co.work(sid, 14, end=end)  # less than half the shift = half
    line = co.line()
    assert (line["Weekly offs worked"], line["Extra pay (off day / holiday work)"], line["Salary"]) == (worked, extra, 28000 + extra)
    assert (line["Weekly offs"], line["Present days"], line["Overtime hours"]) == (4, 24, 0)


def test_a_holiday_is_paid_and_worked_pays_the_company_s_times(co):
    db.save_settings(co.id, {"offday_pay_x": 0, "holiday_pay_x": 1.5})
    db.add_holiday(co.id, f"{MONTH}-10", "Pongal")
    db.add_holiday(co.id, f"{MONTH}-14", "On a Sunday")  # counts as a holiday, not as a weekly off too
    co.work_all(co.add(), but={10})
    worked = co.add("Bala")
    co.work_all(worked)
    assert counted(co.line()) == {"present": 23, "holidays": 2, "offs": 3, "paid": 28, "salary": 28000}
    assert counted(co.line("Bala")) == {"present": 23, "holidays": 2, "offs": 3, "paid": 28, "holiday_worked": 1, "extra": 1500, "salary": 29500}
    assert "weekly offs worked × 0 + holidays worked × 1.5)" in co.sheet()["note"]


def test_only_the_days_worked_here_count(co):
    joined, left, before = co.add(joined=f"{MONTH}-15"), co.add("Bala"), co.add("Chitra")
    co.work_all(joined, first=15)
    co.work_all(left, last=10)
    db.set_staff_left(co.id, left, f"{MONTH}-10", clock.today())
    db.set_staff_left(co.id, before, "2027-01-31", clock.today())  # left before the month: no line
    assert counted(co.line()) == {"present": 12, "offs": 2, "paid": 14, "salary": 14000}
    assert counted(co.line("Bala")) == {"present": 9, "offs": 1, "paid": 10, "salary": 10000}
    assert (co.line()["Joined"], co.line("Bala")["Last working day"]) == (f"{MONTH}-15", f"{MONTH}-10")
    assert [row[0] for row in co.sheet()["rows"]] == ["Bala", "Asha"]  # in the order of their first day in the month, then by name


def test_overtime(co):
    sid = co.add()
    co.work_all(sid, but={3, 4})
    co.work(sid, 3, end="20:30")  # 2 hours more
    co.work(sid, 4, end="18:50")  # 20 minutes more
    line = co.line()
    assert (line["Overtime hours"], line["Overtime pay"], line["Salary"]) == (2.33, 259.26, 28259.26)
    db.save_settings(co.id, {"overtime_min_min": 30})  # 20 minutes no longer count
    line = co.line()
    assert (line["Overtime hours"], line["Overtime pay"], line["Salary"]) == (2, 222.22, 28222.22)
    assert "net of breaks, from 30 min a day)" in co.sheet()["note"]
    db.save_settings(co.id, {"overtime_on": 0})
    sheet = co.sheet()
    assert not [h for h in sheet["head"] if h.startswith("Overtime")] and "No overtime (switched off)" in sheet["note"]
    assert len(sheet["head"]) == len(sheet["rows"][0]) == len(sheet["money"]) and co.line()["Salary"] == 28000


def test_an_unpaid_break_is_not_work_time(co):
    shift = db.shift(co.id, co.row["default_shift_id"])
    db.save_shift(co.id, {**shift, "break_mode": "fixed", "break_min": 60})
    sid = co.add()
    co.work_all(sid, but={3})
    co.work(sid, 3, end="19:30")
    line = co.line()
    assert (line["Shift hours"], line["Overtime hours"], line["Overtime pay"]) == (8, 1, 125)


def test_permission_time_is_paid_and_not_overtime(co):
    sid = co.add()
    co.work_all(sid, but={3})
    co.work(sid, 3, "11:30")
    db.add_request(co.id, {"staff_id": sid, "kind": "permission", "day": f"{MONTH}-03", "from_time": "09:30", "to_time": "11:30",
                           "status": "approved", "requested_at": 1})
    row = days.build_days(co.row, f"{MONTH}-03", f"{MONTH}-03")[0]
    assert (row["status"], row["late_min"], row["worked_sec"], row["overtime_sec"]) == ("Present", 0, 7 * 3600, 0)
    assert counted(co.line()) == {"present": 24, "offs": 4, "paid": 28, "salary": 28000}


def test_flexible_shift_under_half_the_hours_is_half_a_day(co):
    flexible = db.save_shift(co.id, {"name": "Flexi", "kind": "flexible", "hours_needed": 8})
    sid = co.add(shift_id=flexible)
    co.work_all(sid, but={3, 4})
    co.work(sid, 3, "10:00", "13:59")  # under 4 of 8 hours
    co.work(sid, 4, "10:00", "14:00")
    assert counted(co.line()) | {"salary": 0} == {"present": 23.5, "offs": 4, "absent": 0.5, "paid": 27.5, "not_paid": 0.5, "salary": 0}


def test_no_salary_set_leaves_the_money_empty(co):
    co.work_all(co.add(pay=None))
    sheet = co.sheet()
    row = sheet["rows"][0]
    assert [v for v, is_money in zip(row, sheet["money"]) if is_money] == [""] * 5
    assert (co.line()["Present days"], co.line()["Paid days"]) == (24, 28)


def test_which_people_and_how_the_file_is_headed(co, monkeypatch):
    office = db.add_branch(co.id, {"name": "Salem", "lat": 11.0, "lng": 77.0})
    a, b = co.add(branch_id=office, team="Sales"), co.add("Bala", field_staff=1)
    other = db.add_company("tenant-b", "Other Co", "PN_B")
    db.add_staff(other, {"phone": "919999999999", "name": "Zoya", "joined_on": "2026-01-01"})
    names = lambda **more: [row[0] for row in co.sheet(**more)["rows"]]  # noqa: E731
    assert (names(), names(branch_id=office), names(staff_ids={b}), names(staff_ids=set())) == (["Asha", "Bala"], ["Asha"], ["Bala"], [])
    assert (co.line()["Office"], co.line()["Team"], co.line("Bala")["Office"]) == ("Salem", "Sales", "Field staff")
    assert co.line()["WhatsApp"] == f"+{db.staff_by_id(co.id, a)['phone']}"
    assert co.sheet()["title"] == "Salary for 2027-02 (28 days)"
    monkeypatch.setattr(clock, "now", lambda: clock.unix_at(f"{MONTH}-10", "08:00"))  # before today's shift: not counted yet
    assert co.sheet()["title"] == "Salary for 2027-02 (28 days) · attendance counted up to 2027-02-10"
    assert (co.line()["Absent days"], co.line()["Weekly offs"]) == (8, 1)
