"""The employer's WhatsApp menu on a real, empty Postgres: what no recorded call of the old app (golden.py) goes through, first
of all what changes data or gives out salaries, and what a branch manager must never reach."""
from types import SimpleNamespace

import pytest

from app.staff_attendance import clock, db, employer, links, wa
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")

OWNER, HARI, MANO, ASHA, BALA, SITA = (f"91980000000{n}" for n in range(1, 7))
NOW = clock.unix_at("2027-01-20", "10:00")  # a Wednesday


@pytest.fixture
def co(monkeypatch):
    """Offices North (branch manager Mano, staff Asha and Mano) and South (Bala). Logins: owner, HR (Hari), Mano.
    co.out = the messages sent; co.files = what WhatsApp has, by media id."""
    pgtest.start()
    pgtest.empty()
    out, files, clock_now = [], {}, SimpleNamespace(t=NOW)
    monkeypatch.setattr(clock, "now", lambda: clock_now.t)
    monkeypatch.setattr(links, "BASE", "https://anril.test")
    monkeypatch.setattr(wa, "_deliver", lambda _company, payload: out.append(payload) or True)
    monkeypatch.setattr(wa, "upload", lambda _company, data, _mime, filename: out.append({"file": filename, "data": data}) or "media-1")
    monkeypatch.setattr(wa, "media", lambda _company, media_id: files[media_id])
    cid = db.add_company("tenant-a", "Asha Traders", "PN_A")
    north, south = (db.add_branch(cid, {"name": name, "lat": lat, "lng": 77.0}) for name, lat in (("North", 11.0), ("South", 9.0)))
    for phone, name, office, level in ((ASHA, "Asha", north, "staff"), (BALA, "Bala", south, "staff"), (MANO, "Mano", north, "branch_manager")):
        db.add_staff(cid, {"phone": phone, "name": name, "level": level, "branch_id": office, "joined_on": "2027-01-01"})
    db.add_user(cid, {"name": "Olga", "role": "owner", "phone": OWNER})
    db.add_user(cid, {"name": "Hari", "role": "hr", "phone": HARI})
    db.add_user(cid, {"name": "Mano", "role": "branch_manager", "phone": MANO, "branch_id": north})
    return SimpleNamespace(id=cid, north=north, south=south, out=out, files=files, clock=clock_now, company=lambda: db.company_by_id(cid),
                           staff=lambda phone: db.staff_by_phone_any(cid, phone), chat=lambda phone: db.chat(cid, phone),
                           log=lambda: [c["what"] for c in db.changes(cid)])


def message(co, phone: str, tapped=None, typed="", **msg) -> tuple[bool, list[dict]]:
    """One message from an employer → was it answered, and the messages sent."""
    co.out.clear()
    staff = db.staff_by_phone(co.id, phone)
    done = employer.handle(co.company(), employer.who(co.company(), phone), {"from": phone, "type": "text", **msg}, tapped=tapped,
                           typed=typed.lower(), raw=typed, staff=staff, is_staff_word=lambda word: word in ("in", "out", "leave"))
    return done, list(co.out)


def body(sent: dict) -> str:
    return sent["text"]["body"] if sent["type"] == "text" else sent["interactive"]["body"]["text"]


def ids(sent: dict) -> list[str]:
    action = sent["interactive"]["action"]
    return [b["reply"]["id"] for b in action["buttons"]] if "buttons" in action else [r["id"] for r in action["sections"][0]["rows"]]


def tap(co, phone: str, button: str) -> str:
    return body(message(co, phone, tapped=button)[1][-1])


def say(co, phone: str, text: str) -> str:
    return body(message(co, phone, typed=text)[1][-1])


def pin(co, phone: str, lat=11.5, lng=77.5) -> str:
    return body(message(co, phone, type="location", location={"latitude": lat, "longitude": lng})[1][-1])


def send_file(co, phone: str, text: str, name="staff.csv") -> list[str]:
    co.files["m1"] = text.encode()
    return [body(m) for m in message(co, phone, type="document", document={"id": "m1", "filename": name, "mime_type": "text/csv"})[1]]


def ask_leave(co, phone: str, level: int = 1) -> int:
    lid = db.add_leave(co.id, {"staff_id": co.staff(phone)["id"], "from_day": "2027-01-25", "to_day": "2027-01-25", "type": "Casual leave",
                               "status": "pending", "source": "whatsapp", "requested_at": NOW})
    if level == 2:
        db.escalate_leave(co.id, lid, "Mano (Branch manager)")
    return lid


# ---------- approvals ----------

def test_an_old_button_never_decides_another_offices_leave(co):
    lid = ask_leave(co, BALA)
    assert tap(co, MANO, f"em:a:l:{lid}").startswith("Not found.")
    assert tap(co, MANO, "em:a:l:999").startswith("Not found.")
    assert db.leave_by_id(co.id, lid)["status"] == "pending"


