"""The AI never reads a message that didn't deliver: the customer never saw it (Prem, 2026-12-11).

Every place that hands chat history to an AI drops rows whose delivery_status is "failed".
Rows with no status (older messages, inbound) stay.
"""
from pathlib import Path

from app.services.message_history import drop_undelivered

BACKEND = Path(__file__).resolve().parents[1]

ROWS = [
    {"direction": "inbound", "content": "Hi", "delivery_status": "sent"},
    {"direction": "outbound", "content": "Offer you never got", "delivery_status": "failed"},
    {"direction": "outbound", "content": "Old reply", "delivery_status": None},
    {"direction": "outbound", "content": "Seen reply", "delivery_status": "read"},
]


class _Fake:
    """Any query chain returns itself; execute() gives the rows."""
    def __init__(self, rows):
        self.data = rows

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def execute(self):
        return self


def test_drop_undelivered_keeps_everything_but_failed():
    assert [r["content"] for r in drop_undelivered(ROWS)] == ["Hi", "Old reply", "Seen reply"]
    assert drop_undelivered(None) == []


def test_ai_reply_history_skips_failed():
    from app.services.ai_reply import _recent_thread

    rows = list(reversed(ROWS))  # the query returns newest first
    out = _recent_thread(_Fake(rows), "lead-1", limit=6, tenant_id="t1")
    assert "Offer you never got" not in [r["content"] for r in out]
    assert len(out) == 3


def test_brain_lead_context_skips_failed():
    from app.services.brain.lead_context import _recent_messages

    out = _recent_messages(_Fake(list(reversed(ROWS))), "t1", "lead-1")
    assert [m["text"] for m in out] == ["Hi", "Old reply", "Seen reply"]


AI_READERS = [
    "app/services/ai_reply.py", "app/services/context_builder.py", "app/services/conversation_compactor.py",
    "app/services/brain/lead_context.py", "app/routes/leads.py", "app/services/lost_reasons.py",
    "app/services/visit_booking.py", "app/routes/chat_actions.py",
]


def test_every_ai_history_reader_drops_undelivered():
    missing = [f for f in AI_READERS if "drop_undelivered(" not in (BACKEND / f).read_text(encoding="utf-8")]
    assert missing == []
