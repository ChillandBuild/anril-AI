"""What each screen gets, on a real, empty Postgres: the numbers and texts, who sees what, and that 500 people cost no more
database queries than 5."""
import json
from types import SimpleNamespace

import pytest

from app.staff_attendance import access, admin, clock, db, links, pg, views, wa
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")
TODAY = "2027-03-10"  # a Wednesday
ASHA, BALA, CHITRA, DEVI, ELAN = (f"91980000000{n}" for n in range(1, 6))
SCREENS = ("today", "staff", "roster", "calendar", "reports", "person", "leave", "salary", "features", "offices", "log", "users", "settings")
HIDDEN = ("s3cret-qr", "sealed-drive-token", "drive-root", "drive-file", "selfies/own-file", "203.0.113.77")
TEAM = [{"user_id": "u-owner", "name": "Olga", "role": "owner"}, {"user_id": "u-new", "name": "Nila", "role": "telecaller"}]


def at(hhmm: str, day: str = TODAY) -> int:
    return clock.unix_at(day, hhmm)


@pytest.fixture
def co(monkeypatch):
    """North: Asha (late, flagged, a salary), Chitra (Sales; approved leave), Elan (removed). South: Bala (present). Devi: field staff,
    no office. co.owner(view), co.hr(view), co.manager() (Mano, North) = that person's ctx."""
    pgtest.start()
    pgtest.empty()
    monkeypatch.setattr(clock, "now", lambda: at("12:00"))
    monkeypatch.setattr(wa, "_deliver", lambda _company, _payload: True)
    monkeypatch.setattr(links, "BASE", "https://anril.test")
    cid = db.add_company("tenant-a", "Asha Traders", "PN_A")
    north = db.add_branch(cid, {"name": "North", "lat": 11.0168, "lng": 76.9558, "office_ips": "203.0.113.10", "leave_to": "919800000020"})
    south = db.add_branch(cid, {"name": "South", "lat": 11.0, "lng": 77.0})
    db.set_branch(cid, north, {"qr_on": 1, "qr_secret": "s3cret-qr"})
    people = ((ASHA, "Asha", north, {}), (BALA, "Bala", south, {}), (CHITRA, "Chitra", north, {"team": "Sales"}),
              (DEVI, "Devi", None, {"field_staff": True}), (ELAN, "Elan", north, {}))
    for phone, name, office, more in people:
        db.add_staff(cid, {"phone": phone, "name": name, "branch_id": office, "joined_on": "2027-01-01", "weekly_off": "default", **more})
    ids = {phone: db.staff_by_phone_any(cid, phone)["id"] for phone, *_ in people}
    db.set_staff(cid, ids[ASHA], {"monthly_salary": 31000, "consent_at": at("09:00", "2027-01-01"), "lang": "ta"})
    db.set_staff_active(cid, ids[ELAN], False)
    db.set_staff_left(cid, ids[ELAN], "2027-03-05", TODAY)
    logins = {
        "owner": db.add_user(cid, {"name": "Olga", "role": "owner", "anril_user_id": "u-owner", "phone": "919800000010"}),
        "hr": db.add_user(cid, {"name": "Hema", "role": "hr", "anril_user_id": "u-hr"}),
        "manager": db.add_user(cid, {"name": "Mano", "role": "branch_manager", "branch_id": north, "phone": "919800000020"}),
    }
    co = SimpleNamespace(id=cid, north=north, south=south, ids=ids, logins=logins)
    for who, uid in logins.items():
        setattr(co, who, lambda view=None, uid=uid: access.Ctx(db.user_by_id(uid), db.company_by_id(cid), view))
    return co


def mark(co, phone, hhmm="09:02", kind="in", day=TODAY, **more) -> int:
    return db.add_mark(co.id, {"staff_id": co.ids[phone], "kind": kind, "shift_day": day, "at": at(hhmm, day), "status": "Present", **more})


def ask(co, phone, first="2027-03-15", last="2027-03-15", **more) -> int:
    return db.add_leave(co.id, {"staff_id": co.ids[phone], "from_day": first, "to_day": last, "type": "Casual leave", "reason": "Family",
                                "status": "pending", "source": "whatsapp", "requested_at": at("08:00"), **more})