def test_nobody_decides_their_own_or_twice(co):
    own = ask_leave(co, MANO)
    assert tap(co, MANO, f"em:a:l:{own}").startswith("This is your own: someone else decides it.")
    second = ask_leave(co, ASHA, level=2)
    db.set_branch(co.id, co.north, {"leave_to": MANO})
    db.save_settings(co.id, {"two_level": 1, "leave_to": HARI})
    assert tap(co, MANO, f"em:r:l:{second}").startswith("You already gave the first OK")
    assert {db.leave_by_id(co.id, x)["status"] for x in (own, second)} == {"pending"}
    assert tap(co, MANO, "em:appr") == "✅ Nothing waiting for you.\n2 more waiting for someone else (your own, or the final OK from HR)."


def test_approve_all_takes_only_the_list_that_was_shown(co):
    first = ask_leave(co, ASHA)
    shown = ids(message(co, OWNER, tapped="em:appr")[1][0])[0]
    later = ask_leave(co, BALA)
    assert tap(co, OWNER, "em:all:somethingold").startswith("That list has changed")
    assert tap(co, OWNER, shown).startswith("That list has changed")  # the list was saved again, with both
    assert {db.leave_by_id(co.id, x)["status"] for x in (first, later)} == {"pending"}
    assert tap(co, OWNER, ids(co.out[0])[0]).startswith("✅ Approved 2.")


def test_a_long_list_is_cut_but_all_of_it_is_approved(co):
    for _ in range(25):
        ask_leave(co, ASHA)
    text = body(message(co, OWNER, tapped="em:appr")[1][0])
    assert text.startswith("📝 *25 pending*") and "\n… and " in text and len(text) < 1024
    assert len(co.chat(OWNER)["data"]["keys"]) == 25


def test_next_after_the_last(co):
    lid = ask_leave(co, ASHA)
    assert tap(co, OWNER, f"em:n:l:{lid}") == "That was the last one. 1 still waiting for you."


# ---------- staff ----------

def test_a_branch_manager_cannot_remove_from_another_office(co):
    tap(co, MANO, "em:rem")
    assert say(co, MANO, "Bala") == 'Nobody called "Bala" is on staff · North. Type the name or number again.'
    assert say(co, MANO, BALA).startswith("Nobody called")
    assert tap(co, MANO, f"em:p:{co.staff(BALA)['id']}") == "Not found. Type the name again."
    # a conversation about someone who moved to the other office meanwhile
    db.set_chat(co.id, MANO, "em_remove", "confirm", {"id": co.staff(BALA)["id"], "name": "Bala", "day": "2027-01-20"}, NOW)
    assert tap(co, MANO, "em:ok") == "❌ Person not found."
    assert co.staff(BALA)["left_on"] is None and co.log() == []


def test_the_last_day_must_be_readable_and_recent(co):
    tap(co, OWNER, "em:rem")
    say(co, OWNER, "Asha")
    assert say(co, OWNER, "someday").startswith("I could not read that date.")
    assert say(co, OWNER, "10/12/2026").startswith("That is more than a month ago.")
    assert say(co, OWNER, "20/12/2026") == "Remove Asha? Last working day: 20 Dec."
    assert tap(co, OWNER, "em:ok").startswith("✅ Asha removed.")
    assert co.staff(ASHA)["left_on"] == "2026-12-20"


def test_someone_added_meanwhile_is_not_added_again(co):
    say(co, OWNER, "add Ravi 9876543210 North")
    db.add_staff(co.id, {"phone": "919876543210", "name": "Ravi K", "joined_on": "2027-01-01"})
    assert tap(co, OWNER, "em:ok") == "❌ That number is already on staff as Ravi K."
    assert co.staff("919876543210")["name"] == "Ravi K"


def test_a_role_lowered_in_the_middle_saves_nothing(co):
    tap(co, OWNER, "em:f:salary")
    db.update_user(co.id, db.user_by_phone(co.id, OWNER)["id"], {"role": "branch_manager", "branch_id": co.north})
    assert tap(co, OWNER, "em:ok") == "This login can no longer do this (its rights changed). Nothing was saved."
    assert co.company()["staff_salary_on"] == 0


def test_a_file_with_many_problems(co):
    rows = "".join(f"Person {n},12345,North\n" for n in range(20))
    text, question = send_file(co, OWNER, "Name,Phone,Branch\nGood,9876543210,North\n" + rows)
    assert "✅ 1 ready to add\n❌ 20 with problems" in text and text.endswith("… and 5 more")
    assert question == "Add the 1 ready person?"
    assert tap(co, OWNER, "em:ok").startswith("✅ Added 1 staff from staff.csv.\n20 not added")
    assert send_file(co, OWNER, "Name,Phone\nBad,1\n")[0].endswith("Fix the file and send it again.")
    assert send_file(co, OWNER, "Who,Number plate\nBad,1\n")[0].startswith("❌ The first row must have the column names")
    assert co.chat(OWNER) is None


