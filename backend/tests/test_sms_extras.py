"""SMS page extras: the ₹ estimate, moving a scheduled campaign and deleting."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.routes import sms
from app.services import bulk9_client, sms_account_daily, sms_campaigns as camp, sms_wallet
from app.services.bulk9_client import Bulk9Error, Bulk9Timeout
from tests.fake_supabase import FakeSupabase

T = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
NOW = datetime(2026, 11, 3, 10, 0, tzinfo=timezone.utc)
CTX = {"tenant_id": T, "api_key": "k", "user_id": "u1"}


def _campaign(db, status="scheduled", send_at=NOW + timedelta(hours=2), tenant=T, **extra):
    return db.add("sms_campaigns", tenant_id=tenant, name="Diwali", template_text="Hi", sender_id="ANRILT",
                  template_type="promotional", status=status, send_at=send_at.isoformat(),
                  created_at=NOW.isoformat(), **extra)


# ---------------------------------------------------------------- ₹ estimate

def test_rate_is_the_clients_own_recent_charge_per_part():
    db = FakeSupabase()
    db.add("sms_messages", tenant_id=T, sms_count=2, amount_debited="0.50", updated_at="2026-11-02")
    db.add("sms_messages", tenant_id=T, sms_count=1, amount_debited="0.25", updated_at="2026-11-02")
    db.add("sms_messages", tenant_id=T, sms_count=1, amount_debited=None, updated_at="2026-11-02")
    db.add("sms_messages", tenant_id=OTHER, sms_count=1, amount_debited="9", updated_at="2026-11-02")
    assert float(camp.rate_per_sms(db, T)) == 0.25


def test_no_charge_reported_yet_means_no_estimate():
    db = FakeSupabase()
    db.add("sms_messages", tenant_id=T, sms_count=1, amount_debited=None)
    assert camp.rate_per_sms(db, T) is None


# ---------------------------------------------------------------- reschedule

def test_reschedule_moves_the_campaign_and_its_queued_messages():
    db = FakeSupabase()
    c = _campaign(db)
    db.add("sms_messages", tenant_id=T, campaign_id=c["id"], status="queued", send_at=c["send_at"])
    db.add("sms_messages", tenant_id=T, campaign_id=c["id"], status="skipped", send_at=c["send_at"])
    new = NOW + timedelta(days=1)
    camp.reschedule_campaign(db, T, c["id"], new, now=NOW)
    assert db.rows("sms_campaigns")[0]["send_at"] == new.isoformat()
    queued, skipped = db.rows("sms_messages")
    assert queued["send_at"] == new.isoformat() and skipped["send_at"] == c["send_at"]


@pytest.mark.parametrize("status,starts_in,when,code", [
    ("sending", timedelta(hours=2), timedelta(days=1), 409),
    ("scheduled", timedelta(seconds=30), timedelta(days=1), 409),  # the scheduler may already have it
    ("scheduled", timedelta(hours=2), timedelta(minutes=-5), 422),  # into the past
])
def test_reschedule_refusals(status, starts_in, when, code):
    db = FakeSupabase()
    c = _campaign(db, status=status, send_at=NOW + starts_in)
    with pytest.raises(camp.SmsError) as e:
        camp.reschedule_campaign(db, T, c["id"], NOW + when, now=NOW)
    assert e.value.status == code


def test_reschedule_another_tenants_campaign_is_not_found():
    db = FakeSupabase()
    c = _campaign(db, tenant=OTHER)
    with pytest.raises(camp.SmsError) as e:
        camp.reschedule_campaign(db, T, c["id"], NOW + timedelta(days=1), now=NOW)
    assert e.value.status == 404


# ---------------------------------------------------------------- delete

def test_delete_hides_a_finished_campaign_but_keeps_its_spend():
    db = FakeSupabase()
    c = _campaign(db, status="completed")
    db.add("sms_messages", tenant_id=T, campaign_id=c["id"], status="delivered", sms_count=2, amount_debited="0.4")
    camp.delete_campaign(db, T, c["id"], now=NOW)
    assert camp.get_campaign_row(db, T, c["id"]) is None
    assert len(db.rows("sms_messages")) == 1
    item = sms_wallet.history(db, T)["items"][0]
    assert item["label"] == "Diwali (deleted)" and item["campaign_id"] is None and item["sms"] == -2


@pytest.mark.parametrize("status,code", [("scheduled", 409), ("sending", 409)])
def test_live_campaigns_cannot_be_deleted(status, code):
    db = FakeSupabase()
    c = _campaign(db, status=status)
    with pytest.raises(camp.SmsError) as e:
        camp.delete_campaign(db, T, c["id"], now=NOW)
    assert e.value.status == code and db.rows("sms_campaigns")[0].get("deleted_at") is None


def test_deleting_twice_or_across_tenants_is_not_found():
    db = FakeSupabase()
    c = _campaign(db, status="cancelled")
    camp.delete_campaign(db, T, c["id"], now=NOW)
    with pytest.raises(camp.SmsError) as e:
        camp.delete_campaign(db, T, c["id"], now=NOW)
    assert e.value.status == 404
    theirs = _campaign(db, status="cancelled", tenant=OTHER)
    with pytest.raises(camp.SmsError) as e:
        camp.delete_campaign(db, T, theirs["id"], now=NOW)
    assert e.value.status == 404


@pytest.mark.asyncio
async def test_deleted_campaigns_leave_the_list():
    db = FakeSupabase()
    keep = _campaign(db, status="completed")
    gone = _campaign(db, status="cancelled", deleted_at=NOW.isoformat())
    with patch.object(sms, "get_supabase", lambda: db):
        out = await sms.list_campaigns(limit=50, offset=0, ctx=CTX)
    assert [c["id"] for c in out["campaigns"]] == [keep["id"]] and gone["id"] != keep["id"]


# ---------------------------------------------------------------- report dates are Indian days

def test_report_dates_cover_the_indian_day():
    from datetime import date
    lo, hi = sms._day_bounds(date(2026, 11, 3), date(2026, 11, 3))
    assert lo == "2026-11-03T00:00:00+05:30"
    assert hi == "2026-11-03T23:59:59.999999+05:30"


# ---------------------------------------------------------------- night hold + daily chart

def test_quiet_release_is_10am_ist_for_night_sends_only():
    assert sms.quiet_release("2026-11-04T17:17:09+00:00").isoformat() == "2026-11-05T10:00:00+05:30"  # 10:47 PM IST
    assert sms.quiet_release("2026-11-04T21:30:00+00:00").isoformat() == "2026-11-05T10:00:00+05:30"  # 3 AM IST
    assert sms.quiet_release("2026-11-04T06:00:00+00:00") is None  # 11:30 AM IST
    assert sms.quiet_release(None) is None


@pytest.mark.asyncio
async def test_summary_counts_night_held_messages_and_days():
    from datetime import date
    db = FakeSupabase()
    night = "2026-11-04T17:17:09+00:00"  # 10:47 PM IST, held till 10 AM on the 5th
    for _ in range(2):
        db.add("sms_messages", tenant_id=T, status="submitted", created_at=night, submitted_at=night)
    db.add("sms_messages", tenant_id=T, status="delivered", created_at="2026-11-03T06:00:00+00:00",
           submitted_at="2026-11-03T06:00:00+00:00")
    db.add("sms_messages", tenant_id=OTHER, status="submitted", created_at=night, submitted_at=night)
    # Anril OTP: only codes Bulk9 accepted as SMS count (WhatsApp-only and failed sends have no request id).
    db.add("otp_requests", tenant_id=T, sms_request_id="r1", created_at="2026-11-04T05:00:00+00:00")
    db.add("otp_requests", tenant_id=T, sms_request_id=None, created_at="2026-11-04T05:01:00+00:00")
    db.add("otp_requests", tenant_id=OTHER, sms_request_id="r2", created_at="2026-11-04T05:02:00+00:00")
    at_3am = datetime(2026, 11, 4, 21, 53, tzinfo=timezone.utc)
    with patch.object(sms, "get_supabase", lambda: db), patch.object(sms, "_utcnow", lambda: at_3am), \
         patch.object(sms.bulk9_client, "sms_summary", AsyncMock(return_value={})):
        out = await sms.reports_summary(date(2026, 11, 3), date(2026, 11, 5), CTX)
    assert out["held"] == 2
    assert out["daily"] == [
        {"day": "2026-11-03", "delivered": 1, "failed": 0, "waiting": 0, "otp": 0},
        {"day": "2026-11-04", "delivered": 0, "failed": 0, "waiting": 2, "otp": 1},
        {"day": "2026-11-05", "delivered": 0, "failed": 0, "waiting": 0, "otp": 0},
    ]
    with patch.object(sms, "get_supabase", lambda: db), \
         patch.object(sms, "_utcnow", lambda: datetime(2026, 11, 5, 5, 0, tzinfo=timezone.utc)), \
         patch.object(sms.bulk9_client, "sms_summary", AsyncMock(return_value={})):
        assert (await sms.reports_summary(date(2026, 11, 3), date(2026, 11, 5), CTX))["held"] == 0  # after 10 AM


@pytest.mark.asyncio
async def test_summary_counts_more_than_1000_otps():
    from datetime import date
    db = FakeSupabase()
    for _ in range(1203):
        db.add("otp_requests", tenant_id=T, sms_request_id="r", created_at="2026-11-04T05:00:00+00:00")
    with patch.object(sms, "get_supabase", lambda: db), \
         patch.object(sms.bulk9_client, "sms_summary", AsyncMock(return_value={})):
        out = await sms.reports_summary(date(2026, 11, 4), date(2026, 11, 4), CTX)
    assert out["daily"][0]["otp"] == 1203


@pytest.mark.asyncio
async def test_summary_counts_only_anril_sms_the_operator_accepted():
    """The dashboard subtracts this from Bulk9's own total to find SMS the client's app sent. A row Anril
    stopped itself (opted out, no consent...) is 'failed' with no request id: it never reached Bulk9."""
    from datetime import date
    db = FakeSupabase()
    day = "2026-11-04T06:00:00+00:00"
    db.add("sms_messages", tenant_id=T, status="delivered", request_id="SAbc", created_at=day, submitted_at=day)
    db.add("sms_messages", tenant_id=T, status="failed", request_id="SDef", created_at=day, submitted_at=day)  # operator failure
    db.add("sms_messages", tenant_id=T, status="failed", request_id=None, created_at=day)    # stopped by Anril
    db.add("sms_messages", tenant_id=T, status="submitted", request_id="dry-run-x", created_at=day, submitted_at=day)  # local safe mode
    db.add("sms_messages", tenant_id=OTHER, status="delivered", request_id="SGhi", created_at=day, submitted_at=day)
    with patch.object(sms, "get_supabase", lambda: db), \
         patch.object(sms.bulk9_client, "sms_summary", AsyncMock(return_value={})):
        out = await sms.reports_summary(date(2026, 11, 4), date(2026, 11, 4), CTX)
    assert out["at_operator"] == 2


@pytest.mark.asyncio
async def test_scheduled_sms_belongs_to_the_day_bulk9_got_it():
    """Rows are created with the campaign. One made on the 3rd and sent on the 5th is in Bulk9's count for
    the 5th, so it must be subtracted there, or it shows up as "sent from your own app"."""
    from datetime import date
    db = FakeSupabase()
    db.add("sms_messages", tenant_id=T, status="delivered", request_id="SAbc",
           created_at="2026-11-03T06:00:00+00:00", submitted_at="2026-11-05T06:00:00+00:00")
    with patch.object(sms, "get_supabase", lambda: db), \
         patch.object(sms.bulk9_client, "sms_summary", AsyncMock(return_value={})):
        made = await sms.reports_summary(date(2026, 11, 3), date(2026, 11, 3), CTX)
        sent = await sms.reports_summary(date(2026, 11, 5), date(2026, 11, 5), CTX)
    assert (made["at_operator"], sent["at_operator"]) == (0, 1)


@pytest.mark.asyncio
async def test_summary_says_which_day_night_held_sms_were_handed_over():
    from datetime import date
    db = FakeSupabase()
    night = "2026-11-04T17:17:09+00:00"  # 10:47 PM IST on the 4th
    for tenant in (T, T, OTHER):
        db.add("sms_messages", tenant_id=tenant, status="submitted", request_id="S1", created_at=night, submitted_at=night)
    for now, held in ((datetime(2026, 11, 4, 21, 53, tzinfo=timezone.utc), {"2026-11-04": 2}),
                      (datetime(2026, 11, 5, 5, 0, tzinfo=timezone.utc), {})):  # after 10 AM
        with patch.object(sms, "get_supabase", lambda: db), patch.object(sms, "_utcnow", lambda now=now: now), \
             patch.object(sms.bulk9_client, "sms_summary", AsyncMock(return_value={})):
            out = await sms.reports_summary(date(2026, 11, 3), date(2026, 11, 5), CTX)
        assert out["held_days"] == held


# ---------------------------------------------------------------- whole account, day by day

def _bulk9_day(sent):
    return {"return": True, "data": {"sent": sent, "delivered": sent, "pending": 0, "failed": 0, "blocked": 0, "error": 0}}


@pytest.fixture
def clean_day_cache():
    sms_account_daily.clear()
    yield
    sms_account_daily.clear()


@pytest.mark.asyncio
async def test_account_daily_a_day_bulk9_did_not_answer_is_null_not_zero(clean_day_cache):
    from datetime import date

    async def summary(_key, *, date_from, date_to):
        assert date_from == date_to
        if date_from == "2026-11-04":
            raise Bulk9Timeout("no answer")
        if date_from == "2026-11-03":
            return {"return": True}  # answered, but without counts
        return _bulk9_day(7)

    with patch.object(sms.bulk9_client, "sms_summary", summary):
        out = await sms.reports_daily(date(2026, 11, 3), date(2026, 11, 5), CTX)
    assert [d["day"] for d in out["days"]] == ["2026-11-03", "2026-11-04", "2026-11-05"]
    assert [d["bulk9"] for d in out["days"]] == [None, None, _bulk9_day(7)]


@pytest.mark.asyncio
async def test_account_daily_remembers_finished_days_only(clean_day_cache):
    from datetime import date
    calls = []

    async def summary(key, *, date_from, date_to):
        calls.append((key, date_from))
        if date_from == "2026-11-02" and len(calls) <= 4:
            raise Bulk9Timeout("no answer")
        return _bulk9_day(1)

    days = [date(2026, 11, d) for d in (1, 2, 3, 4)]
    with patch.object(sms.bulk9_client, "sms_summary", summary):
        await sms_account_daily.account_daily("k", days, today=date(2026, 11, 4))
        calls.clear()
        calls.extend([("pad", "")] * 4)
        again = await sms_account_daily.account_daily("k", days, today=date(2026, 11, 4))
        # The 1st is remembered; the 2nd failed, so it is asked again; yesterday and today still change.
        assert sorted(calls[4:]) == [("k", "2026-11-02"), ("k", "2026-11-03"), ("k", "2026-11-04")]
        assert all(d["bulk9"] for d in again)
        calls.clear()
        calls.extend([("pad", "")] * 4)
        await sms_account_daily.account_daily("other-client", days[:1], today=date(2026, 11, 4))
        assert calls[4:] == [("other-client", "2026-11-01")]  # one client's numbers never reach another


@pytest.mark.asyncio
async def test_account_daily_refuses_more_than_30_days():
    from datetime import date
    with pytest.raises(HTTPException) as e:
        await sms.reports_daily(date(2026, 11, 1), date(2026, 12, 1), CTX)
    assert e.value.status_code == 422


# ---------------------------------------------------------------- why the client's own app SMS failed

def _log(status="Failed", reason="Number not active", udf1=None, at=1796969239, **extra):
    return {"request_id": "S1", "status": status, "status_description": reason, "udf1": udf1, "sent_timestamp": at, **extra}


@pytest.mark.asyncio
async def test_app_failures_counts_reasons_of_the_clients_own_app_only():
    from datetime import date
    asked = []

    async def logs(_key, *, date_from, date_to, page, limit):
        asked.append((date_from, date_to, page))
        if date_from != "2026-12-06":
            return {"data": []}
        if page == 1:
            return {"data": [_log(), _log(status="Delivered", reason="Delivered successfully"),
                             _log(udf1="0f8e4c1a-2b3d-4e5f-8a9b-0c1d2e3f4a5b"), _log(udf1="otp:0f8e4c1a")],
                    "pagination": {"total_pages": 2}}
        return {"data": [_log(at=1796969300), _log(status="Rejected", reason=None, description="DLT_HEADER_INVALID"),
                         _log(udf1="client-tag-7")], "pagination": {"total_pages": 2}}

    with patch.object(sms.bulk9_client, "sms_logs", logs):
        out = await sms.reports_app_failures(date(2026, 12, 6), date(2026, 12, 12), CTX)
    # Bulk9 lists at most 3 days a call.
    assert sorted(asked) == [("2026-12-06", "2026-12-08", 1), ("2026-12-06", "2026-12-08", 2),
                             ("2026-12-09", "2026-12-11", 1), ("2026-12-12", "2026-12-12", 1)]
    assert out == {"partial": False, "reasons": [
        {"reason": "Number not active", "count": 3, "last_at": "2026-12-11T06:08:20+00:00"},
        {"reason": "DLT_HEADER_INVALID", "count": 1, "last_at": "2026-12-11T06:07:19+00:00"}]}


@pytest.mark.asyncio
async def test_app_failures_says_when_it_did_not_see_everything():
    from datetime import date
    pages = []

    async def logs(_key, *, date_from, date_to, page, limit):
        if date_from == "2026-12-09":
            raise Bulk9Timeout("no answer")
        pages.append(page)
        return {"data": [_log()], "pagination": {"total_pages": 99}}

    with patch.object(sms.bulk9_client, "sms_logs", logs):
        slow = await sms.reports_app_failures(date(2026, 12, 9), date(2026, 12, 9), CTX)
        huge = await sms.reports_app_failures(date(2026, 12, 12), date(2026, 12, 12), CTX)
    assert slow == {"partial": True, "reasons": []}
    assert huge["partial"] is True and len(pages) == sms_account_daily.MAX_LOG_PAGES
