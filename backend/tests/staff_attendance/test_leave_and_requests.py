"""Leave and requests on a real, empty Postgres: asking, one and two approvers, cancelling, loss of pay. The recorded calls
of the old app (golden.py) cover the rest."""
import threading
from types import SimpleNamespace

import pytest

from app.staff_attendance import approval, clock, db, leave, requests, wa
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")

ASHA, BALA, MANO, HARI, OWNER, STRANGER = (f"91980000000{n}" for n in range(1, 7))
NOW = clock.unix_at("2027-01-20", "10:00")  # a Wednesday


@pytest.fixture
def co(monkeypatch):
    """A company with an office (approver Mano), HR (Hari) and the owner. co.out = the WhatsApp messages sent."""
    pgtest.start()
    pgtest.empty()
    out = []
    monkeypatch.setattr(clock, "now", lambda: NOW)
    monkeypatch.setattr(wa, "_deliver", lambda _company, payload: out.append(payload) or True)
    cid = db.add_company("tenant-a", "Asha Traders", "PN_A")
    db.save_settings(cid, {"leave_to": HARI, "owner_to": OWNER})
    office = db.add_branch(cid, {"name": "North", "lat": 11.0, "lng": 77.0, "leave_to": MANO})
    for phone, name, level in ((ASHA, "Asha", "staff"), (BALA, "Bala", "staff"), (MANO, "Mano", "branch_manager"), (HARI, "Hari", "hr")):
        db.add_staff(cid, {"phone": phone, "name": name, "level": level, "branch_id": office, "joined_on": "2027-01-01"})
    return SimpleNamespace(id=cid, out=out, row=lambda: db.company_by_id(cid), staff=lambda phone: db.staff_by_phone_any(cid, phone))


def words(message: dict) -> str:
    """The text of a message, or a template's parameters joined."""
    if message["type"] == "text":
        return message["text"]["body"]
    return " | ".join(p["text"] for p in message["template"]["components"][0]["parameters"])


def sent(co, phone: str) -> list[str]:
    return [words(m) for m in co.out if m["to"] == phone]


def ask(co, phone=ASHA, first="2027-01-25", last=None, **more) -> int:
    """→ the id of the leave asked."""
    r = leave.request(co.row(), co.staff(phone), {"type": "Casual leave", "from_day": first, "to_day": last, "reason": "family", **more})
    assert r["ok"], r["message"]
    return db.leaves(co.id, staff_id=co.staff(phone)["id"])[0]["id"]


def granted(co, first: str, last: str, kind="Casual leave", **more) -> int:
    return db.add_leave(co.id, {"staff_id": co.staff(ASHA)["id"], "from_day": first, "to_day": last, "type": kind, "status": "approved",
                                "source": "admin", "requested_at": NOW, **more})


def set_type(co, name="Casual leave", **values) -> None:
    db.save_leave_type(co.id, {**db.leave_type(co.id, name), **values})


def together(monkeypatch, *calls) -> list:
    """Run the calls at the same moment: each has read the item as waiting before any of them decides."""
    ready, real, answers = threading.Barrier(len(calls), timeout=10), approval.is_self, [None] * len(calls)
    first_time = threading.local()

    def is_self(*args, **kwargs):
        if not getattr(first_time, "done", False):
            first_time.done = True
            ready.wait()
        return real(*args, **kwargs)

    def run(i):
        answers[i] = calls[i]()

    monkeypatch.setattr(approval, "is_self", is_self)
    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    return answers


# ---------- asking ----------

def test_asking_uses_the_link_only_when_all_is_right(co):
    used = []

    def asked(answer=True, **f):
        r = leave.request(co.row(), co.staff(ASHA), {"type": "Casual leave", "from_day": "2027-01-25", **f}, lambda: used.append(1) or answer)
        return r["ok"], r["message"].split(":")[0]

    assert asked(type="Holiday") == (False, "Please pick a leave type from the list.")
    assert asked(from_day="2027-02-31")[1].startswith("Please pick the dates again")
    assert asked(to_day="2027-01-24")[1].startswith("Please pick the dates again")
    assert asked(from_day="2027-01-12")[1].startswith("Leave can be asked up to 7 days back only")
    assert asked(to_day="2027-03-27") == (False, "Leave can be at most 60 days at a time.")
    assert asked(from_day="2027-01-24")[1].startswith("Those dates are all weekly offs")
    assert not used and not co.out
    assert asked(False) == (False, "This link was already used. Send Hi on WhatsApp for a new one.")
    assert len(used) == 1 and not co.out and not db.leaves(co.id) and not db.changes(co.id)
    assert asked() == (True, "📨 Leave request sent to your manager")
    assert len(used) == 2 and [m["to"] for m in co.out] == [MANO, ASHA]
    assert asked()[1].startswith("You already have leave asked or approved on these dates")
    db.save_settings(co.id, {"leave_on": 0})
    assert leave.request(co.row(), co.staff(ASHA), {}) == {"ok": False, "off": True, "message": "Your company has switched this off."}


