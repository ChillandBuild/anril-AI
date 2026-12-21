"""One WhatsApp message in, on a real, empty Postgres: the order of the checks, repeated and simultaneous messages, and that
nobody reaches another person's things by a made-up button. What the bot answers is covered by the recorded calls of the old
app (golden.py: 561 messages)."""
import itertools
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import psycopg
import pytest

from app.staff_attendance import bot, clock, db, inbound, links, wa
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")

ASHA, BALA, HR, STRANGER = "919800000001", "919800000002", "919800000009", "919800000077"
NOW = clock.unix_at("2027-03-10", "11:00")  # a Wednesday
ids = itertools.count(1)


@pytest.fixture
def co(monkeypatch):
    pgtest.start()
    pgtest.empty()
    out = []
    monkeypatch.setattr(clock, "now", lambda: NOW)
    monkeypatch.setattr(links, "BASE", "https://anril.test")
    monkeypatch.setattr(wa, "_deliver", lambda _company, payload: out.append(payload) or True)
    cid = db.add_company("tenant-a", "Asha Traders", "PN_A")
    db.save_settings(cid, {"leave_to": HR})
    db.add_branch(cid, {"name": "North", "lat": 11.0, "lng": 77.0})
    for phone, name in ((ASHA, "Asha"), (BALA, "Bala")):
        db.add_staff(cid, {"phone": phone, "name": name, "joined_on": "2027-01-01", "lang": "en", "consent_at": NOW - 9999})
    return SimpleNamespace(id=cid, out=out, row=lambda: db.company_by_id(cid), staff=lambda phone=ASHA: db.staff_by_phone_any(cid, phone))


def message(phone: str, kind: str, body: dict | None = None, **more) -> dict:
    return {"id": f"wamid.{next(ids)}", "from": phone, "timestamp": str(NOW), "type": kind, kind: body or {}, **more}


def text(phone: str, words: str, **more) -> dict:
    return message(phone, "text", {"body": words}, **more)


def tap(phone: str, button: str, **more) -> dict:
    return message(phone, "interactive", {"type": "button_reply", "button_reply": {"id": button, "title": "x"}}, **more)


def said(co, msg: dict) -> list[dict]:
    """The messages sent back."""
    before = len(co.out)
    bot.handle(co.row(), msg)
    return co.out[before:]


def body(m: dict) -> str:
    return m["text"]["body"] if m["type"] == "text" else m["interactive"]["body"]["text"]


def buttons(m: dict) -> list[str]:
    return [b["reply"]["id"] for b in m["interactive"]["action"]["buttons"]]


def count(table: str) -> int:
    return db.val(f"SELECT COUNT(*) FROM {table}")


# ---------- what is handled at all ----------

def test_the_same_message_twice_is_answered_once(co):
    msg = text(ASHA, "Hi")
    assert len(said(co, msg)) == 1 and said(co, msg) == [] and said(co, {**msg}) == []


def test_the_same_message_twice_at_the_same_moment(co):
    msg = tap(ASHA, "in")
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: inbound.handle("tenant-a", [{"messages": [msg]}]), range(8)))
    assert len(co.out) == 1 and count("links") == 1


def test_a_message_from_before_yesterday_is_ignored_and_not_even_remembered(co):
    assert said(co, text(ASHA, "Hi", timestamp=str(NOW - 86401))) == [] and count("seen_messages") == 0
    assert len(said(co, text(ASHA, "Hi", timestamp=str(NOW - 86400)))) == 1
    no_time = text(ASHA, "Hi")
    del no_time["timestamp"]
    assert len(said(co, no_time)) == 1


@pytest.mark.parametrize("kind", ["reaction", "system", "unsupported"])
def test_a_thumbs_up_gets_no_answer_and_opens_no_window(co, kind):
    assert said(co, message(ASHA, kind)) == [] and db.contact_last_msg(co.id, ASHA) == 0


def test_a_message_we_could_not_mark_as_seen_can_come_again(co):
    msg = text(ASHA, "Hi")
    with psycopg.connect(pgtest.start(), autocommit=True) as conn:
        conn.execute("ALTER TABLE attendance.seen_messages ADD CONSTRAINT broken CHECK (msg_id = '')")
        try:
            with pytest.raises(psycopg.errors.CheckViolation):
                bot.handle(co.row(), msg)
        finally:
            conn.execute("ALTER TABLE attendance.seen_messages DROP CONSTRAINT broken")
    assert not co.out and len(said(co, msg)) == 1


def test_one_message_that_fails_does_not_stop_the_next(co, monkeypatch):
    real = bot.greet
    monkeypatch.setattr(bot, "greet", lambda company, staff, *a: 1 / 0 if staff["name"] == "Asha" else real(company, staff, *a))
    inbound.handle("tenant-a", [{"messages": [text(ASHA, "Hi"), text(BALA, "Hi")]}])
    assert [m["to"] for m in co.out] == [BALA]


def test_a_paused_company_says_one_line_and_records_nothing(co):
    db.set_company(co.id, {"status": "suspended"})
    [m] = said(co, tap(ASHA, "in"))
    assert m["type"] == "text" and "Asha Traders" in body(m)
    assert count("links") == 0 and co.staff()["last_msg_at"] is None and db.contact_last_msg(co.id, ASHA) == NOW


# ---------- two at once ----------

