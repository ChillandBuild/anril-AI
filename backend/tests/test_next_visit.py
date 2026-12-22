"""The next visit saved on a booking the customer came for: only a date, or a real booking (migration 417).
Saving it, how it reads, the order page's lookup, and the line on the bill."""
import re
import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services import bill_files, journeys, next_visit, orders
from app.services import bookings as bk
from test_bookings_api import MANAGER, NOBODY, OWNER, RAVI, VIEWER, T1, T2, add_booking, as_, env  # noqa: F401
from test_bookings_engine import ist
from tests.test_orders import T as SHOP, _deal, _lead, db as shop_db  # noqa: F401  (the fixture)

CAME = "b0000000-0000-4000-8000-000000000001"
NEXT = "b0000000-0000-4000-8000-000000000002"
RAVI_COLUMN = "2e000000-0000-4000-8000-000000000001"
CHAIR_2 = "2e000000-0000-4000-8000-000000000002"
DEAL = "de000000-0000-4000-8000-000000000001"
URL = f"/api/v1/bookings/{CAME}/next-visit"


def came(env, **kw):
    """Came this morning (the clock is Mon 23 Nov 2026, 9:30 AM IST)."""
    return add_booking(env.db, **{"id": CAME, "number": 1, "status": "came", "start": ist("2026-11-23", "09:00"),
                                  "deal_id": DEAL, **kw})


def later(env, **kw):
    return add_booking(env.db, **{"id": NEXT, "number": 2, "start": ist("2026-12-01", "11:00"), **kw})


def put(env, who=OWNER, **body):
    return as_(env, who).put(URL, json=body)


def row(env, booking_id=CAME):
    return next(b for b in env.db.rows("bookings") if b["id"] == booking_id)


# ── only a date ──────────────────────────────────────────────────

def test_a_date_is_saved_and_reads_like_a_customer_would_say_it(env):
    came(env)
    out = put(env, date="2027-01-12")
    assert out.status_code == 200
    assert out.json() == {"date": "2027-01-12", "start_at": None, "booking_id": None, "text": "Tue 12 Jan"}
    assert row(env)["next_visit_on"] == "2027-01-12" and row(env)["next_booking_id"] is None


@pytest.mark.parametrize("day,ok", [("2026-11-23", False), ("2026-11-20", False), ("2026-11-24", True),
                                    ("2027-12-28", True), ("2027-12-29", False)])
def test_the_date_is_from_tomorrow_to_400_days(env, day, ok):
    came(env)
    out = put(env, date=day)
    assert (out.status_code == 200) is ok
    if not ok:
        assert out.status_code == 400 and "tomorrow" in out.json()["detail"]
        assert not row(env).get("next_visit_on")


@pytest.mark.parametrize("bad", ["soon", "", "2026-13-40"])
def test_a_bad_date_is_refused_and_keeps_what_was_saved(env, bad):
    came(env, next_visit_on="2027-01-12")
    out = put(env, date=bad)
    assert out.status_code == 400 and "valid date" in out.json()["detail"]
    assert row(env)["next_visit_on"] == "2027-01-12"


def test_both_is_refused_and_neither_clears_it(env):
    came(env, next_visit_on="2027-01-12")
    later(env)
    assert put(env, date="2027-01-12", booking_id=NEXT).status_code == 400
    out = put(env, date=None, booking_id=None)
    assert out.status_code == 200 and out.json() is None
    assert row(env)["next_visit_on"] is None and row(env)["next_booking_id"] is None


@pytest.mark.parametrize("status", ["held", "booked", "no_show", "cancelled"])
def test_only_after_they_came(env, status):
    came(env, status=status)
    out = put(env, date="2027-01-12")
    assert out.status_code == 400 and "Came" in out.json()["detail"]


# ── a real booking ───────────────────────────────────────────────

def test_a_booking_is_linked_and_replaces_the_date(env):
    came(env, next_visit_on="2027-01-12")
    later(env)
    out = put(env, booking_id=NEXT)
    assert out.status_code == 200
    assert out.json() == {"date": "2026-12-01", "start_at": row(env, NEXT)["start_at"], "booking_id": NEXT,
                          "text": "Tue 1 Dec, 11:00 AM"}
    assert row(env)["next_visit_on"] is None and row(env)["next_booking_id"] == NEXT
    assert put(env, date="2027-01-12").json()["text"] == "Tue 12 Jan"
    assert row(env)["next_booking_id"] is None


def test_the_same_phone_or_the_same_lead_is_the_same_customer(env):
    came(env)
    later(env, phone="+919000000009")                       # same lead, a new number
    assert put(env, booking_id=NEXT).status_code == 200
    row(env, NEXT).update(phone="+919876543210", lead_id=None)
    assert put(env, booking_id=NEXT).status_code == 200


