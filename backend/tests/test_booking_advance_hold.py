"""Group 3 B: any booking that needs an advance waits as "held" until it is paid. Deadline = the earlier of
created + A hours (24) and start - B hours (3), never under 15 minutes. One halfway note, then release_holds frees
the slot, tells the customer and rings staff. A link booking keeps its 15-minute number check, then gets the
advance deadline once the number is confirmed. Payment (webhook or staff) books it through confirm_if_ready."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from app.services import booking_messages as bm
from app.services import booking_orders as bo
from app.services import booking_setup as bsetup
from app.services import bookings as bk
from tests.test_booking_messages import IST as BM_IST, NOW as BM_NOW, PHONE, T1, iso, ist, w  # noqa: F401
from tests.test_bookings_engine import NOW, T1 as E_T1, clock, make_db, msgs  # noqa: F401
from tests.test_bookings_engine import ist as eist

CUT = "5e000000-0000-4000-8000-000000000002"      # the service with a ₹200 advance
READING = "5e000000-0000-4000-8000-000000000001"  # no advance
RAVI = "2e000000-0000-4000-8000-000000000001"


def run(coro):
    return asyncio.run(coro)


# ── the deadline ─────────────────────────────────────────────────────────────

def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=BM_IST)


def test_deadline_is_a_hours_after_booking_when_the_visit_is_far():
    created = _at(23, 9, 30)
    assert bsetup.advance_deadline(created, _at(26, 16), {}) == created + timedelta(hours=24)


def test_deadline_is_b_hours_before_the_visit_when_that_comes_first():
    assert bsetup.advance_deadline(_at(23, 9, 30), _at(24, 10), {}) == _at(24, 7)


def test_deadline_follows_the_owner_rules():
    rules = {"advance_wait_min": 360, "advance_before_min": 0}
    assert bsetup.advance_deadline(_at(23, 9), _at(26, 16), rules) == _at(23, 15)
    assert bsetup.advance_deadline(_at(23, 9), _at(23, 12), rules) == _at(23, 12)


def test_a_late_booking_gets_the_shortest_hold():
    created = _at(23, 9, 30)
    assert bsetup.advance_deadline(created, _at(23, 11), {}) == created + timedelta(minutes=15)
    assert bsetup.advance_deadline(created, _at(23, 12, 40), {}) == created + timedelta(minutes=15)  # 12:40-3h = 9:40


def test_the_two_rules_are_saved_with_their_limits():
    db = make_db()
    saved = bsetup.update_settings(db, E_T1, {"advance_wait_min": 720, "advance_before_min": 60})
    assert (saved["advance_wait_min"], saved["advance_before_min"]) == (720, 60)
    for bad in ({"advance_wait_min": 30}, {"advance_wait_min": 5000}, {"advance_before_min": 3000}):
        with pytest.raises(bsetup.BookingError):
            bsetup.update_settings(db, E_T1, bad)
    assert bsetup.DEFAULT_RULES["advance_wait_min"] == 1440 and bsetup.DEFAULT_RULES["advance_before_min"] == 180


# ── staff and chat bookings with an advance are held ────────────────────────

@pytest.fixture
def order(monkeypatch):
    made = AsyncMock(return_value={"deal_id": "d1", "payment_url": "https://rzp.io/l/adv", "advance": 20000})
    monkeypatch.setattr(bo, "create_advance_order", made)
    return made


def _book(db, **kw):
    args = dict(service_id=CUT, resource_id=RAVI, start_at=eist("2026-11-24", "10:00").isoformat(),
                phone="9876543210", customer_name="Priya", source="phone", send_advance_link=True)
    args.update(kw)
    return run(bk.create_booking(db, E_T1, **args))


@pytest.mark.parametrize("source", ["phone", "walk_in"])
def test_staff_bookings_with_an_advance_wait_held_until_b_hours_before(msgs, order, source):
    row, info = _book(make_db(), source=source)
    assert row["status"] == "held" and info["payment_url"] == "https://rzp.io/l/adv"
    assert row["hold_until"] == bk.iso(eist("2026-11-24", "07:00"))   # 10 AM visit - 3 h, before created + 24 h
    assert bm.phone_ok(row)
    msgs.send_confirmation.assert_not_awaited()                         # confirmed only once paid
    assert order.await_args.kwargs["send_whatsapp_message"] is True     # the pay link still goes to them


def test_a_far_booking_waits_a_hours(msgs, order):
    row, _ = _book(make_db(), start_at=eist("2026-11-26", "16:00").isoformat())
    assert row["hold_until"] == bk.iso(NOW + timedelta(hours=24))


def test_a_late_booking_holds_15_minutes(msgs, order):
    row, _ = _book(make_db(), start_at=eist("2026-11-23", "11:00").isoformat())
    assert row["hold_until"] == bk.iso(NOW + timedelta(minutes=15))


def test_without_an_advance_staff_bookings_are_booked_as_before(msgs, order):
    row, _ = _book(make_db(), service_id=READING)
    assert row["status"] == "booked" and row["hold_until"] is None
    msgs.send_confirmation.assert_awaited_once()
    row2, _ = _book(make_db(), send_advance_link=False)                 # advance link not asked for
    assert row2["status"] == "booked"


def test_staff_holds_do_not_use_up_the_link_hold_limit(msgs, order):
    db = make_db()
    _book(db)
    assert bk._unchecked_holds(db, E_T1, NOW) == 0


def test_a_link_booking_keeps_its_15_minute_number_check(msgs, order):
    row, _ = run(bk.create_booking(db := make_db(), E_T1, service_id=CUT, resource_id=RAVI,
                                   start_at=eist("2026-11-24", "16:00").isoformat(), phone="9876543210",
                                   customer_name="Priya", source="link", public=True))
    assert row["status"] == "held" and row["hold_until"] == bk.iso(NOW + timedelta(minutes=15))
    assert bk._unchecked_holds(db, E_T1, NOW) == 1


# ── payment books it (webhook or staff) ──────────────────────────────────────

def test_paying_books_a_staff_hold_and_sends_the_confirmation(w):
    w.booking(status="held", source="phone", phone_checked=False, advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW + timedelta(hours=6)))
    w.paid = True
    assert run(bm.confirm_paid_booking(w.db, T1, "d1")) == 1
    assert w.row()["status"] == "booked" and w.row()["hold_until"] is None
    assert any("confirmed" in s[2] for s in w.sent if s[0] == "text")
    assert run(bm.confirm_paid_booking(w.db, T1, "d1")) == 0        # nothing held on that order any more


def test_an_unpaid_or_other_order_books_nothing(w):
    w.booking(status="held", source="chat", phone_checked=True, advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW + timedelta(hours=6)))
    assert run(bm.confirm_paid_booking(w.db, T1, "d1")) == 0         # not paid yet
    w.paid = True
    assert run(bm.confirm_paid_booking(w.db, T1, "d9")) == 0
    assert run(bm.confirm_paid_booking(w.db, "t-2", "d1")) == 0      # another business
    assert w.row()["status"] == "held"


def test_the_razorpay_webhook_books_the_held_booking():
    from app.routes.intake import _handle_deal_payment_event
    from tests.test_orders import OrdersFake
    db = OrdersFake()
    db.add("leads", id="L1", tenant_id=T1, phone=PHONE, name="Priya")
    db.rows("deals").append({"id": "d1", "tenant_id": T1, "deal_number": 1, "stage": "awaiting_payment",
                             "total_paise": 80000, "paid_paise": 0, "lead_id": "L1", "payment_link": "https://p"})
    paid = {"payload": {"payment": {"entity": {"id": "pay_1", "amount": 20000}}}}
    confirm = AsyncMock(return_value=1)
    with patch("app.services.deals.get_supabase", return_value=db), \
         patch("app.routes.intake.get_supabase", return_value=db), \
         patch("app.routes.intake.send_whatsapp", AsyncMock()), \
         patch.object(bm, "confirm_paid_booking", confirm):
        assert run(_handle_deal_payment_event(paid, "payment_link.paid", "d1", T1)) == {"status": "ok"}
    confirm.assert_awaited_once()
    assert confirm.await_args.args[1:] == (T1, "d1")


def test_staff_taking_the_advance_books_the_held_booking():
    from app.services import orders
    from tests.test_orders import OrdersFake
    db = OrdersFake()
    db.rows("deals").append({"id": "d1", "tenant_id": T1, "deal_number": 1, "stage": "awaiting_payment",
                             "total_paise": 80000, "paid_paise": 0, "lead_id": None})
    confirm = AsyncMock(return_value=1)
    with patch.object(bm, "confirm_paid_booking", confirm), patch.object(orders, "ensure_invoice"):
        run(orders.take_payment(db, T1, "d1", 20000, "cash"))
    confirm.assert_awaited_once()
    assert confirm.await_args.args[1:] == (T1, "d1")


# ── the halfway note ─────────────────────────────────────────────────────────

def _held(w, *, made_ago: timedelta, left: timedelta, **kw):
    w.db.add("deals", id="d1", tenant_id=T1, payment_link="https://rzp.io/l/adv", paid_paise=0, stage="awaiting_payment")
    return w.booking(status="held", source="phone", advance_paise=20000, deal_id="d1",
                     created_at=iso(BM_NOW - made_ago), hold_until=iso(BM_NOW + left), advance_note_at=None,
                     start_at=iso(ist(23, 16)), **kw)


def test_the_halfway_note_goes_once_with_the_amount_the_deadline_and_the_link(w):
    _held(w, made_ago=timedelta(hours=5), left=timedelta(hours=1))   # hold 9 AM-11 AM: 10 AM is halfway
    w.booking  # noqa
    assert run(bm.release_holds(w.db, BM_NOW)) == 0                  # nothing released
    texts = [s[2] for s in w.sent if s[0] == "text"]
    assert len(texts) == 1
    assert "₹200" in texts[0] and bm.when_text(iso(BM_NOW + timedelta(hours=1))) in texts[0]
    assert "4:00 PM" in texts[0] and "https://rzp.io/l/adv" in texts[0]
    assert w.row()["advance_note_at"]
    run(bm.release_holds(w.db, BM_NOW + timedelta(minutes=20)))
    assert len([s for s in w.sent if s[0] == "text"]) == 1


def test_no_note_before_halfway(w):
    _held(w, made_ago=timedelta(hours=1), left=timedelta(hours=5))
    run(bm.release_holds(w.db, BM_NOW))
    assert w.sent == [] and w.row()["advance_note_at"] is None


def test_no_note_on_a_15_minute_hold(w):
    _held(w, made_ago=timedelta(minutes=10), left=timedelta(minutes=5))
    run(bm.release_holds(w.db, BM_NOW))
    assert w.sent == []


def test_no_note_once_paid(w):
    _held(w, made_ago=timedelta(hours=5), left=timedelta(hours=1))
    w.paid = True
    run(bm.release_holds(w.db, BM_NOW))
    assert not any("₹200" in s[2] for s in w.sent if s[0] == "text")


def test_outside_24_hours_the_note_goes_by_its_template(w):
    _held(w, made_ago=timedelta(hours=5), left=timedelta(hours=1))
    w.window(False)
    w.approve("advance_due")
    run(bm.release_holds(w.db, BM_NOW))
    tpl = [s for s in w.sent if s[0] == "template"]
    assert len(tpl) == 1 and tpl[0][2] == "anril_advance_due"
    values = [p["text"] for p in tpl[0][3][-1]["parameters"]]
    assert values[0] == "Priya" and values[1] == "₹200" and values[-1] == "https://rzp.io/l/adv"
    spec = bm.BOOKING_TEMPLATES["advance_due"]
    assert spec["body"].count("{{") == 5 and not spec["body"].rstrip().endswith("}}")


def test_the_advance_template_is_in_set_up_templates():
    from app.services import template_setup
    e = template_setup.entry("advance_due")
    assert e and e.name == "anril_advance_due" and len(e.labels) == 5


# ── release at the deadline ──────────────────────────────────────────────────

def test_release_frees_the_slot_tells_the_customer_and_rings_staff(w):
    w.booking(status="held", source="phone", advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW - timedelta(minutes=3)), advance_note_at=iso(BM_NOW - timedelta(hours=3)))
    assert run(bm.release_holds(w.db, BM_NOW)) == 1
    assert w.row()["status"] == "cancelled" and w.released == ["bk-1"]
    assert "cancelled" not in bsetup.LIVE                            # the slot is free for others again
    told = [s[2] for s in w.sent if s[0] == "text"]
    assert len(told) == 1 and "advance was not paid" in told[0] and "book another time" in told[0]
    rung = [b for b in w.bells if b["type"] == "booking_cancelled"]
    assert {b["user"] for b in rung} == {"u-owner", "u-mgr", "u-ravi"}
    assert "advance" in rung[0]["message"]


def test_an_unconfirmed_link_hold_is_released_without_a_bell(w):
    w.booking(status="held", source="link", phone_checked=False, advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW - timedelta(minutes=3)))
    run(bm.release_holds(w.db, BM_NOW))
    assert w.row()["status"] == "cancelled" and w.bells == [] and w.sent == []


# ── a link booking: number confirmed -> the advance deadline ────────────────

def test_confirming_the_number_starts_the_7_minute_pay_window(w):
    """The customer's own link booking: once the number is proved, the payment step starts and lasts 7 minutes
    (even if that ends before the 15-minute number check would have)."""
    created = BM_NOW - timedelta(minutes=5)
    w.booking(status="held", source="link", phone_checked=False, advance_paise=20000, deal_id="d1",
              created_at=iso(created), hold_until=iso(created + timedelta(minutes=15)),
              start_at=iso(ist(25, 16)), end_at=iso(ist(25, 17)), block_end_at=iso(ist(25, 17)))
    assert run(bm.handle_booking_code(w.db, T1, "lead-1", PHONE, "BK-0012")) is True
    row = w.row()
    assert row["status"] == "held" and row["phone_checked"] is True
    assert row["hold_until"] == iso(BM_NOW + timedelta(minutes=7))


def test_sending_the_code_again_does_not_restart_the_pay_window(w):
    w.booking(status="held", source="link", phone_checked=False, advance_paise=20000, deal_id="d1",
              created_at=iso(BM_NOW - timedelta(minutes=5)), hold_until=iso(BM_NOW + timedelta(minutes=10)),
              start_at=iso(ist(25, 16)), end_at=iso(ist(25, 17)), block_end_at=iso(ist(25, 17)))
    run(bm.handle_booking_code(w.db, T1, "lead-1", PHONE, "BK-0012"))
    later = BM_NOW + timedelta(minutes=4)
    with patch.object(bm, "_now", lambda: later):
        run(bm.handle_booking_code(w.db, T1, "lead-1", PHONE, "BK-0012"))
    assert w.row()["hold_until"] == iso(BM_NOW + timedelta(minutes=7))


def test_a_staff_booking_confirming_its_number_still_moves_to_the_advance_deadline(w):
    created = BM_NOW - timedelta(minutes=5)
    w.booking(status="held", source="phone", phone_checked=False, advance_paise=20000, deal_id="d1",
              created_at=iso(created), hold_until=iso(created + timedelta(minutes=15)),
              start_at=iso(ist(25, 16)), end_at=iso(ist(25, 17)), block_end_at=iso(ist(25, 17)))
    run(bm.handle_booking_code(w.db, T1, "lead-1", PHONE, "BK-0012"))
    assert w.row()["hold_until"] == iso(created + timedelta(hours=24))


def test_confirming_the_number_never_shortens_the_hold(w):
    created = BM_NOW - timedelta(minutes=5)
    w.booking(status="held", source="phone", phone_checked=False, advance_paise=20000, deal_id="d1",
              created_at=iso(created), hold_until=iso(created + timedelta(minutes=15)),
              start_at=iso(ist(23, 12)), end_at=iso(ist(23, 13)), block_end_at=iso(ist(23, 13)))
    run(bm.handle_booking_code(w.db, T1, "lead-1", PHONE, "BK-0012"))
    assert w.row()["hold_until"] == iso(created + timedelta(minutes=15))


# ── hostile review (planner), 21 Dec ─────────────────────────────────────────

def test_a_halfway_note_that_falls_at_night_waits_for_message_hours(w):
    _held(w, made_ago=timedelta(hours=11), left=timedelta(hours=1))   # hold 11 PM-11 AM: halfway is 5 AM
    run(bm.release_holds(w.db, BM_NOW - timedelta(hours=5)))          # 5 AM: outside 9 AM-9 PM
    assert [s for s in w.sent if s[0] == "text"] == [] and w.row()["advance_note_at"] is None
    run(bm.release_holds(w.db, BM_NOW - timedelta(hours=1)))          # 9 AM: the note goes
    assert len([s for s in w.sent if s[0] == "text"]) == 1


def test_no_note_without_a_live_pay_link(w):
    """A pay link lives 24 h (payment_razorpay._LINK_EXPIRE_SECONDS); an expired one is cleared. A note with a
    booking code where the link should be helps nobody."""
    _held(w, made_ago=timedelta(hours=5), left=timedelta(hours=1))
    w.db.rows("deals")[0]["payment_link"] = None
    run(bm.release_holds(w.db, BM_NOW))
    assert not any("₹200" in s[2] for s in w.sent if s[0] == "text")


def test_the_advance_wait_is_at_most_24_hours_because_a_pay_link_lives_24_hours():
    db = make_db()
    assert bsetup.update_settings(db, E_T1, {"advance_wait_min": 1440})["advance_wait_min"] == 1440
    with pytest.raises(bsetup.BookingError):
        bsetup.update_settings(db, E_T1, {"advance_wait_min": 1500})


# ── a customer booking themselves has 7 minutes to pay (Prem, 22 Dec) ───────

@pytest.mark.parametrize("source", ["chat", "ai"])
def test_a_customer_booking_in_the_chat_is_held_7_minutes(msgs, order, source):
    row, _ = _book(make_db(), source=source, in_chat=True)
    assert row["status"] == "held" and row["hold_until"] == bk.iso(NOW + timedelta(minutes=7))


def test_a_staff_booking_still_gets_the_owners_advance_deadline(msgs, order):
    row, _ = _book(make_db(), source="phone", start_at=eist("2026-11-26", "16:00").isoformat())
    assert row["hold_until"] == bk.iso(NOW + timedelta(hours=24))


def test_the_customer_sources_are_real_sources():
    assert set(bsetup.CUSTOMER_SOURCES) <= set(bk.SOURCES) and bsetup.PAY_MINUTES == 7
    assert set(bsetup.CUSTOMER_SOURCES) == {"link", "chat", "ai"}


def _row(**kw):
    base = dict(status="held", advance_paise=20000, created_at=bk.iso(NOW - timedelta(minutes=3)),
                hold_until=bk.iso(NOW + timedelta(minutes=4)), phone_checked=True)
    base.update(kw)
    return base


@pytest.mark.parametrize("source", ["chat", "ai", "link"])
def test_a_move_never_gives_a_customer_the_long_hold(source):
    start = eist("2026-11-28", "16:00")                               # far away: the owner's rule would say 24 h
    got = bk._moved_hold(_row(source=source), start, {}, NOW)
    assert got == {"hold_until": bk.iso(NOW + timedelta(minutes=7))}
    longer = _row(source=source, hold_until=bk.iso(NOW + timedelta(minutes=12)))
    assert bk._moved_hold(longer, start, {}, NOW) == {"hold_until": bk.iso(NOW + timedelta(minutes=12))}


def test_a_move_of_an_unproved_link_hold_keeps_its_number_check():
    assert bk._moved_hold(_row(source="link", phone_checked=False), eist("2026-11-28", "16:00"), {}, NOW) == {}


def test_a_staff_move_keeps_the_owners_deadline():
    got = bk._moved_hold(_row(source="phone"), eist("2026-11-28", "16:00"), {}, NOW)
    assert got == {"hold_until": bk.iso(NOW - timedelta(minutes=3) + timedelta(hours=24))}


def test_a_customer_hold_is_released_at_its_time_with_no_grace(w):
    w.booking(status="held", source="chat", phone_checked=True, advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW - timedelta(seconds=30)))
    assert run(bm.release_holds(w.db, BM_NOW)) == 1
    assert w.row()["status"] == "cancelled" and w.row()["cancelled_by"] == "system"


def test_a_staff_hold_still_waits_the_grace(w):
    w.booking(status="held", source="phone", advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW - timedelta(seconds=30)))
    assert run(bm.release_holds(w.db, BM_NOW)) == 0 and w.row()["status"] == "held"
    assert run(bm.release_holds(w.db, BM_NOW + timedelta(minutes=2))) == 1
    assert w.row()["status"] == "cancelled"


def _deal_with_link(w, **kw):
    row = dict(id="d1", tenant_id=T1, razorpay_payment_link_id="plink_1", payment_link="https://rzp.io/l/adv",
               link_expires_at=iso(BM_NOW + timedelta(hours=20)), paid_paise=0, stage="awaiting_payment")
    row.update(kw)
    w.db.add("deals", **row)


@pytest.mark.parametrize("source", ["chat", "phone"])
def test_release_cancels_the_pay_link_before_freeing_the_slot(w, monkeypatch, source):
    _deal_with_link(w)
    seen = []

    async def cancel(plink_id, tenant_id):
        seen.append((plink_id, tenant_id, w.row()["status"]))
        return True

    monkeypatch.setattr("app.services.payment_razorpay.cancel_payment_link", cancel)
    w.booking(status="held", source=source, phone_checked=True, advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW - timedelta(minutes=3)))
    assert run(bm.release_holds(w.db, BM_NOW)) == 1
    assert seen == [("plink_1", T1, "held")] and w.row()["status"] == "cancelled"


def test_a_failing_link_cancel_does_not_stop_the_release(w, monkeypatch):
    _deal_with_link(w)

    async def cancel(plink_id, tenant_id):
        raise RuntimeError("razorpay down")

    monkeypatch.setattr("app.services.payment_razorpay.cancel_payment_link", cancel)
    w.booking(status="held", source="chat", phone_checked=True, advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW - timedelta(minutes=3)))
    assert run(bm.release_holds(w.db, BM_NOW)) == 1 and w.row()["status"] == "cancelled"


def test_a_link_razorpay_wont_cancel_gives_the_payment_two_minutes_to_reach_us(w, monkeypatch):
    """Paid at 6:59, the webhook is still on its way: Razorpay refuses the cancel, so the slot isn't given away yet."""
    _deal_with_link(w)

    async def cancel(plink_id, tenant_id):
        return False

    monkeypatch.setattr("app.services.payment_razorpay.cancel_payment_link", cancel)
    w.booking(status="held", source="chat", phone_checked=True, advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW - timedelta(seconds=30)))
    assert run(bm.release_holds(w.db, BM_NOW)) == 0 and w.row()["status"] == "held"
    w.paid = True                                      # the webhook lands
    assert run(bm.release_holds(w.db, BM_NOW + timedelta(minutes=1))) == 1 and w.row()["status"] == "booked"


