"""The report files, opened again with openpyxl: the same numbers as the rows, one office for a branch manager, salary refused.
The recorded calls of the old app (golden.py) cover the rest."""
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from app.staff_attendance import access, clock, db, excel, links, pg, wa
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")
FIRST, TODAY = "2027-03-01", "2027-03-10"


def seed(cid, office, n, team="Sales"):
    """One person who came on Monday 8 March, with a leave and a request."""
    db.add_staff(cid, {"phone": f"9198000{n:05}", "name": f"Person {n:03}", "branch_id": office, "joined_on": "2027-01-01", "team": team})
    s = db.staff_by_phone(cid, f"9198000{n:05}")
    db.set_staff(cid, s["id"], {"monthly_salary": 31000})
    at = clock.unix_at("2027-03-08", "09:30")
    came = db.add_mark(cid, {"staff_id": s["id"], "kind": "in", "shift_day": "2027-03-08", "at": at, "status": "Present", "lat": 11.5, "lng": 77.0,
                             "distance_m": 0, "wifi_ok": 0, "flags": "Not on office WiFi", "review": "needs_review", "selfie_file": "a.jpg"})
    db.add_mark(cid, {"staff_id": s["id"], "kind": "out", "shift_day": "2027-03-08", "at": at + 10 * 3600, "in_mark_id": came, "status": "Present"})
    db.update_mark(cid, came, {"closed": 1})
    db.add_leave(cid, {"staff_id": s["id"], "from_day": "2027-03-04", "to_day": "2027-03-05", "status": "approved", "requested_at": at,
                       "reason": "=1+1", "source": "admin"})
    db.add_request(cid, {"staff_id": s["id"], "kind": "permission", "day": "2027-03-09", "from_time": "15:00", "to_time": "16:00", "requested_at": at})


@pytest.fixture
def co(monkeypatch):
    pgtest.start()
    pgtest.empty()
    out = []
    monkeypatch.setattr(clock, "now", lambda: clock.unix_at(TODAY, "20:00"))
    monkeypatch.setattr(links, "BASE", "https://anril.test")
    monkeypatch.setattr(wa, "_deliver", lambda _company, payload: out.append(payload) or True)
    monkeypatch.setattr(wa, "upload", lambda _company, data, _mime, name: out.append(data) or "media-1")
    cid = db.add_company("tenant-a", "Asha Traders", "PN_A")
    north, south = (db.add_branch(cid, {"name": n, "lat": 11.0, "lng": 77.0}) for n in ("North", "South"))
    seed(cid, north, 1)
    seed(cid, south, 2, "Stores")
    users = {"owner": {"role": "owner", "phone": "919800000090"}, "manager": {"role": "branch_manager", "branch_id": north, "phone": "919800000091"}}
    ids = {k: db.add_user(cid, {"name": k.title(), **u}) for k, u in users.items()}

    def ctx(who="owner", view=None):
        return access.Ctx(db.user_by_id(ids[who]), db.company_by_id(cid), view)
    return SimpleNamespace(id=cid, north=north, south=south, ctx=ctx, out=out)


def opened(data: bytes) -> SimpleNamespace:
    ws = load_workbook(BytesIO(data)).worksheets[0]
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    return SimpleNamespace(ws=ws, title=rows[0][0], sub=rows[1][0], head=rows[3], rows=rows[4:],
                           col=lambda h: [r[rows[3].index(h)] for r in rows[4:]])


def make(co, kind, who="owner", team="", view=None):
    return opened(excel.excel(co.ctx(who, view), kind, FIRST, TODAY, team))


def test_the_monthly_file_holds_the_numbers_of_the_report(co):
    f = make(co, "monthly")
    sub, head, rows = excel.monthly_rows(co.ctx(), FIRST, TODAY)
    assert (f.title, f.sub, f.head) == ("Asha Traders · Attendance summary", sub, head) and f.rows == rows
    person = dict(zip(head, rows[0]))
    assert (person["Name"], person["Present days"], person["Leave days"], person["Total hours"], person["Team"]) == ("Person 001", 1, 2, 10, "Sales")
    assert f.ws.freeze_panes == "A5" and f.ws["A1"].font.b and f.ws["C4"].font.b and not f.ws["C5"].font.b


def test_the_daily_file_has_one_line_per_person_and_day(co):
    f = make(co, "daily")
    assert len(f.rows) == 20
    day = dict(zip(f.head, next(r for r in f.rows if r[:2] == ["2027-03-08", "Person 001"])))
    assert (day["Status"], day["First in"], day["Last out"], day["Hours"], day["Waiting for review"]) == ("Present", "09:30 AM", "07:30 PM", 10, "Yes")


