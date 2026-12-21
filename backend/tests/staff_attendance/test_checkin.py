"""The check-in page, the leave form and the surprise checks on a real, empty Postgres: the limits of a link to the second, two
sends at once, whatever a stranger can put in the body, the photo storage being down. The recorded calls of the old app
(golden.py) cover the rest."""
import base64
import io
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from app.staff_attendance import checkin, clock, db, links, selfies, surprise, wa
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")

ASHA, TAMIL, BOSS = "919800000001", "919800000002", "919800000009"
NOW = clock.unix_at("2027-01-20", "09:20")  # a Wednesday
OFFICE = {"lat": 11.0169, "lng": 76.9559}
HERE, FAR = {**OFFICE, "accuracy": 10}, {"lat": 11.0375, "lng": 76.9558, "accuracy": 10}
OFFICE_IP, HOME_IP = "203.0.113.10", "198.51.100.7"
EXPIRED = "This link has expired or was already used. Send Hi on WhatsApp for a new one."
NO_SELFIE = "Selfie missing. Take the selfie, then press the button again."


class Bucket(dict):
    def upload(self, path, photo, _options):
        self[path] = photo


@pytest.fixture
def co(monkeypatch):
    """A company with one office and two people. co.at = the clock, co.out = the messages sent, co.photos = the storage."""
    pgtest.start()
    pgtest.empty()
    c = SimpleNamespace(at=NOW, out=[], photos=Bucket())
    monkeypatch.setattr(clock, "now", lambda: c.at)
    monkeypatch.setattr(wa, "_deliver", lambda _company, payload: c.out.append(payload) or True)
    monkeypatch.setattr(selfies, "_store", lambda: c.photos)
    monkeypatch.setattr(links, "BASE", "https://anril.example.com")
    c.id = db.add_company("tenant-a", "Asha Traders", "PN_A")
    db.save_settings(c.id, {"alert_to": BOSS, "alerts_on": 1, "selfie_on": 1, "wifi_check_on": 1, "surprise_on": 0})
    db.touch_contact(c.id, BOSS, NOW)
    c.office = db.add_branch(c.id, {"name": "Main", **OFFICE, "office_ips": OFFICE_IP})
    for phone, name, lang in ((ASHA, "Asha", "en"), (TAMIL, "Tamilselvi", "ta")):
        db.add_staff(c.id, {"phone": phone, "name": name, "branch_id": c.office, "joined_on": "2027-01-01", "lang": lang})
        db.set_staff(c.id, db.staff_by_phone_any(c.id, phone)["id"], {"last_msg_at": NOW})
    c.staff = lambda phone=ASHA: db.staff_by_phone_any(c.id, phone)
    c.marks = lambda: db.marks_of_day(c.id, c.staff()["id"], "2027-01-20")
    return c


def link(co, kind="in", phone=ASHA, minutes=checkin.CHECK_LINK_MIN) -> str:
    token = f"{kind}-{len(phone)}-{phone}-{co.at}"
    db.add_link(token, co.id, co.staff(phone)["id"], kind, co.at + minutes * 60)
    return token


