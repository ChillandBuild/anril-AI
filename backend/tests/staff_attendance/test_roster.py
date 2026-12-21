"""The weekly roster: the screen's data, who may set whom, and the week as an Excel file."""
from types import SimpleNamespace

import pytest

from app.staff_attendance import access, clock, db, pg, roster, sheets
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer (ATTENDANCE_TEST_DATABASE_URL)")
MON, TUE, SUN = "2030-03-11", "2030-03-12", "2030-03-17"
ANU, BALA, CHITRA = "919400000001", "919400000002", "919400000003"


@pytest.fixture
def co(monkeypatch):
    pgtest.empty()
    monkeypatch.setattr(clock, "now", lambda: clock.unix_at("2030-03-13", "10:00"))
    cid = db.add_company("tenant-1", "Ten Co", "PN_1")
    east, west = (db.add_branch(cid, {"name": name, "lat": 13.0, "lng": 80.2, "radius_m": 150}) for name in ("East", "West"))
    late = db.save_shift(cid, {"name": "Late", "kind": "fixed", "start_time": "14:00", "end_time": "22:00"})
    for phone, name, office, team in ((BALA, "Bala", west, None), (ANU, "anu", east, "Sales"), (CHITRA, "Chitra", east, "Ops")):
        db.add_staff(cid, {"phone": phone, "name": name, "branch_id": office, "team": team, "weekly_off": "default"})
    company = db.company_by_id(cid)

    def ctx(role="owner", branch_id=None, view=None):
        return access.Ctx({"id": 1, "name": "Kumar", "role": role, "branch_id": branch_id}, company, view)
    return SimpleNamespace(id=cid, east=east, west=west, late=late, ctx=ctx, sid=lambda phone: db.staff_by_phone_any(cid, phone)["id"],
                           cells=lambda: {(r["staff_id"], r["day"]): r["shift_id"] or "off" for r in db.roster_between(cid, MON, SUN)})


def test_monday():
    assert {roster.monday(clock.add_days(MON, i)) for i in range(7)} == {MON}
    assert roster.monday("2030-02-31") == roster.monday(None) == roster.monday(clock.today())


def test_the_screen(co):
    db.add_holiday(co.id, TUE, "Pongal")
    anu = co.sid(ANU)
    assert roster.save(co.ctx(), {"week": SUN, f"c_{anu}_{TUE}": str(co.late), f"c_{anu}_{MON}": "off", f"c_{anu}_2030-03-18": "off"}) == {"changed": 2}
    v = roster.view(co.ctx(), "2030-03-14")
    assert (v["week"], v["to"], v["title"], v["last_week"], v["next_week"]) == (MON, SUN, "11 Mar 2030 – 17 Mar 2030", "2030-03-04", "2030-03-18")
    assert [p["name"] for p in v["people"]] == ["anu", "Bala", "Chitra"]
    cells = v["people"][0]["cells"]
    assert cells[0] == {"day": MON, "value": "off", "usual": "General", "plan": "Off"}
    assert cells[1] == {"day": TUE, "value": str(co.late), "usual": "General", "plan": "Late"}
    assert cells[6] == {"day": SUN, "value": "", "usual": "Off", "plan": "Off"}
    assert v["days"][0] == {"day": MON, "label": "Mon 11 Mar", "holiday": None, "off": 1, "set": 1} and v["days"][1]["holiday"] == "Pongal"
    assert v["days"][6]["off"] == 3 and v["totals"] == {"people": 3, "of": 3, "set": 2} and v["teams"] == ["Ops", "Sales"]
    assert [(s["name"], s["label"]) for s in v["shifts"]] == [("General", "09:30–18:30"), ("Late", "14:00–22:00")]
    assert v["can_set"] and not v["own_branch_only"]


def test_filters(co):
    def names(view=None, **q):
        return [p["name"] for p in roster.view(co.ctx(view=view), MON, q)["people"]]
    assert names(team="Sales") == ["anu"] and names(co.east) == ["anu", "Chitra"] and names(co.west) == ["Bala"]
    assert names(branch_id=co.west) == ["anu", "Bala", "Chitra"]  # the office comes from the top of the page, not the screen's query
    assert names(search="AN") == ["anu"] and names(search="00003") == ["Chitra"] and names(team="", search="") == ["anu", "Bala", "Chitra"]


