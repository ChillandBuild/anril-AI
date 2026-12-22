"""Group 4: booking inside the WhatsApp chat (services/booking_chat.py). Taps go in through the webhook's own
handler; the database is the bookings FakeSupabase with the table's three constraints; WhatsApp and money are faked."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.routes import webhook
from app.services import booking_ai, booking_chat as bc
from app.services import booking_messages as bm
from app.services import booking_orders as bo
from app.services import booking_setup as bsetup
from app.services import bookings as bk
from app.services import deal_actions, deal_turn
from tests.test_bookings_engine import HOURS, NOW, T1, T2, ist, make_db

LEAD = "10000000-0000-4000-8000-000000000001"
PHONE = "+919876543210"
READING = "5e000000-0000-4000-8000-000000000001"   # ₹500, no advance, 30 min
CUT = "5e000000-0000-4000-8000-000000000002"       # ₹800, ₹200 advance, 60 min + 15 gap
RAVI = "2e000000-0000-4000-8000-000000000001"
CHAIR = "2e000000-0000-4000-8000-000000000002"


class World:
    def __init__(self):
        self.db = make_db()
        self.sent: list[SimpleNamespace] = []
        self.bells: list[str] = []
        self.blocked = False
        self.auto_reply = True
        self.escalated: list[str] = []
        self.db.rows("leads")[0].update(last_inbound_at=None, blocked_at=None, opted_out=False, ai_enabled=True,
                                        source="whatsapp")
        self.db.add("booking_settings", tenant_id=T1, link_token="tok", **{**bsetup.DEFAULT_RULES, "chat_on": True})

    @property
    def settings(self) -> dict:
        return self.db.rows("booking_settings")[0]

    @property
    def last(self) -> SimpleNamespace:
        return self.sent[-1]

    def bookings(self, *status) -> list[dict]:
        return [b for b in self.db.rows("bookings") if not status or b["status"] in status]

    def only(self, *services):
        """Keep just these services (one = its list is skipped)."""
        for s in self.db.rows("booking_services"):
            s["active"] = s["id"] in services

    def booking(self, **kw) -> dict:
        n = len(self.db.rows("bookings")) + 1
        start = kw.pop("start", ist("2026-11-26", "10:00"))
        row = dict(id=f"b0000000-0000-4000-8000-{n:012d}", tenant_id=T1, number=n, lead_id=LEAD, phone=PHONE,
                   customer_name="Priya", service_id=READING, resource_id=RAVI, start_at=bk.iso(start),
                   end_at=bk.iso(start + timedelta(minutes=30)), block_end_at=bk.iso(start + timedelta(minutes=30)),
                   booking_date=bk.ist_date(start).isoformat(), day_guard=True, status="booked", source="phone",
                   phone_checked=True, advance_paise=0, deal_id=None, hold_until=None, moved_count=0,
                   created_at=bk.iso(NOW - timedelta(days=1)))
        row.update(kw)
        self.db.add("bookings", **row)
        return self.db.rows("bookings")[-1]      # the stored row (add() gives a copy), so tests see it change

    def tap(self, payload: str, *, kind: str = "list_reply", phone: str = PHONE):
        """The customer taps a row or a button. True = ours: it never reaches the AI."""
        self.sent.clear()
        msg = {"interactive": {"type": kind, kind: {"id": payload, "title": "x"}}}
        return run(webhook._handle_booking_message(self.db, T1, LEAD, phone, "interactive", msg, "x"))

    def choices(self) -> dict[str, str]:
        """Every title the customer can tap in the last message -> its id."""
        return {t: i for m in self.sent[-1:] for t, i in m.taps}

    def pick(self, title: str):
        """Tap the row or button that has this title in the last message."""
        assert self.tap(self.choices()[title]) is True

    def say(self, text: str) -> bool:
        self.sent.clear()
        return run(bc.handle_words(self.db, T1, LEAD, PHONE, text))


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def w(monkeypatch):
    world = World()
    booking_ai.clear_cache()
    monkeypatch.setattr(bk, "_now", lambda: NOW)
    monkeypatch.setattr(bm, "_now", lambda: NOW)
    monkeypatch.setattr(bsetup, "now_utc", lambda: NOW)
    monkeypatch.setattr(webhook, "_inbound_stamp", lambda: bk.iso(NOW))
    monkeypatch.setattr("app.config_dynamic.get_setting", lambda key, fallback=None, tenant_id=None: {
        "meta_phone_number_id": "pn", "meta_access_token": "tok", "meta_waba_id": "waba"}.get(key, fallback))

    async def is_blocked(tenant_id, value, channel="whatsapp"):
        return world.blocked
    monkeypatch.setattr("app.services.blocked_guard.is_blocked", is_blocked)

    def out(kind, phone, body, taps=(), rows=(), url=None):
        assert body and len(body) <= 1024 and "Aira" not in body
        world.sent.append(SimpleNamespace(kind=kind, phone=phone, body=body, taps=list(taps), rows=list(rows), url=url))
        return {"messages": [{"id": f"wamid.{len(world.db.rows('messages'))}.{len(world.sent)}"}]}

    async def send_list(phone, body, button, sections, tenant_id=None, **kw):
        rows = [r for s in sections for r in s["rows"]]
        assert 1 <= len(rows) <= 10 and 1 <= len(button) <= 20
        assert len({r["id"] for r in rows}) == len(rows)
        for r in rows:
            assert 1 <= len(r["title"]) <= 24 and len(r["id"]) <= 200 and len(r.get("description", "")) <= 72
        return out("list", phone, body, [(r["title"], r["id"]) for r in rows], rows)

    async def send_buttons(phone, body, buttons, tenant_id=None, **kw):
        assert 1 <= len(buttons) <= 3 and all(1 <= len(b["title"]) <= 20 and len(b["id"]) <= 256 for b in buttons)
        return out("buttons", phone, body, [(b["title"], b["id"]) for b in buttons])

    async def send_url(to_number, body_text, button_text, button_url, tenant_id=None, **kw):
        assert len(button_text) <= 20
        return out("url", to_number, body_text, url=button_url)

    async def send_text(phone, text, tenant_id=None, **kw):
        return out("text", phone, text)["messages"][0]["id"]

    monkeypatch.setattr("app.services.meta_cloud.send_list_message", send_list)
    monkeypatch.setattr("app.services.meta_cloud.send_interactive_buttons", send_buttons)
    monkeypatch.setattr("app.services.meta_cloud.send_cta_url_message", send_url)
    monkeypatch.setattr("app.services.ai_reply.send_whatsapp", send_text)
    monkeypatch.setattr("app.services.ai_reply._trigger_chat_escalation", lambda **k: world.escalated.append(k["reason"]))
    monkeypatch.setattr("app.services.shop_settings.order_mode", lambda t: "web")
    monkeypatch.setattr("app.services.open_hours.read", lambda db, t: {"set": False})
    monkeypatch.setattr(bm, "ring_bell", lambda db, t, b, kind, title, text: world.bells.append(kind))
    monkeypatch.setattr("app.services.automation_guards.ai_replies_allowed_for_lead", lambda *a, **k: world.auto_reply)
    monkeypatch.setattr("app.services.purchases.supplier_by_phone", lambda *a, **k: None)
    monkeypatch.setattr("app.services.intake.get_in_progress_session", lambda *a, **k: None)
    return world


@pytest.fixture
def order(w, monkeypatch):
    """booking_orders.create_advance_order, as far as the booking sees it."""
    async def make(tenant_id, booking, service, amount, *, send_whatsapp_message=False, created_by=None, db=None):
        db.add("deals", id="d1", tenant_id=tenant_id, stage="awaiting_payment", paid_paise=0, refunded_paise=0,
               payment_link="https://rzp.io/l/adv", total_paise=80000)
        db.table("bookings").update({"deal_id": "d1", "advance_paise": amount}).eq("id", booking["id"]).execute()
        return {"deal_id": "d1", "payment_url": "https://rzp.io/l/adv", "message_sent": False}
    made = AsyncMock(side_effect=make)
    monkeypatch.setattr(bo, "create_advance_order", made)
    return made


# ── booking, step by step ───────────────────────────────────────────────────

def test_service_day_time_confirm_books_it(w):
    assert w.say("book") is True
    assert w.last.kind == "list" and list(w.choices()) == ["Reading", "Cut"]
    assert w.last.rows[0]["description"] == "₹500 · 30 minutes"
    w.pick("Reading")
    assert list(w.choices())[0] == "Mon 23 Nov"
    w.pick("Tue 24 Nov")
    w.pick("10:30 AM")
    assert w.last.kind == "buttons" and "Tue 24 Nov, 10:30 AM" in w.last.body and "₹500" in w.last.body
    assert w.bookings() == []                                       # nothing is held or booked before Confirm
    w.pick("Confirm")
    (b,) = w.bookings()
    assert b["status"] == "booked" and b["source"] == "chat" and b["phone_checked"] is True and b["lead_id"] == LEAD
    assert b["customer_name"] == "Priya" and b["hold_until"] is None
    assert len(w.sent) == 1 and "is confirmed for Tue 24 Nov, 10:30 AM" in w.last.body
    assert w.bells == ["booking_new"]                               # nobody at the shop made it: they hear


def test_taps_open_the_24_hour_window_and_are_saved_in_the_chat(w):
    w.only(READING)
    w.say("book")
    w.db.rows("leads")[0]["last_inbound_at"] = None
    w.pick("Tue 24 Nov")
    assert w.db.rows("leads")[0]["last_inbound_at"] == bk.iso(NOW)
    assert w.db.rows("messages")[-1]["content"] == w.last.body


def test_one_service_skips_the_service_list(w):
    w.only(READING)
    w.say("book")
    assert "Tue 24 Nov" in w.choices()


def test_a_service_nobody_does_is_not_offered(w):
    w.db.tables["booking_service_resources"] = [r for r in w.db.rows("booking_service_resources") if r["service_id"] != CUT]
    w.say("book")
    assert "Tue 24 Nov" in w.choices()                              # only Reading is left, so its days


def test_the_catalogue_price_is_the_one_shown(w):
    w.db.add("catalog_items", id="c0000000-0000-4000-8000-000000000001", tenant_id=T1, price_paise=65000)
    w.say("book")
    assert w.last.rows[0]["description"].startswith("₹650")


def test_more_than_ten_services_get_a_more_row(w):
    for i in range(12):
        s = w.db.add("booking_services", tenant_id=T1, name=f"Extra {i:02d}", duration_min=30, price_paise=0,
                     advance_paise=0, gap_after_min=0, active=True, sort=10 + i, id=f"5e000000-0000-4000-8000-1000000000{i:02d}")
        w.db.add("booking_service_resources", service_id=s["id"], resource_id=RAVI, tenant_id=T1)
    w.say("book")
    first = list(w.choices())
    assert len(first) == 10 and first[-1] == "More"
    w.pick("More")
    assert set(first[:-1]) | set(w.choices()) == {"Reading", "Cut", *(f"Extra {i:02d}" for i in range(12))}


def test_every_free_time_of_a_long_day_can_be_reached(w):
    w.only(READING)
    w.say("book")
    w.pick("Tue 24 Nov")
    seen = []
    while True:
        seen += [t for t in w.choices() if t != "More"]
        if "More" not in w.choices():
            break
        assert w.last.rows[-1]["description"].startswith("From ")
        w.pick("More")
    want = bk.times_for_day(w.db, T1, bsetup.list_services(w.db, T1)[0], "any", bk.parse_day("2026-11-24"), w.settings, staff=False)
    assert len(seen) == len(want) == 26 and len(set(seen)) == 26    # two staff free at 10:00 = one row


def test_seven_days_then_later_days(w):
    w.only(READING)
    w.say("book")
    days = list(w.choices())
    assert len(days) == 8 and days[-1] == "Later days"
    w.pick("Later days")
    assert list(w.choices())[0] == "Mon 30 Nov"


def test_the_owner_rules_for_customers_apply(w):
    """Notice and days ahead: a chat customer never sees what the public link would not show."""
    w.only(READING)
    w.settings.update(min_notice_min=60 * 24, days_ahead=2)
    w.say("book")
    assert list(w.choices()) == ["Tue 24 Nov", "Wed 25 Nov"]
    assert w.tap(f"bkc:ok:s.{READING}:{bc._mins(ist('2026-11-23', '16:00'))}:50000:0") is True
    assert w.bookings() == [] and w.last.kind == "list"
    w.tap(f"bkc:ok:s.{READING}:{bc._mins(ist('2026-12-01', '10:00'))}:50000:0")
    assert w.bookings() == []


# ── limits, advance, races ──────────────────────────────────────────────────

def ok_id(day="2026-11-24", hhmm="10:00", service=READING, price=50000, advance=0) -> str:
    return f"bkc:ok:s.{service}:{bc._mins(ist(day, hhmm))}:{price}:{advance}"


def test_a_day_with_their_own_booking_is_not_offered(w):
    w.only(READING)
    w.booking(start=ist("2026-11-24", "16:00"))
    w.say("book")
    assert "Tue 24 Nov" not in w.choices() and "Wed 25 Nov" in w.choices()
    assert w.tap(ok_id()) is True                                   # an old Confirm for that day
    assert len(w.bookings()) == 1 and "already have a booking that day" in w.last.body and w.last.kind == "list"


def test_max_upcoming_bookings(w):
    w.booking(start=ist("2026-11-25", "10:00"))
    w.booking(start=ist("2026-11-26", "10:00"))
    w.say("book")
    assert "already have 2 bookings" in w.last.body and "My bookings" in w.choices()
    w.tap(ok_id())
    assert len(w.bookings()) == 2 and "already have 2 bookings" in w.last.body


def test_an_advance_holds_the_slot_and_sends_the_pay_link_once(w, order):
    w.tap(f"bkc:c:s.{CUT}:{bc._mins(ist('2026-11-24', '10:00'))}")
    assert "Advance to pay: ₹200" in w.last.body
    w.pick("Confirm")
    (b,) = w.bookings()
    assert b["status"] == "held" and b["phone_checked"] is True
    assert b["hold_until"] == bk.iso(NOW + timedelta(minutes=7))    # the customer's own booking: 7 minutes to pay
    assert order.await_args.kwargs["send_whatsapp_message"] is False
    assert [m.url for m in w.sent] == ["https://rzp.io/l/adv"]      # one message, with the pay button
    assert "Pay the ₹200 advance within 7 minutes (by 9:37 AM) to confirm it" in w.last.body
    assert "BK-0001" in w.last.body


def test_too_many_no_shows_pay_an_advance(w, order, monkeypatch):
    monkeypatch.setattr("app.services.order_quotes.advance_rule", lambda t: {"type": "none"})
    monkeypatch.setattr("app.services.order_quotes.advance_for", lambda price, rule: 0)
    for d in ("2026-11-10", "2026-11-11"):
        w.booking(start=ist(d, "10:00"), status="no_show")
    w.tap(ok_id())                                                   # their old list said "no advance"
    assert w.bookings("held", "booked") == [] and "Advance to pay: ₹250" in w.last.body
    w.pick("Confirm")
    assert w.bookings("held")[0]["advance_paise"] == 25000


def test_no_pay_link_means_no_booking(w, monkeypatch):
    monkeypatch.setattr(bo, "create_advance_order", AsyncMock(side_effect=bo.BookingOrderError("razorpay down")))
    w.tap(ok_id(service=CUT, price=80000, advance=20000))
    (b,) = w.bookings()
    assert b["status"] == "cancelled" and "payment link" in w.last.body and len(w.sent) == 1
    assert "not booked" in w.last.body and "bkc:talk" in w.choices().values()     # a person, not "try again" for ever


def test_a_double_tap_on_confirm_books_once_and_confirms_once(w):
    w.tap(ok_id())
    w.bookings()[0]["created_at"] = bk.iso(NOW)
    assert w.tap(ok_id()) is True
    assert len(w.bookings()) == 1 and w.sent == []
    w.bookings()[0]["created_at"] = bk.iso(NOW - timedelta(hours=5))
    w.tap(ok_id())                                                   # hours later: an answer, still one booking
    assert len(w.bookings()) == 1 and "already have this booking" in w.last.body


def _rival(w, monkeypatch, **kw):
    """Another booking of this phone lands between our checks and our insert."""
    real, done = bk._free_columns, []

    def free(*a, **k):
        got = real(*a, **k)
        if not done:
            done.append(1)
            w.booking(created_at=bk.iso(NOW), source="chat", day_guard=False, **kw)
        return got
    monkeypatch.setattr(bk, "_free_columns", free)


def test_two_confirms_at_the_same_moment_leave_one_booking(w, monkeypatch):
    w.settings["one_per_day"] = False                                # the day rule can't save us here
    _rival(w, monkeypatch, start=ist("2026-11-24", "10:00"), resource_id=RAVI)
    assert w.tap(ok_id()) is True
    assert len(w.bookings()) == 1 and w.sent == [] and w.bells == []


def test_two_quick_confirms_for_different_times_respect_the_limit(w, monkeypatch):
    w.settings["one_per_day"] = False
    w.booking(start=ist("2026-11-25", "10:00"))
    _rival(w, monkeypatch, start=ist("2026-11-26", "10:00"))
    w.tap(ok_id())
    assert len(w.bookings()) == 2 and "already have 2 bookings" in w.last.body


def test_the_time_was_taken_meanwhile(w):
    for r in (RAVI, CHAIR):
        w.booking(phone="+919000000009", lead_id=None, start=ist("2026-11-24", "10:00"), resource_id=r)
    assert w.tap(ok_id()) is True
    assert len(w.bookings()) == 2 and "just taken" in w.last.body
    assert "10:30 AM" in w.choices() and "10:00 AM" not in w.choices()


def test_a_tap_on_last_weeks_list_offers_fresh_days(w):
    w.tap(f"bkc:t:s.{READING}:2026-11-16:0")
    assert w.bookings() == [] and "No free times left" in w.last.body and "Tue 24 Nov" in w.choices()


def test_a_changed_price_is_shown_again_before_booking(w):
    w.tap(ok_id(price=40000))
    assert w.bookings() == [] and "price has changed" in w.last.body and "₹500" in w.last.body
    w.pick("Confirm")
    assert len(w.bookings()) == 1


def test_no_free_day_says_so_and_offers_a_person(w):
    w.only(READING)
    for r in w.db.rows("booking_resources"):
        r["hours"] = {}
    w.say("book")
    assert "no free times" in w.last.body and "/book/tok" in w.last.body
    w.pick("Talk to us")
    assert w.escalated and "reply here soon" in w.last.body


def test_a_customer_without_a_phone_number_gets_the_link(w):
    assert w.tap(f"bkc:d:s.{READING}:0", phone="IN.1234567890123456") is True
    assert "/book/tok" in w.last.body and w.bookings() == []


# ── tap ids are not proof ───────────────────────────────────────────────────

def test_another_business_service_or_switched_off_service_is_refused(w):
    w.db.add("booking_services", id="5e000000-0000-4000-8000-00000000000f", tenant_id=T2, name="Secret", duration_min=30,
             price_paise=100, advance_paise=0, gap_after_min=0, active=True, sort=0)
    w.db.rows("booking_services")[1]["active"] = False
    for sid in ("5e000000-0000-4000-8000-00000000000f", CUT):
        for tap in (f"bkc:d:s.{sid}:0", ok_id(service=sid)):
            assert w.tap(tap) is True
            assert "not available" in w.last.body and "Secret" not in w.last.body
    assert w.bookings() == []


@pytest.mark.parametrize("change", [{"phone": "+919000000009"}, {"tenant_id": T2}])
def test_someone_elses_booking_cannot_be_moved_or_cancelled(w, change):
    b = w.booking(**change)
    before = dict(b)
    for tap in (f"bkc:d:b.{b['id']}:0", f"bkc:x:{b['id']}", f"bkc:b:{b['id']}", f"bk_cancel:{b['id']}",
                f"bkc:ok:b.{b['id']}:{bc._mins(ist('2026-11-24', '10:00'))}:0:0"):
        assert w.tap(tap) is True
        assert len(w.sent) == 1 and "Reading" not in w.last.body
    assert b == before


@pytest.mark.parametrize("payload", ["bkc:", "bkc:zzz", "bkc:d:s.nope:0", "bkc:t:s.%s:bad:x" % READING, "bk_unknown:1",
                                     "bkc:ok:s.%s:99999999999999999:0:0" % READING, "bkc:c:x"])
def test_every_tap_of_ours_is_answered_even_a_broken_one(w, payload):
    assert w.tap(payload) is True
    assert len(w.sent) == 1


def test_a_crash_is_still_our_answer(w, monkeypatch):
    monkeypatch.setattr(bk, "days_with_times", lambda *a, **k: 1 / 0)
    assert w.tap(f"bkc:d:s.{READING}:0") is True
    assert "try again" in w.last.body


def test_a_reminder_button_that_crashes_is_still_answered(w, monkeypatch):
    monkeypatch.setattr(bm, "handle_booking_button", AsyncMock(side_effect=RuntimeError("db down")))
    assert w.tap("bk_cancel:x", kind="button_reply") is True
    assert len(w.sent) == 1 and "try again" in w.last.body
    w.blocked = True
    assert w.tap("bk_cancel:x", kind="button_reply") is True and w.sent == []


@pytest.mark.parametrize("payload", ["shop:menu", "cod_yes:1", "svc:1", "fb:5:x", "choice:1", "quote_accept:1", "pkg_gold"])
def test_other_features_taps_pass_through_untouched(w, payload):
    """The shop, star feedback, the business picker and the AI's own choices keep their taps."""
    assert w.tap(payload) is False and w.tap(payload, kind="button_reply") is False
    assert w.sent == [] and w.db.rows("leads")[0]["last_inbound_at"] is None