@pytest.fixture
def busy(co):
    """Something of everything today."""
    late = mark(co, ASHA, "10:15", status="Late", lat=11.0168, lng=76.9558, distance_m=1240, accuracy_m=12, ip="203.0.113.77", wifi_ok=0,
                flags="Not on office WiFi", review="needs_review", selfie_file="selfies/own-file")
    first = mark(co, BALA, "09:00", lat=11.0, lng=77.0, distance_m=8, wifi_ok=1)
    db.update_mark(co.id, first, {"drive_file_id": "drive-file"})
    mark(co, BALA, "11:00", "out", in_mark_id=first)
    ask(co, CHITRA, TODAY, TODAY, status="approved", source="admin", decided_by="Olga (Owner)", decided_at=at("08:00"))
    ask(co, ASHA)
    ask(co, BALA, requested_at=at("08:10"))
    db.add_request(co.id, {"staff_id": co.ids[ASHA], "kind": "permission", "day": "2027-03-11", "from_time": "10:00", "to_time": "11:00",
                           "reason": "Bank", "requested_at": at("08:30")})
    db.set_roster(co.id, co.ids[ASHA], "2027-03-12", {"off": 1}, "Olga (Owner)", at("08:00"))
    db.add_holiday(co.id, "2027-03-03", "Founders day")
    db.add_surprise(co.id, {"staff_id": co.ids[BALA], "shift_day": TODAY, "due_at": at("10:30")})
    db.update_surprise(co.id, 1, {"status": "missed", "sent_at": at("10:30")})
    db.add_circle(co.id, {"branch_id": co.north, "name": "Back gate", "lat": 11.02, "lng": 76.96, "radius_m": 80})
    db.add_office_net(co.id, co.north, "203.0.113.55", at("09:00", "2027-01-06"), 4)
    db.save_settings(co.id, {"drive_refresh_token": "sealed-drive-token", "drive_email": "office@example.com", "drive_root_id": "drive-root"})
    admin.save_shift(co.owner(), {"name": "Night", "start_time": "22:00", "end_time": "06:00", "weekly_off": "none"})
    co.late = late
    return co


def show(name: str, ctx, **q) -> dict:
    """As the route calls it."""
    with db.scope():
        more = {"users": {"team": TEAM}, "offices": {"ip": "203.0.113.10"}}.get(name, {})
        return getattr(views, name)(ctx, {**more, **q})


def names(rows) -> list[str]:
    return [r["name"] for r in rows]


# ---------- every screen ----------

@pytest.mark.parametrize("who", ["owner", "hr", "manager"])
@pytest.mark.parametrize("name", SCREENS)
def test_every_screen_is_plain_data_without_secrets(busy, name, who):
    q = {"staff": str(busy.ids[ASHA]), "day": TODAY} if name in ("calendar", "person") else {}
    ctx = getattr(busy, who)()
    data = show(name, ctx, **q)
    if name == "salary" and who == "manager":
        assert data is None
        return
    text = json.dumps(data, ensure_ascii=False)
    assert isinstance(data, dict) and not [secret for secret in HIDDEN if secret in text]


@pytest.mark.parametrize("name", ["today", "staff", "roster", "calendar", "reports", "leave"])
def test_a_branch_manager_reads_about_their_own_office_only(busy, name):
    text = json.dumps(show(name, busy.manager()))
    assert "Asha" in text and "Bala" not in text and "Devi" not in text


def test_nobody_reads_about_another_company(busy):
    other = db.add_company("tenant-b", "Other", "PN_B")
    ctx = access.Ctx(db.user_by_id(db.add_user(other, {"name": "Xavier", "role": "owner", "phone": "919800000099"})), db.company_by_id(other))
    for name in SCREENS:
        data = show(name, ctx, **({"staff": str(busy.ids[ASHA])} if name in ("calendar", "person", "leave") else {}))
        assert name == "person" and data is None or "Asha" not in json.dumps(data), name