@pytest.mark.parametrize("change,words", [
    ({"tenant_id": T2}, "not found"),
    ({"phone": "+919000000009", "lead_id": "10000000-0000-4000-8000-000000000009"}, "another customer"),
    ({"phone": "+919000000009", "lead_id": None}, "another customer"),
    ({"status": "cancelled"}, "cancelled"),
    ({"status": "no_show"}, "no show"),
    ({"status": "came"}, "came"),
    ({"start": ist("2026-11-23", "09:15")}, "already passed"),
])
def test_a_booking_that_cannot_be_the_next_visit(env, change, words):
    came(env)
    later(env, **change)
    out = put(env, booking_id=NEXT)
    assert out.status_code in (400, 404) and words in out.json()["detail"]
    assert not row(env).get("next_booking_id")


def test_two_bookings_with_no_lead_and_different_phones_are_not_one_customer(env):
    came(env, lead_id=None)
    later(env, lead_id=None, phone="+919000000009")
    assert put(env, booking_id=NEXT).status_code == 400


@pytest.mark.parametrize("bad", [CAME, "not-an-id", "b0000000-0000-4000-8000-00000000000f"])
def test_itself_or_an_unknown_booking_is_refused(env, bad):
    came(env)
    assert put(env, booking_id=bad).status_code in (400, 404)


# ── who may ──────────────────────────────────────────────────────

def test_the_same_people_as_came(env):
    came(env)
    assert put(env, who=MANAGER, date="2027-01-12").status_code == 200
    assert put(env, who=RAVI, date="2027-01-13").status_code == 200          # his own column
    assert put(env, who=VIEWER, date="2027-01-14").status_code == 403
    assert put(env, who=NOBODY, date="2027-01-14").status_code == 403
    row(env)["resource_id"] = CHAIR_2
    assert put(env, who=RAVI, date="2027-01-14").status_code == 403
    row(env)["tenant_id"] = T2
    assert put(env, date="2027-01-14").status_code == 404
    assert row(env)["next_visit_on"] == "2027-01-13"


# ── how it reads ─────────────────────────────────────────────────

def test_a_moved_booking_shows_its_new_time_and_a_cancelled_one_nothing(env):
    b = came(env, next_booking_id=NEXT)
    later(env)
    row(env, NEXT)["start_at"] = bk.iso(ist("2026-12-03", "16:30"))
    assert next_visit.of_booking(env.db, T1, b)["text"] == "Thu 3 Dec, 4:30 PM"
    for status, shown in (("cancelled", False), ("no_show", False), ("came", True), ("held", True)):
        row(env, NEXT)["status"] = status
        assert bool(next_visit.of_booking(env.db, T1, b)) is shown, status
    row(env, NEXT).update(status="booked", tenant_id=T2)
    assert next_visit.of_booking(env.db, T1, b) is None


def test_the_day_board_carries_it_with_one_lookup_for_all(env):
    came(env, next_booking_id=NEXT)
    add_booking(env.db, id="b0000000-0000-4000-8000-000000000003", number=3, status="came", next_visit_on="2027-01-12",
                start=ist("2026-11-23", "08:00"), phone="+919000000003")
    add_booking(env.db, id="b0000000-0000-4000-8000-000000000004", number=4, status="came", next_booking_id=NEXT,
                start=ist("2026-11-23", "07:00"), phone="+919000000004")
    later(env)
    with patch.object(next_visit, "_linked", wraps=next_visit._linked) as looked:
        day = as_(env, OWNER).get("/api/v1/bookings/day?date=2026-11-23").json()
    assert looked.call_count == 1
    assert {b["number"]: (b["next_visit"] or {}).get("text") for b in day["bookings"]} == {
        1: "Tue 1 Dec, 11:00 AM", 3: "Tue 12 Jan", 4: "Tue 1 Dec, 11:00 AM"}


def test_the_board_still_opens_when_the_lookup_fails(env):
    came(env, next_booking_id=NEXT)
    with patch.object(next_visit, "_linked", side_effect=RuntimeError("db down")):
        day = as_(env, OWNER).get("/api/v1/bookings/day?date=2026-11-23")
    assert day.status_code == 200 and day.json()["bookings"][0]["next_visit"] is None


# ── the order page ───────────────────────────────────────────────

def of_order(env, who=OWNER, deal=DEAL):
    return as_(env, who).get(f"/api/v1/bookings/by-order/{deal}")


def test_the_order_page_finds_its_booking(env):
    b = came(env, next_visit_on="2027-01-12")
    out = of_order(env)
    assert out.status_code == 200 and out.json() == {
        "booking_id": CAME, "status": "came", "service_id": b["service_id"], "resource_id": RAVI_COLUMN,
        "lead_id": b["lead_id"], "phone": "+919876543210", "customer_name": "Priya",
        "next_visit": {"date": "2027-01-12", "start_at": None, "booking_id": None, "text": "Tue 12 Jan"}}


def test_an_order_that_is_no_bookings_gives_nothing(env):
    came(env)
    assert of_order(env, deal="de000000-0000-4000-8000-000000000009").json() is None
    assert of_order(env, deal="not-an-id").json() is None
    row(env)["tenant_id"] = T2
    assert of_order(env).json() is None