def test_a_blocked_customer_gets_nothing_and_books_nothing(w):
    w.blocked = True
    assert w.tap(ok_id()) is True
    assert w.sent == [] and w.bookings() == []


# ── move and cancel ─────────────────────────────────────────────────────────

def test_move_keeps_the_booking_its_number_and_its_advance(w):
    b = w.booking(advance_paise=20000, deal_id="d9")
    assert w.say("move my booking") is True
    assert "Thu 26 Nov, 10:00 AM" in w.last.body
    w.pick("Thu 26 Nov")                                             # the same day is fine: the booking itself is not in the way
    assert "10:00 AM" not in w.choices()                             # but the time it has now is not offered
    w.pick("10:30 AM")
    assert "10:30 AM" in w.last.body and b["start_at"] == bk.iso(ist("2026-11-26", "10:00"))
    w.pick("Confirm")
    assert b["start_at"] == bk.iso(ist("2026-11-26", "10:30")) and b["moved_count"] == 1
    assert (b["number"], b["deal_id"], b["advance_paise"], len(w.bookings())) == (1, "d9", 20000, 1)
    assert len(w.sent) == 1 and "is moved to Thu 26 Nov, 10:30 AM" in w.last.body
    assert w.bells == ["booking_moved"]                              # the customer moved it, so staff hear about it


