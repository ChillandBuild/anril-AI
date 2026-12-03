"""Razorpay webhook gaps (migration 364): refund.processed / refund.failed move a pending refund,
a repeated x-razorpay-event-id does nothing, a crashed handler gives its id back, account.* events
store Razorpay's review of a connected account, and the daily check catches refunds no webhook told
us about."""
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.routes import intake
from app.services import order_refunds, orders
from app.services import razorpay_events as rev
from app.services import razorpay_oauth as ro
from tests.fake_supabase import FakeSupabase

NOW = datetime(2026, 12, 3, 6, 0, tzinfo=timezone.utc)


class _Req:
    def __init__(self, payload: dict, event_id: str | None = None, secret: str = "whsec"):
        self._body = json.dumps(payload).encode()
        self.headers = {"x-razorpay-signature": hmac.new(secret.encode(), self._body, hashlib.sha256).hexdigest()}
        if event_id:
            self.headers["x-razorpay-event-id"] = event_id

    async def body(self):
        return self._body

    async def json(self):
        return json.loads(self._body)


def _refund_event(event="refund.processed", refund_id="rfnd_A", deal_id="d1", account_id="acc_A"):
    return {
        "event": event, "account_id": account_id, "created_at": 1764741600,
        "payload": {
            "refund": {"entity": {"id": refund_id, "payment_id": "pay_1", "amount": 169800,
                                  "notes": {"deal_id": deal_id, "reason": "wrong size"}}},
            "payment": {"entity": {"id": "pay_1", "notes": []}},
        },
    }


def _account_event(event, created_at, account_id="acc_A"):
    return {"event": event, "account_id": account_id, "created_at": created_at, "contains": ["account"], "payload": {}}


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(ro.env_settings, "razorpay_oauth_webhook_secret", "whsec")
    monkeypatch.setattr(ro, "_invalidate", lambda: None)
    fake = FakeSupabase()
    fake.add("app_settings", tenant_id="t1", key=ro.KEY_ACCOUNT, value="acc_A")
    fake.add("app_settings", tenant_id="t1", key=ro.KEY_ACCESS, value="tok", is_secret=True)
    fake.add("deals", id="d1", tenant_id="t1", deal_number=42, paid_paise=169800, refunded_paise=169800)
    monkeypatch.setattr(intake, "get_supabase", lambda: fake)
    monkeypatch.setattr(intake, "_payment_note_tenant_id", lambda s, d: "t1" if d == "d1" else None)
    return fake


def _refund_row(db, status="pending", tenant_id="t1", refund_id="rfnd_A", created_at="2026-12-01T10:00:00+00:00"):
    """The stored row itself (db.add returns a copy), so a test sees what the code changed."""
    added = db.add("deal_refunds", tenant_id=tenant_id, deal_id="d1", amount_paise=169800, method="razorpay",
                   status=status, razorpay_payment_id="pay_1", razorpay_refund_id=refund_id, created_at=created_at)
    return next(r for r in db.rows("deal_refunds") if r["id"] == added["id"])


# ── refund events ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_refund_processed_moves_pending_to_done(db):
    row = _refund_row(db)
    out = await intake.razorpay_oauth_webhook(_Req(_refund_event()))
    assert out == {"status": "ok", "event": "refund.processed"}
    assert row["status"] == "done"


@pytest.mark.asyncio
async def test_refund_failed_marks_failed_rings_and_logs(db):
    row = _refund_row(db)
    with patch("app.services.alert_events.refund_failed") as bell, patch.object(orders, "_audit") as audit:
        out = await intake.razorpay_oauth_webhook(_Req(_refund_event("refund.failed")))
    assert out["status"] == "ok"
    assert row["status"] == "failed"
    assert bell.call_args.kwargs == {"deal_id": "d1", "deal_label": f"order {orders.order_label({'deal_number': 42})}",
                                     "amount_paise": 169800}
    assert audit.call_args.args[3] == "order.refund_failed"


@pytest.mark.asyncio
async def test_a_final_refund_is_never_undone(db):
    row = _refund_row(db, status="done")
    with patch("app.services.alert_events.refund_failed") as bell:
        out = await intake.razorpay_oauth_webhook(_Req(_refund_event("refund.failed")))
    assert out["status"] == "ignored"
    assert row["status"] == "done"
    bell.assert_not_called()


