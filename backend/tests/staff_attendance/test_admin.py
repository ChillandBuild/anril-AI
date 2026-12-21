"""What the page can change, on a real, empty Postgres: logins, adding back, reviews, offices. The recorded calls of the old app
(golden.py) cover the rest."""
from types import SimpleNamespace

import pytest

from app.staff_attendance import access, admin, clock, db, drive, links, selfies, wa
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")
TODAY = "2027-03-10"  # a Wednesday
ASHA, BALA = "919800000001", "919800000002"


@pytest.fixture
def co(monkeypatch):
    """Offices North (staff Asha, manager Mano) and South (staff Bala). co.owner(), co.hr(), co.manager() = that person's ctx."""
    pgtest.start()
    pgtest.empty()
    out = []
    monkeypatch.setattr(clock, "now", lambda: clock.unix_at(TODAY, "12:00"))
    monkeypatch.setattr(wa, "_deliver", lambda _company, payload: out.append(payload) or True)
    monkeypatch.setattr(links, "BASE", "https://anril.test")
    cid = db.add_company("tenant-a", "Asha Traders", "PN_A")
    north, south = (db.add_branch(cid, {"name": n, "lat": 11.0, "lng": 77.0}) for n in ("North", "South"))
    for phone, name, office in ((ASHA, "Asha", north), (BALA, "Bala", south)):
        db.add_staff(cid, {"phone": phone, "name": name, "branch_id": office, "joined_on": "2027-01-01"})
    logins = {
        "owner": db.add_user(cid, {"name": "Olga", "role": "owner", "anril_user_id": "u-owner"}),
        "hr": db.add_user(cid, {"name": "Hema", "role": "hr", "anril_user_id": "u-hr"}),
        "manager": db.add_user(cid, {"name": "Mano", "role": "branch_manager", "branch_id": north, "phone": "919800000020"}),
    }
    other = db.add_company("tenant-b", "Other", "PN_B")
    stranger = db.add_user(other, {"name": "Xavier", "role": "hr", "phone": "919800000099"})
    ctx = {k: (lambda uid=uid: access.Ctx(db.user_by_id(uid), db.company_by_id(cid))) for k, uid in logins.items()}
    return SimpleNamespace(id=cid, other=other, out=out, north=north, south=south, logins=logins, stranger=stranger, **ctx,
                           staff=lambda phone=ASHA: db.staff_by_phone_any(cid, phone),
                           login=lambda name: next((u for u in db.users(cid) if u["name"] == name), None),
                           log=lambda: [(c["what"], c["target"], c["old_value"], c["new_value"]) for c in db.changes(cid)])


def mark(co, phone=ASHA, **more) -> int:
    return db.add_mark(co.id, {"staff_id": co.staff(phone)["id"], "kind": "in", "shift_day": TODAY, "at": clock.now(), "status": "Late",
                               "review": "needs_review", **more})


# ---------- logins ----------

def test_a_login_is_an_anril_team_member_or_a_whatsapp_number_or_both(co):
    assert admin.add_user(co.owner(), {"name": "Nobody", "role": "hr"}) == "Pick a team member or give a WhatsApp number."
    assert admin.add_user(co.owner(), {"name": "", "role": "hr", "anril_user_id": "u-1"})
    assert admin.add_user(co.owner(), {"name": "Ravi", "role": "hr", "phone": "12345"})
    assert admin.add_user(co.owner(), {"name": "Ravi", "role": "hr", "anril_user_id": "u-1", "phone": "+91 98000 00031"}) is None
    assert admin.add_user(co.owner(), {"name": "Sita", "role": "branch_manager", "branch_id": str(co.south), "phone": "919800000032"}) is None
    ravi, sita = co.login("Ravi"), co.login("Sita")
    assert (ravi["anril_user_id"], ravi["phone"], ravi["role"], ravi["branch_id"]) == ("u-1", "919800000031", "hr", None)
    assert (sita["anril_user_id"], sita["role"], sita["branch_id"]) == (None, "branch_manager", co.south)
    assert [w[:2] for w in co.log()] == [("Login added", "Sita"), ("Login added", "Ravi")]