def test_a_double_tap_on_the_move_moves_once(w, monkeypatch):
    b = w.booking()
    tap = f"bkc:ok:b.{b['id']}:{bc._mins(ist('2026-11-27', '10:00'))}:0:0"
    w.tap(tap)
    assert w.tap(tap) is True
    assert b["moved_count"] == 1 and "already" in w.last.body
    # the second tap read the booking before the first one saved
    b2 = w.booking(start=ist("2026-11-28", "10:00"))
    stale = {**b2, "start_at": bk.iso(ist("2026-11-29", "11:00"))}
    monkeypatch.setattr(bk, "get_booking", lambda *a: dict(stale))
    w.tap(f"bkc:ok:b.{b2['id']}:{bc._mins(ist('2026-11-30', '10:00'))}:0:0")
    assert b2["start_at"] == bk.iso(ist("2026-11-28", "10:00")) and b2["moved_count"] == 0


def test_a_move_stays_with_the_same_person(w):
    """The link page keeps the doctor / stylist they booked; so does the chat. Anyone only when that person left."""
    b = w.booking(resource_id=RAVI)
    other = w.booking(phone="+919000000009", resource_id=RAVI, start=ist("2026-11-27", "10:00"))
    w.tap(f"bkc:t:b.{b['id']}:2026-11-27:0")
    assert "10:00 AM" not in w.choices() and "10:30 AM" in w.choices()      # Ravi is busy at 10, the chair is free
    w.tap(f"bkc:ok:b.{b['id']}:{bc._mins(ist('2026-11-27', '10:00'))}:0:0")
    assert b["start_at"] == bk.iso(ist("2026-11-26", "10:00")) and "taken" in w.last.body
    w.pick("10:30 AM")
    assert "With Ravi" in w.last.body
    w.pick("Confirm")
    assert (b["resource_id"], b["start_at"]) == (RAVI, bk.iso(ist("2026-11-27", "10:30")))
    next(r for r in w.db.rows("booking_resources") if r["id"] == RAVI)["active"] = False
    w.tap(f"bkc:t:b.{b['id']}:2026-11-27:0")
    assert "10:00 AM" in w.choices() and other["resource_id"] == RAVI