def test_an_import_says_who_got_no_welcome(co, monkeypatch):
    send_file(co, OWNER, "Name,Phone\nRavi,9876543210\nMeena,9876543211\n")
    monkeypatch.setattr(wa, "_deliver", lambda _company, payload: payload["type"] != "template" and not co.out.append(payload))
    assert "⚠️ 2 could not get the welcome message" in tap(co, OWNER, "em:ok")


def test_a_branch_managers_file_adds_to_their_office_only(co):
    text = send_file(co, MANO, "Name,Phone,Branch,Salary\nRavi,9876543210,,18000\nMeena,9876543211,South,\nBala,9800000005,,\n")[0]
    assert "✅ 1 ready to add" in text
    tap(co, MANO, "em:ok")
    ravi = co.staff("919876543210")
    assert (ravi["branch_id"], ravi["monthly_salary"]) == (co.north, None)
    assert co.staff("919876543211") is None and co.staff(BALA)["branch_id"] == co.south


# ---------- office location ----------

def test_the_owner_picks_the_office_then_shares_the_pin(co):
    other = db.add_branch(db.add_company("tenant-b", "Other", "PN_B"), {"name": "Theirs", "lat": 1.0, "lng": 1.0})
    assert ids(message(co, OWNER, tapped="em:loc")[1][0]) == [f"em:lb:{co.north}", f"em:lb:{co.south}"]
    assert tap(co, OWNER, f"em:lb:{other}").startswith("Hi Olga!")  # another company's office: not an answer
    tap(co, OWNER, "em:loc")
    assert tap(co, OWNER, f"em:lb:{co.south}").startswith("📍 *Set office location: South*")
    assert pin(co, OWNER).startswith("Set *South* to this point?\n📍 11.50000, 77.50000\nhttps://maps.google.com/?q=11.5,77.5\nThat is ")
    assert tap(co, OWNER, "em:ok").startswith("✅ South: office location saved.")
    south, north = db.branch(co.id, co.south), db.branch(co.id, co.north)
    assert (south["lat"], south["lng"], north["lat"]) == (11.5, 77.5, 11.0) and co.log() == ["Office location changed"]
    assert db.branch_any_company(other)["lat"] == 1.0


def test_the_first_office_comes_from_a_pin(co):
    for office in (co.north, co.south):
        db.delete_branch(co.id, office)
    assert "Set *Main office* to this point?" in pin(co, OWNER)
    assert ids(co.out[0])[0] == "em:ok" and co.chat(OWNER)["data"]["branchId"] == 0
    assert tap(co, OWNER, "em:ok").startswith("✅ Main office: office location saved.")
    office = db.branches(co.id)[0]
    assert (office["name"], office["lat"], office["lng"], office["radius_m"]) == ("Main office", 11.5, 77.5, 150)


def test_only_the_owner_sets_a_location(co):
    for phone in (HARI, MANO):
        assert pin(co, phone) == "Office locations are set by the owner (as on the panel)."
        assert co.chat(phone) is None
    assert not employer._pin_of({"type": "location", "location": {"latitude": "x"}})
    assert not employer._pin_of({"type": "location", "location": {"latitude": 91, "longitude": 7}})


# ---------- holidays, reports, features ----------

@pytest.mark.parametrize("typed, day, name", [
    ("25 Dec Christmas", "2027-12-25", "Christmas"),  # the closest is last December, a holiday is the next one
    ("Jan 26 Republic Day", "2027-01-26", "Republic Day"), ("1/5 May Day", "2027-05-01", "May Day"),
    ("25 Dec 2026 Christmas", "2026-12-25", "Christmas"), ("25 Dec", None, None), ("Christmas", None, None), ("", None, None)])
def test_parse_holiday(co, typed, day, name):
    assert employer.parse_holiday(typed) == (day and {"day": day, "name": name})


def test_a_branch_manager_adds_no_holiday(co):
    assert say(co, MANO, "add holiday") == "Holidays are added by the owner or HR."
    db.set_chat(co.id, MANO, "em_hol", "confirm", {"day": "2027-12-25", "name": "Christmas"}, NOW)
    assert tap(co, MANO, "em:ok").startswith("This login can no longer do this")
    assert db.holidays(co.id) == []