def test_a_branch_manager_sees_and_sets_only_his_own_office(co):
    ctx = co.ctx("branch_manager", co.west)
    v = roster.view(ctx, MON)
    assert [p["name"] for p in v["people"]] == ["Bala"] and v["own_branch_only"] and v["teams"] == []
    assert roster.save(ctx, {"week": MON, f"c_{co.sid(ANU)}_{TUE}": "off", f"c_{co.sid(BALA)}_{TUE}": "off"}) == {"changed": 1}
    assert co.cells() == {(co.sid(BALA), TUE): "off"}
    file = sheets.write([{"rows": [["Name", "Phone", "Mon"], ["Anu", ANU, "Late"]]}])
    assert roster.import_file(ctx, file, "roster.xlsx", MON) == {"error": f'Nothing was saved. Please fix: Line 2: no one in your branch with phone "{ANU}"'}
    assert roster.view(co.ctx("branch_manager"), MON)["people"] == []  # no office given yet


def test_a_wrong_shift_saves_nothing(co):
    other = db.add_company("tenant-2", "Other Co", "PN_2")
    for value in (str(db.company_by_id(other)["default_shift_id"]), "99", "abc"):
        f = {"week": MON, f"c_{co.sid(ANU)}_{MON}": "off", f"c_{co.sid(ANU)}_{TUE}": value}
        assert roster.save(co.ctx(), f) == {"error": "Shift not found."}
    assert co.cells() == {} and db.changes(co.id) == []


def test_the_week_as_excel_and_back(co):
    anu, bala = co.sid(ANU), co.sid(BALA)
    roster.save(co.ctx(), {"week": MON, f"c_{anu}_{MON}": str(co.late), f"c_{bala}_{TUE}": "off"})
    file = roster.template(co.ctx(), "2030-03-13")
    rows = sheets.read(file)
    assert rows[0] == ["Ten Co · Weekly roster from 11 Mar 2030"] and rows[1][0].endswith("Shifts: General, Late")
    assert rows[2][:4] == ["Name", "Phone", "Mon 2030-03-11", "Tue 2030-03-12"]
    assert rows[3:5] == [["anu", ANU, "Late"], ["Bala", BALA, "", "Off"]]
    assert roster.import_file(co.ctx(), file, "roster.xlsx", MON) == {"changed": 0}
    before = co.cells()
    roster.save(co.ctx(), {"week": MON, f"c_{anu}_{MON}": "", f"c_{bala}_{TUE}": str(co.late)})
    assert co.cells() != before
    assert roster.import_file(co.ctx(), file, "roster.xlsx", MON) == {"changed": 2} and co.cells() == before
    assert roster.import_file(co.ctx(), file, "roster.xlsx", "2030-03-18")["error"].startswith("No day columns found")


def test_a_file_that_is_no_roster(co):
    def error(rows):
        return roster.import_file(co.ctx(), sheets.write([{"rows": rows}]), "roster.xlsx", MON)["error"]
    assert error([["Name", "Mon"], ["Anu", "Late"]]).startswith("The file needs a Phone column")
    lunch = error([["Phone", "Monday"], *([ANU, "Lunch"] for _ in range(12))])
    assert lunch.startswith('Nothing was saved. Please fix: Line 2, Mon: no shift called "Lunch" · Line 3') and lunch.endswith(" · and 2 more")
    assert roster.import_file(co.ctx(), b"old", "roster.xls", MON)["error"].startswith("This is an old Excel file")
    assert co.cells() == {}


def test_the_office_picked_at_the_top(co):
    anu, bala, chitra = co.sid(ANU), co.sid(BALA), co.sid(CHITRA)
    db.set_roster(co.id, anu, "2030-03-04", {"off": True}, "Kumar (Owner)", 0)
    db.set_roster(co.id, bala, "2030-03-04", {"off": True}, "Kumar (Owner)", 0)
    east = co.ctx(view=co.east)
    v = roster.view(east, MON)
    assert [p["name"] for p in v["people"]] == ["anu", "Chitra"] and v["totals"]["of"] == 2 and not v["own_branch_only"]
    assert [row[0] for row in sheets.read(roster.template(east, MON))[3:]] == ["anu", "Chitra"]
    assert roster.copy_last_week(east, {"week": MON}) == {"changed": 1} and co.cells() == {(anu, MON): "off"}
    # cells and a file name their people: someone of another office is saved too (the page keeps unsaved cells across offices)
    assert roster.save(east, {"week": MON, f"c_{bala}_{TUE}": "off", f"c_{chitra}_{TUE}": "off"}) == {"changed": 2}
    file = sheets.write([{"rows": [["Name", "Phone", "Wed"], ["Bala", BALA, "Late"]]}])
    assert roster.import_file(east, file, "roster.xlsx", MON) == {"changed": 1}
    assert co.cells() == {(anu, MON): "off", (bala, TUE): "off", (chitra, TUE): "off", (bala, "2030-03-13"): co.late}