def test_a_link_that_stays_uncancelled_is_released_after_the_two_minutes(w, monkeypatch):
    _deal_with_link(w)

    async def cancel(plink_id, tenant_id):
        return False

    monkeypatch.setattr("app.services.payment_razorpay.cancel_payment_link", cancel)
    w.booking(status="held", source="chat", phone_checked=True, advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW - timedelta(seconds=30)))
    assert run(bm.release_holds(w.db, BM_NOW)) == 0
    assert run(bm.release_holds(w.db, BM_NOW + timedelta(minutes=2))) == 1 and w.row()["status"] == "cancelled"


def test_no_cancel_for_another_businesss_order_or_an_expired_link(w, monkeypatch):
    seen = []

    async def cancel(plink_id, tenant_id):
        seen.append(plink_id)
        return True

    monkeypatch.setattr("app.services.payment_razorpay.cancel_payment_link", cancel)
    _deal_with_link(w, tenant_id="t-2")
    w.booking(status="held", source="chat", advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW - timedelta(minutes=3)))
    _deal_with_link(w, id="d2", razorpay_payment_link_id="plink_2", link_expires_at=iso(BM_NOW - timedelta(minutes=1)))
    w.booking(id="bk-2", number=13, status="held", source="chat", advance_paise=20000, deal_id="d2",
              hold_until=iso(BM_NOW - timedelta(minutes=3)), start_at=iso(ist(24, 16)),
              end_at=iso(ist(24, 17)), block_end_at=iso(ist(24, 17)))
    assert run(bm.release_holds(w.db, BM_NOW)) == 2 and seen == []