def test_who_gets_the_salary_file(co):
    for button in ("em:rep:s", "em:rs:2026-12"):
        assert tap(co, MANO, button) == "Salary reports are for the owner and HR only."
    assert ids(message(co, MANO, tapped="em:rep")[1][0]) == ["em:rm:2026-12", "em:rm:2027-01", "em:home"]
    file = message(co, HARI, tapped="em:rs:2026-12")[1]
    assert file[0]["file"] == "Salary-Dec-2026.xlsx" and file[1]["document"]["caption"] == "Salary report · Dec 2026"
    assert co.log() == ["Salary report sent on WhatsApp"]
    assert tap(co, HARI, "em:rs:2027-02").endswith("Which month?")  # a month to come
    db.save_settings(co.id, {"salary_on": 0})
    for button in ("em:rep:s", "em:rs:2026-12"):  # an old button after salary was switched off
        assert tap(co, HARI, button) == "Salary is switched off for your company (panel → Features ON/OFF)."
    assert co.log() == ["Salary report sent on WhatsApp"]


def test_a_file_whatsapp_did_not_take_is_not_logged_as_sent(co, monkeypatch):
    monkeypatch.setattr(wa, "upload", lambda *_: None)
    assert tap(co, OWNER, "em:rs:2026-12") == ("❌ The file could not be sent just now. Download it from the panel: "
                                               "https://anril.test/dashboard/staff-attendance")
    assert co.log() == []


def test_features_of_other_offices_and_companies(co):
    other = db.add_branch(db.add_company("tenant-b", "Other", "PN_B"), {"name": "Theirs", "lat": 1.0, "lng": 1.0})
    for key in (f"qr:{other}", "payroll"):  # not ours; on the panel only
        assert tap(co, OWNER, f"em:f:{key}").startswith("🔀 *Feature ON/OFF*")
        assert co.chat(OWNER) is None
    assert tap(co, MANO, f"em:f:qr:{co.north}") == "Features are switched on or off by the owner or HR."


# ---------- Today, lists, an employer who is also on staff ----------

def test_names_in_each_group(co):
    mark = {"staff_id": co.staff(ASHA)["id"], "kind": "in", "at": NOW, "shift_day": "2027-01-20", "status": "Late", "review": "needs_review"}
    db.add_mark(co.id, mark)
    db.add_staff(co.id, {"phone": BALA, "name": "Bala", "branch_id": co.south, "weekly_off": "Wed"})
    assert tap(co, OWNER, "em:t:in") == "*In today (1)*\n• Asha 10:00 AM (late)"
    assert tap(co, OWNER, "em:t:flags") == "*Flags today (1)*\n• Asha: Needs review"
    assert tap(co, OWNER, "em:t:off") == "*Off today today (1)*\n• Bala – Weekly off"
    assert tap(co, MANO, "em:t:off") == "*Off today today (0)* · North\nNobody."
    co.clock.t = clock.unix_at("2027-01-20", "08:00")
    assert tap(co, MANO, "em:t:notyet") == "*Not in yet today (1)* · North\n• Mano (due by 09:30 AM)"
    assert tap(co, OWNER, "em:t:nothing").startswith("📊 *Today 08:00 AM*")


def test_staff_list_with_and_without_teams(co):
    assert tap(co, MANO, "em:list") == "👥 *Staff (2)* · North\n• Asha · +91 98000 00004\n• Mano · +91 98000 00003"
    db.set_staff(co.id, co.staff(BALA)["id"], {"team": "sales"})
    assert tap(co, OWNER, "em:list") == ("👥 *Staff (3)*\n\n*sales*\n• Bala · +91 98000 00005 · South\n\n*No team*\n"
                                         "• Asha · +91 98000 00004 · North\n• Mano · +91 98000 00003 · North")


def test_staff_actions_of_an_employer_go_on_to_the_staff_menu(co):
    tap(co, MANO, "em:add")
    assert message(co, MANO, typed="me") == (False, [])
    assert co.chat(MANO) is None
    assert message(co, MANO, tapped="in") == (False, []) and message(co, MANO, typed="leave") == (False, [])
    db.set_chat(co.id, MANO, "permission", "time", {}, NOW)
    assert message(co, MANO, typed="3 pm - 4 pm") == (False, []) and co.chat(MANO)  # the next answer of their own request
    assert tap(co, MANO, "em:today") and co.chat(MANO) is None
    assert len(message(co, MANO, typed="language")[1]) == 2  # they pick for their own messages
    assert "type *me*" in say(co, MANO, "hi") and "type *me*" not in say(co, OWNER, "hi")
    assert message(co, OWNER, typed="in")[0]  # not on staff: the menu


def test_a_conversation_left_alone_is_forgotten(co):
    tap(co, OWNER, "em:f:surprise")
    before = co.company()["surprise_on"]
    co.clock.t += employer.IDLE + 1
    assert tap(co, OWNER, "em:ok").startswith("Hi Olga!")
    assert co.company()["surprise_on"] == before and co.chat(OWNER) is None
