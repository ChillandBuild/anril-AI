"""Anril's own pay page (services/pay_page.py): the WhatsApp link opens /pay/{bill_token}, which
opens Razorpay Checkout with the phone filled in. Razorpay is faked; only the server's own
fetch of the payment and its order decides what gets recorded."""
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.services import pay_page
from tests.fake_supabase import FakeSupabase

TENANT = "t-1"
TOKEN = "tok_abcdefghijklmnop"


def _db(**deal_over) -> FakeSupabase:
    db = FakeSupabase()
    db.add("tenants", id=TENANT, name="Anril AI Tech")
    db.add("leads", id="lead-1", tenant_id=TENANT, name=None, phone="+916369781582")
    db.add("deals", **{
        "id": "d-1", "tenant_id": TENANT, "lead_id": "lead-1", "deal_number": 13, "stage": "awaiting_payment",
        "total_paise": 100, "paid_paise": 0, "bill_token": TOKEN, "payment_link": pay_page.pay_url(TOKEN),
        "razorpay_payment_link_id": "plink_1", "updated_at": "2999-01-01T00:00:00+00:00", **deal_over,
    })
    db.add("deal_items", deal_id="d-1", tenant_id=TENANT, name="Payment", qty=1, line_total_paise=100)
    return db


class _Rzp:
    """Fake Razorpay calls patched over payment_razorpay."""

    def __init__(self):
        self.link = {"id": "plink_1", "status": "created", "amount": 100, "amount_paid": 0}
        self.orders: list[dict] = []
        self.payment = {"id": "pay_Pay1234567", "order_id": "order_Ord1234567", "status": "captured", "amount": 100}
        self.order = {"id": "order_Ord1234567", "amount": 100, "notes": {"deal_id": "d-1", "plink_id": "plink_1"}}
        self.cancelled: list[str] = []
        self.captured: list[tuple] = []
        self.link_reads = 0
        self.existing: list[dict] | None = []  # orders Razorpay already has (None: can't be read)
        self.order_paid: list[dict] | None = [{"id": "pay_Swe1234567", "status": "captured", "amount": 100}]
        self.listed: list[dict] = []

    async def list_orders(self, tenant_id, *, receipt=None, since=None):
        self.listed.append({"receipt": receipt, "since": since})
        if self.existing is None:
            return None
        return [o for o in self.existing if receipt is None or o.get("receipt") == receipt]

    async def order_payments(self, order_id, tenant_id):
        return self.order_paid

    async def fetch_link(self, plink_id, tenant_id):
        self.link_reads += 1
        return self.link

    async def create_order(self, tenant_id, amount_paise, receipt, notes):
        self.orders.append({"amount": amount_paise, "receipt": receipt, "notes": notes, "tenant": tenant_id})
        return {"id": "order_Ord1234567", "amount": amount_paise}

    async def fetch_payment(self, payment_id, tenant_id):
        return self.payment

    async def fetch_order(self, order_id, tenant_id):
        return self.order

    async def capture(self, payment_id, amount_paise, tenant_id):
        self.captured.append((payment_id, amount_paise))
        return True

    async def cancel(self, plink_id, tenant_id):
        self.cancelled.append(plink_id)
        return True


@pytest.fixture
def rzp():
    fake = _Rzp()
    with patch("app.services.payment_razorpay.fetch_payment_link", fake.fetch_link), \
         patch("app.services.payment_razorpay.create_order", fake.create_order), \
         patch("app.services.payment_razorpay.fetch_payment", fake.fetch_payment), \
         patch("app.services.payment_razorpay.fetch_order", fake.fetch_order), \
         patch("app.services.payment_razorpay.capture_payment", fake.capture), \
         patch("app.services.payment_razorpay.cancel_payment_link", fake.cancel), \
         patch("app.services.payment_razorpay.list_orders", fake.list_orders), \
         patch("app.services.payment_razorpay.fetch_order_payments", fake.order_payments), \
         patch("app.services.payment_razorpay.checkout_key", lambda tenant_id: "rzp_live_pub"):
        yield fake


@pytest.fixture
def settle():
    """The shared 'a Razorpay payment came in' path: marks the fake deal paid like the real one."""
    calls = []

    def make(db):
        async def fake(tenant_id, deal_id, payment_id, paid_paise):
            calls.append((tenant_id, deal_id, payment_id, paid_paise))
            deal = db.rows("deals")[0]
            deal["paid_paise"] = deal["paid_paise"] + paid_paise
            if deal["paid_paise"] >= deal["total_paise"]:
                deal["stage"] = "won"
            else:
                deal["payment_link"] = None
            return {"status": "ok"}
        return patch("app.routes.intake.settle_deal_payment", fake)
    make.calls = calls
    return make