def test_a_half_day(co):
    ask(co, half="first")
    assert sent(co, MANO) == ["Asha | Casual leave | 25 Jan (first half) (0.5 days) | family | Casual leave: 12 days left"]
    lv = db.leaves(co.id)[0]
    assert leave.decide(co.row(), lv["id"], True, "Mano", MANO)["ok"]
    assert sent(co, ASHA)[-1] == "✅ Leave approved: Casual leave, 25 Jan (first half). By Mano. · Casual leave balance now: 11.5 days"
    assert leave.balances(co.row(), co.staff(ASHA))["Casual leave"]["taken"] == 0.5
    r = leave.request(co.row(), co.staff(ASHA), {"type": "Casual leave", "from_day": "2027-01-24", "half": "second"})
    assert not r["ok"] and "weekly offs" in r["message"]
    ask(co, first="2027-02-01", last="2027-02-02", half="first")  # two days: "half" means nothing
    assert db.leaves(co.id)[0]["half_day"] == 0


# ---------- deciding ----------

def test_two_levels(co):
    db.save_settings(co.id, {"two_level": 1})
    lid = ask(co)
    assert [m["to"] for m in co.out] == [MANO, ASHA]
    assert leave.decide(co.row(), lid, True, "?", STRANGER)["message"] == "You are not the approver for this leave."
    assert "your own leave" in leave.decide(co.row(), lid, True, "Asha", ASHA)["message"]

    assert leave.decide(co.row(), lid, True, "Mano", MANO)["message"] == "👍 First OK given: Asha, Casual leave, 25 Jan. Sent on for the final OK."
    lv = db.leave_by_id(co.id, lid)
    assert (lv["status"], lv["level"], lv["first_by"]) == ("pending", 2, "Mano")
    assert sent(co, HARI)[0].startswith("Asha | Casual leave (approved by Mano, needs your final OK) | 25 Jan (1 day)")
    assert "It now needs the final OK from HR" in sent(co, ASHA)[-1]
    assert "first OK by Mano" in leave.status_text(co.row(), co.staff(ASHA))["text"]

    assert "already gave the first OK" in leave.decide(co.row(), lid, True, "Mano", MANO)["message"]
    assert leave.decide(co.row(), lid, True, "Hari", HARI)["message"] == "✅ Approved: Asha, Casual leave, 25 Jan."
    assert leave.decide(co.row(), lid, False, "Owner", OWNER)["message"] == "This leave was already approved by Hari."
    assert [c["what"] for c in reversed(db.changes(co.id))] == ["Leave asked", "Leave approved (first step)", "Leave approved"]

    no = ask(co, first="2027-02-01")
    assert leave.decide(co.row(), no, False, "Mano", MANO)["ok"]  # a "no" at the first step is final
    assert db.leave_by_id(co.id, no)["status"] == "rejected"


def test_a_manager_and_hr_go_up(co):
    ask(co, MANO)
    ask(co, HARI)
    assert [m["to"] for m in co.out] == [HARI, MANO, OWNER, HARI]


@pytest.mark.parametrize("approve", [(True, True), (True, False)])
def test_two_approvers_at_the_same_moment(co, monkeypatch, approve):
    lid, company = ask(co), co.row()
    co.out.clear()
    answers = together(monkeypatch, lambda: leave.decide(company, lid, approve[0], "Mano", MANO),
                       lambda: leave.decide(company, lid, approve[1], "Owner", OWNER))
    won, lost = sorted(answers, key=lambda a: not a["ok"])
    lv = db.leave_by_id(co.id, lid)
    assert won["ok"] and lost == {"ok": False, "message": f"This leave was already {lv['status']} by {lv['decided_by']}."}
    assert len(co.out) == 1 and f"By {lv['decided_by']}." in sent(co, ASHA)[0]
    assert sum(c["what"] in ("Leave approved", "Leave rejected") for c in db.changes(co.id)) == 1