def test_two_people_at_once_get_their_own_answers(co):
    for _ in range(5):
        batch = [text(ASHA, "check in"), text(BALA, "my day")]
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda m: inbound.handle("tenant-a", [{"messages": [m]}]), batch))
    by = {p: [m for m in co.out if m["to"] == p] for p in (ASHA, BALA)}
    assert len(by[ASHA]) == len(by[BALA]) == 5
    assert {m["interactive"]["type"] for m in by[ASHA]} == {"cta_url"} and {m["interactive"]["type"] for m in by[BALA]} == {"button"}
    assert {r["staff_id"] for r in db.rows("SELECT staff_id FROM links")} == {co.staff()["id"]}


def test_two_quick_taps_on_break_start_one_break(co):
    shift = db.default_shift(co.id)
    db.save_shift(co.id, {**shift, "break_mode": "marked", "break_min": 60})
    db.add_mark(co.id, {"staff_id": co.staff()["id"], "kind": "in", "shift_day": "2027-03-10", "at": NOW - 3600, "status": "Present"})
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda m: inbound.handle("tenant-a", [{"messages": [m]}]), [tap(ASHA, "brk"), tap(ASHA, "brk")]))
    assert count("breaks") == 1 and [buttons(m) for m in co.out] == [["bkend", "out", "menu"]] * 2


# ---------- who is writing ----------

def test_a_stranger_and_someone_who_left_get_nothing_but_one_line(co):
    db.set_staff_left(co.id, co.staff(BALA)["id"], "2027-03-09", "2027-03-08")
    db.set_staff(co.id, co.staff(BALA)["id"], {"lang": "ta"})
    [a], [b] = said(co, tap(STRANGER, "in")), said(co, tap(BALA, "in"))
    assert "only for Asha Traders" in body(a) and "Asha Traders" in body(b) and body(a) != body(b)  # he reads it in Tamil
    assert count("links") == 0


def test_language_then_consent_then_the_buttons(co):
    db.set_staff(co.id, co.staff()["id"], {"lang": None, "consent_at": None})
    assert buttons(said(co, tap(ASHA, "in"))[0]) == ["lang:en", "lang:ta"]
    assert buttons(said(co, tap(ASHA, "lang:en"))[0]) == ["ok:agree", "lang"]
    assert buttons(said(co, text(ASHA, "in"))[0]) == ["ok:agree", "lang"] and count("links") == 0
    assert buttons(said(co, tap(ASHA, "ok:agree"))[0]) == ["in", "leave", "menu"]


def test_made_up_buttons_never_touch_another_person_s_items(co):
    bala = co.staff(BALA)["id"]
    lv = db.add_leave(co.id, {"staff_id": bala, "from_day": "2027-03-20", "to_day": "2027-03-20", "requested_at": NOW})
    rq = db.add_request(co.id, {"staff_id": bala, "kind": "other", "day": "2027-03-10", "reason": "x", "requested_at": NOW})
    for button in (f"lv:c:{lv}", f"rq:c:{rq}", f"lv:a:{lv}", f"rq:r:{rq}", "lv:a:99999999999999999999", "rq:c:99999999999999999999"):
        [m] = said(co, tap(ASHA, button))
        assert m["type"] == "text"
    assert db.leave_by_id(co.id, lv)["status"] == db.request_by_id(co.id, rq)["status"] == "pending"


# ---------- the text of buttons and conversations ----------

def test_the_same_choices_come_as_a_list_when_two_would_read_the_same(co):
    for day in ("2027-03-20", "2027-03-21"):
        db.add_leave(co.id, {"staff_id": co.staff()["id"], "from_day": day, "to_day": day, "requested_at": NOW})
    assert said(co, tap(ASHA, "lv:my"))[1]["interactive"]["type"] == "button"
    db.add_leave(co.id, {"staff_id": co.staff()["id"], "from_day": "2027-03-20", "to_day": "2027-03-22", "requested_at": NOW})
    rows = said(co, text(ASHA, "leave status"))[1]["interactive"]["action"]["sections"][0]["rows"]
    assert [r["title"][:3] for r in rows] == ["1. ", "2. ", "3. "] and len({r["id"] for r in rows}) == 3


def test_a_conversation_ends_on_another_word_and_after_fifteen_minutes(co, monkeypatch):
    said(co, tap(ASHA, "me:req"))
    assert db.chat(co.id, ASHA)["flow"] == "other"
    assert buttons(said(co, text(ASHA, "hello"))[0]) == ["in", "leave", "menu"] and db.chat(co.id, ASHA) is None
    said(co, tap(ASHA, "me:req"))
    monkeypatch.setattr(clock, "now", lambda: NOW + 901)
    assert buttons(said(co, text(ASHA, "Need a salary advance"))[0]) == ["in", "leave", "menu"] and count("requests") == 0


@pytest.mark.parametrize("typed", ["code", "code 12345", "constructor", "in 1234567", "", "🙂"])
def test_what_nobody_understands_gets_the_greeting_and_no_link(co, typed):
    assert buttons(said(co, text(ASHA, typed))[0]) == ["in", "leave", "menu"] and count("links") == 0


def test_every_answer_is_plain_json(co):
    for word in ("hi", "menu", "my day", "my attendance", "holidays", "my week", "leave", "apply leave", "leave balance",
                 "my leave", "permission"):
        assert said(co, text(ASHA, word)), word
    json.dumps(co.out)