def test_the_order_page_lookup_keeps_to_the_persons_own_column(env):
    came(env)
    assert of_order(env, who=NOBODY).status_code == 403
    assert of_order(env, who=RAVI).json()["booking_id"] == CAME
    assert of_order(env, who=VIEWER).json()["booking_id"] == CAME      # no column of their own: sees every column
    row(env)["resource_id"] = CHAIR_2
    assert of_order(env, who=RAVI).json() is None


# ── the bill ─────────────────────────────────────────────────────

TOKEN = "tok_abcdefghijklmnopqr"


def bill(db, **deal):
    _deal(db, **{"lead_id": "L1", "stage": "won", "bill_token": TOKEN, "invoice_number": "2026-27/0045",
                 "total_paise": 50000, "paid_paise": 50000, "bill_type": "simple", "gst_paise": 0, **deal})
    db.add("deal_items", tenant_id=SHOP, deal_id="d1", name="Facial", variant_label=None, qty=1, unit_price_paise=50000,
           gst_rate=0)


def visit(db, **kw):
    return db.add("bookings", **{"tenant_id": SHOP, "number": 1, "phone": "+919840012345", "lead_id": "L1",
                                 "status": "came", "deal_id": "d1", "start_at": "2026-12-22T05:30:00+00:00", **kw})


def test_the_bill_says_the_next_visit(shop_db):
    _lead(shop_db)
    bill(shop_db)
    assert orders.public_bill(shop_db, TOKEN)["next_visit"] is None
    visit(shop_db, next_visit_on="2027-01-12")
    assert orders.public_bill(shop_db, TOKEN)["next_visit"] == "Tue 12 Jan"
    n = visit(shop_db, number=2, deal_id=None, status="booked", start_at="2027-01-12T05:30:00+00:00")
    shop_db.rows("bookings")[0].update(next_visit_on=None, next_booking_id=n["id"])
    assert orders.public_bill(shop_db, TOKEN)["next_visit"] == "Tue 12 Jan, 11:00 AM"


def test_a_past_next_visit_stays_on_the_old_bill(shop_db):
    _lead(shop_db)
    bill(shop_db)
    visit(shop_db, next_visit_on="2020-01-14")
    assert orders.public_bill(shop_db, TOKEN)["next_visit"] == "Tue 14 Jan"


def test_a_family_on_one_phone_never_sees_each_others_visit(shop_db):
    _lead(shop_db)
    bill(shop_db)
    visit(shop_db, customer_name="Amma")
    visit(shop_db, number=2, customer_name="Child", deal_id="d2", next_visit_on="2027-01-12")
    assert orders.public_bill(shop_db, TOKEN)["next_visit"] is None


@pytest.mark.parametrize("stage", ["lost", "quoted"])
def test_not_on_a_cancelled_bill_or_a_quote(shop_db, stage):
    _lead(shop_db)
    bill(shop_db, stage=stage, quote_sent_at="2026-12-22T05:30:00+00:00")
    visit(shop_db, next_visit_on="2027-01-12")
    assert orders.public_bill(shop_db, TOKEN)["next_visit"] is None


def test_a_lookup_problem_never_breaks_a_bill(shop_db, caplog):
    _lead(shop_db)
    bill(shop_db)
    visit(shop_db, next_visit_on="2027-01-12")
    with patch.object(next_visit, "of_booking", side_effect=RuntimeError("column next_visit_on does not exist")):
        out = orders.public_bill(shop_db, TOKEN)
    assert out["next_visit"] is None and out["total_paise"] == 50000
    assert "next visit" in caplog.text


@pytest.mark.parametrize("draw", [bill_files.bill_png, bill_files.invoice_pdf])
def test_the_picture_and_the_pdf_carry_the_line_only_when_there_is_one(draw):
    pytest.importorskip("fpdf")
    plain = bill_files.sample_bill()
    line = {**plain, "next_visit": "Tue 12 Jan, 11:00 AM"}
    a, b = draw(plain), draw(line)
    assert a[:4] == b[:4] and a[:4] in (b"\x89PNG", b"%PDF")
    assert len(b) != len(a)
    assert len(draw({**plain, "next_visit": None})) == len(a)


# ── the migration ────────────────────────────────────────────────

def test_the_newest_trigger_check_lists_every_start():
    folder = Path(__file__).resolve().parents[1] / "supabase" / "migrations"
    last = [p for p in sorted(folder.glob("*.sql")) if "ADD CONSTRAINT journeys_trigger_check" in p.read_text(encoding="utf-8")][-1]
    listed = re.search(r"journeys_trigger_check CHECK \(trigger IN \((.*?)\)\)", last.read_text(encoding="utf-8"), re.S)
    assert set(re.findall(r"'(\w+)'", listed.group(1))) == set(journeys.TRIGGERS)
