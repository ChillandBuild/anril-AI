"""Journeys' own daily limit per customer (docs/plans/journeys-engine-step-1.md, section B)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.services import daily_limit as dl
from tests.fake_supabase import FakeSupabase

T, LEAD = "t1", "lead-1"
NOW = datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc)      # 12:00 IST
IST_MIDNIGHT = datetime(2026, 12, 20, 18, 30, tzinfo=timezone.utc)


@pytest.fixture
def db():
    return FakeSupabase()


def _msg(db, at, **kw):
    row = dict(tenant_id=T, lead_id=LEAD, direction="outbound", channel="whatsapp", content="x",
               created_at=at.isoformat(), sent_by_user_id=None, reply_source=None)
    row.update(kw)
    db.rows("messages").append(row)


def test_counts_broadcast_booking_reminder_and_followup_rows(db):
    _msg(db, NOW - timedelta(hours=3), template_name="diwali_offer")          # broadcast
    _msg(db, NOW - timedelta(hours=2), template_name="booking_reminder")      # booking reminder
    _msg(db, NOW - timedelta(hours=1), reply_source="reengagement")           # follow-up
    _msg(db, NOW - timedelta(minutes=5), reply_source="journey")              # journey
    assert dl.automatic_sent_today(db, T, LEAD, NOW) == 4


def test_ignores_staff_typed_and_ai_chat_replies(db):
    _msg(db, NOW - timedelta(hours=1), sent_by_user_id="staff-1")
    _msg(db, NOW - timedelta(hours=1), reply_source="ai")
    _msg(db, NOW - timedelta(hours=1), reply_source="knowledge")
    _msg(db, NOW - timedelta(hours=1), reply_source="quick_reply_block")
    _msg(db, NOW - timedelta(hours=1), reply_source="business_picker")
    _msg(db, NOW - timedelta(hours=1), reply_source="expert_handoff")
    _msg(db, NOW - timedelta(hours=1), direction="inbound")
    _msg(db, NOW - timedelta(hours=1), lead_id="someone-else")
    _msg(db, NOW - timedelta(hours=1), tenant_id="t2")
    assert dl.automatic_sent_today(db, T, LEAD, NOW) == 0


def test_counts_from_ist_midnight(db):
    assert dl.ist_day_start(NOW) == IST_MIDNIGHT
    _msg(db, IST_MIDNIGHT - timedelta(minutes=1))     # 11:59 PM IST yesterday
    _msg(db, IST_MIDNIGHT + timedelta(minutes=1))     # 12:01 AM IST today
    assert dl.automatic_sent_today(db, T, LEAD, NOW) == 1


@pytest.mark.parametrize("stored,expected", [(None, 3), ("", 3), ("abc", 3), ("0", 3), ("11", 3),
                                             ("1", 1), ("7", 7), ("10", 10)])
def test_journey_cap_defaults_to_3_and_clamps_1_to_10(stored, expected):
    with patch.object(dl, "get_setting", return_value=stored):
        assert dl.cap(T) == expected


def test_journey_cap_is_separate_from_lead_reply_daily_cap():
    from app.services import lead_reply_followups
    assert dl.CAP_KEY == "journey_daily_cap" != lead_reply_followups.DAILY_CAP_KEY
    seen = []
    with patch.object(dl, "get_setting", side_effect=lambda key, fallback=None, tenant_id=None: seen.append(key)):
        dl.cap(T)
    assert seen == ["journey_daily_cap"]


def test_set_cap_saves_and_rejects_out_of_range():
    with patch.object(dl, "save_setting") as save:
        assert dl.set_cap(T, 5) == 5
        save.assert_called_once_with("journey_daily_cap", "5", tenant_id=T)
        for bad in (0, 11):
            with pytest.raises(ValueError):
                dl.set_cap(T, bad)