@pytest.mark.asyncio
async def test_open_page_shows_the_links_amount_and_only_the_phone(rzp):
    out = await pay_page.page(_db(), TOKEN)
    assert out["state"] == "open"
    assert out["amount_paise"] == 100 and out["number"] == "D-0013"
    assert out["business"] == "Anril AI Tech"
    assert out["prefill"] == {"contact": "+916369781582"}   # no name saved: Razorpay asks for it


@pytest.mark.asyncio
async def test_a_saved_name_is_filled_in_too(rzp):
    db = _db()
    db.rows("leads")[0]["name"] = "Test 1"
    out = await pay_page.page(db, TOKEN)
    assert out["prefill"] == {"contact": "+916369781582", "name": "Test 1"}


@pytest.mark.asyncio
async def test_a_won_order_shows_paid_without_asking_razorpay(rzp):
    out = await pay_page.page(_db(stage="won", paid_paise=100), TOKEN)
    assert out["state"] == "paid" and rzp.link_reads == 0


@pytest.mark.asyncio
async def test_an_advance_paid_with_no_new_link_shows_part_paid_with_the_balance(rzp):
    out = await pay_page.page(_db(total_paise=1000, paid_paise=100, payment_link=None), TOKEN)
    assert out["state"] == "part_paid" and out["balance_paise"] == 900


@pytest.mark.asyncio
async def test_an_expired_link_cannot_be_paid(rzp):
    rzp.link = {**rzp.link, "status": "expired"}
    out = await pay_page.page(_db(), TOKEN)
    assert out["state"] == "expired"
    with pytest.raises(HTTPException) as e:
        await pay_page.start(_db(), TOKEN)
    assert e.value.status_code == 409 and rzp.orders == []


@pytest.mark.asyncio
async def test_a_cancelled_order_is_closed(rzp):
    out = await pay_page.page(_db(stage="lost"), TOKEN)
    assert out["state"] == "closed"


@pytest.mark.asyncio
async def test_unknown_or_malformed_token_is_404(rzp):
    for bad in ("nope", "x" * 20, "../../etc"):
        with pytest.raises(HTTPException) as e:
            await pay_page.page(_db(), bad)
        assert e.value.status_code == 404


@pytest.mark.asyncio
async def test_start_makes_an_order_for_what_the_link_still_asks(rzp):
    rzp.link = {**rzp.link, "amount": 500, "amount_paid": 0}
    out = await pay_page.start(_db(total_paise=1000), TOKEN)
    assert rzp.orders == [{"amount": 500, "receipt": "plink_1", "tenant": TENANT,
                           "notes": {"deal_id": "d-1", "plink_id": "plink_1"}}]
    assert out["order_id"] == "order_Ord1234567" and out["key"] == "rzp_live_pub"
    assert out["prefill"] == {"contact": "+916369781582"} and out["amount_paise"] == 500


@pytest.mark.asyncio
async def test_confirm_records_a_captured_payment_and_closes_the_link_when_paid_in_full(rzp, settle):
    db = _db()
    with settle(db):
        out = await pay_page.confirm(db, TOKEN, "order_Ord1234567", "pay_Pay1234567")
    assert settle.calls == [(TENANT, "d-1", "pay_Pay1234567", 100)]
    assert rzp.cancelled == ["plink_1"]
    assert out["state"] == "paid"


@pytest.mark.asyncio
async def test_an_advance_keeps_the_link_so_its_cancel_cannot_close_the_order(rzp, settle):
    # Razorpay's "link cancelled" notice for the current link closes an open order: never send it
    # for an order that is still open after an advance.
    db = _db(total_paise=1000)
    with settle(db):
        out = await pay_page.confirm(db, TOKEN, "order_Ord1234567", "pay_Pay1234567")
    assert rzp.cancelled == []
    assert out["state"] == "part_paid" and out["balance_paise"] == 900


@pytest.mark.asyncio
async def test_an_authorized_payment_is_captured_first(rzp, settle):
    rzp.payment = {**rzp.payment, "status": "authorized"}
    db = _db()
    with settle(db):
        await pay_page.confirm(db, TOKEN, "order_Ord1234567", "pay_Pay1234567")
    assert rzp.captured == [("pay_Pay1234567", 100)] and len(settle.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"payment": {"order_id": "order_other"}},             # a payment for some other order
    {"payment": {"status": "failed"}},                    # not paid
    {"order": {"notes": {"deal_id": "d-other"}}},         # an order made for another deal
    {"order": {"notes": []}},                             # Razorpay's empty notes
])
async def test_confirm_records_nothing_unless_razorpay_says_this_deal_was_paid(rzp, settle, change):
    for name, fields in change.items():
        setattr(rzp, name, {**getattr(rzp, name), **fields})
    db = _db()
    with settle(db), pytest.raises(HTTPException) as e:
        await pay_page.confirm(db, TOKEN, "order_Ord1234567", "pay_Pay1234567")
    assert e.value.status_code == 409
    assert settle.calls == [] and rzp.cancelled == []