def _link_hold(w, **kw):
    return w.booking(**{**dict(status="held", source="link", phone_checked=False, created_at=bk.iso(NOW),
                               hold_until=bk.iso(NOW + timedelta(minutes=15))), **kw})


def test_moving_a_link_booking_in_the_chat_proves_the_number(w):
    """Their own WhatsApp is the number check: the unpaid slot gets its 7 minutes to pay, not the 15 minutes."""
    w.db.add("deals", id="d9", tenant_id=T1, stage="awaiting_payment", paid_paise=0, refunded_paise=0)
    b = _link_hold(w, advance_paise=20000, deal_id="d9")
    w.tap(f"bkc:ok:b.{b['id']}:{bc._mins(ist('2026-11-27', '10:00'))}:0:0")
    assert b["phone_checked"] is True and b["status"] == "held"
    assert b["hold_until"] == bk.iso(NOW + timedelta(minutes=7))
    assert "within 7 minutes (by 9:37 AM)" in w.last.body


def test_my_booking_confirms_an_unproved_link_booking(w):
    b = _link_hold(w)
    w.say("my booking")
    assert "advance" not in w.last.body and "confirm" in w.last.body.lower()
    assert b["phone_checked"] is False                                       # looking at it proves nothing
    w.pick("Confirm it")
    assert (b["status"], b["phone_checked"], len(w.sent)) == ("booked", True, 1)
    w.tap(f"bkc:mine:{b['id']}")
    assert "10:00 AM" in w.last.body and "Confirm it" not in w.choices()


