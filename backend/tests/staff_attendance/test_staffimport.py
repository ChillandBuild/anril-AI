"""Adding staff from a file or one typed line, and the welcome they get. (The recorded calls of golden.py cover the rest.)"""
from types import SimpleNamespace

import pytest

from app.staff_attendance import access, clock, db, sheets, staffimport, wa, welcome
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer (ATTENDANCE_TEST_DATABASE_URL)")
NOW = clock.unix_at("2026-12-07", "10:00")
RAVI, MEENA = "919876543210", "919876543211"


@pytest.fixture
def co(monkeypatch):
    pgtest.empty()
    out = []
    monkeypatch.setattr(clock, "now", lambda: NOW)
    monkeypatch.setattr(wa, "_deliver", lambda _company, message: out.append(message) or True)
    cid = db.add_company("tenant-1", "Ten Co", "PN_1")
    office = db.add_branch(cid, {"name": "Chennai", "lat": 13.0, "lng": 80.2, "radius_m": 150})
    other = db.add_branch(cid, {"name": "Erode office", "lat": 11.3, "lng": 77.7, "radius_m": 150})
    company = db.company_by_id(cid)

    def ctx(role="owner", branch_id=None):
        return access.Ctx({"id": 1, "name": "Kumar", "role": role, "branch_id": branch_id}, company)
    return SimpleNamespace(id=cid, company=company, office=office, other=other, out=out, ctx=ctx, staff=lambda phone: db.staff_by_phone_any(cid, phone))


HEAD = ["Name", "Phone", "Branch", "Team", "Shift", "Joined", "Salary", "Weekly off"]


def one(co, *cells, ctx=None) -> dict:
    return staffimport.check(ctx or co.ctx(), [HEAD, list(cells)])["people"][0]


# ---------- the file ----------

def test_the_template_opens_again_and_imports_cleanly(co):
    read = staffimport.read_file(staffimport.template(co.company), "staff-import-template.xlsx")
    assert read["rows"][0] == HEAD and [len(r) for r in read["rows"]] == [8, 8, 8]
    ravi, meena = staffimport.check(co.ctx(), read["rows"])["people"]
    assert ravi["errors"] == meena["errors"] == [] and (ravi["phone"], meena["phone"]) == (RAVI, MEENA)
    assert ravi["f"] == {"name": "Ravi Kumar", "phone": RAVI, "level": "staff", "field_staff": "0", "team": "Sales", "branch_id": str(co.office),
                         "shift_start": "09:30", "shift_end": "18:30", "joined_on": "2026-12-01", "monthly_salary": "18000", "weekly_off": "Sun"}
    assert (meena["shift"], meena["off"], meena["salary"], meena["office"]) == ("General (09:30–18:30)", "Sunday + Saturday", None, "Chennai")


def test_a_file_without_the_headings_or_with_too_many_people(co):
    assert staffimport.check(co.ctx(), [["foo", "bar"], ["1", "2"]])["error"].startswith("The first row must have the column names: Name and Phone")
    assert staffimport.check(co.ctx(), [])["people"] == []
    many = [["Name", "Mobile"], *([f"P{i}", 9000000000 + i] for i in range(1001))]
    assert staffimport.check(co.ctx(), many)["error"] == "The file has 1001 people. Please send at most 1000 at a time."
    assert len(staffimport.check(co.ctx(), many[:-1])["people"]) == 1000


def test_headings_may_come_later_and_line_numbers_match_the_file(co):
    rows = [["Our staff"], [], ["Employee Name ", "WhatsApp No.", "Dept"], ["", ""], ["Asha", 9876543210.0, " Sales  North "], ["", "12"]]
    asha, nobody = staffimport.check(co.ctx(), rows)["people"]
    assert (asha["line"], asha["phone"], asha["team"], asha["errors"]) == (5, RAVI, "Sales North", [])
    assert (nobody["line"], nobody["errors"]) == (6, ["Name is empty", 'Phone "12" looks wrong (10 digits, or with country code)'])


