"""execute_broadcast reads past PostgREST's 1000-row answer cap (FakeSupabase.max_rows plays it).

Two lookups used to read one answer only: who already has a recipient row for this campaign (a resumed run
re-sent to everyone past row 1000) and which customer each phone belongs to (people past 1000 got no lead_id,
so no chat message, no lead score, no not-replying count)."""
import asyncio
from unittest.mock import AsyncMock, patch

from app.services import broadcast_executor as ex
from tests.fake_supabase import FakeSupabase

T1 = "tenant-1"


class _Picker:
    def __init__(self, _tenant_id, **_kw): pass
    def next(self): return {"id": "n1", "meta_phone_number_id": "pn1"}
    async def record_sent(self, _sender): pass
    def numbers_used_label(self): return "+910000000000"


def _phones(n: int) -> list[str]:
    return [f"+9190{i:08d}" for i in range(n)]


def _run(db: FakeSupabase, phones: list[str]):
    db.rows("message_templates").append({"tenant_id": T1, "name": "diwali", "status": "APPROVED",
                                         "language": "en", "body_text": "hi", "variations": []})
    db.rows("scheduled_broadcasts").append({"id": "sb1", "tenant_id": T1, "status": "pending", "template_name": "diwali",
                                            "leads_json": [{"phone": p, "name": ""} for p in phones], "tag_id": None,
                                            "variable_mapping": [], "opt_in_source": "website"})
    send = AsyncMock(return_value={"messages": [{"id": "w"}]})
    db.max_rows = 1000
    with patch.object(ex, "get_supabase", return_value=db), patch.object(ex, "SenderPicker", _Picker), \
            patch.object(ex, "send_template_message", new=send), patch.object(ex, "meter"), \
            patch.object(ex, "new_lead_score_and_segment", return_value=(10, "C")), \
            patch.object(ex, "_pushback_checkpoint", return_value=False):
        result = asyncio.run(ex.execute_broadcast(dict(db.rows("scheduled_broadcasts")[-1])))
    return result, send


def test_a_resumed_run_sends_none_of_1500_already_recorded_people():
    db, phones = FakeSupabase(), _phones(1500)
    for p in phones:   # the run before the restart (or the day before the daily limit deferred it) sent to all
        db.add("broadcast_recipients", tenant_id=T1, broadcast_id="sb1", phone=p, send_status="sent")
    result, send = _run(db, phones)
    assert send.await_count == 0 and result["sent"] == 0
    assert len(db.rows("broadcast_recipients")) == 1500   # nobody got a second row


def test_every_known_customer_gets_their_lead_id_past_1000():
    db, phones = FakeSupabase(), _phones(1200)
    for i, p in enumerate(phones):
        db.add("leads", id=f"lead-{i}", tenant_id=T1, phone=p, name="", deleted_at=None)
    result, _send = _run(db, phones)
    assert result["sent"] == 1200
    rows = db.rows("broadcast_recipients")
    assert len(rows) == 1200 and all(r.get("lead_id") for r in rows)
    assert {r["lead_id"] for r in rows} == {f"lead-{i}" for i in range(1200)}
