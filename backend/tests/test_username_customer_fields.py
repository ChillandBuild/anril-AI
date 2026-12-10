"""A WhatsApp customer known only by username (no phone yet) must not show as "—" on Orders, Deals, Notes and
the Calling assignment log: each screen's data carries the username and WhatsApp ID (Prem, 2026-12-11)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import assignment_log, deals, lead_notes
from app.services import orders
from tests.fake_supabase import FakeSupabase

LEAD = {"id": "lead-1", "name": None, "phone": None, "wa_username": "lakshmi", "wa_user_id": "IN.123"}


def test_selects_ask_for_username_and_whatsapp_id():
    for select in (deals.DEAL_SELECT, orders.ORDER_SELECT, lead_notes.NOTE_SELECT):
        assert "wa_username" in select and "wa_user_id" in select


def test_order_row_customer_has_username():
    deal = {"id": "d1", "deal_number": 1, "stage": "new", "lead_id": "lead-1", "total_paise": 0, "leads": LEAD,
            "created_at": "2026-12-11T10:00:00+00:00"}
    customer = orders.order_row(deal)["customer"]
    assert (customer["wa_username"], customer["wa_user_id"]) == ("lakshmi", "IN.123")


def test_deal_summary_lead_has_username():
    row = {"id": "d1", "deal_number": 1, "stage": "new", "source": "whatsapp", "total_paise": 0, "lead_id": "lead-1",
           "created_at": "2026-12-11T10:00:00+00:00", "leads": LEAD}
    lead = deals._summary(row)["lead"]
    assert (lead["wa_username"], lead["wa_user_id"]) == ("lakshmi", "IN.123")


def test_assignment_log_event_has_username():
    db = FakeSupabase()
    db.add("leads", tenant_id="t1", **LEAD)
    out = assignment_log._hydrate(db, "t1", [{"id": "e1", "lead_id": "lead-1", "metadata": {}}])
    assert (out[0]["lead_username"], out[0]["lead_wa_user_id"]) == ("lakshmi", "IN.123")


def test_notes_customer_list_has_username():
    src = (Path(__file__).resolve().parents[1] / "app/routes/lead_notes.py").read_text(encoding="utf-8")
    assert 'select("id, name, phone, wa_username, wa_user_id, score' in src


def test_call_iq_names_fall_back_to_username():
    from app.services import call_iq_reports as ciq
    db = FakeSupabase()
    db.add("leads", tenant_id="t1", id="a", name=None, phone="+919999900391", wa_username="lakshmi")
    db.add("leads", tenant_id="t1", id="b", name="Ravi", phone="+919999900392", wa_username="ravi")
    db.add("leads", tenant_id="t1", id="c", name=None, phone="+919999900393", wa_username=None)
    assert ciq._lead_names(db, "t1", ["a", "b", "c"]) == {"a": "@lakshmi", "b": "Ravi", "c": ""}
    assert [ciq.lead_display_name(ld) for ld in db.rows("leads")] == ["@lakshmi", "Ravi", None]
