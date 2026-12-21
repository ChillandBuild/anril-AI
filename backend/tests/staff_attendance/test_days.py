"""Day statuses and the calendar data on a real, empty Postgres: what the recorded calls (golden.py) do not show."""
import pytest

from app.staff_attendance import calendar, clock, db, days, i18n, pg
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")

EN, TA = i18n.of(None), i18n.of({"lang": "ta"})
TODAY = "2027-02-10"  # a Wednesday


@pytest.fixture
def cid(monkeypatch):
    pgtest.start()
    pgtest.empty()
    monkeypatch.setattr(clock, "now", lambda: clock.unix_at(TODAY, "20:00"))
    return db.add_company("tenant-a", "Asha Traders", "PN_A")


def person(cid, phone="919800000001", name="Asha", **more) -> dict:
    db.add_staff(cid, {"phone": phone, "name": name, "joined_on": "2027-01-01", **more})
    return db.staff_by_phone(cid, phone)


def mark(cid, staff, kind, day, hhmm, **more) -> int:
    return db.add_mark(cid, {"staff_id": staff["id"], "kind": kind, "shift_day": day, "at": clock.unix_at(day, hhmm), "status": "Present", **more})


def statuses(cid, first, last=TODAY, **more) -> dict:
    return {r["day"][8:]: r["status"] for r in days.build_days(db.company_by_id(cid), first, last, **more)}


def test_a_long_range_stops_at_62_days():
    assert days.days_between("2027-01-30", "2027-02-02") == ["2027-01-30", "2027-01-31", "2027-02-01", "2027-02-02"]
    assert len(days.days_between("2026-01-01", "2027-01-01")) == 62 and days.days_between("2027-01-02", "2027-01-01") == []


def test_the_gap_of_someone_who_left_and_came_back_is_no_day_at_all(cid):
    s = person(cid)
    db.set_staff_left(cid, s["id"], "2027-02-02", TODAY)
    assert db.rejoin(cid, s["id"], "2027-02-09")
    assert statuses(cid, "2027-02-01") == {"01": "Absent", "02": "Absent", "09": "Absent", "10": "Absent"}


def test_another_company_s_people_and_other_offices_stay_out(cid):
    office = db.add_branch(cid, {"name": "Salem", "lat": 11.0, "lng": 77.0})
    a, b = person(cid, branch_id=office), person(cid, "919800000002", "Bala")
    other = db.add_company("tenant-b", "Other Co", "PN_B")
    z = person(other, "919800000003", "Zoya")
    rows = lambda **more: [r["staff"]["name"] for r in days.build_days(db.company_by_id(cid), TODAY, TODAY, **more)]  # noqa: E731
    assert rows() == ["Asha", "Bala"] and rows(branch_id=office) == ["Asha"] and rows(branch_id=-1) == []
    assert rows(staff_id=b["id"]) == ["Bala"] and rows(staff_id=z["id"]) == [] and rows(branch_id=office, staff_id=a["id"]) == ["Asha"]


def test_the_number_of_queries_does_not_grow_with_people_and_days(cid, monkeypatch):
    asked, real = [], pg._run
    monkeypatch.setattr(pg, "_run", lambda sql, args: asked.append(sql) or real(sql, args))

    def queries(first):
        asked.clear()
        assert statuses(cid, first)
        return len(asked)

    person(cid)
    one = queries(TODAY)
    for n in range(2, 9):
        person(cid, f"91980000000{n}", f"P{n}")
    assert queries("2027-01-11") == one == 11  # the company, then ten lists


def test_the_month_as_a_calendar(cid):
    s = person(cid, joined_on="2027-02-03")
    came = mark(cid, s, "in", "2027-02-04", "10:15", review="needs_review")
    mark(cid, s, "out", "2027-02-04", "18:30", in_mark_id=came)
    db.add_holiday(cid, "2027-02-15", "Pongal")
    db.add_leave(cid, {"staff_id": s["id"], "from_day": "2027-02-13", "to_day": "2027-02-16", "type": "Sick leave",
                       "status": "approved", "requested_at": 1})
    db.set_roster(cid, s["id"], "2027-02-18", {"off": True}, "HR", 1)
    grid = calendar.month_grid(db.company_by_id(cid), s, "2027-02", tr=EN)
    look = {c["n"]: c["kind"] for c in grid["cells"] if c["kind"]}
    assert look == {3: "absent", 4: "late", 5: "absent", 6: "absent", 7: "off", 8: "absent", 9: "absent", 10: "absent",
                    13: "leave", 14: "off", 15: "holiday", 16: "leave", 18: "off", 21: "off", 28: "off"}
    assert (grid["title"], grid["lead"], len(grid["cells"]), grid["prev"], grid["next"]) == ("Asha · Feb 2027", 0, 28, "2027-01", None)
    assert grid["cells"][3] == {"day": "2027-02-04", "n": 4, "kind": "late", "code": "L", "title": "Late by 45 min", "flag": True}
    assert grid["cells"][0] == {"day": "2027-02-01", "n": 1, "kind": None, "code": "", "title": "", "flag": False}
    last = calendar.month_grid(db.company_by_id(cid), s, "2026-12", tr=EN)
    assert (last["prev"], last["next"], last["lead"]) == ("2026-11", "2027-01", 1) and not any(c["kind"] for c in last["cells"])