def jpeg() -> str:
    out = io.BytesIO()
    Image.new("RGB", (240, 320), "gray").save(out, "JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


def sent(co, phone=ASHA) -> list[str]:
    return [m["text"]["body"] for m in co.out if m["to"] == phone and m["type"] == "text"]


# ---------- sending ----------

def test_check_in_and_out(co):
    r = checkin.submit(link(co), {"photo": jpeg(), **HERE, "readings": 4}, OFFICE_IP)
    assert r == {"ok": True, "message": "✅ Checked in at 09:20 AM."}
    assert sent(co) == ["✅ Checked in at 09:20 AM.\nOn time. Have a good day!"] and not sent(co, BOSS)
    [mark] = co.marks()
    assert (mark["status"], mark["flags"], mark["review"], mark["gps_readings"], mark["ip"]) == ("Present", "", "ok", 4, OFFICE_IP)
    assert mark["selfie_file"] == f"{co.id}/{NOW}-{co.staff()['id']}-in.jpg"
    Image.open(io.BytesIO(co.photos[mark["selfie_file"]])).verify()
    co.at = clock.unix_at("2027-01-20", "18:35")
    r = checkin.submit(link(co, "out"), {"photo": jpeg(), **HERE, "lat": 11.01691}, OFFICE_IP)
    assert r == {"ok": True, "message": "✅ Checked out at 06:35 PM. Worked today: 9 h 15 min."}
    first, last = co.marks()
    assert first["closed"] == 1 and last["in_mark_id"] == first["id"]


def test_two_sends_at_the_same_moment_give_one_mark(co, monkeypatch):
    """Even without taking turns (two servers): the link can be used up only once."""
    token, ready, real, answers = link(co), threading.Barrier(2, timeout=10), db.use_link, []
    monkeypatch.setattr(db, "serial", lambda _key: threading.Lock())
    monkeypatch.setattr(db, "use_link", lambda *args: (ready.wait(), real(*args))[1])
    body = {"photo": jpeg(), **HERE}
    sends = [threading.Thread(target=lambda: answers.append(checkin.submit(token, body, OFFICE_IP))) for _ in range(2)]
    for s in sends:
        s.start()
    for s in sends:
        s.join()
    assert sorted(a["ok"] for a in answers) == [False, True] and len(co.marks()) == 1 and len(sent(co)) == 1
    assert {"ok": False, "message": EXPIRED} in answers


def test_a_second_tap_waits_for_the_first_and_is_told(co):
    token, body, answers = link(co), {"photo": jpeg(), **HERE}, []
    taps = [threading.Thread(target=lambda: answers.append(checkin.submit(token, body, OFFICE_IP))) for _ in range(4)]
    for tap in taps:
        tap.start()
    for tap in taps:
        tap.join()
    assert sorted(a["ok"] for a in answers) == [False, False, False, True] and len(co.marks()) == len(sent(co)) == len(co.photos) == 1


def test_link_not_opened_works_two_minutes_to_the_second(co):
    token, body = link(co), {"photo": jpeg(), **HERE}
    co.at = NOW + 121
    assert checkin.submit(token, body, OFFICE_IP) == {"ok": False, "message": EXPIRED}
    assert checkin.page(token, OFFICE_IP)["state"] == "expired" and db.link(token)["opened_at"] is None  # too late to start the grace
    co.at = NOW + 120
    assert checkin.submit(token, body, OFFICE_IP)["ok"]


@pytest.mark.parametrize("opened", [60, 120])
def test_opened_in_time_works_five_minutes_more(co, opened):
    token, body = link(co), {"photo": jpeg(), **HERE}
    co.at = NOW + opened
    assert checkin.page(token, OFFICE_IP)["state"] == "open"
    co.at += 30
    checkin.page(token, OFFICE_IP)  # opening it again does not start it anew
    assert db.link(token)["opened_at"] == NOW + opened
    co.at = NOW + opened + 301
    assert checkin.submit(token, body, OFFICE_IP) == {"ok": False, "message": EXPIRED} and not co.marks()
    co.at -= 1
    assert checkin.submit(token, body, OFFICE_IP)["ok"]


def test_paused_company_opens_and_saves_nothing(co):
    token, form = link(co), link(co, "leave", TAMIL, checkin.LEAVE_LINK_MIN)
    db.set_company(co.id, {"status": "suspended"})
    text = "Attendance for Asha Traders is paused for now. Please tell your manager."
    assert checkin.page(token, OFFICE_IP) == {"state": "paused", "lang": "en", "title": "Asha Traders", "text": text}
    assert checkin.place_check(token, HERE) == {"ok": False, "paused": True, "text": text}
    assert checkin.submit(token, {"photo": jpeg(), **HERE}, OFFICE_IP) == {"ok": False, "message": text}
    assert checkin.leave_page(form)["state"] == "paused" and checkin.leave_page(form)["lang"] == "ta"
    assert not checkin.leave_submit(form, {"type": "Casual leave", "from_day": "2027-01-21"})["ok"]
    assert not co.marks() and not co.out and not db.leaves(co.id)
    assert not db.link(token)["opened_at"] and not db.link(token)["used_at"] and not db.link(form)["used_at"]


def test_refused_outside_the_office(co):
    db.save_settings(co.id, {"refuse_outside": 1})
    token = link(co)
    assert checkin.place_check(token, FAR) == {"ok": True, "state": "outside", "icon": "❌",
                                               "text": "Outside office: 2.3 km from Main. A check-in from here will not be accepted."}
    r = checkin.submit(token, {"photo": jpeg(), **FAR}, OFFICE_IP)
    assert not r["ok"] and "retry" not in r and r["message"].startswith("❌ Check-in not accepted. You are 2.3 km away from Main.")
    [mark] = co.marks()
    assert (mark["status"], mark["review"], mark["reviewed_by"], mark["flags"]) == (
        "Rejected", "rejected", "System (too far from office)", "2.3 km from Main")
    assert sent(co, BOSS) == ["⚠️ Attendance alert: Asha: 2.3 km from Main at check-in (09:20 AM). Rejected."]
    assert db.open_check_in(co.id, co.staff()["id"], NOW) is None
    db.save_settings(co.id, {"refuse_outside": 0})
    co.at += 60
    assert not checkin.submit(link(co), {"photo": jpeg(), **FAR}, HOME_IP)["ok"]
    assert (co.marks()[-1]["status"], co.marks()[-1]["review"]) == ("Outside office", "needs_review")
    assert sent(co, BOSS)[1:] == ["⚠️ Attendance alert: Asha: 2.3 km from Main, not on office WiFi at check-in (09:21 AM). Needs review."]


# ---------- whatever a stranger sends ----------

@pytest.mark.parametrize("body", [
    None, [], "text", 7, True, {}, {"photo": None}, {"photo": ["data:image/jpeg;base64,AAAA"]}, {"photo": {"a": 1}}, {"photo": 5},
    {"photo": ""}, {"photo": "data:image/png;base64,AAAA"}, {"photo": "data:image/jpeg;base64,"}, {"photo": "data:image/jpeg;base64,AA AA"},
    {"photo": "data:image/jpeg;base64,AAAA\n"}, {"photo": "data:image/jpeg;base64," + "A" * checkin.MAX_PHOTO}])
def test_no_usable_selfie_is_asked_again(co, body):
    token = link(co)
    assert checkin.submit(token, body, OFFICE_IP) == {"ok": False, "retry": True, "message": NO_SELFIE}
    assert not db.link(token)["used_at"] and not co.marks()


@pytest.mark.parametrize("letters", ["A", "AAAA", "AA=A", "=", "A" * 4001])
def test_a_photo_that_cannot_be_read_is_flagged(co, letters):
    checkin.submit(link(co), {"photo": f"data:image/jpeg;base64,{letters}", **HERE}, OFFICE_IP)
    assert co.marks()[0]["flags"] == "Photo could not be read" and co.marks()[0]["selfie_file"]


NAN, INF, HUGE = float("nan"), float("inf"), 10 ** 400


@pytest.mark.parametrize("place", [
    {}, {"lat": None, "lng": 77}, {"lat": "x", "lng": 77}, {"lat": [11], "lng": 77}, {"lat": {}, "lng": {}}, {"lat": NAN, "lng": NAN},
    {"lat": INF, "lng": 1}, {"lat": HUGE, "lng": 1}, {"lat": 1e300, "lng": 1}, {"lat": 90.1, "lng": 1}, {"lat": 1, "lng": -180.1}])
def test_no_usable_location(co, place):
    db.save_settings(co.id, {"selfie_on": 0})
    token = link(co)
    assert checkin.place_check(token, place) == {"ok": False}
    r = checkin.submit(token, {**place, "accuracy": place.get("lat"), "readings": place.get("lat")}, OFFICE_IP)
    assert not r["ok"] and r["message"] == "🟠 Checked in at 09:20 AM. Sent to your manager for review."
    [mark] = co.marks()
    assert mark["flags"] == "No location" and [mark[k] for k in ("lat", "lng", "accuracy_m", "gps_readings", "distance_m")] == [None] * 5


@pytest.mark.parametrize("accuracy, stored", [
    (HUGE, 0), (INF, 0), (NAN, 0), ("x", 0), ([], 0), (True, 1), (None, 0), ("12.5", 13), (-3, 0), (1e300, 20_000_000), (12.4, 12)])
def test_odd_accuracy(co, accuracy, stored):
    db.save_settings(co.id, {"selfie_on": 0})
    token = link(co)
    assert checkin.place_check(token, {**OFFICE, "accuracy": accuracy})["state"] == ("unsure" if stored > 1000 else "inside")
    checkin.submit(token, {**OFFICE, "accuracy": accuracy, "readings": accuracy}, OFFICE_IP)
    [mark] = co.marks()
    assert mark["accuracy_m"] == stored and (mark["gps_readings"] or 0) == min(20, stored)


def test_true_is_a_number_like_any_other(co):
    db.save_settings(co.id, {"selfie_on": 0, "refuse_outside": 0})
    checkin.submit(link(co), {"lat": True, "lng": True}, OFFICE_IP)
    assert (co.marks()[0]["lat"], co.marks()[0]["lng"], co.marks()[0]["status"]) == (1, 1, "Outside office")


def test_unknown_link(co):
    for token in ("", "nope", "a\0b", "' OR 1=1 --"):
        assert checkin.page(token, OFFICE_IP)["state"] == "expired" and checkin.leave_page(token)["state"] == "expired"
        assert checkin.submit(token, {}, OFFICE_IP) == checkin.leave_submit(token, {}) == {"ok": False, "message": EXPIRED}
        assert checkin.place_check(token, {}) == {"ok": False}
    assert checkin.submit(link(co, "leave"), {"photo": jpeg()}, OFFICE_IP)["message"] == EXPIRED  # a leave link does not check in


def test_attendance_goes_on_when_the_photo_storage_is_down(co, monkeypatch):
    def down():
        raise ConnectionError("no storage")
    monkeypatch.setattr(selfies, "_store", down)
    r = checkin.submit(link(co), {"photo": jpeg(), **HERE}, OFFICE_IP)
    assert r["message"] == "🟠 Checked in at 09:20 AM. Sent to your manager for review."
    [mark] = co.marks()
    assert (mark["selfie_file"], mark["flags"], mark["review"], mark["status"]) == (None, "Photo could not be saved", "needs_review", "Present")


# ---------- what the pages show ----------

def test_page(co):
    p = checkin.page(link(co), OFFICE_IP)
    assert {k: p[k] for k in ("state", "kind", "lang", "title", "name", "company", "selfie", "field")} == {
        "state": "open", "kind": "in", "lang": "en", "title": "Check in", "name": "Asha", "company": "Asha Traders", "selfie": True, "field": False}
    assert p["checks"] == [
        {"id": "loc", "icon": "⏳", "text": "Inside office: checking…"}, {"id": "net", "icon": "✅", "text": "Office internet · Match"},
        {"id": "link", "icon": "✅", "text": "Fresh link · OK (send by 09:25 AM)"}, {"id": "selfie", "icon": "⏳", "text": "Selfie: take it below"}]
    assert p["texts"]["finding"] == "📍 Finding your location… ±{m} m (reading {n} of {of})" and p["texts"]["found"].count("{m}") == 1
    assert p["texts"]["send"] == "Check in" and p["texts"]["wifi"] == " · stay on the office WiFi"
    assert next(c for c in checkin.page(link(co, "out"), HOME_IP)["checks"] if c["id"] == "net")["icon"] == "🟠"


def test_page_in_tamil_without_selfie_and_wifi(co):
    db.save_settings(co.id, {"selfie_on": 0, "wifi_check_on": 0})
    token = link(co, phone=TAMIL)
    p, english = checkin.page(token, HOME_IP), checkin.page(link(co), HOME_IP)
    assert (p["lang"], p["title"], p["selfie"], p["texts"]["wifi"]) == ("ta", "Check-in", False, "")
    assert [c["id"] for c in p["checks"]] == ["loc", "link"] and p["checks"][1]["text"] == "புதிய link · சரி (09:25 AM-க்குள் அனுப்புங்கள்)"
    assert p["texts"].keys() == english["texts"].keys() and all(x in p["texts"]["finding"] for x in ("{m}", "{n}", "{of}"))
    assert checkin.submit(token, HERE, HOME_IP)["ok"]
    assert checkin.page(token, HOME_IP) == {"state": "used", "lang": "ta", "title": "✅ இந்த link ஏற்கனவே பயன்படுத்தப்பட்டது",
                                            "text": "புதிய link-க்கு WhatsApp-க்குச் சென்று Hi அனுப்புங்கள்."}


def test_leave_page_and_form(co):
    token = link(co, "leave", minutes=checkin.LEAVE_LINK_MIN)
    p = checkin.leave_page(token)
    assert (p["state"], p["lang"], p["title"], p["name"], p["today"], p["earliest"]) == (
        "open", "en", "Ask for leave", "Asha", "2027-01-20", "2027-01-13")
    assert p["balances"][0] == "Casual leave: 12 of 12 left" and "Loss of pay" in p["types"] and p["texts"]["example"] == "e.g. fever"
    for body in (None, [], {"type": ["Casual leave"]}, {"type": "Casual leave", "from_day": 20270121},
                 {"type": "Casual leave", "from_day": "2027-01-21", "to_day": {"a": 1}}):
        r = checkin.leave_submit(token, body)
        assert not r["ok"] and r["retry"] and not db.link(token)["used_at"]
    assert checkin.leave_submit(token, {"type": "Casual leave", "from_day": "2027-01-21", "half": ["first"], "reason": {"a": "\0"}})["ok"]
    assert checkin.leave_submit(token, {"type": "Casual leave", "from_day": "2027-01-25"}) == {"ok": False, "message": EXPIRED}
    assert len(db.leaves(co.id)) == 1 and checkin.leave_page(token)["state"] == "used"


def test_leave_reason_with_half_an_emoji(co):
    assert checkin.leave_submit(link(co, "leave"), {"type": "Casual leave", "from_day": "2027-01-21", "reason": "fever \ud83e"})["ok"]


def test_leave_page_in_tamil_and_switched_off(co):
    token = link(co, "leave", TAMIL)
    p = checkin.leave_page(token)
    assert (p["lang"], p["title"], p["balances"][0]) == ("ta", "லீவு கேட்க", "Casual leave: 12-ல் 12 மீதி")
    db.save_settings(co.id, {"leave_on": 0})
    off = checkin.leave_page(token)
    assert (off["state"], off["lang"], off["title"]) == ("off", "ta", "லீவு கேட்க") and off["text"]
    r = checkin.leave_submit(token, {"type": "Casual leave", "from_day": "2027-01-21"})
    assert r["off"] and "retry" not in r and not db.link(token)["used_at"]


# ---------- surprise checks ----------

def quick_check(co) -> str:
    """Checked in, and a check sent now. → its token"""
    db.save_settings(co.id, {"surprise_on": 1, "surprise_answer_min": 5})
    db.add_mark(co.id, {"staff_id": co.staff()["id"], "kind": "in", "shift_day": "2027-01-20", "at": co.at - 3600, "status": "Present"})
    db.add_surprise(co.id, {"staff_id": co.staff()["id"], "shift_day": "2027-01-20", "due_at": co.at})
    surprise.send_due(co.at)
    return db.one("SELECT token FROM surprise_checks")["token"]


def check(co) -> dict:
    return db.one("SELECT * FROM surprise_checks")


def test_surprise_page_and_answer(co):
    co.at = NOW + 2 * 3600
    token = quick_check(co)
    url = co.out[-1]["interactive"]["action"]["parameters"]["url"]
    assert url == f"https://anril.example.com/attendance/s/{token}"
    p = checkin.page(token, OFFICE_IP)
    assert (p["kind"], p["title"], p["selfie"], p["texts"]["send"]) == ("check", "Quick check", False, "Confirm I am in the office")
    assert db.link(token)["opened_at"] is None  # no grace
    co.at += 300
    assert checkin.submit(token, HERE, OFFICE_IP) == {"ok": True, "message": "✅ Confirmed 11:25 AM · In office"}
    assert check(co)["status"] == "confirmed" and not sent(co, BOSS)
    assert checkin.submit(token, HERE, OFFICE_IP) == {"ok": False, "message": EXPIRED}


def test_surprise_answered_from_elsewhere(co):
    token = quick_check(co)
    r = checkin.submit(token, FAR, HOME_IP)
    assert r == {"ok": False, "message": "🟠 Quick check 09:20 AM: 2.3 km from Main, not on office WiFi. Sent to your manager."}
    assert check(co)["note"] == "2.3 km from Main · not on office WiFi" and check(co)["status"] == "failed"
    assert sent(co, BOSS) == ["⚠️ Attendance alert: Asha: quick check at 09:20 AM answered, but 2.3 km from Main, not on office WiFi."]


@pytest.mark.parametrize("body", [None, [], {"lat": NAN, "lng": HUGE, "accuracy": INF}, {"lat": [], "lng": {}, "accuracy": "x"}])
def test_surprise_with_an_odd_body(co, body):
    assert checkin.submit(quick_check(co), body, OFFICE_IP)["message"] == "🟠 Quick check 09:20 AM: no location. Sent to your manager."
    assert (check(co)["lat"], check(co)["accuracy_m"]) == (None, None)


def test_surprise_answer_after_the_deadline(co):
    token = quick_check(co)
    checkin.page(token, OFFICE_IP)
    link_row = db.link(token)
    co.at += 300
    surprise.close_missed(co.at)
    assert check(co)["status"] == "sent"  # its last second
    co.at += 1
    assert checkin.submit(token, HERE, OFFICE_IP) == {"ok": False, "message": EXPIRED}  # opened in time does not help here
    surprise.close_missed(co.at)
    assert (check(co)["status"], check(co)["note"]) == ("missed", "Not answered in 5 minutes")
    assert sent(co, BOSS) == ["⚠️ Attendance alert: Asha: quick check at 09:20 AM not answered."]
    # an answer already on its way when the job closed it: the deadline won, nobody is told twice
    assert surprise.answer(link_row, HERE, OFFICE_IP) == {"ok": False, "message": "This quick check is already closed."}
    assert check(co)["status"] == "missed" and len(sent(co, BOSS)) == 1


def test_surprise_times_are_apart_and_inside_the_shift(co, monkeypatch):
    db.save_settings(co.id, {"surprise_on": 1, "surprise_per_day": 3})
    draws = iter([0.99, 0.0, 0.01, 0.5, 0.999])
    monkeypatch.setattr(surprise, "_random", lambda: next(draws))
    company = db.company_by_id(co.id)
    assert surprise.schedule(company, co.staff(), "2027-01-20", NOW) == 3  # 0.01 is too close to 0.0: drawn again
    due = [clock.ist(c["due_at"])["hhmm"] for c in db.rows("SELECT due_at FROM surprise_checks ORDER BY due_at")]
    assert due == ["10:00", "14:00", "17:59"]
    assert surprise.schedule(company, co.staff(), "2027-01-20", NOW) == 0  # once per shift
