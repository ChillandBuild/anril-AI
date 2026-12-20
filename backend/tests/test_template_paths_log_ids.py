"""Every path that sends a WhatsApp template and logs it in `messages` saves the template's ids, name and the
exact words sent (migration 394: template_id, meta_template_id, template_name, template_text)."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

T = "tenant-1"
TPL = {"id": "tpl-1", "meta_template_id": "meta-9", "name": "my_template"}


class FakeQuery:
    def __init__(self, db, name):
        self.db, self.name, self.op, self.single = db, name, "select", False

    def select(self, *a, **k):
        return self

    def insert(self, row, *a, **k):
        self.op = "insert"
        self.db.inserts.setdefault(self.name, []).append(row)
        self.row = row
        return self

    def update(self, *a, **k):
        self.op = "update"
        return self

    def maybe_single(self):
        self.single = True
        return self

    def __getattr__(self, _name):  # eq, in_, limit, order, is_, upsert ...
        return lambda *a, **k: self

    def execute(self):
        if self.op == "insert":
            row = self.row if isinstance(self.row, dict) else {}
            return SimpleNamespace(data=[{"id": "m1", **row}])
        rows = self.db.rows.get(self.name, [])
        if self.single:
            return SimpleNamespace(data=rows[0] if rows else None)
        return SimpleNamespace(data=list(rows))


class FakeDB:
    def __init__(self, **rows):
        self.rows, self.inserts = rows, {}

    def table(self, name):
        return FakeQuery(self, name)

    def message(self):
        return self.inserts["messages"][0]


def assert_logged(msg, words, name="my_template"):
    assert msg["template_id"] == "tpl-1"
    assert msg["meta_template_id"] == "meta-9"
    assert msg["template_name"] == name
    assert msg["template_text"] == words


@pytest.mark.asyncio
async def test_manual_send_one_logs_the_template():
    from app.services import call_details_share as share
    db = FakeDB(message_templates=[TPL])
    lead = {"id": "L1", "phone": "+919811112222", "last_inbound_at": None, "blocked_at": None}
    with patch.object(share, "_lead", return_value=lead), patch.object(share, "_whatsapp_ready", return_value=True), \
         patch.object(share, "send_approved_template", AsyncMock(return_value=("wamid.1", "Hi Ravi, see you soon"))):
        await share.send_details(db, T, "L1", text=None, template_id="tpl-1", variables=["Ravi"],
                                 now=share.datetime.now())
    assert_logged(db.message(), "Hi Ravi, see you soon")
    assert db.message()["content"] == "Hi Ravi, see you soon"


@pytest.mark.asyncio
async def test_auto_message_send_one_logs_the_template():
    from app.services import auto_messages as svc
    template = {**TPL, "language": "en", "status": "APPROVED", "body_text": "Hello {{1}}, welcome!"}
    db = FakeDB(
        auto_message_sends=[{"id": "s1"}], leads=[{"id": "L1", "name": "Priya"}],
        auto_message_rules=[{"id": "r1", "enabled": True, "template_id": "tpl-1"}], message_templates=[template],
    )
    send = {"id": "s1", "tenant_id": T, "lead_id": "L1", "rule_id": "r1", "phone": "+919811112222", "name": "Priya"}
    components = [{"type": "body", "parameters": [{"type": "text", "text": "Priya"}]}]
    with patch("app.services.automation_guards.instant_template_allowed", return_value=True), \
         patch.object(svc, "build_components", return_value=components), \
         patch("app.services.meta_cloud.send_template_message", AsyncMock(return_value={"messages": [{"id": "w1"}]})):
        assert await svc.send_one(db, send) is True
    msg = db.message()
    assert_logged(msg, "Hello Priya, welcome!")
    assert msg["content"] == "[Auto-message: my_template]"


@pytest.mark.asyncio
async def test_reengagement_followup_template_logs_the_template():
    from app.services import reengagement_service as rs
    db = FakeDB(message_templates=[{**TPL, "body_text": "Hi {{1}}, still interested?"}])
    picker = MagicMock()
    picker.next.return_value = {"meta_phone_number_id": "pn1"}
    lead = {"id": "L1", "name": "Ravi", "phone": "+919811112222"}
    with patch.object(rs, "SenderPicker", return_value=picker), patch.object(rs, "template_status", return_value="APPROVED"), \
         patch.object(rs, "_header_component", return_value=None), \
         patch.object(rs, "send_template_message", AsyncMock(return_value={"messages": [{"id": "w1"}]})):
        rs._NO_SENDER_UNTIL.clear()
        await rs.send_followup_template(db, T, lead, template_name="my_template", template_variables=["name"])
    msg = db.message()
    assert_logged(msg, "Hi Ravi, still interested?")
    assert msg["content"] == "[Template Broadcast: my_template]"


@pytest.mark.asyncio
async def test_shop_cod_ask_confirm_logs_the_real_template_words():
    from app.services import shop_cod
    db = FakeDB(leads=[{"id": "L1", "name": "Asha", "phone": "+919000000001", "last_inbound_at": None}])
    deal = {"id": "d1", "lead_id": "L1", "deal_number": 42, "total_paise": 109900}
    tpl = {**TPL, "name": "anril_cod_confirm", "language": "en", "status": "APPROVED",
           "body_text": "Hi {{1}}, confirm COD order {{2}} for {{3}}?"}
    with patch("app.services.call_details_share._approved_templates", return_value=[tpl]), \
         patch.object(shop_cod, "_lead", return_value={"id": "L1", "name": "Asha", "last_inbound_at": None}), \
         patch("app.services.meta_cloud.send_template_message", AsyncMock(return_value={"messages": [{"id": "w1"}]})):
        assert await shop_cod.ask_confirm(db, T, deal, "+919000000001") == "template"
    msg = db.message()
    number, total = shop_cod._number(deal), shop_cod.deals._rupees(109900)
    assert_logged(msg, f"Hi Asha, confirm COD order {number} for {total}?", name="anril_cod_confirm")
    assert msg["content"].startswith("Confirm your cash on delivery order")


@pytest.mark.asyncio
async def test_immediate_broadcast_send_logs_the_template():
    from app.routes import upload
    db = FakeDB()
    picker = MagicMock()
    picker.next.return_value = {"meta_phone_number_id": "pn1"}
    picker.record_sent = AsyncMock()
    picker.numbers_used_label.return_value = "pn1"
    phone = upload._normalize_phone("919876543210")
    lead = SimpleNamespace(phone="919876543210", name="Ravi", extra_cols=None, opt_in_source="web")
    body = SimpleNamespace(template_name="my_template", variable_mapping=[], tag_id=None, csv_file_url=None,
                           csv_file_path=None, csv_file_name=None)
    tpl_header = {**TPL, "body_text": "Hello {{1}}!", "language": "en"}
    with patch.object(upload, "get_supabase", return_value=db), patch.object(upload, "SenderPicker", return_value=picker), \
         patch.object(upload, "send_template_message", AsyncMock(return_value={"messages": [{"id": "w1"}]})):
        await upload._execute_immediate_send(
            tenant_id=T, broadcast_id="b1", broadcast_timestamp=upload.datetime.now(upload.timezone.utc), body=body,
            eligible=[lead], rejected=[], invalid_leads=[], all_phones=[phone],
            phone_to_lead_id={phone: "L1"}, phone_to_lead_name={phone: "Ravi"},
            tpl_body="Hello {{1}}!", tpl_lang="en", tpl_header=tpl_header, _has_fail_reason=False,
        )
    msg = db.message()
    assert_logged(msg, "Hello Ravi!")
    assert msg["content"] == "[Template: my_template]"


SERVICES = Path(__file__).resolve().parents[1] / "app"
PATHS = [
    "services/call_details_share.py", "services/scheduled_templates.py", "services/orders.py",
    "routes/upload.py", "services/broadcast_executor.py", "services/auto_messages.py",
    "services/booking_messages.py", "services/comeback_offer.py", "services/customer_feedback.py",
    "services/fee_plans.py", "services/intake.py", "services/partner_events.py", "services/meta_lead_forms.py",
    "services/shop_cod.py", "services/reengagement_service.py", "routes/leads.py", "services/courses.py",
    "services/stock_asks.py",
]


@pytest.mark.parametrize("path", PATHS)
def test_every_template_send_path_adds_the_template_fields(path):
    assert "template_fields" in (SERVICES / path).read_text(encoding="utf-8"), path


@pytest.mark.asyncio
async def test_followup_template_fills_named_values_and_keeps_name_and_phone():
    """Journeys (docs/plans/journeys-more-starts.md, D3): a run's details fill the variables named after them."""
    from app.services import reengagement_service as rs
    db = FakeDB(message_templates=[{**TPL, "body_text": "Hi {{1}}, order {{2}} is now due {{3}}. {{4}}"}])
    picker = MagicMock()
    picker.next.return_value = {"meta_phone_number_id": "pn1"}
    lead = {"id": "L1", "name": "Ravi", "phone": "+919811112222"}
    send = AsyncMock(return_value={"messages": [{"id": "w1"}]})
    with patch.object(rs, "SenderPicker", return_value=picker), patch.object(rs, "template_status", return_value="APPROVED"), \
         patch.object(rs, "_header_component", return_value=None), patch.object(rs, "send_template_message", send):
        rs._NO_SENDER_UNTIL.clear()
        await rs.send_followup_template(db, T, lead, template_name="my_template",
                                        template_variables=["name", "order_number", "new_date", "other"],
                                        values={"order_number": "#12", "new_date": "30 Dec", "name": "Not this"})
    body = next(c for c in send.await_args.kwargs["components"] if c["type"] == "body")
    assert [p["text"] for p in body["parameters"]] == ["Ravi", "#12", "30 Dec", ""]