def test_an_unproved_link_booking_inside_the_cutoff_can_still_be_confirmed(w):
    """Booked on the link for 2 hours from now: too late to move, but not confirmed either, so say so."""
    b = _link_hold(w, start=NOW + timedelta(hours=2))
    w.say("my booking")
    assert "isn't confirmed yet" in w.last.body and list(w.choices()) == ["Confirm it"]
    w.pick("Confirm it")
    assert b["status"] == "booked"


def test_confirming_an_advance_link_booking_in_the_chat_sends_the_pay_button(w):
    w.db.add("deals", id="d9", tenant_id=T1, stage="awaiting_payment", paid_paise=0, refunded_paise=0,
             payment_link="https://rzp.io/l/adv", total_paise=80000)
    b = _link_hold(w, advance_paise=20000, deal_id="d9")
    w.tap(f"bkc:mine:{b['id']}")
    assert b["hold_until"] == bk.iso(NOW + timedelta(minutes=7)) and w.last.url == "https://rzp.io/l/adv"
    other = _link_hold(w, phone="+919000000009", start=ist("2026-11-27", "10:00"))
    w.tap(f"bkc:mine:{other['id']}")
    assert other["phone_checked"] is False and "couldn't find" in w.last.body


def test_cutoff_and_move_limit_are_the_links(w):
    soon = w.booking(start=ist("2026-11-23", "12:00"))               # 2.5 h away, the cut-off is 3 h
    for tap in (f"bkc:d:b.{soon['id']}:0", f"bkc:x:{soon['id']}", f"bk_cancel:{soon['id']}"):
        w.tap(tap)
        assert "call" in w.last.body and soon["status"] == "booked"
    moved = w.booking(start=ist("2026-11-26", "10:00"), moved_count=bk.MAX_CUSTOMER_MOVES)
    w.tap(f"bkc:d:b.{moved['id']}:0")
    assert "call the business to change it again" in w.last.body
    w.tap(f"bkc:ok:b.{moved['id']}:{bc._mins(ist('2026-11-27', '10:00'))}:0:0")
    assert moved["moved_count"] == bk.MAX_CUSTOMER_MOVES