def test_every_problem_of_a_line_is_named(co):
    p = one(co, "Asha", "", "Madurai", "", "Late night", "31/2/2026", "lots", "Funday")
    assert p["errors"] == [
        "Phone is empty", 'No office called "Madurai" (offices: Chennai, Erode office)', 'No shift called "Late night" (shifts: General)',
        'Joined date "31/2/2026" not understood (use e.g. 2026-11-01 or 1/11/2026)', 'Salary "lots" is not a number',
        'Weekly off "Funday" not understood (use e.g. Sun or Sat, Sun or Sunday + 2nd Saturday)']
    p = one(co, "Asha", RAVI, "FIELD", "", "10 am - 7 pm", 46357, "₹ 15,000.50", "2nd Saturday")
    assert p["errors"] == [] and p["office"] == "Field staff" and p["shift"] == "10:00–19:00 (a new shift)"
    assert (p["joined"], p["salary"], p["f"]["weekly_off"]) == ("2026-12-01", 15001, "Sat2")


def test_who_is_already_here(co):
    db.add_staff(co.id, {"phone": RAVI, "name": "Ravi", "branch_id": co.office})
    db.add_staff(co.id, {"phone": MEENA, "name": "Meena", "branch_id": co.other})
    db.set_staff_active(co.id, co.staff(MEENA)["id"], False)
    people = staffimport.check(co.ctx(), [HEAD, ["R", RAVI], ["M", MEENA], ["M2", MEENA]])["people"]
    assert [(p["errors"], p["again"]) for p in people] == [(["Already on staff as Ravi"], False), ([], True), (["Same phone as line 3"], True)]


def test_a_branch_manager_stays_in_his_own_office_and_never_sees_salary(co):
    mine = co.ctx("branch_manager", co.office)
    db.add_staff(co.id, {"phone": MEENA, "name": "Meena", "branch_id": co.other})
    assert one(co, "Asha", RAVI, "Erode", ctx=mine)["errors"] == ["You can only add staff to your own office"]
    assert one(co, "Asha", MEENA, ctx=mine)["errors"] == ["This number belongs to someone at another office (ask the owner or HR)"]
    p = one(co, "Asha", RAVI, "", "", "", "", 50000, ctx=mine)
    assert p["errors"] == [] and p["office"] == "Chennai" and p["salary"] is None and "monthly_salary" not in p["f"]


def test_another_company_is_never_seen(co):
    other = db.add_company("tenant-2", "Other Co", "PN_2")
    db.add_branch(other, {"name": "Salem", "lat": 11.6, "lng": 78.1, "radius_m": 150})
    db.add_staff(other, {"phone": RAVI, "name": "Someone else"})
    p = one(co, "Ravi", RAVI, "Salem")
    assert p["errors"] == ['No office called "Salem" (offices: Chennai, Erode office)'] and p["again"] is False


def test_a_typed_line(co):
    db.save_shift(co.id, {"name": "Night", "kind": "fixed", "start_time": "22:00", "end_time": "06:00"})
    p = staffimport.parse_line(co.ctx(), "add staff: Arun Kumar +91 98765 43212 night field, joined 5 Jan")["person"]
    assert p["name"] == "Arun Kumar" and p["phone"] == "919876543212"
    p = staffimport.parse_line(co.ctx(), "Ravi 9876543210 sales chennai branch night from 5 Jan")["person"]
    assert (p["name"], p["team"], p["office"], p["shift"], p["joined"], p["errors"]) == ("Ravi", "sales", "Chennai", "Night (22:00–06:00 🌙)", "2027-01-05", [])
    p = staffimport.parse_line(co.ctx(), "Meena, 98765 43211, Salem office, Night Shift Team")["person"]
    assert p["errors"][0].startswith('No office called "Salem office"') and p["team"] == "Shift Team" and p["shift"].startswith("Night")
    p = staffimport.parse_line(co.ctx(), "Meena, 98765 43211, night team")["person"]  # the first piece only as a whole
    assert p["team"] == "night team" and p["shift"] == ""
    assert "could not find a WhatsApp number" in staffimport.parse_line(co.ctx(), "Ravi 12345")["error"]
    assert staffimport.parse_line(co.ctx(), "9876543210")["error"].startswith("Please put the name first")