def test_salaries_only_for_owner_and_hr_and_only_while_salary_is_on(busy):
    def asha(ctx):
        data = show("staff", ctx)
        return data["shows_salary"], next(p for p in data["people"] if p["name"] == "Asha")

    on, row = asha(busy.hr())
    assert on and (row["salary"], row["salary_text"], row["edit"]["monthly_salary"]) == (31000, "₹31000", 31000)
    db.save_settings(busy.id, {"salary_on": 0})
    assert show("salary", busy.owner()) is None and show("reports", busy.owner())["salary_month"] is None
    for ctx in (busy.owner(), busy.manager()):
        on, row = asha(ctx)
        assert not on and "31000" not in json.dumps(row)


# ---------- today ----------

def test_today_counts_lists_and_alerts(busy):
    data = show("today", busy.owner())
    counts = {c["key"]: c["n"] for c in data["counts"]}
    assert (counts["late"], counts["leave"], counts["checks_missed"], counts["needs_review"]) == (1, 1, 1, 1)
    asha, bala = (next(p for p in data["people"] if p["name"] == n) for n in ("Asha", "Bala"))
    assert (asha["in"], asha["out"], asha["status"], asha["kind"], asha["where"]) == ("10:15 AM", "on shift", "Late", "late", "North")
    assert asha["checks"] == "GPS 1.2 km · Office internet ✗ · Selfie ✓ · QR ✗"
    assert (bala["out"], bala["hours"], bala["checks"]) == ("11:00 AM", "2.00", "GPS 8 m · Office internet ✓ · Selfie ✓")
    assert next(p for p in data["people"] if p["name"] == "Devi")["checks"] == ""
    assert [(a["who"], a["what"]) for a in data["alerts"]["list"]] == [
        ("Asha · 10:15 AM check-in", "Not on office WiFi"), ("Bala · 10:30 AM", "Surprise check not answered")]
    m = next(m for m in data["marks"] if m["id"] == busy.late)
    assert (m["selfie"], m["distance"], m["gps"], m["wifi"], m["can_review"]) == ("yes", "1.2 km", "GPS ±12 m", "Not office", True)
    assert m["map"] == "https://maps.google.com/?q=11.0168,76.9558"
    assert (data["waiting"], data["files_from"], data["files_to"], data["surprise"]["list"][0]["result"]) == (3, "2027-03-01", TODAY, "Missed")
    assert data["files"][-1] == {"value": "log", "label": "Change log"} and show("today", busy.manager())["files"][-1]["value"] == "requests"


def test_today_filters_by_flag_team_office_and_day(busy):
    assert names(show("today", busy.owner(), show="review")["people"]) == ["Asha"]
    assert names(show("today", busy.owner(), team="Sales")["people"]) == ["Chitra"]
    assert names(show("today", busy.owner(busy.south))["people"]) == ["Bala"]
    assert show("today", busy.owner(), **{"from": "2027-03-09"})["day"] == "2027-03-09"
    assert show("today", busy.owner(), **{"from": "yesterday"})["day"] == TODAY


def test_a_reviewed_mark_says_who_decided(busy):
    admin.review(busy.hr(), {"id": str(busy.late), "review": "approved", "d": "approved"})
    m = next(m for m in show("today", busy.owner())["marks"] if m["id"] == busy.late)
    assert not m["can_review"] and m["reviewed"] == f"{m['review']} by Hema (HR)"


# ---------- calendar, reports, the printed month ----------

def test_calendar_opens_the_first_person_and_a_picked_day(busy):
    data = show("calendar", busy.owner())
    assert (data["people"][0]["label"], data["people"][-1]["label"]) == ("Asha · North", "Elan (left) · North")
    assert data["staff"] == busy.ids[ASHA] and data["month"] == "2027-03" and data["detail"] is None
    picked = show("calendar", busy.owner(), staff=str(busy.ids[BALA]), day="2027-02-02")
    assert (picked["staff"], picked["month"], picked["day"]) == (busy.ids[BALA], "2027-02", "2027-02-02") and picked["detail"]