@pytest.mark.asyncio
async def test_confirm_when_razorpay_cannot_be_reached_records_nothing(rzp, settle):
    async def gone(*_a, **_k):
        return None
    db = _db()
    with patch("app.services.payment_razorpay.fetch_payment", gone), settle(db), pytest.raises(HTTPException) as e:
        await pay_page.confirm(db, TOKEN, "order_Ord1234567", "pay_Pay1234567")
    assert e.value.status_code == 502 and settle.calls == []


@pytest.mark.asyncio
async def test_confirm_rejects_malformed_ids_before_calling_razorpay(rzp, settle):
    db = _db()
    with settle(db):
        for order_id, payment_id in (("order_Ord1234567/../x", "pay_Pay1234567"), ("order_Ord1234567", "pay Pay1234567"), ("", "pay_Pay1234567")):
            with pytest.raises(HTTPException) as e:
                await pay_page.confirm(db, TOKEN, order_id, payment_id)
            assert e.value.status_code == 400
    assert settle.calls == []


def test_pay_url_uses_the_frontend(monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://example.test/")
    assert pay_page.pay_url("abc") == "https://example.test/pay/abc"


def test_the_routes_are_public_and_wired(rzp):
    """No sign-in: the token is the credential. A bad token is a 404, not a 401."""
    from fastapi.testclient import TestClient
    from app.main import app
    db = _db()
    with patch("app.routes.orders.get_supabase", return_value=db):
        client = TestClient(app)
        assert client.get("/api/v1/public/bills/short/pay").status_code == 404
        r = client.get(f"/api/v1/public/bills/{TOKEN}/pay")
        assert r.status_code == 200 and r.json()["state"] == "open"
        assert client.post(f"/api/v1/public/bills/{TOKEN}/pay/start").json()["order_id"] == "order_Ord1234567"
        bad = client.post(f"/api/v1/public/bills/{TOKEN}/pay/confirm", json={"order_id": "x", "payment_id": "y"})
        assert bad.status_code == 400


# ── One order per link: a second tab or a second tap pays the same order, never a second one ──

@pytest.mark.asyncio
async def test_start_reuses_the_links_unpaid_order_for_the_same_amount(rzp):
    rzp.existing = [{"id": "order_Old1234567", "status": "attempted", "amount": 100, "receipt": "plink_1",
                     "notes": {"deal_id": "d-1", "plink_id": "plink_1"}}]
    out = await pay_page.start(_db(), TOKEN)
    assert out["order_id"] == "order_Old1234567" and rzp.orders == []


@pytest.mark.asyncio
async def test_an_order_for_a_different_amount_is_not_reused(rzp):
    rzp.existing = [{"id": "order_Old1234567", "status": "created", "amount": 40, "receipt": "plink_1",
                     "notes": {"deal_id": "d-1", "plink_id": "plink_1"}}]
    out = await pay_page.start(_db(), TOKEN)
    assert out["order_id"] == "order_Ord1234567" and len(rzp.orders) == 1


@pytest.mark.asyncio
async def test_start_on_an_order_already_paid_records_it_and_opens_nothing(rzp, settle):
    db = _db()
    rzp.existing = [{"id": "order_Old1234567", "status": "paid", "amount": 100, "receipt": "plink_1",
                     "notes": {"deal_id": "d-1", "plink_id": "plink_1"}}]
    with settle(db), pytest.raises(HTTPException) as e:
        await pay_page.start(db, TOKEN)
    assert e.value.status_code == 409 and rzp.orders == []
    assert settle.calls == [(TENANT, "d-1", "pay_Swe1234567", 100)]


@pytest.mark.asyncio
async def test_start_when_the_orders_cannot_be_checked_opens_nothing(rzp):
    rzp.existing = None
    with pytest.raises(HTTPException) as e:
        await pay_page.start(_db(), TOKEN)
    assert e.value.status_code == 502 and rzp.orders == []


# ── The backup when the customer never comes back to the page ──

def _paid_order(**over) -> dict:
    return {"id": "order_Old1234567", "status": "paid", "amount": 100, "receipt": "plink_1",
            "notes": {"deal_id": "d-1", "plink_id": "plink_1"}, **over}


@pytest.mark.asyncio
async def test_the_sweep_records_a_paid_order_nobody_confirmed_once(rzp, settle):
    db = _db()
    rzp.existing = [_paid_order(), _paid_order(id="order_Opn1234567", status="created")]
    with settle(db):
        await pay_page.sweep_unconfirmed_orders(db)
    assert settle.calls == [(TENANT, "d-1", "pay_Swe1234567", 100)]
    assert rzp.listed[0]["receipt"] is None and rzp.listed[0]["since"]
    db.add("deal_payments", tenant_id=TENANT, deal_id="d-1", razorpay_payment_id="pay_Swe1234567")
    with settle(db):
        await pay_page.sweep_unconfirmed_orders(db)
    assert len(settle.calls) == 1  # recorded already: left alone


@pytest.mark.asyncio
async def test_the_sweep_ignores_orders_anril_did_not_make_or_for_another_business(rzp, settle):
    db = _db()
    db.add("deals", id="d-other", tenant_id="t-2", deal_number=1, stage="awaiting_payment")
    rzp.existing = [_paid_order(notes={}), _paid_order(id="order_Oth1234567", notes={"deal_id": "d-other"})]
    with settle(db):
        await pay_page.sweep_unconfirmed_orders(db)
    assert settle.calls == []


@pytest.mark.asyncio
async def test_the_sweep_skips_a_payment_that_was_not_captured(rzp, settle):
    db = _db()
    rzp.existing = [_paid_order()]
    rzp.order_paid = [{"id": "pay_Swe1234567", "status": "failed", "amount": 100}]
    with settle(db):
        await pay_page.sweep_unconfirmed_orders(db)
    assert settle.calls == []


# ── A cancelled link must not leave a payable order behind ──

@pytest.mark.asyncio
@pytest.mark.parametrize("status, paying", [("attempted", True), ("paid", True), ("created", False)])
async def test_an_order_being_paid_counts_as_maybe_paid(rzp, status, paying):
    rzp.existing = [{"id": "order_Old1234567", "status": status, "amount": 100, "receipt": "plink_1"}]
    assert await pay_page.order_may_be_paying(TENANT, "plink_1") is paying


@pytest.mark.asyncio
async def test_orders_that_cannot_be_read_count_as_maybe_paid(rzp):
    rzp.existing = None
    assert await pay_page.order_may_be_paying(TENANT, "plink_1") is True


@pytest.mark.asyncio
async def test_a_held_booking_waits_when_its_order_is_being_paid(rzp):
    from app.services import booking_messages
    db = _db(link_expires_at=None)
    rzp.existing = [{"id": "order_Old1234567", "status": "attempted", "amount": 100, "receipt": "plink_1"}]
    assert await booking_messages._cancel_pay_link(db, TENANT, {"id": "b-1", "deal_id": "d-1"}) is False
    assert rzp.cancelled == ["plink_1"]


# ── The Paid page shows as soon as Razorpay says paid; the receipt and the rest follow ──

class _Later:
    """Stands in for FastAPI's BackgroundTasks: runs nothing until asked."""

    def __init__(self):
        self.tasks = []

    def add_task(self, fn, *args, **kwargs):
        self.tasks.append((fn, args, kwargs))

    async def run(self):
        for fn, args, kwargs in self.tasks:
            await fn(*args, **kwargs)


@pytest.mark.asyncio
async def test_confirm_answers_paid_before_the_slow_part_runs(rzp, settle):
    db, later = _db(), _Later()
    with settle(db):
        out = await pay_page.confirm(db, TOKEN, "order_Ord1234567", "pay_Pay1234567", background=later)
        assert out["state"] == "paid" and out["paid_paise"] == 100 and out["balance_paise"] == 0
        assert settle.calls == [] and rzp.cancelled == []
        await later.run()
    assert settle.calls == [(TENANT, "d-1", "pay_Pay1234567", 100)] and rzp.cancelled == ["plink_1"]


@pytest.mark.asyncio
async def test_an_advance_answers_part_paid_with_the_balance_at_once(rzp, settle):
    db, later = _db(total_paise=1000), _Later()
    with settle(db):
        out = await pay_page.confirm(db, TOKEN, "order_Ord1234567", "pay_Pay1234567", background=later)
    assert out["state"] == "part_paid" and out["balance_paise"] == 900 and out["paid_paise"] == 100


@pytest.mark.asyncio
async def test_a_payment_already_recorded_is_not_counted_twice(rzp, settle):
    db, later = _db(stage="won", paid_paise=100), _Later()
    db.add("deal_payments", tenant_id=TENANT, deal_id="d-1", razorpay_payment_id="pay_Pay1234567")
    with settle(db):
        out = await pay_page.confirm(db, TOKEN, "order_Ord1234567", "pay_Pay1234567", background=later)
    assert out["state"] == "paid" and out["paid_paise"] == 100 and later.tasks == []