def test_a_branch_manager_stays_in_his_office_whatever_is_picked(co):
    anu, bala = co.sid(ANU), co.sid(BALA)
    db.set_roster(co.id, anu, "2030-03-04", {"off": True}, "Kumar (Owner)", 0)
    db.set_roster(co.id, bala, "2030-03-04", {"off": True}, "Kumar (Owner)", 0)
    ctx = co.ctx("branch_manager", co.west, view=co.east)
    assert [p["name"] for p in roster.view(ctx, MON)["people"]] == ["Bala"]
    assert [row[0] for row in sheets.read(roster.template(ctx, MON))[3:]] == ["Bala"]
    assert roster.save(ctx, {"week": MON, f"c_{anu}_{TUE}": "off"}) == {"changed": 0}  # not one of his: not even looked at
    assert roster.copy_last_week(ctx, {"week": MON}) == {"changed": 1} and co.cells() == {(bala, MON): "off"}
    file = sheets.write([{"rows": [["Name", "Phone", "Tue"], ["Anu", ANU, "Off"]]}])
    assert roster.import_file(ctx, file, "roster.xlsx", MON)["error"].endswith(f'no one in your branch with phone "{ANU}"')
    assert co.cells() == {(bala, MON): "off"}


def test_a_cell_named_twice_in_a_file(co):
    """Each line is compared with the week as it was before the upload; the last one that differs is what stays."""
    anu = co.sid(ANU)
    db.set_roster(co.id, anu, TUE, {"off": True}, "Kumar (Owner)", 0)
    file = sheets.write([{"rows": [["Phone", "Tue"], [ANU, "Late"], [ANU, ""]]}])
    assert roster.import_file(co.ctx(), file, "roster.xlsx", MON) == {"changed": 2} and co.cells() == {}
    assert [(c["old_value"], c["new_value"]) for c in reversed(db.changes(co.id))] == [("Off", "Late"), ("Off", "usual")]
    file = sheets.write([{"rows": [["Phone", "Tue"], [ANU, ""], [ANU, "Late"]]}])
    assert roster.import_file(co.ctx(), file, "roster.xlsx", MON) == {"changed": 1} and co.cells() == {(anu, TUE): co.late}


# ---------- a whole week of many people costs as many queries as of a few ----------

def _crowd(co, first: int, n: int) -> None:
    for i in range(first, first + n):
        db.add_staff(co.id, {"phone": f"9197{i:08}", "name": f"P{i:03}", "branch_id": co.east if i % 2 else co.west})


def _week_cost(co, monkeypatch) -> tuple[int, ...]:
    """Queries to save every cell of the week, clear them, upload them, and copy last week over them."""
    asked, real = [], pg._run

    def cost(do) -> int:
        asked.clear()
        with monkeypatch.context() as m:
            m.setattr(pg, "_run", lambda sql, args: asked.append(sql) or real(sql, args))
            do()
        return len(asked)
    db.set_rosters(co.id, dict.fromkeys(co.cells()), "Kumar (Owner)", 0)  # an empty week to start with
    people = db.staff_between(co.id, MON, SUN)
    days = [clock.add_days(MON, i) for i in range(7)]
    grid = {"week": MON, **{f"c_{s['id']}_{day}": "off" for s in people for day in days}}
    logged = len(db.changes(co.id, 100_000))
    saved = cost(lambda: roster.save(co.ctx(), grid))
    assert len(co.cells()) == 7 * len(people) and len(db.changes(co.id, 100_000)) == logged + 7 * len(people)
    cleared = cost(lambda: roster.save(co.ctx(), {**grid, **{k: "" for k in grid if k != "week"}}))
    assert co.cells() == {}
    upload = sheets.write([{"rows": [["Phone", *days], *([s["phone"], *["Late"] * 7] for s in people)]}])
    imported = cost(lambda: roster.import_file(co.ctx(), upload, "roster.xlsx", MON))
    assert set(co.cells().values()) == {co.late} and len(co.cells()) == 7 * len(people)
    for s in people:
        db.set_roster(co.id, s["id"], "2030-03-04", {"off": True}, "Kumar (Owner)", 0)
    copied = cost(lambda: roster.copy_last_week(co.ctx(), {"week": MON}))
    assert co.cells() == {(s["id"], MON): "off" for s in people}
    return saved, cleared, imported, copied


def test_a_week_of_65_people_costs_as_many_queries_as_5(co, monkeypatch):
    _crowd(co, 0, 2)
    few = _week_cost(co, monkeypatch)
    _crowd(co, 2, 60)
    many = _week_cost(co, monkeypatch)
    assert many == few and max(many) <= 8, (few, many)