def test_calendar_of_someone_at_another_office(busy):
    bala = str(busy.ids[BALA])
    assert show("calendar", busy.owner(busy.north), staff=bala)["staff"] == busy.ids[BALA]
    assert show("calendar", busy.manager(), staff=bala)["staff"] == busy.ids[ASHA]


def test_calendar_of_a_company_without_staff(co):
    cid = db.add_company("tenant-b", "New", "PN_B")
    ctx = access.Ctx(db.user_by_id(db.add_user(cid, {"name": "Xavier", "role": "owner", "phone": "919800000099"})), db.company_by_id(cid))
    assert show("calendar", ctx) == {"people": [], "staff": None, "month": "2027-03", "day": None, "grid": None, "detail": None}


def test_reports_add_up_and_stay_inside_62_days(busy):
    data = show("reports", busy.owner())
    assert (data["from"], data["to"]) == ("2027-03-01", TODAY)
    asha = next(p for p in data["people"] if p["name"] == "Asha")
    # 1-10 March: Sunday the 7th off, a holiday on the 3rd
    assert [asha[k] for k in ("work", "present", "late", "absent", "off", "holidays", "flagged")] == [8, 1, 1, 7, 1, 1, 1]
    assert data["late"] == [{"id": busy.ids[ASHA], "name": "Asha", "late": 1, "percent": 100}]
    assert data["weekly"]["title"] == "Mon 2027-03-01 to 2027-03-07" and show("reports", busy.manager())["weekly"] is None
    wide = show("reports", busy.owner(), **{"from": "2026-01-01", "to": "2030-01-01"})
    assert (wide["from"], wide["to"]) == ("2026-01-01", "2026-03-03")


def test_reports_office_filter(busy):
    assert names(show("reports", busy.owner(), branch=str(busy.south))["people"]) == ["Bala"]
    assert names(show("reports", busy.owner(busy.south))["people"]) == ["Bala"]
    assert len(show("reports", busy.owner(busy.south), branch="")["people"]) == 5
    assert "Bala" not in names(show("reports", busy.manager(), branch=str(busy.south))["people"])


def test_reports_unpaid_is_the_leave_beyond_the_balance(co):
    casual = next(t for t in db.leave_types(co.id) if t["name"] == "Casual leave")
    db.save_leave_type(co.id, {**casual, "per_year": 2, "carry_max": 0})
    ask(co, ASHA, "2027-03-01", "2027-03-06", status="approved")
    row = next(p for p in show("reports", co.owner())["people"] if p["name"] == "Asha")
    assert (row["leave"], row["unpaid"]) == (6, 4)


def test_the_printed_month_of_one_person(busy):
    data = show("person", busy.owner(), staff=str(busy.ids[ASHA]))
    assert (data["month_name"], data["so_far"], data["about"], data["summary"]) == ("Mar 2027", "1 to 10, so far", "North · Asha", None)
    assert data["made"] == "2027-03-10 12:00 PM by Olga (Owner)"
    one, = data["people"]
    last = one["days"][-1]
    assert (len(one["days"]), last["weekday"], last["in"], last["notes"]) == (10, "Wed", "10:15 AM", "Needs review")
    assert last["status"].startswith("Late (") and "31000" not in json.dumps(data)
    report = next(p for p in show("reports", busy.owner())["people"] if p["name"] == "Asha")
    assert [one[k] for k in ("work", "late", "absent", "hours")] == [report[k] for k in ("work", "late", "absent", "hours")]


def test_the_printed_month_of_everyone_and_who_may_not(busy):
    data = show("person", busy.owner(), month="2027-02")
    assert (data["so_far"], data["about"], data["people"], data["summary"]["total"]["people"]) == ("", "All offices", [], 5)
    assert len(show("person", busy.owner(), each="1")["people"]) == 5
    assert show("person", busy.manager())["about"] == "North"
    assert show("person", busy.manager(), staff=str(busy.ids[BALA])) is None and show("person", busy.owner(), staff="999") is None
    future = show("person", busy.owner(), staff=str(busy.ids[ASHA]), month="2027-05")
    assert future["people"][0]["days"] == [] and future["people"][0]["work"] == 0


# ---------- leave ----------

