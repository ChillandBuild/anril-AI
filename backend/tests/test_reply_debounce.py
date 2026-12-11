"""Quick messages from one customer get one AI reply (P2-77, 2026-12-11).

Each inbound message's reply waits 3 s, then goes ahead only if that message is still the newest
from the customer. The check reads the database, so it holds across backend workers."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from app.services import reply_debounce
from tests.fake_supabase import FakeSupabase

T, LEAD = "tenant-1", "lead-1"


def _inbound(db, mid, at, lead=LEAD, field="meta_message_id"):
    db.add("messages", tenant_id=T, lead_id=lead, direction="inbound", created_at=at, **{field: mid})


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch):
    monkeypatch.setattr(reply_debounce.asyncio, "sleep", AsyncMock())


def test_burst_of_three_sends_one_reply():
    db = FakeSupabase()
    for i, mid in enumerate(("w1", "w2", "w3")):
        _inbound(db, mid, f"2026-12-11T10:02:0{i}+00:00")
    gen = AsyncMock()
    with patch.object(reply_debounce, "get_supabase", return_value=db), \
         patch("app.services.ai_reply.generate_reply", gen):
        for mid in ("w1", "w2", "w3"):
            asyncio.run(reply_debounce.reply_when_quiet("meta_message_id", mid, tenant_id=T,
                                                        lead_id=LEAD, message=mid, channel="instagram"))
    assert gen.await_count == 1
    assert gen.await_args.kwargs["message"] == "w3"


def test_single_message_replies_after_quiet():
    db = FakeSupabase()
    _inbound(db, "only", "2026-12-11T10:00:00+00:00")
    assert asyncio.run(reply_debounce.wait_for_quiet(db, T, LEAD, "meta_message_id", "only")) is True
    reply_debounce.asyncio.sleep.assert_awaited_with(reply_debounce.QUIET_SECONDS)


def test_other_leads_messages_do_not_hold_a_reply():
    db = FakeSupabase()
    _inbound(db, "mine", "2026-12-11T10:00:00+00:00")
    _inbound(db, "theirs", "2026-12-11T10:00:05+00:00", lead="lead-2")
    assert asyncio.run(reply_debounce.wait_for_quiet(db, T, LEAD, "meta_message_id", "mine")) is True


def test_telegram_uses_its_own_id_field():
    db = FakeSupabase()
    _inbound(db, "11", "2026-12-11T10:00:00+00:00", field="tg_message_id")
    _inbound(db, "12", "2026-12-11T10:00:01+00:00", field="tg_message_id")
    assert asyncio.run(reply_debounce.wait_for_quiet(db, T, LEAD, "tg_message_id", "11")) is False
    assert asyncio.run(reply_debounce.wait_for_quiet(db, T, LEAD, "tg_message_id", "12")) is True


def test_extra_files_of_one_message_count_as_that_message():
    db = FakeSupabase()
    _inbound(db, "mid#1", "2026-12-11T10:00:01+00:00")
    assert asyncio.run(reply_debounce.wait_for_quiet(db, T, LEAD, "meta_message_id", "mid")) is True


def test_no_message_id_or_a_failed_read_still_replies():
    db = FakeSupabase()
    assert asyncio.run(reply_debounce.wait_for_quiet(db, T, LEAD, "meta_message_id", None)) is True
    broken = FakeSupabase()
    broken.table = lambda name: (_ for _ in ()).throw(RuntimeError("db down"))
    assert asyncio.run(reply_debounce.wait_for_quiet(broken, T, LEAD, "meta_message_id", "x")) is True
