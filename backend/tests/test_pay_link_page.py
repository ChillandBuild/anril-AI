"""Anril's pay page for one Razorpay link that isn't a bill's own link: a course fee part, a
form-answers booking, an AI-chat package. /pay/{link token}: the token is signed by the server and
names the business and the link, so nothing new is stored. Razorpay is faked as in test_pay_page."""
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.services import pay_page
from tests.fake_supabase import FakeSupabase
from tests.test_pay_page import TENANT, _db, _Later, rzp, settle  # noqa: F401  (fixtures)

FEE_LINK = {"id": "plink_Fee1234567", "status": "created", "amount": 1000, "amount_paid": 0,
            "description": "Fee part 2", "customer": {"contact": "+916369781582", "name": "Keerthi"},
            "notes": {"deal_id": "d-1", "fee_plan_id": "fp-1", "fee_part": "1"}}
FORM_LINK = {"id": "plink_Frm1234567", "status": "created", "amount": 500, "amount_paid": 0,
             "description": "Consultation — Keerthi (IN-ABCD1234)", "customer": {"contact": "+916369781582"},
             "notes": {"booking_id": "s-1", "booking_ref": "IN-ABCD1234"}}


def _token(plink_id: str, tenant: str = TENANT) -> str:
    return pay_page.link_pay_url(tenant, plink_id).rsplit("/", 1)[1]


def _with_session(db: FakeSupabase, **over) -> FakeSupabase:
    db.add("intake_sessions", **{"id": "s-1", "tenant_id": TENANT, "lead_id": "lead-1", "status": "awaiting_payment",
                                 "razorpay_payment_id": None, **over})
    return db


@pytest.fixture
def intake_settle():
    calls = []

    async def fake(session_id, payment_id, amount_paise):
        calls.append((session_id, payment_id, amount_paise))
        return True

    with patch("app.routes.intake.settle_intake_payment", fake):
        yield calls


# ── The token ──

def test_a_link_token_names_the_business_and_the_link_and_cannot_be_altered():
    token = _token("plink_Fee1234567")
    assert pay_page._link_target(token) == (TENANT, "plink_Fee1234567")
    forged = token[:-1] + ("A" if token[-1] != "A" else "B")   # another link of the same business
    with pytest.raises(HTTPException) as e:
        pay_page._link_target(forged)
    assert e.value.status_code == 404


def test_a_bill_token_is_never_read_as_a_link_token():
    assert pay_page._is_link_token("tok_abcdefghijklmnop") is False
    assert pay_page._is_link_token(_token("plink_Fee1234567")) is True


# ── The page ──

@pytest.mark.asyncio
async def test_a_fee_part_shows_its_own_amount_on_the_order(rzp):
    rzp.link = dict(FEE_LINK)
    out = await pay_page.page(_db(total_paise=3000), _token("plink_Fee1234567"))
    assert out["state"] == "open" and out["amount_paise"] == 1000
    assert out["number"] == "D-0013"
    assert out["items"] == [{"name": "Fee part 2", "qty": 1, "line_total_paise": 1000}]
    assert out["total_paise"] == 1000 and out["balance_paise"] == 1000
    assert out["prefill"] == {"contact": "+916369781582", "name": "Keerthi"}
    assert out["business"] == "Anril AI Tech"


@pytest.mark.asyncio
async def test_a_form_answers_booking_shows_its_booking_code(rzp):
    rzp.link = dict(FORM_LINK)
    out = await pay_page.page(_with_session(_db()), _token("plink_Frm1234567"))
    assert out["state"] == "open" and out["amount_paise"] == 500
    assert out["number"] == "IN-ABCD1234" and out["is_booking"] is True
    assert out["prefill"] == {"contact": "+916369781582"}   # no name on the link: Razorpay asks for it


@pytest.mark.asyncio
async def test_no_saved_phone_means_checkout_asks_for_it(rzp):
    rzp.link = {**FORM_LINK, "customer": {}}
    out = await pay_page.page(_with_session(_db()), _token("plink_Frm1234567"))
    assert out["prefill"] == {}


@pytest.mark.asyncio
async def test_a_link_naming_another_business_order_shows_none_of_it(rzp):
    rzp.link = dict(FEE_LINK)
    db = _db(tenant_id="t-other")
    out = await pay_page.page(db, _token("plink_Fee1234567"))
    assert out["number"] == "" and out["items"] == [{"name": "Fee part 2", "qty": 1, "line_total_paise": 1000}]