def test_leave_what_waits_and_who_may_decide(busy):
    data = show("leave", busy.owner())
    assert [(p["name"], p["type"], p["can_decide"]) for p in data["pending"]] == [
        ("Asha", "Casual leave", True), ("Bala", "Casual leave", True), ("Asha", "Permission", True)]
    assert len(data["approve_all"]) == 3 and {t["key"]: t["n"] for t in data["tabs"]} == {
        "pending": 2, "approved": 1, "rejected": 0, "cancelled": 0, "all": None}
    lv, = show("leave", busy.owner(), status="approved")["leaves"]
    assert (lv["name"], lv["days"], lv["from"], lv["decided"], lv["can_cancel"]) == ("Chitra", 1, "Added in panel", "by Olga (Owner)", True)
    assert names(show("leave", busy.owner(), status="all", staff=str(busy.ids[BALA]))["leaves"]) == ["Bala"]
    row = next(r for r in data["balances"]["rows"] if r["name"] == "Chitra")
    at_casual = data["balances"]["types"].index("Casual leave")
    assert row["left"][at_casual] == next(t["per_year"] for t in db.leave_types(busy.id) if t["name"] == "Casual leave") - 1
    assert data["holidays"] == [{"day": "2027-03-03", "name": "Founders day", "label": "Wed 3 Mar 2027"}] and data["leave_types"]


def test_leave_of_a_branch_manager_in_two_steps(busy):
    db.save_settings(busy.id, {"two_level": 1, "leave_to": "919800000021"})
    data = show("leave", busy.manager())
    assert [(p["step"], p["approve"]) for p in data["pending"]] == [("Your OK, then HR", "Approve (send to HR)")] * 2
    assert data["leave_types"] is None and data["holidays"] is None
    assert admin.decide_leave(busy.manager(), {"id": str(data["pending"][0]["id"]), "d": "approved"}) is None
    first = show("leave", busy.manager())["pending"][0]
    assert (first["step"], first["can_decide"], first["why_not"]) == ("First OK by Mano (Branch manager)", False, "Waiting for the final OK (HR)")
    assert show("leave", busy.hr())["pending"][0]["can_decide"]


def test_nobody_decides_or_adds_their_own_leave(busy):
    db.update_user(busy.id, busy.logins["hr"], {"staff_id": busy.ids[ASHA]})
    data = show("leave", busy.hr())
    assert data["pending"][0]["why_not"] == "Your own: someone else decides"
    assert {lv["name"]: lv["can_decide"] for lv in data["leaves"]} == {"Asha": False, "Bala": True}
    assert {p["label"]: p["can_add"] for p in data["people"]} == {"Asha": False, "Bala": True, "Chitra": True, "Devi": True}


# ---------- staff and shifts ----------

def test_staff_rows_and_what_may_be_done(busy):
    db.set_staff_left(busy.id, busy.ids[BALA], "2027-03-31", TODAY)
    data = show("staff", busy.owner())
    by = {p["name"]: p for p in data["people"]}
    assert {n: p["can"] for n, p in by.items()} == {"Asha": "remove", "Bala": "keep", "Chitra": "remove", "Devi": "remove", "Elan": "add_back"}
    assert by["Asha"]["consent"] == {"ok": True, "text": "Agreed", "when": "2027-01-01 09:00 AM"} and by["Asha"]["tamil"]
    assert by["Bala"]["can_welcome"] and not by["Asha"]["can_welcome"] and not by["Elan"]["can_welcome"]
    assert (by["Devi"]["office"], by["Asha"]["weekly_off"], by["Elan"]["left_on"]) == ("Field staff", "Sunday (company rule)", "2027-03-05")
    assert data["form"]["offices"][0] == {"value": "", "label": "First office"} and data["form"]["shifts"][0]["label"].endswith("(default)")
    night = next(s for s in data["shifts"] if s["name"] == "Night")
    assert (night["split"], night["split_middle"], night["weekly_off"], night["edit"]["weekly_off"], night["can_remove"]) == (
        "02:00", True, "none", "none", True)
    usual = next(s for s in data["shifts"] if s["default"])
    assert not usual["can_remove"] and usual["edit"]["weekly_off"] == "" and usual["people"] == 4