def test_a_name_that_looks_like_a_formula_stays_text(co):
    db.add_staff(co.id, {"phone": RAVI, "name": "=1+1", "branch_id": co.office})
    from app.staff_attendance import roster
    rows = sheets.read(roster.template(co.ctx(), "2026-12-07"))
    assert rows[3][:2] == ["=1+1", RAVI]


def test_saving_adds_only_the_people_without_problems(co):
    ctx = co.ctx()
    people = staffimport.check(ctx, [HEAD, ["Ravi", RAVI, "Erode", "Sales", "10-7"], ["Meena", MEENA], ["Bad", "12"]])["people"]
    assert staffimport.save(ctx, people, "staff.xlsx") == {"added": 2, "failed": []}
    ravi = co.staff(RAVI)
    assert (ravi["branch_id"], ravi["team"], ravi["welcome"], db.shift(co.id, ravi["shift_id"])["start_time"]) == (co.other, "Sales", "sent", "10:00")
    assert [m["to"] for m in co.out] == [RAVI, MEENA]  # one welcome each
    log = db.changes(co.id)[0]
    assert (log["what"], log["target"], log["new_value"]) == ("Staff imported (2)", "staff.xlsx", "2 added")
    again = staffimport.check(ctx, [HEAD, ["Ravi", RAVI]])["people"]
    assert staffimport.save(ctx, again) == {"added": 0, "failed": []} and len(co.out) == 2


# ---------- the welcome ----------

def new_person(co, **patch) -> dict:
    db.add_staff(co.id, {"phone": RAVI, "name": "Ravi", "branch_id": co.office})
    if patch:
        db.set_staff(co.id, co.staff(RAVI)["id"], patch)
    return co.staff(RAVI)


def test_the_welcome_is_a_template_until_they_write(co):
    assert welcome.send(co.company, new_person(co), "Kumar (Owner)") == "sent"
    assert co.out[0]["template"]["name"] == "staff_welcome" and co.staff(RAVI)["welcome"] == "sent"
    assert welcome.send(co.company, new_person(co, last_msg_at=NOW - 3600), "Kumar (Owner)") == "sent"
    assert co.out[1]["type"] == "interactive"
    assert [(c["what"], c["target"], c["new_value"]) for c in db.changes(co.id)] == [
        ("Welcome sent", "Ravi (91 98765 43210)", "consent message"), ("Welcome sent", "Ravi (91 98765 43210)", "template staff_welcome")]


@pytest.mark.parametrize("answer", [False, RuntimeError("no token")])
def test_a_welcome_that_fails_is_recorded(co, monkeypatch, answer):
    def deliver(_company, _message):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(wa, "_deliver", deliver)
    assert welcome.send(co.company, new_person(co), "Kumar (Owner)") == "failed"
    assert co.staff(RAVI)["welcome"] == "failed" and db.changes(co.id)[0]["what"] == "Welcome not sent"
    assert welcome.status_line(co.staff(RAVI)) == {"ok": False, "text": "Welcome not sent: ask them to say Hi"}


def test_a_welcome_the_server_never_finished(co):
    new_person(co, welcome="sending", welcome_at=NOW - 599)
    assert welcome.fail_stuck() == 0
    db.set_staff(co.id, co.staff(RAVI)["id"], {"welcome_at": NOW - 601})
    assert welcome.fail_stuck() == 1 and welcome.fail_stuck() == 0
    assert co.staff(RAVI)["welcome"] == "failed" and not co.out