@pytest.mark.asyncio
async def test_refund_made_outside_anril_is_answered_200(db):
    out = await intake.razorpay_oauth_webhook(_Req(_refund_event(refund_id="rfnd_dashboard")))
    assert out == {"status": "ignored", "event": "refund.processed"}


def test_refund_status_only_touches_the_tenants_own_row(db):
    other = _refund_row(db, tenant_id="t2")
    assert order_refunds.apply_razorpay_refund_status(db, "t1", "rfnd_A", "processed") == "ignored"
    assert other["status"] == "pending"


@pytest.mark.asyncio
async def test_pasted_key_route_handles_refund_events_too(db):
    row = _refund_row(db)
    with patch.object(intake, "verify_webhook_signature", return_value=True):
        out = await intake.razorpay_webhook(_Req(_refund_event()))
    assert out["status"] == "ok"
    assert row["status"] == "done"


def test_note_ids_skip_empty_list_notes_and_read_refund_notes():
    assert intake._payment_note_ids(_refund_event()) == (None, "d1")
    assert intake._payment_note_ids({"payload": {"payment": {"entity": {"notes": []}}}}) == (None, None)


# ── repeats ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_repeated_event_id_does_nothing_the_second_time(db):
    _refund_row(db)
    with patch.object(order_refunds, "apply_razorpay_refund_status", wraps=order_refunds.apply_razorpay_refund_status) as apply:
        first = await intake.razorpay_oauth_webhook(_Req(_refund_event(), event_id="evt_Q1"))
        second = await intake.razorpay_oauth_webhook(_Req(_refund_event(), event_id="evt_Q1"))
    assert first["status"] == "ok"
    assert second == {"status": "duplicate", "event": "refund.processed"}
    assert apply.call_count == 1
    assert [r["event_id"] for r in db.rows("razorpay_webhook_events")] == ["evt_Q1"]


@pytest.mark.asyncio
async def test_a_crashed_handler_gives_its_event_id_back(db):
    with patch.object(order_refunds, "apply_razorpay_refund_status", side_effect=RuntimeError("db down")):
        with pytest.raises(RuntimeError):
            await intake.razorpay_oauth_webhook(_Req(_refund_event(), event_id="evt_Q2"))
    assert db.rows("razorpay_webhook_events") == []
    row = _refund_row(db)
    out = await intake.razorpay_oauth_webhook(_Req(_refund_event(), event_id="evt_Q2"))  # Razorpay's retry
    assert out["status"] == "ok"
    assert row["status"] == "done"


@pytest.mark.asyncio
async def test_bad_signature_never_claims_an_event_id(db):
    req = _Req(_refund_event(), event_id="evt_Q3", secret="wrong")
    with pytest.raises(HTTPException):
        await intake.razorpay_oauth_webhook(req)
    assert db.rows("razorpay_webhook_events") == []


def test_prune_forgets_ids_older_than_a_week(db):
    db.add("razorpay_webhook_events", event_id="evt_old", event="x", received_at=(NOW - timedelta(days=8)).isoformat())
    db.add("razorpay_webhook_events", event_id="evt_new", event="x", received_at=(NOW - timedelta(days=1)).isoformat())
    rev.prune(db, now=NOW)
    assert [r["event_id"] for r in db.rows("razorpay_webhook_events")] == ["evt_new"]


# ── account status ────────────────────────────────────────────────────────────

def _status(db, tenant_id="t1"):
    return ro._read(db, tenant_id, ro.STATUS_KEYS).get(ro.KEY_ACCOUNT_STATUS)


@pytest.mark.asyncio
async def test_account_events_store_razorpays_review(db):
    out = await intake.razorpay_oauth_webhook(_Req(_account_event("account.under_review", 100)))
    assert out == {"status": "ok", "event": "account.under_review"}
    assert _status(db) == "under_review"
    await intake.razorpay_oauth_webhook(_Req(_account_event("account.product.activated", 200)))
    assert _status(db) == "activated"