def test_the_details_of_one_day(cid):
    s = person(cid)
    came = mark(cid, s, "in", TODAY, "09:20", lat=11.5, lng=77.0, distance_m=1500, accuracy_m=12, wifi_ok=0, qr_ok=1, selfie_file="a.jpg",
                review="needs_review", flags="Not on office WiFi")
    db.add_break(cid, {"staff_id": s["id"], "shift_day": TODAY, "in_mark_id": came, "start_at": clock.unix_at(TODAY, "13:00")})
    db.end_break(cid, db.open_break(cid, s["id"], came)["id"], clock.unix_at(TODAY, "13:30"), "staff")
    mark(cid, s, "out", TODAY, "19:30", in_mark_id=came)
    db.update_mark(cid, came, {"closed": 1})
    db.add_request(cid, {"staff_id": s["id"], "kind": "permission", "day": TODAY, "from_time": "16:00", "to_time": "17:00",
                         "status": "rejected", "requested_at": 1})
    db.add_leave(cid, {"staff_id": s["id"], "from_day": TODAY, "to_day": TODAY, "type": "Sick leave",
                       "status": "cancelled", "requested_at": 1})
    company = db.company_by_id(cid)
    d = calendar.day_detail(company, s, TODAY, tr=EN, selfies=True)
    assert [(x["label"], x["value"], x["tone"]) for x in d["lines"]] == [
        ("Status", "On time", "good"), ("Shift", "General · 09:30–18:30", ""), ("Check-in", "09:20 AM", ""), ("Check-out", "07:30 PM", ""),
        ("Worked", "9 h 40 min", ""), ("Break", "30 min", ""), ("Overtime", "40 min", "")]
    first = d["marks"][0]
    assert first == {"id": came, "kind": "in", "title": "✅ In 09:20 AM", "status": "Present",
                     "review": "needs_review", "review_text": "Waiting for review", "map": "https://maps.google.com/?q=11.5,77",
                     "where": "1.5 km from office · GPS ±12 m", "checks": "Not office internet · Office QR ✓", "flags": "Not on office WiFi", "selfie": True}
    assert d["marks"][1]["map"] is None and not d["marks"][1]["selfie"]
    assert d["breaks"] == [{"label": "01:00 PM – 01:30 PM", "value": "30 min", "tone": ""}]
    assert [x["label"].split(",")[0] for x in d["requests"]] == ["Permission"] and d["note"] == ""  # a cancelled one is not shown
    assert calendar.day_detail(company, s, TODAY, tr=EN)["marks"][0]["selfie"] is False
    assert calendar.day_detail(company, s, TODAY, tr=TA, lang="ta")["marks"][0]["flags"] != "Not on office WiFi"


def test_days_to_come_and_days_before_they_joined(cid):
    s = person(cid)
    db.add_leave(cid, {"staff_id": s["id"], "from_day": "2027-02-12", "to_day": "2027-02-12", "type": "Sick leave",
                       "status": "approved", "half_day": 1, "half": "first", "requested_at": 1})
    db.add_holiday(cid, "2027-02-12", "Pongal")
    company = db.company_by_id(cid)
    d = calendar.day_detail(company, s, "2027-02-12", tr=EN)
    assert [(x["label"], x["value"]) for x in d["lines"]] == [("Shift", "09:30–18:30"), ("Holiday", "Pongal"), ("Leave", "Sick leave (½)")]
    assert d["note"] == "This day has not come yet."
    assert calendar.day_detail(company, s, "2026-12-31", tr=EN)["note"] == "Not working here on this day."
    assert calendar.day_detail(company, s, "2027-02-09", tr=EN)["note"] == "Nothing recorded on this day."
    assert calendar.day_detail(company, s, "2027-02-07", tr=EN)["note"] == ""  # a weekly off