def test_the_lists(co):
    marks = make(co, "marks")
    assert sorted(marks.col("In/Out")) == ["In", "In", "Out", "Out"]
    came = dict(zip(marks.head, marks.rows[marks.col("In/Out").index("In")]))
    assert (came["Distance (m)"], came["Office WiFi"], came["Latitude"]) == (0, "No", 11.5)
    assert came["Selfie link"].startswith("https://anril.test/dashboard/staff-attendance/selfie/")
    leave = make(co, "leave")
    assert leave.col("Days") == [2, 2] and leave.col("Source") == ["Admin panel"] * 2
    assert leave.col("Reason") == ["=1+1"] * 2 and leave.ws["H5"].data_type == "s"  # text, never run as a formula
    asked = make(co, "requests")
    assert (asked.col("Kind"), asked.col("From"), asked.col("Asked on")) == (["Permission"] * 2, ["15:00"] * 2, ["2027-03-08"] * 2)


def test_overtime_switched_off_leaves_every_file(co):
    assert [h for h in make(co, "monthly").head if h.startswith("Overtime")]
    db.save_settings(co.id, {"overtime_on": 0})
    for kind in ("monthly", "daily"):
        f = make(co, kind)
        assert not [h for h in f.head if h.startswith("Overtime")] and f.col("Team")[0] == "Sales"


@pytest.mark.parametrize("kind", ["monthly", "daily", "marks", "leave", "requests"])
def test_a_branch_managers_file_has_their_own_office_only(co, kind):
    mine = make(co, kind, "manager")
    assert set(mine.col("Name")) == {"Person 001"} and mine.title.startswith("Asha Traders · North · ")
    assert set(make(co, kind).col("Name")) == {"Person 001", "Person 002"}
    assert set(make(co, kind, view=co.south).col("Name")) == set(make(co, kind, team="Stores").col("Name")) == {"Person 002"}


def test_salary_and_the_change_log_are_refused_to_a_branch_manager(co):
    for kind in ("salary", "log"):
        assert excel.excel(co.ctx("manager"), kind, FIRST, TODAY) is None and excel.excel(co.ctx(), kind, FIRST, TODAY)
    assert excel.send_salary(co.ctx("manager"), {})["error"] == "Only the owner or HR can do this."
    db.save_settings(co.id, {"salary_on": 0})
    assert excel.excel(co.ctx(), "salary", FIRST, TODAY) is None and "error" in excel.send_salary(co.ctx(), {}) and not co.out


def test_the_salary_file_of_one_team(co):
    f = make(co, "salary", team="Sales")
    assert f.title.startswith("Asha Traders · ") and f.title.endswith(" · Team Sales")
    assert (f.col("Name"), f.col("Monthly salary")) == (["Person 001"], [31000])
    assert f.ws.cell(5, f.head.index("Monthly salary") + 1).number_format != "General"


def test_the_salary_file_to_my_own_whatsapp(co):
    assert "Send Hi" in excel.send_salary(co.ctx(), {"month": "2027-03"})["error"] and not co.out
    db.touch_contact(co.id, "919800000090", clock.now())
    r = excel.send_salary(co.ctx(), {"month": "2027-09", "team": "Stores & co"})  # a month to come = this month
    assert r == {"month": "2027-03", "team": "Stores & co", "msg": "Sent to your WhatsApp (+919800000090): Salary-Mar-2027-Stores_co.xlsx"}
    assert co.out[1]["document"]["caption"] == "Salary report · Mar 2027 (so far) · Team Stores & co"
    assert db.changes(co.id)[0]["what"] == "Salary report sent on WhatsApp"


def test_more_people_are_not_more_questions_to_the_database(co, monkeypatch):
    asked, run = [], pg._run
    monkeypatch.setattr(pg, "_run", lambda *args, **kw: asked.append(1) or run(*args, **kw))

    def questions():
        counts = {}
        for kind in (*excel.EXCEL_TYPES, "salary"):
            ctx = co.ctx()
            asked.clear()
            excel.excel(ctx, kind, FIRST, TODAY)
            counts[kind] = len(asked)
        return counts
    few = questions()
    for n in range(3, 23):
        seed(co.id, co.north, n)
    assert min(few.values()) > 0 and questions() == few