def test_the_same_person_twice_is_refused_also_when_switched_off(co):
    ctx = co.owner()
    assert "Hema" in admin.add_user(ctx, {"name": "Again", "role": "hr", "anril_user_id": "u-hr"})
    assert "Mano" in admin.update_user(ctx, {"id": str(co.logins["hr"]), "phone": "919800000020"})
    assert admin.user_active(ctx, {"id": str(co.logins["manager"]), "on": "0"}) is None
    assert "Mano" in admin.add_user(ctx, {"name": "Again", "role": "hr", "phone": "91 98000 00020"})
    assert co.login("Again") is None and co.login("Hema")["phone"] in (None, "")


def test_a_branch_manager_needs_an_office_of_this_company(co):
    foreign = db.add_branch(co.other, {"name": "Theirs", "lat": 1, "lng": 1})
    for branch_id in ("", "999", str(foreign)):
        form = {"name": "Sita", "role": "branch_manager", "branch_id": branch_id, "phone": "919800000032"}
        assert admin.add_user(co.owner(), form) and co.login("Sita") is None


def test_the_owner_role_goes_to_no_second_anril_login(co):
    assert admin.add_user(co.owner(), {"name": "Two", "role": "owner", "anril_user_id": "u-2"})
    assert admin.update_user(co.owner(), {"id": str(co.logins["hr"]), "role": "owner"})
    assert co.login("Two") is None and co.login("Hema")["role"] == "hr"


def test_of_themself_only_the_whatsapp_number_and_the_anril_owner_stays_on(co):
    two = access.Ctx(db.user_by_id(db.add_user(co.id, {"name": "Two", "role": "owner", "phone": "919800000033"})), db.company_by_id(co.id))
    me = {"id": str(co.logins["owner"])}
    assert admin.user_active(two, {**me, "on": "0"}) and admin.update_user(two, {**me, "role": "hr"})
    assert admin.user_active(co.owner(), {**me, "on": "0"})
    assert admin.update_user(co.owner(), {**me, "role": "hr", "name": "X"}) is None and not co.log()
    assert admin.update_user(co.owner(), {**me, "role": "hr", "phone": "98000 00055"}) is None
    olga = co.login("Olga")
    assert (olga["active"], olga["role"], olga["phone"]) == (1, "owner", "919800000055") and len(co.log()) == 1


def test_changing_someone_elses_login(co):
    ctx, hema = co.owner(), {"id": str(co.logins["hr"])}
    assert admin.update_user(ctx, {**hema, "role": "branch_manager", "branch_id": str(co.south), "phone": "+91 98000 00044"}) is None
    u = co.login("Hema")
    assert (u["role"], u["branch_id"], u["phone"], u["anril_user_id"]) == ("branch_manager", co.south, "919800000044", "u-hr")
    assert co.log()[0][:2] == ("Login changed", "Hema")
    lines = len(co.log())
    assert admin.update_user(ctx, {**hema, "name": "Hema"}) is None and len(co.log()) == lines  # nothing changed, nothing logged
    assert admin.update_user(ctx, {"id": str(co.logins["manager"]), "phone": ""}) == "Pick a team member or give a WhatsApp number."
    for action in (admin.update_user, admin.user_active):
        assert action(ctx, {"id": str(co.stranger), "on": "0", "name": "X"})
    assert db.user_by_id(co.stranger)["name"] == "Xavier"


def test_a_login_switched_off_and_on_again(co):
    who = {"id": str(co.logins["hr"])}
    assert admin.user_active(co.owner(), {**who, "on": "0"}) is None and not co.login("Hema")["active"]
    assert admin.user_active(co.owner(), {**who, "on": "1"}) is None and co.login("Hema")["active"]
    assert len(co.log()) == 2


# ---------- staff ----------

def test_removed_kept_and_added_back(co):
    ctx, asha = co.owner(), {"id": str(co.staff()["id"])}
    assert admin.staff_active(ctx, {**asha, "on": "0", "last_day": "2027-03-20"}) is None and co.staff()["active"] == 1  # comes until then
    assert admin.staff_active(ctx, {**asha, "on": "1"}) is None and co.staff()["left_on"] is None
    assert admin.staff_active(ctx, {**asha, "on": "0", "last_day": "2027-03-05"}) is None and co.staff()["active"] == 0
    assert "2027-03-05" in admin.staff_active(ctx, {**asha, "on": "1", "joined_on": "2027-03-05"})
    assert admin.staff_active(ctx, {**asha, "on": "1"}) is None
    assert (co.staff()["joined_on"], co.staff()["active"], co.staff()["left_on"]) == (TODAY, 1, None)
    assert [(p["joined_on"], p["left_on"]) for p in db.staff_periods(co.id)] == [("2027-01-01", "2027-03-05")]


