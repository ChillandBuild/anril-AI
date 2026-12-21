"""The staff member's own dashboard: the one-time link, the session, and that nobody ever sees or cancels another person's
things. The recorded calls of the old app (golden.py) cover the link message."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app.staff_attendance import clock, db, links, selfies, staffview, tokens, wa
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")

ASHA, BALA, OWNER = "919800000001", "919800000002", "919800000009"
TODAY = "2027-03-10"  # a Wednesday
NOW = clock.unix_at(TODAY, "11:00")


@pytest.fixture
def co(monkeypatch):
    pgtest.start()
    pgtest.empty()
    at, out = [NOW], []
    monkeypatch.setattr(clock, "now", lambda: at[0])
    monkeypatch.setattr(links, "BASE", "https://anril.test")
    monkeypatch.setattr(wa, "_deliver", lambda _company, payload: out.append(payload) or True)
    cid = db.add_company("tenant-a", "Asha Traders", "PN_A")
    db.save_settings(cid, {"owner_to": OWNER})
    for phone, name, lang in ((ASHA, "Asha", "en"), (BALA, "Bala", "ta")):
        db.add_staff(cid, {"phone": phone, "name": name, "joined_on": "2027-01-01", "lang": lang, "consent_at": NOW})
    return SimpleNamespace(id=cid, out=out, row=lambda: db.company_by_id(cid), staff=lambda phone=ASHA: db.staff_by_phone_any(cid, phone),
                           later=lambda minutes: at.__setitem__(0, NOW + minutes * 60))


def token_for(co, phone=ASHA) -> str:
    link = staffview.new_link(co.row(), co.staff(phone))
    assert link.startswith("https://anril.test/attendance/me/")
    return link.rpartition("/")[2]


def view(co, phone=ASHA) -> dict:
    return staffview.from_session(staffview.open_session(token_for(co, phone)))


def add_leave(co, phone=ASHA, day="2027-03-20", **more) -> int:
    return db.add_leave(co.id, {"staff_id": co.staff(phone)["id"], "from_day": day, "to_day": day, "requested_at": NOW, **more})


def add_request(co, phone=ASHA, **more) -> int:
    return db.add_request(co.id, {"staff_id": co.staff(phone)["id"], "kind": "permission", "day": TODAY, "from_time": "15:00",
                                  "to_time": "16:00", "reason": "Bank", "requested_at": NOW, **more})


# ---------- the link and the session ----------

def test_a_link_opens_one_session_for_its_own_person(co):
    token = token_for(co)
    session = staffview.open_session(token)
    sv = staffview.from_session(session)
    assert (sv["company"]["id"], sv["staff"]["name"], sv["lang"]) == (co.id, "Asha", "en")
    assert db.link(token)["used_at"] == NOW and staffview.open_session(token) is None
    assert view(co, BALA)["tr"]("dash.cancel") == "ரத்து செய்"


def test_what_the_link_shows_does_not_use_it_up(co):
    token = token_for(co)
    page = staffview.link_page(token)
    assert page == staffview.link_page(token) == {
        "state": "ready", "lang": "en", "title": "My dashboard", "hello": "Hi Asha",
        "text": "Tap the button to open your attendance. Only you can see it.", "button": "Open my dashboard"}
    db.set_company(co.id, {"status": "suspended"})
    paused = staffview.link_page(token)
    assert (paused["state"], paused["title"], paused["button"]) == ("paused", "My dashboard", "") and "Asha Traders" in paused["text"]
    db.set_company(co.id, {"status": "active"})
    assert staffview.open_session(token) and staffview.link_page(token)["state"] == "ended"


def test_an_ended_link_speaks_the_persons_language(co):
    token = token_for(co, BALA)
    co.later(5.1)
    mine, unknown = staffview.link_page(token), staffview.link_page("nothing")
    assert (mine["state"], mine["lang"], unknown["state"], unknown["lang"]) == ("ended", "ta", "ended", "en")
    assert unknown["title"] == "Your dashboard has closed" and "30 minutes" in unknown["text"] and mine["text"] != unknown["text"]


def test_two_taps_at_once_open_one_session(co):
    token = token_for(co)
    with ThreadPoolExecutor(6) as pool:
        assert sum(s is not None for s in pool.map(staffview.open_session, [token] * 6)) == 1


def test_a_link_works_five_minutes_and_only_if_it_is_a_dashboard_link(co):
    late, on_time = token_for(co), token_for(co)
    co.later(5)
    assert staffview.open_session(on_time)
    co.later(5.1)
    assert staffview.open_session(late) is None and db.link(late)["used_at"] is None
    db.add_link("leave-link", co.id, co.staff()["id"], "leave", NOW + 9999)
    assert staffview.open_session("leave-link") is None and staffview.open_session("nothing") is None


def test_the_session_closes_after_thirty_minutes(co):
    session = staffview.open_session(token_for(co))
    co.later(30)
    assert staffview.from_session(session)
    co.later(30.1)
    assert staffview.from_session(session) is None


def test_a_text_made_for_something_else_or_changed_is_no_session(co):
    who = {"company": co.id, "staff": co.staff()["id"]}
    assert staffview.from_session(tokens.seal(who, "drive-connect", 600)) is None
    session = staffview.open_session(token_for(co))
    flipped = session[:30] + ("A" if session[30] != "A" else "B") + session[31:]
    assert [staffview.from_session(x) for x in (flipped, "", None, "x")] == [None] * 4


@pytest.mark.parametrize("change", [
    lambda co: db.set_staff_active(co.id, co.staff()["id"], False),
    lambda co: db.set_staff_left(co.id, co.staff()["id"], "2027-03-09", "2027-03-08"),  # their last day has passed
    lambda co: db.set_staff(co.id, co.staff()["id"], {"consent_at": None}),
    lambda co: db.save_settings(co.id, {"staff_dash_on": 0}),
    lambda co: db.set_company(co.id, {"status": "suspended"}),
], ids=["removed", "left", "no consent", "dashboard off", "company paused"])
def test_the_dashboard_closes_at_once(co, change):
    session, unused = staffview.open_session(token_for(co)), token_for(co)
    change(co)
    assert staffview.from_session(session) is None
    assert staffview.open_session(unused) is None and db.link(unused)["used_at"] is None  # refused, not used up
    assert staffview.link_page(unused)["state"] in ("ended", "paused")  # no button that can only fail


def test_the_last_working_day_itself_still_counts(co):
    db.set_staff_left(co.id, co.staff()["id"], TODAY, TODAY)
    assert view(co)


# ---------- only their own ----------

def test_cancelling_own_leave_and_request(co):
    lv, rq = add_leave(co), add_request(co)
    sv = view(co)
    assert staffview.cancel_leave(sv, lv) == "Cancelled: Casual leave, 20 Mar."
    assert staffview.cancel_request(sv, rq) == "Cancelled: Permission, 10 Mar · 3:00 PM–4:00 PM (1 h)."
    assert db.leave_by_id(co.id, lv)["status"] == db.request_by_id(co.id, rq)["status"] == "cancelled"
    assert [m["to"] for m in co.out] == [OWNER, OWNER]
    assert [c["what"] for c in db.changes(co.id)] == ["Permission cancelled by staff", "Leave cancelled by staff"]


def test_another_person_s_leave_and_request_are_not_found(co):
    lv, rq = add_leave(co, BALA), add_request(co, BALA)
    other = db.add_company("tenant-b", "Other Co", "PN_B")
    db.add_staff(other, {"phone": ASHA, "name": "Zoya"})
    zoya = db.staff_by_phone(other, ASHA)["id"]
    theirs = db.add_leave(other, {"staff_id": zoya, "from_day": TODAY, "to_day": TODAY, "requested_at": NOW})
    sv = view(co)
    assert {staffview.cancel_leave(sv, i) for i in (lv, theirs, 999)} == {sv["tr"]("lv.notFound")}
    assert {staffview.cancel_request(sv, i) for i in (rq, 999)} == {sv["tr"]("rq.notFound")}
    untouched = db.leave_by_id(co.id, lv), db.request_by_id(co.id, rq), db.leave_by_id(other, theirs)
    assert [x["status"] for x in untouched] == ["pending"] * 3
    assert not co.out and not db.changes(co.id)


def test_what_is_decided_can_not_be_cancelled(co):
    lv = add_leave(co, status="approved")
    assert staffview.cancel_leave(view(co), lv) == view(co)["tr"]("lv.cantCancel", status="approved")
    assert db.leave_by_id(co.id, lv)["status"] == "approved"


def test_only_their_own_selfie(co, monkeypatch):
    monkeypatch.setattr(selfies, "_store", lambda: SimpleNamespace(download=lambda path: f"photo {path}".encode()))
    a, b = (db.add_mark(co.id, {"staff_id": co.staff(p)["id"], "kind": "in", "shift_day": TODAY, "at": NOW, "status": "Present",
                               "selfie_file": f"{p}.jpg"})
            for p in (ASHA, BALA))
    sv = view(co)
    assert staffview.selfie(sv, a) == f"photo {ASHA}.jpg".encode()
    assert staffview.selfie(sv, b) is None and staffview.selfie(sv, 999) is None
    db.update_mark(co.id, a, {"selfie_deleted": 1})
    assert staffview.selfie(sv, a) is None


def test_the_leave_form_link(co):
    link = db.link(staffview.leave_link(view(co)).removeprefix("https://anril.test/attendance/l/"))
    assert (link["kind"], link["staff_id"], link["expires_at"]) == ("leave", co.staff()["id"], NOW + 300)


# ---------- the page ----------

def test_the_page_is_about_them_only(co):
    lv, old, rq = add_leave(co), add_leave(co, day="2026-12-01", status="approved"), add_request(co, status="approved")
    add_leave(co, BALA), add_request(co, BALA)
    page = staffview.home(view(co))
    assert (page["hello"], page["month"], page["day"], page["detail"]) == ("Hi Asha", "2027-03", None, None)
    assert page["note"] == "Asha Traders · only you can see this page · 10 Mar 2027"
    assert page["calendar"]["title"] == "Asha · Mar 2027"
    assert page["leaves"] == [{"id": lv, "type": "Casual leave", "dates": "20 Mar", "status": "pending",
                               "status_text": "Waiting", "can_cancel": True}]
    assert page["requests"] == [{"id": rq, "what": "Permission, 10 Mar · 3:00 PM–4:00 PM (1 h)", "reason": "Bank", "status": "approved",
                                 "status_text": "Approved", "can_cancel": False}]
    assert old and page["can_apply"] and page["salary"] is None
    casual = next(r for r in page["balance"]["rows"] if r["type"] == "Casual leave")
    assert casual == {"type": "Casual leave", "left": 12, "taken": 0} and page["balance"]["year"] == "2027"


def test_a_picked_day_brings_its_month_and_details(co):
    page = staffview.home(view(co), "2027-01", "2027-02-01")
    assert (page["month"], page["day"], page["detail"]["title"]) == ("2027-02", "2027-02-01", "1 Feb 2027 · details")
    assert staffview.home(view(co), "2027-01")["month"] == "2027-01"
    nonsense = staffview.home(view(co), "2027-13", "2027-02-31")
    assert (nonsense["month"], nonsense["day"]) == ("2027-03", None)


def test_salary_only_when_the_company_shows_it(co):
    db.set_staff(co.id, co.staff()["id"], {"monthly_salary": 28000})
    db.save_settings(co.id, {"staff_salary_on": 1})
    shown = staffview.home(view(co))["salary"]
    assert "Mar 2027" in shown and "₹" in shown and "*" not in shown
    db.save_settings(co.id, {"salary_on": 0})
    assert staffview.home(view(co))["salary"] is None


def test_unpaid_days_and_switched_off_leave_and_every_word_in_tamil(co):
    add_leave(co, BALA, day="2027-03-09", type="Loss of pay", status="approved")
    db.save_settings(co.id, {"leave_on": 0})
    sv = view(co, BALA)
    page = staffview.home(sv)
    assert page["balance"]["loss_of_pay"] == sv["tr"]("dash.lop", n=1) and not page["can_apply"]
    english = view(co)["tr"]
    assert [key for key, text in page["texts"].items() if text in (key, english(key))] == ["day.map"]  # "Map" is said in English