@pytest.mark.asyncio
async def test_an_older_account_event_arriving_late_is_dropped(db):
    await intake.razorpay_oauth_webhook(_Req(_account_event("account.activated", 200)))
    out = await intake.razorpay_oauth_webhook(_Req(_account_event("account.under_review", 100)))
    assert out["status"] == "ignored"
    assert _status(db) == "activated"


@pytest.mark.asyncio
async def test_account_event_for_an_unknown_account_is_ignored(db):
    out = await intake.razorpay_oauth_webhook(_Req(_account_event("account.suspended", 100, account_id="acc_Z")))
    assert out["status"] == "ignored"
    assert db.rows("app_settings") and _status(db) is None


def test_unknown_account_event_names_are_not_statuses():
    assert ro.account_status_from_event("account.app.authorization_revoked") is None
    assert ro.account_status_from_event("account.requirements.updated") is None
    assert ro.account_status_from_event("payment.captured") is None
    assert ro.account_status_from_event("account.needs_clarification") == "needs_clarification"


def test_disconnect_forgets_the_status(db):
    ro.record_account_status(db, "t1", "suspended", 100)
    ro.clear_tokens(db, "t1")
    assert _status(db) is None


@pytest.mark.asyncio
async def test_reconnecting_another_account_drops_the_old_status(db, monkeypatch):
    ro.record_account_status(db, "t1", "suspended", 100)
    db.add("app_settings", tenant_id="t1", key=ro.KEY_STATE, value="st", is_secret=True)
    db.add("app_settings", tenant_id="t1", key=ro.KEY_STATE_EXPIRES, value=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat())
    monkeypatch.setattr(ro, "_token_request", AsyncMock(return_value={
        "access_token": "a2", "refresh_token": "r2", "expires_in": 7862400, "razorpay_account_id": "acc_B"}))
    await ro.complete(db, "t1", "code", "st")
    assert _status(db) is None


# ── daily check ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_daily_check_settles_old_pending_refunds_only(db):
    old = _refund_row(db, created_at=(NOW - timedelta(hours=5)).isoformat())
    fresh = _refund_row(db, refund_id="rfnd_B", created_at=(NOW - timedelta(minutes=10)).isoformat())
    fetch = AsyncMock(return_value="processed")
    with patch("app.services.payment_razorpay.fetch_refund_status", fetch):
        counts = await order_refunds.check_pending_razorpay_refunds(db=db, now=NOW)
    assert counts == {"checked": 1, "done": 1, "failed": 0}
    assert old["status"] == "done" and fresh["status"] == "pending"
    fetch.assert_awaited_once_with("pay_1", "rfnd_A", "t1")


@pytest.mark.asyncio
async def test_daily_check_keeps_going_when_one_tenant_fails(db):
    a = _refund_row(db, created_at=(NOW - timedelta(hours=5)).isoformat())
    b = _refund_row(db, refund_id="rfnd_B", created_at=(NOW - timedelta(hours=5)).isoformat())
    fetch = AsyncMock(side_effect=[RuntimeError("Razorpay connection expired"), "processed"])
    with patch("app.services.payment_razorpay.fetch_refund_status", fetch):
        counts = await order_refunds.check_pending_razorpay_refunds(db=db, now=NOW)
    assert counts["done"] == 1
    assert a["status"] == "pending" and b["status"] == "done"


# ── a server that died mid-handler ────────────────────────────────────────────

def test_a_finished_or_running_event_is_a_repeat(db):
    assert rev.claim(db, "evt_R", "t1", "refund.processed", now=NOW) is True
    assert rev.claim(db, "evt_R", "t1", "refund.processed", now=NOW + timedelta(seconds=30)) is False
    rev.finish(db, "evt_R")
    assert rev.claim(db, "evt_R", "t1", "refund.processed", now=NOW + timedelta(hours=1)) is False


def test_a_run_that_died_is_taken_over_once_by_the_retry(db):
    assert rev.claim(db, "evt_D", "t1", "payment_link.paid", now=NOW) is True  # server killed here
    later = NOW + timedelta(minutes=5)
    assert rev.claim(db, "evt_D", "t1", "payment_link.paid", now=later) is True
    assert rev.claim(db, "evt_D", "t1", "payment_link.paid", now=later) is False