def test_a_branch_manager_reaches_only_their_own_office(co):
    ctx, bala = co.manager(), {"id": str(co.staff(BALA)["id"])}
    for on in ("0", "1"):
        assert admin.staff_active(ctx, {**bala, "on": on}) == "Person not found."
    assert admin.staff_active(ctx, {"id": str(co.staff()["id"]), "on": "0"}) is None
    assert co.staff(BALA)["active"] == 1 and co.staff()["left_on"] == TODAY


def test_a_new_person_gets_the_welcome_and_ctx_knows_how_it_went(co, monkeypatch):
    ctx = co.owner()
    assert admin.add_staff(ctx, {"name": "Chitra", "phone": "+91 98000 00003", "weekly_off": ""}) is None
    assert ctx.welcomes == ["sent"] and co.out[0]["template"]["name"] == "staff_welcome" and co.staff("919800000003")["welcome"] == "sent"
    monkeypatch.setattr(wa, "_deliver", lambda *_: False)
    assert admin.add_staff(ctx, {"name": "Devi", "phone": "919800000004", "weekly_off": ""}) is None and ctx.welcomes == ["sent", "failed"]


def test_a_failure_half_way_keeps_nothing_of_the_person(co, monkeypatch):
    def boom(*_, **__):
        raise RuntimeError("boom")
    monkeypatch.setattr(db, "set_staff", boom)  # the salary is saved after the person
    with pytest.raises(RuntimeError):
        admin.add_staff(co.owner(), {"name": "Paid", "phone": "919800000005", "weekly_off": "", "monthly_salary": "20000"})
    assert co.staff("919800000005") is None and not co.log() and not co.out


@pytest.mark.parametrize("salary", ["abc", "-1", "inf", "nan"])
def test_a_salary_that_is_no_number_is_refused_and_a_managers_is_never_read(co, salary):
    form = {"name": "Eva", "phone": "919800000006", "weekly_off": "", "monthly_salary": salary}
    assert admin.add_staff(co.owner(), form) and co.staff("919800000006") is None
    assert admin.add_staff(co.manager(), {**form, "monthly_salary": "50000"}) is None
    assert not co.staff("919800000006")["monthly_salary"]


# ---------- marks ----------

def test_a_review_is_logged_once_and_only_for_the_own_office(co):
    ours, theirs = mark(co, flags="Not on office WiFi"), mark(co, BALA)
    ctx = co.manager()
    assert admin.review(ctx, {"id": str(theirs), "d": "approved"})
    assert db.mark(co.id, theirs)["review"] == "needs_review" and not co.log()
    for _ in range(2):  # pressed twice
        assert admin.review(ctx, {"id": str(ours), "d": "rejected"}) is None
    m = db.mark(co.id, ours)
    assert (m["review"], m["reviewed_by"], m["reviewed_at"]) == ("rejected", "Mano (Branch manager)", clock.now())
    assert len(co.log()) == 1


def test_no_one_reviews_their_own_check_in(co):
    db.add_staff(co.id, {"phone": "919800000020", "name": "Mano", "branch_id": co.north, "joined_on": "2027-01-01"})
    own = mark(co, "919800000020", flags="5 km from the office")
    assert admin.review(co.manager(), {"id": str(own), "d": "approved"}) == "Your own check-in is reviewed by someone else."
    assert db.mark(co.id, own)["review"] == "needs_review" and not co.log()
    assert admin.review(co.owner(), {"id": str(own), "d": "approved"}) is None


def test_a_selfie_opens_only_for_the_own_company_and_office(co, monkeypatch):
    monkeypatch.setattr(selfies, "load", lambda _company, m: b"photo of %d" % m["id"])
    ours, theirs = mark(co), mark(co, BALA)
    assert admin.selfie_bytes(co.manager(), ours) == b"photo of %d" % ours and admin.selfie_bytes(co.owner(), theirs)
    stranger = access.Ctx(db.user_by_id(co.stranger), db.company_by_id(co.other))
    assert admin.selfie_bytes(co.manager(), theirs) is None and admin.selfie_bytes(stranger, ours) is None