def test_what_the_edit_form_starts_with_changes_nothing_when_saved(busy):
    ctx, before = busy.owner(), {c["id"] for c in db.changes(busy.id)}
    data = show("staff", ctx)
    for p in data["people"][:4]:
        form = {k: "1" if v is True else "0" if v is False else "" if v is None else str(v) for k, v in p["edit"].items()}
        assert admin.add_staff(ctx, form) is None
    for s in data["shifts"]:
        assert admin.save_shift(ctx, {k: str(v) for k, v in s["edit"].items()}) is None
    new = [c for c in db.changes(busy.id) if c["id"] not in before]
    assert {c["what"] for c in new} == {"Shift changed"} and all(c["old_value"] == c["new_value"] for c in new)  # shifts log every save


def test_staff_of_a_branch_manager(busy):
    data = show("staff", busy.manager())
    assert names(data["people"]) == ["Asha", "Chitra", "Elan"] and data["can_add"] and not data["can_shifts"]
    assert data["form"]["offices"] == [{"value": busy.north, "label": "North"}]
    assert [lv["value"] for lv in data["form"]["levels"]] == ["staff", "branch_manager"] and not any(s["can_edit"] for s in data["shifts"])


# ---------- salary ----------

def test_salary_table_total_and_months(busy):
    data = show("salary", busy.owner())
    asha = next(r for r in data["rows"] if r["name"] == "Asha")
    cells = dict(zip(data["columns"], asha["cells"]))
    assert (cells["Monthly salary"], cells["Daily rate"], cells["Days in month"]) == ("₹31,000.00", "₹1,000.00", "31")
    total = dict(zip(data["columns"], data["total"]["cells"]))
    assert (data["total"]["label"], total["Monthly salary"], total["Daily rate"], total["Salary"]) == (
        "Total (5 people)", "₹31,000.00", "", cells["Salary"])
    assert next(r for r in data["rows"] if r["name"] == "Bala")["cells"][0] == "–"
    assert data["estimate"] and not data["can_final"] and data["last_month"] == "2027-02" and data["phone"] == "91 98000 00010"
    assert show("salary", busy.owner(), month="2027-02")["can_final"]
    db.finalise_salary(busy.id, "2027-02", "Olga (Owner)", at("12:00"))
    done = show("salary", busy.owner(), month="2027-02")
    assert done["final"] == {"when": "2027-03-10 12:00 PM", "by": "Olga (Owner)"} and done["can_reopen"] and not done["can_final"]
    assert done["finalised"][0]["name"] == "Feb 2027" and show("salary", busy.owner(), month="2028-01")["month"] == "2027-03"


def test_salary_without_overtime_has_no_such_columns(busy):
    db.save_settings(busy.id, {"overtime_on": 0})
    assert not [c for c in show("salary", busy.owner())["columns"] if "Overtime" in c]


@pytest.mark.parametrize("x, text", [(0, "₹0.00"), (999.5, "₹999.50"), (100000, "₹1,00,000.00"), (1234567.4, "₹12,34,567.40"), ("", "–")])
def test_rupees(x, text):
    assert views._rupees(x) == text


# ---------- features, offices, log, logins, settings ----------

def test_features_are_all_the_switches(busy):
    data = show("features", busy.hr())
    assert {s["key"] for s in data["company"]} == set(admin.FEATURES)
    assert [(s["label"], s["on"]) for s in data["offices"]] == [("Office QR · North", True), ("Office QR · South", False)]


def test_offices(busy):
    data = show("offices", busy.owner())
    north, south = data["offices"]
    assert (north["point"], north["radius_m"], north["approver"]) == ("11.0168, 76.9558", 150, "91 98000 00020")
    assert south["approver"] == "company approver"
    assert north["learned"][0]["text"] == "learned 6 Jan from 4 staff, last seen 6 Jan" and north["circles"][0]["name"] == "Back gate"
    assert north["screen_url"].startswith("https://anril.test/") and south["screen_url"] is None and data["my_net"] == "203.0.113.10"
    assert show("offices", busy.hr())["offices"][0]["screen_url"] is None  # no offices right
    assert show("offices", busy.owner(), ip="192.168.1.4")["my_net"] == ""