def test_the_first_ok_twice_at_the_same_moment(co, monkeypatch):
    db.save_settings(co.id, {"two_level": 1})
    lid, company = ask(co), co.row()
    answers = together(monkeypatch, *[lambda: leave.decide(company, lid, True, "Mano", MANO)] * 2)
    assert sorted(a["ok"] for a in answers) == [False, True]
    assert db.leave_by_id(co.id, lid)["status"] == "pending" and len(sent(co, HARI)) == 1


def test_a_correction_is_applied_once(co, monkeypatch):
    f = {"kind": "correction", "day": "2027-01-19", "from_time": "09:30", "to_time": "18:30", "reason": "forgot"}
    rid, company = requests.create(co.row(), co.staff(ASHA), f)["id"], co.row()
    answers = together(monkeypatch, lambda: requests.decide(company, rid, True, "Mano", MANO),
                       lambda: requests.decide(company, rid, True, "Owner", OWNER))
    assert sorted(a["message"] for a in answers) == ["This request was already decided.",
                                                     "✅ Approved: Asha, Correction, 19 Jan · in 9:30 AM, out 6:30 PM."]
    marks = db.marks_of_day(co.id, co.staff(ASHA)["id"], "2027-01-19")
    assert [(m["kind"], clock.ist(m["at"])["hhmm"], m["closed"]) for m in marks] == [("in", "09:30", 1), ("out", "18:30", 0)]


def test_a_correction_that_cannot_be_applied_stays_waiting(co):
    sid, day = co.staff(ASHA)["id"], "2027-01-19"
    mark = db.add_mark(co.id, {"staff_id": sid, "kind": "in", "shift_day": day, "at": clock.unix_at(day, "09:31"), "status": "Present"})
    rid = requests.create(co.row(), co.staff(ASHA), {"kind": "correction", "day": day, "to_time": "18:30", "reason": "forgot"})["id"]
    db.review_mark(co.id, mark, "rejected", "Owner", NOW)  # meanwhile the only check-in is rejected
    logged = len(db.changes(co.id))
    assert "There is no check-in that day" in requests.decide(co.row(), rid, True, "Mano", MANO)["message"]
    assert db.request_by_id(co.id, rid)["status"] == "pending" and len(db.changes(co.id)) == logged


def test_two_levels_for_a_request(co):
    db.save_settings(co.id, {"two_level": 1})
    rid = requests.create(co.row(), co.staff(ASHA), {"kind": "other", "reason": "new ID card"})["id"]
    assert "First OK given" in requests.decide(co.row(), rid, True, "Mano", MANO)["message"]
    assert "already gave the first OK" in requests.decide(co.row(), rid, True, "Mano", MANO)["message"]
    assert "(first OK by Mano)" in requests.status_text(co.row(), co.staff(ASHA))["text"]
    assert requests.decide(co.row(), rid, True, "Hari", HARI)["message"] == "✅ Approved: Asha, Request, 20 Jan."


# ---------- cancelling ----------

def test_cancelling(co):
    lid = ask(co)
    assert leave.cancel(co.row(), co.staff(BALA), lid) == "Leave not found."  # not theirs
    assert leave.cancel(co.row(), co.staff(ASHA), lid) == "Cancelled: Casual leave, 25 Jan."
    assert sent(co, MANO)[-1] == "Asha cancelled their leave request: Casual leave, 25 Jan."
    assert "already cancelled" in leave.cancel(co.row(), co.staff(ASHA), lid)
    assert leave.decide(co.row(), lid, True, "Mano", MANO)["message"] == "This leave was already cancelled by Asha."

    lid = ask(co)
    leave.decide(co.row(), lid, True, "Mano", MANO)
    assert "already approved" in leave.cancel(co.row(), co.staff(ASHA), lid)
    assert leave.balance_left(co.row(), co.staff(ASHA), "Casual leave") == 11
    assert leave.cancel_by_admin(co.row(), lid, "Hari (HR)", "came to work") == {"ok": True}
    assert sent(co, ASHA)[-1] == "❌ Your leave was cancelled: Casual leave, 25 Jan. By Hari (HR). Reason: came to work"
    assert leave.balance_left(co.row(), co.staff(ASHA), "Casual leave") == 12
    assert leave.cancel_by_admin(co.row(), lid, "Hari (HR)", "x")["message"] == "This leave is already cancelled."