# ---------- offices, holidays, Drive ----------

def test_office_qr_and_its_screen_link(co):
    north = {"id": str(co.north)}
    for _ in range(2):
        assert admin.set_branch_qr(co.owner(), {**north, "on": "1"}) is None
    assert db.branch(co.id, co.north)["qr_on"] == 1 and co.log() == [("Office QR turned on", "North", "off", "on")]
    assert admin.new_screen_link(co.owner(), north) is None
    old = db.branch(co.id, co.north)["qr_secret"]
    assert admin.new_screen_link(co.owner(), north) is None and old and db.branch(co.id, co.north)["qr_secret"] != old
    assert co.log()[0] == ("Office screen link renewed", "North", "", "old link stopped")
    for action in (admin.set_branch_qr, admin.new_screen_link, admin.delete_branch):
        assert action(co.owner(), {"id": "999", "on": "1"}) == "Office not found."


def test_a_deleted_office_leaves_its_staff(co):
    assert admin.delete_branch(co.owner(), {"id": str(co.north)}) is None
    assert db.branch(co.id, co.north) is None and co.staff()["active"] == 1 and co.log()[0][:2] == ("Office deleted", "North")


def test_holiday_deleted_and_drive_disconnected(co, monkeypatch):
    db.add_holiday(co.id, "2027-04-14", "Tamil New Year")
    assert admin.delete_holiday(co.owner(), {"day": "2027-04-14"}) is None and not db.holidays(co.id)
    assert admin.delete_holiday(co.owner(), {"day": "2027-04-14"}) == "Holiday not found."
    gone = []
    monkeypatch.setattr(drive, "disconnect", gone.append)
    db.save_settings(co.id, {"drive_email": "asha@example.com"})
    assert admin.disconnect_drive(co.owner()) is None and gone == [co.id]
    assert co.log()[0][:2] == ("Google Drive disconnected", "asha@example.com") and len(co.log()) == 2


def test_a_decision_made_meanwhile_is_not_overturned_from_an_old_screen(co):
    m = mark(co, flags="Not on office WiFi")
    assert admin.review(co.owner(), {"id": str(m), "d": "approved"}) is None
    assert admin.review(co.hr(), {"id": str(m), "d": "rejected"}) == "Already approved by Olga (Owner)."
    assert db.mark(co.id, m)["review"] == "approved" and len(co.log()) == 1


def test_a_branch_manager_keeps_an_hr_level_person_hr_and_does_not_cancel_their_leave(co):
    asha = co.staff()
    level = lambda name: db.add_staff(co.id, {**{k: asha[k] for k in ("phone", "name", "branch_id", "joined_on")}, "level": name})
    level("hr")
    form = {"phone": ASHA, "name": "Asha K", "level": "hr", "weekly_off": "", "branch_id": str(co.north)}
    assert admin.add_staff(co.manager(), form) is None
    assert (co.staff()["name"], co.staff()["level"]) == ("Asha K", "hr")
    level("staff")
    assert admin.add_staff(co.manager(), form) is None and co.staff()["level"] == "staff"  # but never made HR by them
    level("hr")
    lv = db.add_leave(co.id, {"staff_id": asha["id"], "from_day": TODAY, "to_day": TODAY, "type": "Casual leave", "status": "approved", "requested_at": clock.now()})
    assert admin.cancel_leave(co.manager(), {"id": str(lv), "reason": "not needed"}) == "Only the owner or HR can cancel this person's leave."
    assert admin.cancel_leave(co.hr(), {"id": str(lv), "reason": "not needed"}) is None


def test_settings_sent_in_part_keep_the_rest(co):
    db.save_settings(co.id, {"selfie_on": 0, "remind_out_min": 45, "summary_to": "919800000077", "keep_selfie_days": 90})
    before = db.company_by_id(co.id)
    assert admin.save_settings(co.owner(), {"partial": "1", "summary_morning": "08:30", "summary_evening": before["summary_evening"]}) is None
    after = db.company_by_id(co.id)
    assert after["summary_morning"] == "08:30"
    assert {k: after[k] for k in admin._SWITCHES + admin._KEPT if k != "summary_morning"} == \
           {k: before[k] for k in admin._SWITCHES + admin._KEPT if k != "summary_morning"}