@pytest.mark.asyncio
async def test_a_link_closed_after_its_order_was_paid_shows_paid(rzp):
    rzp.link = {**FEE_LINK, "status": "cancelled"}
    rzp.existing = [{"id": "order_Ord1234567", "status": "paid", "amount": 1000, "receipt": "plink_Fee1234567",
                     "notes": {"plink_id": "plink_Fee1234567"}}]
    out = await pay_page.page(_db(), _token("plink_Fee1234567"))
    assert out["state"] == "paid"


@pytest.mark.asyncio
async def test_a_link_that_expired_unpaid_says_so(rzp):
    rzp.link = {**FEE_LINK, "status": "expired"}
    out = await pay_page.page(_db(), _token("plink_Fee1234567"))
    assert out["state"] == "expired" and out["amount_paise"] == 0


# ── Start ──

@pytest.mark.asyncio
async def test_start_makes_one_order_for_the_link_carrying_its_notes(rzp):
    rzp.link = dict(FEE_LINK)
    out = await pay_page.start(_db(), _token("plink_Fee1234567"))
    assert out["amount_paise"] == 1000 and out["key"] == "rzp_live_pub"
    assert rzp.orders == [{"amount": 1000, "receipt": "plink_Fee1234567", "tenant": TENANT, "notes": {
        "deal_id": "d-1", "fee_plan_id": "fp-1", "fee_part": "1", "plink_id": "plink_Fee1234567"}}]


@pytest.mark.asyncio
async def test_start_again_reuses_the_unpaid_order(rzp):
    rzp.link = dict(FORM_LINK)
    rzp.existing = [{"id": "order_Old1234567", "status": "created", "amount": 500, "receipt": "plink_Frm1234567",
                     "notes": {"booking_id": "s-1", "plink_id": "plink_Frm1234567"}}]
    out = await pay_page.start(_with_session(_db()), _token("plink_Frm1234567"))
    assert out["order_id"] == "order_Old1234567" and rzp.orders == []


@pytest.mark.asyncio
async def test_start_on_a_paid_link_opens_nothing(rzp):
    rzp.link = {**FEE_LINK, "status": "paid"}
    with pytest.raises(HTTPException) as e:
        await pay_page.start(_db(), _token("plink_Fee1234567"))
    assert e.value.status_code == 409 and rzp.orders == []


# ── Confirm ──

def _paid(rzp, link: dict, amount: int):
    rzp.link = dict(link)
    rzp.payment = {"id": "pay_Pay1234567", "order_id": "order_Ord1234567", "status": "captured", "amount": amount}
    rzp.order = {"id": "order_Ord1234567", "amount": amount, "receipt": link["id"],
                 "notes": {**link["notes"], "plink_id": link["id"]}}


@pytest.mark.asyncio
async def test_a_paid_fee_part_goes_on_the_order_and_closes_its_link(rzp, settle):
    _paid(rzp, FEE_LINK, 1000)
    db, later = _db(total_paise=3000), _Later()
    with settle(db):
        out = await pay_page.confirm(db, _token("plink_Fee1234567"), "order_Ord1234567", "pay_Pay1234567",
                                     background=later)
        assert out["state"] == "paid" and settle.calls == []
        await later.run()
    assert settle.calls == [(TENANT, "d-1", "pay_Pay1234567", 1000)]
    assert rzp.cancelled == ["plink_Fee1234567"]


@pytest.mark.asyncio
async def test_a_paid_form_answers_booking_is_confirmed_like_its_link(rzp, intake_settle):
    _paid(rzp, FORM_LINK, 500)
    db, later = _with_session(_db()), _Later()
    out = await pay_page.confirm(db, _token("plink_Frm1234567"), "order_Ord1234567", "pay_Pay1234567",
                                 background=later)
    assert out["state"] == "paid" and intake_settle == []
    await later.run()
    assert intake_settle == [("s-1", "pay_Pay1234567", 500)]
    assert rzp.cancelled == ["plink_Frm1234567"]