def test_cancel_asks_first_then_cancels_and_tells_the_shop(w):
    b = w.booking()
    assert w.say("cancel my booking") is True
    assert "Cancel your Reading" in w.last.body and b["status"] == "booked"
    w.pick("No, keep it")
    assert b["status"] == "booked"
    w.tap(f"bkc:x:{b['id']}")
    w.pick("Yes, cancel it")
    assert b["status"] == "cancelled" and b["cancelled_by"] == "customer" and w.bells == ["booking_cancelled"]


def test_cancelling_with_a_paid_advance_leaves_the_money_on_the_order(w):
    w.db.add("deals", id="d9", tenant_id=T1, stage="awaiting_payment", paid_paise=20000, refunded_paise=0)
    b = w.booking(advance_paise=20000, deal_id="d9")
    w.tap(f"bk_cancel:{b['id']}")
    assert b["status"] == "cancelled" and w.db.rows("deals")[0]["paid_paise"] == 20000
    assert w.db.rows("deals")[0]["stage"] == "awaiting_payment"      # staff refund it, as with the link


def test_two_bookings_ask_which_one(w):
    w.booking(start=ist("2026-11-25", "10:00"))
    w.booking(start=ist("2026-11-26", "10:00"))
    w.say("cancel my booking")
    assert list(w.choices()) == ["Wed 25 Nov, 10:00 AM", "Thu 26 Nov, 10:00 AM"]
    w.pick("Thu 26 Nov, 10:00 AM")
    assert "Thu 26 Nov" in w.last.body and "Yes, cancel it" in w.choices()


def test_a_held_booking_moved_nearer_gets_the_new_times_deadline(w):
    """The old hold ran past the new visit: an unpaid slot must free itself before it, for every caller."""
    b = w.booking(status="held", advance_paise=20000, deal_id="d9", start=ist("2026-11-28", "10:00"),
                  created_at=bk.iso(NOW - timedelta(hours=1)), hold_until=bk.iso(NOW + timedelta(hours=23)))
    _window(w)
    run(bk.move_booking(w.db, T1, b["id"], ist("2026-11-23", "18:00"), by="staff"))
    assert b["hold_until"] == bk.iso(ist("2026-11-23", "15:00"))
    assert "Pay the ₹200 advance by Mon 23 Nov, 3:00 PM" in w.last.body


