"""The office QR screen, its link, and alerts. The recorded calls of the old app (golden.py) cover the rest."""
import logging
import re
from types import SimpleNamespace

import pytest

from app.staff_attendance import audit, clock, db, links, notify, officenet, officeqr, wa
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")
NOW = clock.unix_at("2027-05-04", "09:00")


@pytest.fixture
def co(monkeypatch):
    pgtest.start()
    pgtest.empty()
    monkeypatch.setattr(clock, "now", lambda: NOW)
    monkeypatch.setattr(links, "BASE", "https://anril.test")
    cid = db.add_company("tenant-a", "Asha Traders", "PN_A")
    db.save_settings(cid, {"wa_number": "+91 90000 11111", "alerts_on": 1, "alert_to": "919800000009"})
    office = db.add_branch(cid, {"name": "North", "lat": 11.0, "lng": 77.0})
    return SimpleNamespace(id=cid, row=lambda: db.company_by_id(cid), office=lambda: db.branch(cid, office))


def opened(link: str) -> dict | None:
    office_id, _, key = link.rpartition("/")[2].partition("-")
    return officeqr.by_screen(office_id, key)


def test_the_screen_link_opens_its_own_office_until_a_new_one_is_made(co):
    first = officeqr.screen_url(co.row(), co.office())
    assert re.fullmatch(r"https://anril\.test/attendance/screen/1-[A-Za-z0-9_-]{32}", first)
    assert officeqr.screen_url(co.row(), co.office()) == first
    assert opened(first) == {"company": co.row(), "branch": co.office()}
    second = officeqr.new_screen_link(co.row(), co.office())
    assert opened(first) is None and opened(second)
    assert officeqr.by_screen("abc", "x" * 32) is None and officeqr.by_screen(1, "é") is None


def test_the_screen_shows_a_code_that_works_for_two_minutes(co):
    shown = officeqr.screen_now(co.row(), co.office())
    assert shown["link"] == f"https://wa.me/919000011111?text=CODE%20{shown['code']}"
    assert shown["svg"].startswith("<svg ") and (shown["next_in"], shown["time"], shown["office"]) == (30, "09:00 AM", "North")
    staff = {"branch_id": None}
    assert officeqr.check(co.row(), staff, shown["code"], NOW + 119)
    assert not officeqr.check(co.row(), staff, shown["code"], NOW + 120)
    assert not officeqr.check(co.row(), staff, "12345", NOW)


def test_no_whatsapp_number_no_qr(co):
    db.save_settings(co.id, {"wa_number": ""})
    shown = officeqr.screen_now(co.row(), co.office())
    assert shown["link"] is None and shown["svg"] is None and len(shown["code"]) == 6


def test_a_learned_address_stays_learned_when_the_alert_can_not_be_sent(co, monkeypatch):
    def broken(*_):
        raise RuntimeError("no network")

    monkeypatch.setattr(wa, "_deliver", broken)
    office, ids = co.office(), []
    for n in range(3):
        phone = f"91980000010{n}"
        db.add_staff(co.id, {"phone": phone, "name": f"Person {n}", "branch_id": office["id"]})
        ids.append(db.add_mark(co.id, {"staff_id": db.staff_by_phone(co.id, phone)["id"], "kind": "in", "at": NOW + n, "shift_day": "2027-05-04",
                                       "ip": "49.207.1.1", "wifi_ok": 0, "flags": officenet.WIFI_FLAG, "review": "needs_review", "status": "Present"}))
    assert officenet.maybe_learn(co.row(), office, "49.207.1.1", ids[-1], NOW + 2)
    assert [n["net"] for n in db.office_nets(co.id, office["id"])] == ["49.207.1.1"]
    assert all(db.mark(co.id, i)["review"] == "ok" for i in ids)


def test_alerts_for_our_team_only_reach_the_log(co, monkeypatch, caplog):
    monkeypatch.setattr(wa, "_deliver", lambda *_: pytest.fail("nothing is sent"))
    with caplog.at_level(logging.WARNING):
        notify.team_alert("selfies wait since 3 days")
    assert caplog.messages == ["attendance: selfies wait since 3 days"]


def test_the_change_log_writes_everything_as_text(co):
    audit.log(co.id, "", "Radius", old=None, new=150)
    line = db.changes(co.id)[0]
    assert (line["at"], line["who"], line["target"], line["old_value"], line["new_value"]) == (NOW, "System", "", "", "150")