@pytest.mark.asyncio
async def test_a_finished_event_is_marked_done(db):
    _refund_row(db)
    await intake.razorpay_oauth_webhook(_Req(_refund_event(), event_id="evt_Q4"))
    assert db.rows("razorpay_webhook_events")[0]["status"] == "done"


@pytest.mark.asyncio
async def test_repeat_check_outage_still_handles_the_event(db):
    row = _refund_row(db)
    with patch.object(rev, "claim", side_effect=RuntimeError("relation does not exist")):
        out = await intake.razorpay_oauth_webhook(_Req(_refund_event(), event_id="evt_Q5"))
    assert out["status"] == "ok"
    assert row["status"] == "done"


# ── review follow-ups ─────────────────────────────────────────────────────────

def _get_client(*responses):
    from unittest.mock import MagicMock
    client = AsyncMock()
    client.get.side_effect = [MagicMock(status_code=s, is_success=200 <= s < 300, json=MagicMock(return_value=b))
                              for s, b in responses]
    client.__aenter__.return_value = client
    client.__aexit__.return_value = False
    return client


@pytest.mark.asyncio
async def test_fetch_refund_status_reads_razorpay_and_retries_a_401_once():
    from app.services import payment_razorpay as pr
    first, second = _get_client((401, {})), _get_client((200, {"status": "failed"}))
    token = AsyncMock(side_effect=["old", "new"])
    with patch.object(pr.razorpay_oauth, "get_access_token", token), \
         patch("httpx.AsyncClient", side_effect=[first, second]):
        assert await pr.fetch_refund_status("pay_1", "rfnd_A", "t1") == "failed"
    assert second.get.call_args.args[0].endswith("/payments/pay_1/refunds/rfnd_A")
    assert second.get.call_args.kwargs["headers"] == {"Authorization": "Bearer new"}


@pytest.mark.asyncio
async def test_fetch_refund_status_gives_none_when_razorpay_says_no():
    from app.services import payment_razorpay as pr
    with patch.object(pr.razorpay_oauth, "get_access_token", AsyncMock(return_value="tok")), \
         patch("httpx.AsyncClient", return_value=_get_client((404, {}))):
        assert await pr.fetch_refund_status("pay_1", "rfnd_X", "t1") is None


@pytest.mark.asyncio
async def test_daily_check_marks_a_failed_refund_and_rings(db):
    row = _refund_row(db, created_at=(NOW - timedelta(hours=5)).isoformat())
    with patch("app.services.payment_razorpay.fetch_refund_status", AsyncMock(return_value="failed")), \
         patch("app.services.alert_events.refund_failed") as bell:
        counts = await order_refunds.check_pending_razorpay_refunds(db=db, now=NOW)
    assert counts["failed"] == 1 and row["status"] == "failed"
    bell.assert_called_once()


def test_a_failed_refund_still_rings_when_the_order_cant_be_read(db):
    _refund_row(db)
    with patch.object(orders, "_load", side_effect=RuntimeError("db hiccup")), \
         patch("app.services.alert_events.refund_failed") as bell:
        assert order_refunds.apply_razorpay_refund_status(db, "t1", "rfnd_A", "failed") == "failed"
    assert bell.call_args.kwargs["deal_label"] == "an order"


@pytest.mark.asyncio
async def test_refund_notes_naming_another_tenants_order_are_refused(db):
    with pytest.raises(HTTPException):
        await intake.razorpay_oauth_webhook(_Req(_refund_event(deal_id="d_other"), event_id="evt_Q6"))
    assert db.rows("razorpay_webhook_events") == []  # given back, like any failed handler


@pytest.mark.asyncio
async def test_pasted_key_route_skips_repeats_too(db):
    _refund_row(db)
    with patch.object(intake, "verify_webhook_signature", return_value=True):
        await intake.razorpay_webhook(_Req(_refund_event(), event_id="evt_P1"))
        second = await intake.razorpay_webhook(_Req(_refund_event(), event_id="evt_P1"))
    assert second == {"status": "duplicate", "event": "refund.processed"}