def test_a_move_never_ends_the_hold_at_once_or_touches_an_unproved_link_hold(w):
    b = w.booking(status="held", advance_paise=20000, created_at=bk.iso(NOW - timedelta(hours=9)),
                  hold_until=bk.iso(NOW + timedelta(hours=15)))
    run(bk.move_booking(w.db, T1, b["id"], ist("2026-11-23", "10:30"), by="staff"))
    assert b["hold_until"] == bk.iso(NOW + timedelta(minutes=15))
    link = w.booking(status="held", source="link", phone="+919000000009", phone_checked=False, advance_paise=20000,
                     start=ist("2026-11-26", "12:00"), hold_until=bk.iso(NOW + timedelta(minutes=9)))
    run(bk.move_booking(w.db, T1, link["id"], ist("2026-11-27", "10:00"), by="customer"))
    assert link["hold_until"] == bk.iso(NOW + timedelta(minutes=9))


# ── how it starts ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["book", "Book appointment", " BOOKING ", "booking.", "I want to book"])
def test_short_exact_messages_open_it(w, text):
    assert w.say(text) is True and w.last.kind == "list"


@pytest.mark.parametrize("text", ["how much is a booking", "book?", "do you have the notebook", "can I book for Friday 5pm",
                                  "facebook", "", "cancel", "I want to cancel my order booking"])
def test_longer_sentences_stay_with_the_ai(w, text):
    w.booking()
    assert w.say(text) is False and w.sent == []


def test_move_and_cancel_words_without_a_booking_stay_with_the_ai(w):
    """"cancel my booking" may be about an order or a course: nothing of ours to cancel, so the AI answers."""
    for text in ("cancel my booking", "move my booking", "my bookings"):
        assert w.say(text) is False


def test_we_never_start_when_automatic_replies_are_off_but_taps_still_work(w):
    w.auto_reply = False
    assert w.say("book") is False
    w.auto_reply = True
    w.db.rows("leads")[0]["ai_enabled"] = False                      # staff took the chat over
    assert w.say("book") is False
    w.db.rows("leads")[0]["opted_out"] = True
    assert w.tap(ok_id()) is True and len(w.bookings("booked")) == 1  # their own tap is an answer to them


def test_words_wait_while_a_paid_intake_is_running(w, monkeypatch):
    monkeypatch.setattr("app.services.intake.get_in_progress_session", lambda *a, **k: {"id": "s1"})
    assert w.say("book") is False


@pytest.mark.parametrize("off", ["switch", "column", "services", "row"])
def test_off_means_words_do_nothing(w, off):
    if off == "switch":
        w.settings["chat_on"] = False
    elif off == "column":
        del w.settings["chat_on"]                                    # migration 415 not applied yet
    elif off == "row":
        w.db.tables["booking_settings"] = []
    else:
        w.only()
    assert w.say("book") is False and w.sent == []


def test_old_taps_after_the_switch_went_off(w):
    b = w.booking()
    w.settings["chat_on"] = False
    assert w.tap(ok_id()) is True
    assert len(w.bookings()) == 1 and "/book/tok" in w.last.body
    w.tap(f"bkc:x:{b['id']}")                                        # cancelling is never taken away
    assert "Yes, cancel it" in w.choices()


# ── the buttons on our own messages ─────────────────────────────────────────

def _window(w, open_=True):
    w.db.rows("leads")[0]["last_inbound_at"] = bk.iso(NOW - timedelta(hours=1 if open_ else 30))


def test_confirmation_offers_move_and_cancel_only_when_on(w):
    b = w.booking()
    _window(w)
    run(bm.send_confirmation(w.db, T1, b["id"]))
    assert w.last.taps == [("Move", f"bkc:d:b.{b['id']}:0"), ("Cancel booking", f"bkc:x:{b['id']}")]
    w.settings["chat_on"] = False
    run(bm.send_confirmation(w.db, T1, b["id"]))
    assert w.last.kind == "text"


def test_no_move_button_once_it_is_too_late(w):
    b = w.booking(start=ist("2026-11-23", "11:30"))
    _window(w)
    run(bm.send_confirmation(w.db, T1, b["id"]))
    assert w.last.kind == "text"
    run(bm._send_reminder(w.db, T1, b, "today"))
    assert [t for t, _ in w.last.taps] == ["Yes, coming", "Cancel"]


def test_reminder_gets_move_in_the_window_and_the_template_stays_as_approved(w, monkeypatch):
    b = w.booking()
    _window(w)
    run(bm._send_reminder(w.db, T1, b, "tomorrow"))
    assert w.last.taps == [("Yes, coming", f"bk_yes:{b['id']}"), ("Move", f"bkc:d:b.{b['id']}:0"), ("Cancel", f"bk_cancel:{b['id']}")]
    _window(w, False)
    seen = {}

    async def template(db, tenant_id, phone, key, values, payloads, **kw):
        seen["payloads"] = payloads
        return "wamid.T", "text"
    monkeypatch.setattr(bm, "_send_template", template)
    run(bm._send_reminder(w.db, T1, b, "tomorrow"))
    assert seen["payloads"] == [f"bk_yes:{b['id']}", f"bk_cancel:{b['id']}"]


# ── the switch ──────────────────────────────────────────────────────────────

def test_the_switch_is_off_by_default_and_needs_a_service(w):
    assert bsetup.DEFAULT_RULES["chat_on"] is False
    w.settings["chat_on"] = False
    assert bsetup.update_settings(w.db, T1, {"chat_on": True})["chat_on"] is True
    w.settings["chat_on"] = False
    w.only()
    with pytest.raises(bsetup.BookingError, match="service"):
        bsetup.update_settings(w.db, T1, {"chat_on": True})
    assert bsetup.update_settings(w.db, T1, {"chat_on": False, "days_ahead": 7})["days_ahead"] == 7