@pytest.mark.asyncio
async def test_a_booking_already_recorded_is_not_confirmed_twice(rzp, intake_settle):
    _paid(rzp, FORM_LINK, 500)
    db, later = _with_session(_db(), status="paid", razorpay_payment_id="pay_Pay1234567"), _Later()
    rzp.link["status"] = "cancelled"
    rzp.existing = [{"id": "order_Ord1234567", "status": "paid", "amount": 500, "receipt": "plink_Frm1234567",
                     "notes": {"plink_id": "plink_Frm1234567"}}]
    out = await pay_page.confirm(db, _token("plink_Frm1234567"), "order_Ord1234567", "pay_Pay1234567",
                                 background=later)
    assert out["state"] == "paid" and later.tasks == []


@pytest.mark.asyncio
async def test_an_order_made_for_another_link_is_refused(rzp, settle):
    _paid(rzp, FEE_LINK, 1000)
    rzp.order["notes"]["plink_id"] = "plink_Oth1234567"
    rzp.order["receipt"] = "plink_Oth1234567"
    db = _db()
    with settle(db), pytest.raises(HTTPException) as e:
        await pay_page.confirm(db, _token("plink_Fee1234567"), "order_Ord1234567", "pay_Pay1234567")
    assert e.value.status_code == 409 and settle.calls == []


@pytest.mark.asyncio
async def test_a_booking_of_another_business_is_never_confirmed(rzp, intake_settle):
    _paid(rzp, FORM_LINK, 500)
    db = _with_session(_db(), tenant_id="t-other")
    with pytest.raises(HTTPException) as e:
        await pay_page.confirm(db, _token("plink_Frm1234567"), "order_Ord1234567", "pay_Pay1234567")
    assert e.value.status_code == 409 and intake_settle == []


# ── Nobody came back to the page ──

@pytest.mark.asyncio
async def test_the_sweep_records_a_paid_booking_order_nobody_confirmed(rzp, intake_settle):
    db = _with_session(_db())
    db.rows("intake_sessions")[0]["razorpay_payment_link_id"] = "plink_Frm1234567"
    db.rows("intake_sessions")[0]["updated_at"] = "2999-01-01T00:00:00+00:00"
    rzp.existing = [{"id": "order_Ord1234567", "status": "paid", "amount": 500, "receipt": "plink_Frm1234567",
                     "notes": {"booking_id": "s-1", "plink_id": "plink_Frm1234567"}}]
    rzp.order_paid = [{"id": "pay_Swe1234567", "status": "captured", "amount": 500}]
    assert await pay_page.sweep_unconfirmed_orders(db) == 1
    assert intake_settle == [("s-1", "pay_Swe1234567", 500)]


# ── Razorpay's own notice, for when the customer closed the page first ──

@pytest.mark.asyncio
async def test_the_order_paid_notice_records_a_booking_like_its_link_would(intake_settle):
    from app.routes import intake
    payload = {"event": "order.paid", "payload": {
        "order": {"entity": {"id": "order_Ord1234567", "notes": {"booking_id": "s-1", "plink_id": "plink_Frm1234567"}}},
        "payment": {"entity": {"id": "pay_Pay1234567", "amount": 500, "notes": []}}}}
    assert intake._payment_note_ids(payload) == ("s-1", None)
    out = await intake._handle_payment_event(payload, "s-1", None, TENANT)
    assert out == {"status": "ok"} and intake_settle == [("s-1", "pay_Pay1234567", 500)]


@pytest.mark.asyncio
async def test_the_sweep_records_a_paid_fee_part_nobody_confirmed(rzp, settle):
    db = _db(razorpay_payment_link_id=None, updated_at="2000-01-01T00:00:00+00:00")
    db.add("fee_plan_reminders", tenant_id=TENANT, fee_plan_id="fp-1", sent_at="2999-01-01T00:00:00+00:00")
    rzp.existing = [{"id": "order_Ord1234567", "status": "paid", "amount": 1000, "receipt": "plink_Fee1234567",
                     "notes": {"deal_id": "d-1", "fee_plan_id": "fp-1", "plink_id": "plink_Fee1234567"}}]
    rzp.order_paid = [{"id": "pay_Swe1234567", "status": "captured", "amount": 1000}]
    with settle(db):
        assert await pay_page.sweep_unconfirmed_orders(db) == 1
    assert settle.calls == [(TENANT, "d-1", "pay_Swe1234567", 1000)]
