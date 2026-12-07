"""v9.2 P77: "Add to this bill" on New bill. The customer still owes on an older order; the
owner adds that balance as a separate "Previous balance" line. Paying it records the payment on
the OLD order through take_payment (no new sale, no GST, no stock line on the new bill), full
balance only, at most once per bill even when the bill is retried with the same client_ref."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.services import day_closing as dc
from app.services import deals as deals_service
from app.services import orders
from app.services.order_unpaid import unpaid_for_lead
from tests.test_orders import OrdersFake, T

IST = timezone(timedelta(hours=5, minutes=30))
LEAD = "lead-9840012345"
PHONE = "98400 12345"
NOTE = "Paid with bill D-1041"  # the first new bill made on this fake is D-1041
UUID = "0b7c6f8e-1d2a-4c3b-9e8f-112233445566"
PAID_ELSEWHERE = "D-1038 was already paid. You took ₹6,300 for it on this bill: give it back."
NOT_RECORDED = "The bill is saved, but the balance of D-1038 wasn't recorded. Open D-1038 and record the ₹6,300 you took."


class Fake(OrdersFake):
    """deal_payments.paid_at defaults to now, as the column does."""

    def table(self, name):
        q = super().table(name)
        if name == "deal_payments":
            run = q.execute

            def execute():
                res = run()
                for r in self.rows("deal_payments"):
                    r.setdefault("paid_at", datetime.now(timezone.utc).isoformat())
                return res
            q.execute = execute
        return q


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db():
    db = Fake()
    db.add("catalog_items", id="saree", tenant_id=T, name="Kanchi pattu", item_type="product", price_paise=890000,
           gst_rate=5, stock_quantity=4, status="ready")
    db.add("catalog_item_variants", id="red-m", tenant_id=T, catalog_item_id="saree", size="M", colour="Red",
           stock_quantity=1, price_paise=None, sort_order=0)
    db.add("callers", id="A", tenant_id=T, name="Anu", active=True)
    db.add("callers", id="B", tenant_id=T, name="Bala", active=True)
    db.add("leads", id=LEAD, tenant_id=T, phone="+919840012345", name="Priya", deleted_at=None)
    db.add("leads", id="lead-other", tenant_id=T, phone="+919840099999", name="Kumar", deleted_at=None)
    # The old order D-1038: ₹10,000 with a ₹3,700 advance, ₹6,300 left.
    db.rows("deals").append({"id": "old", "tenant_id": T, "deal_number": 1038, "stage": "awaiting_payment",
                             "source": "walk_in", "channel": "store", "total_paise": 1000000, "paid_paise": 370000,
                             "lead_id": LEAD, "handover": "pickup", "delivery_status": "working", "sold_by": "A",
                             "reminders_from": (datetime.now(timezone.utc) - timedelta(days=10)).isoformat(),
                             "reminders_sent": 0, "created_at": "2026-11-01T10:00:00+00:00"})
    db.rows("deal_payments").append({"id": "adv", "tenant_id": T, "deal_id": "old", "amount_paise": 370000,
                                     "method": "cash", "kind": "advance", "note": None,
                                     "paid_at": "2025-11-01T10:00:00+00:00", "created_at": "2025-11-01T10:00:00+00:00"})
    return db


@pytest.fixture(autouse=True)
def quiet_lead_creation():
    def make_lead(tenant_id, phone, source, *, name=None, opt_in_source=None, db=None, **_):
        digits = "".join(c for c in phone if c.isdigit())[-10:]
        existing = next((l for l in db.rows("leads") if l.get("phone") == "+91" + digits), None)
        return existing["id"] if existing else db.add("leads", id=f"lead-{digits}", tenant_id=tenant_id,
                                                      phone="+91" + digits, name=None, deleted_at=None)["id"]
    with patch("app.services.inbound_lead.create_inbound_lead", side_effect=make_lead):
        yield


def _bill(db, **data):
    base = {"mode": "now", "phone": PHONE, "items": [{"catalog_item_id": "saree", "variant_id": "red-m", "qty": 1}],
            "method": "cash", "bill_type": "gst", "discount_paise": 0, "sold_by": "B",
            "settle_order_id": "old", "settle_paise": 630000}
    base.update(data)
    with patch.object(orders, "notify", AsyncMock(return_value={"sent": False, "reason": "no_phone"})) as sent:
        out = run(orders.create_bill(db, T, base, user_id="u1"))
    return out, sent


def _old(db):
    return next(d for d in db.rows("deals") if d["id"] == "old")


def _balance_rows(db):
    return [p for p in db.rows("deal_payments") if p["deal_id"] == "old" and p["id"] != "adv"]


def _new_bills(db):
    return [d for d in db.rows("deals") if d["id"] not in ("old", "far")]


# ── the hint carries the amount ─────────────────────────────────────────────────

def test_unpaid_hint_gives_the_newest_balance_and_label(db):
    out = unpaid_for_lead(db, T, LEAD)
    assert out == {"unpaid_orders": 1, "unpaid_order_id": "old", "unpaid_balance_paise": 630000,
                   "unpaid_order_label": "D-1038"}
    assert unpaid_for_lead(db, T, "lead-other") == {"unpaid_orders": 0, "unpaid_order_id": None,
                                                     "unpaid_balance_paise": 0, "unpaid_order_label": None}


# ── one bill, one balance payment ───────────────────────────────────────────────

def test_settle_records_one_balance_payment_on_old_order(db):
    out, sent = _bill(db)
    rows = _balance_rows(db)
    assert [(r["amount_paise"], r["method"], r["note"]) for r in rows] == [(630000, "cash", NOTE)]
    assert _old(db)["stage"] == "won" and _old(db)["paid_paise"] == 1000000
    new = _new_bills(db)
    assert len(new) == 1 and new[0]["total_paise"] == 890000  # the items only: no ₹6,300, no GST on it
    assert [p["amount_paise"] for p in db.rows("deal_payments") if p["deal_id"] == new[0]["id"]] == [890000]
    assert not [i for i in db.rows("deal_items") if i["deal_id"] == new[0]["id"] and i["name"] != "Kanchi pattu"]
    assert out["previous_balance"] == {"order_id": "old", "order_label": "D-1038", "paise": 630000, "status": "settled"}
    assert sent.await_count == 1  # only the bill message, nothing for the old order
    assert sent.await_args.args[3] == "bill"
    assert sent.await_args.kwargs["extra"] == {"previous_balance": {"order_label": "D-1038", "paise": 630000}}


def test_retry_same_ref_records_balance_once(db):
    first, _ = _bill(db, client_ref="dev-abc12345")
    again, sent2 = _bill(db, client_ref="dev-abc12345")
    assert again["repeated"] is True and again["order"]["id"] == first["order"]["id"]
    assert len(_new_bills(db)) == 1 and len(_balance_rows(db)) == 1
    assert again["previous_balance"]["status"] == "already"
    sent2.assert_not_awaited()


def test_retry_finishes_half_done_settle(db):
    """The second write (the old order's payment) fails after the bill is saved: the bill stands,
    the old order is untouched, the answer says so plainly; the same bill sent again finishes it once."""
    real = orders.settle_previous_balance
    with patch.object(orders, "settle_previous_balance", AsyncMock(side_effect=RuntimeError("db down"))):
        first, sent = _bill(db, client_ref="dev-abc12345")
    assert first["previous_balance"]["status"] == "failed"
    assert first["previous_balance"]["reason"] == ("The bill is saved, but the balance of D-1038 wasn't recorded. "
                                                    "Open D-1038 and record the ₹6,300 you took.")
    assert _old(db)["stage"] == "awaiting_payment" and _old(db)["paid_paise"] == 370000 and not _balance_rows(db)
    assert "extra" not in sent.await_args.kwargs  # the bill message does not claim the old balance was paid
    with patch.object(orders, "settle_previous_balance", side_effect=real):
        again, _ = _bill(db, client_ref="dev-abc12345")
        third, _ = _bill(db, client_ref="dev-abc12345")
    assert again["previous_balance"]["status"] == "settled"
    assert third["previous_balance"]["status"] == "already"
    assert len(_new_bills(db)) == 1 and [r["amount_paise"] for r in _balance_rows(db)] == [630000]


def test_concurrent_settle_second_is_noop(db):
    """Two saves of the same bill at once: both saw the balance unpaid, the other one finished it first."""
    real_mark_won = deals_service.mark_won
    calls = {"n": 0}

    def other_request_wins(tenant_id, deal_id, **kw):
        calls["n"] += 1
        real_mark_won(tenant_id, deal_id, **kw)  # the other request's payment lands...
        deals_service._tag_last_payment(kw["db"], tenant_id, deal_id, "B", NOTE)
        return None  # ...so this one's claim gets nothing back

    with patch.object(deals_service, "mark_won", side_effect=other_request_wins):
        out = run(orders.settle_previous_balance(db, T, "old", 630000, "cash", bill_label="D-1041",
                                                 user_id="u1", caller_id="B"))
    assert calls["n"] == 1
    assert out == {"status": "already"}
    assert len(_balance_rows(db)) == 1


def test_settle_refuses_changed_balance(db):
    db.rows("deal_payments").append({"id": "more", "tenant_id": T, "deal_id": "old", "amount_paise": 130000,
                                     "method": "upi", "kind": "payment", "note": None})
    _old(db)["paid_paise"] = 500000  # ₹5,000 left now, the screen still says ₹6,300
    with pytest.raises(orders.OrderError) as e:
        _bill(db)
    assert str(e.value) == "The balance of D-1038 is now ₹5,000. Add it again to use the new amount."
    assert not _new_bills(db)
    assert [p["id"] for p in db.rows("deal_payments")] == ["adv", "more"]


def test_settle_refuses_other_lead_order(db):
    with pytest.raises(orders.OrderError) as e:
        _bill(db, phone="98400 99999")
    assert str(e.value) == "That order isn't this customer's."
    with pytest.raises(orders.OrderError):
        _bill(db, phone=None)  # a walk-in with no number can't settle anyone's order
    db.rows("deals").append({**_old(db), "id": "far", "tenant_id": "tenant-2"})
    with pytest.raises(orders.OrderError) as e:
        _bill(db, settle_order_id="far")
    assert str(e.value) == "That order isn't this customer's."
    assert not _new_bills(db) and not _balance_rows(db)


def test_settle_refuses_pay_later_and_link(db):
    for extra in ({"mode": "later", "advance_paise": 0}, {"method": "link"}):
        with pytest.raises(orders.OrderError) as e:
            _bill(db, **extra)
        assert str(e.value) == "Add the old balance only when they pay now."
    with pytest.raises(orders.OrderError):
        _bill(db, settle_paise=None)  # both or neither
    assert not _new_bills(db) and not _balance_rows(db)


def test_settle_keeps_old_sold_by(db):
    _bill(db, sold_by="B")
    assert _old(db)["sold_by"] == "A"
    assert _balance_rows(db)[0]["received_by_caller"] == "B"
    assert _new_bills(db)[0]["sold_by"] == "B"


def test_day_closing_counts_balance_today(db):
    _bill(db)
    s = dc.summary(db, T, datetime.now(IST).date())
    assert s["money_in"]["paise"] == 890000 + 630000
    assert next(m for m in s["methods"] if m["label"] == "Cash")["paise"] == 890000 + 630000


def test_due_reminders_skip_settled_order(db):
    _bill(db)
    at_noon = datetime.now(IST).replace(hour=12, minute=0)
    with patch.object(orders, "notify", AsyncMock(return_value={"sent": True})) as sent, \
         patch.object(orders, "_balance_link", AsyncMock(return_value=None)):
        assert run(orders.send_due_reminders(db, now=at_noon)) == 0
    sent.assert_not_awaited()


def test_bill_message_lists_previous_balance(db):
    _bill(db, settle_order_id=None, settle_paise=None)  # a plain bill to compose from
    deal = {**_new_bills(db)[0], "previous_balance": {"order_label": "D-1038", "paise": 630000}}
    text, values = orders.compose(db, T, deal, "bill")
    assert "Previous balance, order D-1038: ₹6,300 paid" in text
    plain, plain_values = orders.compose(db, T, _new_bills(db)[0], "bill")
    assert "Previous balance" not in plain and values == plain_values  # the template values are unchanged


# ── the route ───────────────────────────────────────────────────────────────────

def test_route_wants_both_fields_or_neither(db):
    from app.dependencies.auth import get_current_user
    from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
    from app.main import app
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    app.dependency_overrides[get_tenant_id] = lambda: T
    app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": T, "role": "owner", "user_id": "u1", "permissions": []}
    body = {"mode": "now", "phone": PHONE, "items": [{"catalog_item_id": "saree", "variant_id": "red-m", "qty": 1}],
            "method": "cash"}
    try:
        with patch("app.routes.orders.get_supabase", return_value=db):
            client = TestClient(app)
            assert client.post("/api/v1/orders/bills", json={**body, "settle_order_id": UUID}).status_code == 422
            assert client.post("/api/v1/orders/bills", json={**body, "settle_paise": 630000}).status_code == 422
            assert client.post("/api/v1/orders/bills", json={**body, "settle_order_id": UUID, "settle_paise": 0}).status_code == 422
            bad = client.post("/api/v1/orders/bills", json={**body, "settle_order_id": "old'; drop", "settle_paise": 630000})
            assert bad.status_code == 422  # not an order id: refused before any query, never a 500
            res = client.post("/api/v1/orders/bills", json={**body, "method": "link", "settle_order_id": UUID,
                                                             "settle_paise": 630000})
            assert res.status_code == 400 and res.json()["detail"] == "Add the old balance only when they pay now."
    finally:
        app.dependency_overrides.clear()
    assert not _new_bills(db)


# ── fix round 1: honest reasons, queued resends, a break after the payment landed ───────

def _pay_elsewhere(db):
    deals_service.record_payment(T, "old", 630000, "upi", received_by="u2", db=db)  # taken on the order page


def test_paid_elsewhere_after_the_check_says_give_it_back(db):
    real = orders.check_previous_balance

    def check_then_paid_elsewhere(*a, **kw):
        old = real(*a, **kw)
        _pay_elsewhere(db)  # paid on another device between the check and this bill's payment
        return old

    with patch.object(orders, "check_previous_balance", side_effect=check_then_paid_elsewhere):
        out, sent = _bill(db)
    assert out["previous_balance"]["status"] == "failed"
    assert out["previous_balance"]["reason"] == PAID_ELSEWHERE
    assert [r["method"] for r in _balance_rows(db)] == ["upi"]  # only the other payment, nothing from this bill
    assert len(_new_bills(db)) == 1 and "extra" not in sent.await_args.kwargs


def test_queued_resend_after_paid_elsewhere_saves_the_bill_and_reports_it(db):
    _pay_elsewhere(db)
    out, sent = _bill(db, queued=True, client_ref="dev-queued01")
    assert len(_new_bills(db)) == 1 and _new_bills(db)[0]["total_paise"] == 890000
    assert out["previous_balance"] == {"order_id": "old", "order_label": "D-1038", "paise": 630000,
                                       "status": "failed", "reason": PAID_ELSEWHERE}
    assert [r["method"] for r in _balance_rows(db)] == ["upi"]
    assert "extra" not in sent.await_args.kwargs  # the bill message doesn't claim the old balance
    again, _ = _bill(db, queued=True, client_ref="dev-queued01")  # the queue sends it once more
    assert again["previous_balance"]["reason"] == PAID_ELSEWHERE and len(_new_bills(db)) == 1


def test_live_save_with_the_same_input_still_gets_400(db):
    _pay_elsewhere(db)
    with pytest.raises(orders.OrderError) as e:
        _bill(db)
    assert str(e.value) == "D-1038 is already paid. Take it off this bill."
    assert not _new_bills(db)


@pytest.mark.parametrize("now_paid, reason", [
    # less is left than was taken for it: nothing can be recorded, the money goes back
    (500000, "The balance of D-1038 is now ₹5,000. You took ₹6,300 for it on this bill: give it back."),
    # more is left (a payment was taken back): what was taken is recorded by hand
    (270000, NOT_RECORDED),
])
def test_queued_resend_with_a_changed_balance_reports_it(db, now_paid, reason):
    adv = next(p for p in db.rows("deal_payments") if p["id"] == "adv")
    adv["amount_paise"] = now_paid
    _old(db)["paid_paise"] = now_paid
    out, _ = _bill(db, queued=True)
    assert out["previous_balance"]["status"] == "failed" and out["previous_balance"]["reason"] == reason
    assert len(_new_bills(db)) == 1 and [p["id"] for p in db.rows("deal_payments") if p["deal_id"] == "old"] == ["adv"]


def test_queued_resend_for_a_cancelled_order_says_give_it_back(db):
    _old(db)["stage"] = "lost"
    out, _ = _bill(db, queued=True)
    assert out["previous_balance"]["reason"] == "D-1038 is cancelled. You took ₹6,300 for it on this bill: give it back."
    assert len(_new_bills(db)) == 1 and not _balance_rows(db)


def test_queued_resend_for_a_quote_says_give_it_back(db):
    db.rows("deals").append({"id": "q", "tenant_id": T, "deal_number": 1039, "stage": "quoted", "total_paise": 50000,
                             "paid_paise": 0, "lead_id": LEAD, "created_at": "2026-11-02T10:00:00+00:00"})
    out, _ = _bill(db, queued=True, settle_order_id="q", settle_paise=50000)
    assert out["previous_balance"]["reason"] == "D-1039 is still a quote. You took ₹500 for it on this bill: give it back."


def test_a_break_after_the_payment_landed_reports_settled(db):
    real = orders.take_payment

    async def lands_then_breaks(db_, tenant_id, deal_id, *a, **kw):
        out = await real(db_, tenant_id, deal_id, *a, **kw)
        if deal_id == "old":  # the old order's payment is saved, then the answer is lost
            raise RuntimeError("connection reset")
        return out

    with patch.object(orders, "take_payment", side_effect=lands_then_breaks):
        out, _ = _bill(db, settle_order_id="old")
    assert out["previous_balance"]["status"] == "settled"
    assert [r["amount_paise"] for r in _balance_rows(db)] == [630000]


def test_retry_path_checks_the_order_before_paying(db):
    """A quote can't be paid on the retry path either; a changed balance there is reported, not paid."""
    db.rows("deals").append({"id": "q", "tenant_id": T, "deal_number": 1039, "stage": "quoted", "total_paise": 50000,
                             "paid_paise": 0, "lead_id": LEAD, "created_at": "2026-11-02T10:00:00+00:00"})
    first, _ = _bill(db, queued=True, client_ref="dev-quote001", settle_order_id="q", settle_paise=50000)
    assert first["previous_balance"]["status"] == "failed"
    again, _ = _bill(db, client_ref="dev-quote001", settle_order_id="q", settle_paise=50000)
    assert again["repeated"] is True and again["previous_balance"]["status"] == "failed"
    assert not [p for p in db.rows("deal_payments") if p["deal_id"] == "q"]
    assert next(d for d in db.rows("deals") if d["id"] == "q")["stage"] == "quoted"