def test_rules_still_save_before_the_migration(w, monkeypatch):
    del w.settings["chat_on"]
    saved = bsetup.update_settings(w.db, T1, {"chat_on": False, "days_ahead": 9})   # what the screen sends
    assert saved["days_ahead"] == 9 and "chat_on" not in w.settings
    with pytest.raises(bsetup.BookingError):
        bsetup.update_settings(w.db, T1, {"chat_on": True})


# ── the AI starts it ────────────────────────────────────────────────────────

def _ai(calls, text="", *, buttons=True):
    """One reply through the real reply loop; the model is scripted. Returns (text, outcome, model calls made)."""
    made = []

    async def with_tools(messages, tools=None, **kw):
        made.append("tools")
        return text, calls

    async def plain(messages, **kw):
        made.append("plain")
        return "extra"
    ctx = deal_actions.DealContext(config={}, db=object(), lead_id=LEAD, tenant_id=T1, phone=PHONE,
                                   offerings_enabled=False, buttons_enabled=buttons)
    chat = [{"role": "system", "content": "s"}, {"role": "user", "content": "I need a haircut tomorrow?"}]
    got, _calls, outcome = run(deal_turn.converse_once(chat, [booking_ai.tool()], ctx, tenant_id=T1,
                                                       llm_with_tools=with_tools, llm=plain))
    return got, outcome, made


def _call(args: str) -> list[dict]:
    return [{"function": {"name": "start_booking", "arguments": args}}]


def test_the_ai_starts_the_list_with_one_model_call():
    text, outcome, made = _ai(_call('{"message": "Sure! Which day suits you, today or tomorrow?", "service": "Cut"}'))
    assert text == "Sure! Which day suits you, today or tomorrow?" and made == ["tools"]
    assert outcome.booking == {"what": "book", "service": "Cut"} and outcome.menu is None


def test_a_start_with_no_words_still_costs_no_extra_call():
    text, outcome, made = _ai(_call('{"what": "cancel"}'))
    assert text and made == ["tools"] and outcome.booking["what"] == "cancel"


def test_an_ordinary_reply_starts_nothing():
    _text, outcome, _made = _ai([], "We open at 10.")
    assert outcome.booking is None


def test_start_from_the_ai_opens_the_right_list(w):
    run(bc.start(w.db, T1, LEAD, PHONE, {"what": "book", "service": "cut"}))
    assert "Cut" in w.last.body and "Tue 24 Nov" in w.choices()
    run(bc.start(w.db, T1, LEAD, PHONE, {"what": "book", "service": "Massage"}))
    assert list(w.choices()) == ["Reading", "Cut"]
    run(bc.start(w.db, T1, LEAD, PHONE, {"what": "cancel"}))
    assert "couldn't find" in w.last.body
    w.settings["chat_on"] = False                                    # switched off a moment ago (prompt is cached 60 s)
    run(bc.start(w.db, T1, LEAD, PHONE, {"what": "book"}))
    assert "/book/tok" in w.last.body


def test_prompt_block_on_and_off(w):
    on = booking_ai.prompt_block(w.db, T1, chat=True)
    assert "start_booking" in on and "/book/tok" not in on and "Reading, Cut" in on and "never say a time is free" in on
    link = booking_ai.prompt_block(w.db, T1)                          # Instagram, Facebook, voice, SMS
    assert "/book/tok" in link and "start_booking" not in link
    assert booking_ai.chat_on(w.db, T1) is True
    w.settings["chat_on"] = False
    booking_ai.clear_cache()
    assert booking_ai.chat_on(w.db, T1) is False
    assert booking_ai.prompt_block(w.db, T1) == link
    w.settings.update(chat_on=True, link_on=False)                    # works whether or not the link is on
    booking_ai.clear_cache()
    assert booking_ai.chat_on(w.db, T1) is True and booking_ai.prompt_block(w.db, T1) == ""


def test_other_channels_never_get_the_tool():
    _text, outcome, _made = _ai(_call('{"message": "Sure"}'), buttons=False)
    assert outcome.booking is None


# ── the webhook ─────────────────────────────────────────────────────────────

def test_words_are_answered_before_the_ai_and_only_after_the_burst_check(w, monkeypatch):
    said = []

    async def reply(**kw):
        said.append(kw["message"])
    monkeypatch.setattr("app.db.supabase.get_supabase", lambda: w.db)
    monkeypatch.setattr("app.services.ai_reply.generate_reply", reply)
    monkeypatch.setattr("app.services.reply_debounce.wait_for_quiet", AsyncMock(return_value=True))
    monkeypatch.setattr("app.services.context_builder.build_scorer_context", lambda *a: "")

    def inbound(text):
        run(webhook._process_inbound_message_background(LEAD, T1, PHONE, text, "text", meta_message_id="wamid.in"))
    inbound("book")
    assert said == [] and w.last.kind == "list"
    assert w.db.rows("leads")[0]["last_inbound_at"] == bk.iso(NOW)
    inbound("do you book on Sundays")
    assert said == ["do you book on Sundays"]
    w.settings["chat_on"] = False
    inbound("book")
    assert said[-1] == "book"