def test_logins(busy):
    db.update_user(busy.id, busy.logins["manager"], {"phone": ASHA})  # the same person
    data = show("users", busy.hr())
    by = {u["name"]: u for u in data["users"]}
    assert (by["Mano"]["office"], by["Mano"]["own_staff"], by["Mano"]["by_number"], by["Olga"]["office"]) == ("North", "Asha", True, "All")
    assert (by["Hema"]["you"], by["Hema"]["can_switch"], by["Olga"]["can_switch"], by["Mano"]["can_role"]) == (True, False, False, True)
    assert data["team"] == [{"anril_user_id": "u-new", "name": "Nila", "role": "telecaller"}]


def test_settings(busy):
    data = show("settings", busy.owner())
    assert (data["values"]["summary_morning"], data["weekly_off_text"], data["drive"]["connected"]) == ("10:30", "Sunday", True)
    assert data["templates"]["checked"] == "Not checked with Meta yet" and data["templates"]["rows"]
    form = {k: str(v) for k, v in data["values"].items()} | {s["key"]: str(int(s["on"])) for s in data["switches"]}
    before = len(db.changes(busy.id))
    assert admin.save_settings(busy.owner(), form) is None and len(db.changes(busy.id)) == before


def test_the_log_and_the_line_for_google_drive(co):
    admin.drive_connected(co.owner(), "office@example.com")
    row = show("log", co.owner())["rows"][0]
    assert row == {"when": "2027-03-10 12:00 PM", "who": "Olga (Owner)", "what": "Google Drive connected", "target": "office@example.com",
                   "old": "", "new": ""}


# ---------- 60 people cost as many queries as 5 ----------

def _crowd(co, n: int) -> None:
    for i in range(n):
        phone = f"9197{i:08}"
        db.add_staff(co.id, {"phone": phone, "name": f"P{i:03}", "branch_id": co.north if i % 2 else co.south, "joined_on": "2026-12-01"})
        co.ids[phone] = db.staff_by_phone_any(co.id, phone)["id"]
        db.set_staff(co.id, co.ids[phone], {"monthly_salary": 20000})
        first = mark(co, phone, "09:30", review="needs_review", flags="Not on office WiFi")
        mark(co, phone, "11:30", "out", in_mark_id=first)
        ask(co, phone)
        ask(co, phone, "2026-12-30", "2027-01-02", status="approved")
        ask(co, phone, "2027-02-01", f"2027-02-{2 + i % 20:02}", status="approved")
        db.add_request(co.id, {"staff_id": co.ids[phone], "kind": "permission", "day": "2027-03-11", "from_time": "10:00", "to_time": "11:00",
                               "reason": "Bank", "requested_at": at("08:30")})
        db.add_surprise(co.id, {"staff_id": co.ids[phone], "shift_day": TODAY, "due_at": at("10:30")})
        db.set_roster(co.id, co.ids[phone], TODAY, {"off": 1}, "Olga (Owner)", at("08:00"))
        db.add_user(co.id, {"name": f"U{i}", "role": "hr", "phone": phone})


def _queries(monkeypatch, co) -> dict[str, int]:
    asked, real = [], pg._run
    with monkeypatch.context() as m:
        m.setattr(pg, "_run", lambda sql, args: asked.append(sql) or real(sql, args))
        out = {}
        for name in SCREENS:
            for q in ({}, {"status": "all"}) if name == "leave" else ({"each": "1"},) if name == "person" else ({},):
                ctx = co.owner()
                asked.clear()
                show(name, ctx, **q)
                out[f"{name} {q or ''}"] = len(asked)
    return out


def test_60_people_cost_as_many_queries_as_5(co, monkeypatch):
    _crowd(co, 5)
    few = _queries(monkeypatch, co)
    _crowd(co, 60)
    many = _queries(monkeypatch, co)
    assert many == few and max(many.values()) < 40