# ---------- loss of pay ----------

def test_loss_of_pay_across_a_month_end(co):
    set_type(co, per_year=1)
    granted(co, "2027-01-29", "2027-02-02")  # Fri, Sat, (Sun), Mon, Tue: one day is covered
    company, asha = co.row(), co.staff(ASHA)
    assert leave.lop_days(company, asha, "2027") == {"2027-01-30": 1, "2027-02-01": 1, "2027-02-02": 1}
    assert [leave.lop_in_month(company, asha, m) for m in ("2027-01", "2027-02", "2027-03")] == [1, 2, 0]
    granted(co, "2027-02-26", "2027-03-01", "Loss of pay")
    granted(co, "2027-03-31", "2027-03-31", half_day=1, half="first")
    db.add_holiday(co.id, "2027-02-27", "Festival")
    assert [leave.lop_in_month(company, asha, m) for m in ("2027-02", "2027-03")] == [3, 1.5]


def test_a_leave_across_new_year_counts_in_each_year(co):
    set_type(co, per_year=2, carry_max=1)
    lv = {"type": "Casual leave", "from_day": "2027-12-30", "to_day": "2028-01-05"}  # 2 days in 2027; 4 in 2028 (Sunday 2 Jan)
    company, asha = co.row(), co.staff(ASHA)
    # nothing taken yet: 2027 has 2; 2028 has 2 + 1 carried
    assert leave.leave_balance(company, asha, lv) == {"left": 2, "beyond": 1, "year": "2027"}
    granted(co, lv["from_day"], lv["to_day"])  # now 2027 is used up: nothing is carried
    assert leave.lop_days(company, asha, 2027) == {}
    assert leave.lop_days(company, asha, 2028) == {"2028-01-04": 1, "2028-01-05": 1}


# ---------- who is who; other companies ----------

def test_names_and_approvers(co):
    db.add_user(co.id, {"name": "Priya", "role": "hr", "phone": STRANGER})
    db.add_user(co.id, {"name": "Hari", "role": "owner", "phone": "919800000099", "staff_id": co.staff(HARI)["id"]})
    company = co.row()
    assert [leave.decider_name(company, p) for p in (STRANGER, MANO, "919")] == ["Priya (HR)", "Mano", "+919"]
    assert [approval.is_approver(company, p) for p in (STRANGER, MANO, OWNER, ASHA)] == [True, True, True, False]
    login = db.user_by_phone(co.id, "919800000099")  # linked to the staff record: another number, the same person
    assert "your own leave" in leave.decide(company, ask(co, HARI), True, "Hari", role="owner", user=login)["message"]


def test_another_company_reaches_nothing(co):
    lid = ask(co)
    rid = requests.create(co.row(), co.staff(ASHA), {"kind": "other", "reason": "x"})["id"]
    other = db.company_by_id(db.add_company("tenant-b", "Other", "PN_B"))
    db.save_settings(other["id"], {"leave_to": MANO})  # even the same approver's number
    other = db.company_by_id(other["id"])
    db.add_user(other["id"], {"name": "Boss", "role": "owner", "phone": MANO})
    db.add_staff(other["id"], {"phone": ASHA, "name": "Asha"})
    asha_there = db.staff_by_phone(other["id"], ASHA)
    co.out.clear()
    logged = len(db.changes(co.id))

    assert leave.decide(other, lid, True, "Boss", MANO)["message"] == "This leave request was not found."
    assert leave.decide(other, lid, True, "Boss", role="owner")["message"] == "This leave request was not found."
    assert leave.cancel(other, asha_there, lid) == "Leave not found."
    assert leave.cancel_by_admin(other, lid, "Boss", "x") == {"ok": False, "message": "Leave not found."}
    assert requests.decide(other, rid, True, "Boss", role="owner")["message"] == "This request was not found."
    assert requests.cancel(other, asha_there, rid) == "Request not found."
    assert leave.decider_name(co.row(), MANO) == "Mano"  # the login of the other company is not used here
    assert db.leave_by_id(co.id, lid)["status"] == db.request_by_id(co.id, rid)["status"] == "pending"
    assert not co.out and not db.changes(other["id"]) and len(db.changes(co.id)) == logged