def test_a_paid_hold_is_booked_and_its_link_is_left_alone(w, monkeypatch):
    _deal_with_link(w)
    seen = []

    async def cancel(plink_id, tenant_id):
        seen.append(plink_id)
        return True

    monkeypatch.setattr("app.services.payment_razorpay.cancel_payment_link", cancel)
    w.paid = True
    w.booking(status="held", source="chat", phone_checked=True, advance_paise=20000, deal_id="d1",
              hold_until=iso(BM_NOW - timedelta(minutes=1)))
    assert run(bm.release_holds(w.db, BM_NOW)) == 1
    assert w.row()["status"] == "booked" and seen == []


def test_a_7_minute_hold_gets_no_halfway_note(w):
    w.db.add("deals", id="d1", tenant_id=T1, payment_link="https://rzp.io/l/adv", paid_paise=0, stage="awaiting_payment")
    w.booking(status="held", source="chat", phone_checked=True, advance_paise=20000, deal_id="d1",
              created_at=iso(BM_NOW - timedelta(minutes=4)), hold_until=iso(BM_NOW + timedelta(minutes=3)),
              advance_note_at=None)
    run(bm.release_holds(w.db, BM_NOW))
    assert w.sent == []


def test_the_pay_by_words_say_the_short_window():
    b = {"source": "chat", "hold_until": iso(BM_NOW + timedelta(minutes=7))}
    assert bm.pay_by_text(b, BM_NOW) == "within 7 minutes (by 10:07 AM)"
    assert bm.pay_by_text(b, BM_NOW + timedelta(minutes=5)) == "within 2 minutes (by 10:07 AM)"
    assert bm.pay_by_text(b, BM_NOW + timedelta(minutes=6, seconds=30)) == "within 1 minute (by 10:07 AM)"
    staff = {"source": "phone", "hold_until": iso(ist(24, 7))}
    assert bm.pay_by_text(staff, BM_NOW) == "by " + bm.when_text(iso(ist(24, 7)))
