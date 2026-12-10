"""Automated sends reach a WhatsApp lead that has no phone, by its WhatsApp ID."""
import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from app.services.automation_guards import lead_blocks_automated_outbound  # noqa: E402
from test_evening_comeback import DAYTIME, OK, T, _ready, _waba  # noqa: E402
from test_reengagement_service import _FakePicker, _make_db, _step  # noqa: E402

WA_ID = "IN.13491208655302741918"


def test_guard_allows_a_lead_with_only_a_whatsapp_id():
    assert lead_blocks_automated_outbound({"phone": None, "wa_user_id": WA_ID}) is None


def test_guard_still_blocks_a_lead_with_neither():
    assert lead_blocks_automated_outbound({"phone": None, "wa_user_id": None}) == "no phone"
    assert lead_blocks_automated_outbound({"phone": "", "wa_user_id": ""}) == "no phone"


def test_guard_other_blocks_still_apply_to_an_id_only_lead():
    assert lead_blocks_automated_outbound({"phone": None, "wa_user_id": WA_ID, "opted_out": True}) == "opted out"


def _lead(phone, wa_user_id):
    from datetime import datetime, timezone
    return {"id": "lead-1", "name": "Asha", "phone": phone, "wa_user_id": wa_user_id,
            "last_inbound_at": datetime.now(timezone.utc).isoformat(), "source": None, "extra_cols": {}}


@pytest.mark.asyncio
@pytest.mark.parametrize("phone,wa_id,expected", [(None, WA_ID, WA_ID), ("919999999999", WA_ID, "919999999999")])
async def test_reengagement_sends_to_the_id_or_the_phone(phone, wa_id, expected):
    from app.services import reengagement_service as svc
    logs = []
    with patch.object(svc, "SenderPicker", _FakePicker), patch.object(svc, "template_status", return_value="APPROVED"), \
         patch.object(svc, "send_whatsapp", new=AsyncMock(return_value="sid-1")) as wa:
        ok = await svc._send_reengagement(_make_db(logs), "t1", _lead(phone, wa_id), _step())
    assert ok is True
    assert wa.await_args.args[0] == expected


@pytest.mark.asyncio
async def test_reengagement_template_goes_to_the_id():
    from app.services import reengagement_service as svc
    logs = []
    with patch.object(svc, "SenderPicker", _FakePicker), patch.object(svc, "template_status", return_value="APPROVED"), \
         patch.object(svc, "send_template_message", new=AsyncMock(return_value={"messages": [{"id": "s"}]})) as tpl:
        ok = await svc._send_reengagement(_make_db(logs), "t1", _lead(None, WA_ID), _step(message_type="template"))
    assert ok is True
    assert tpl.await_args.kwargs["to_number"] == WA_ID


def test_comeback_offer_sends_to_the_id_for_a_phoneless_lead():
    from app.services import comeback_offer as co
    db = _ready()
    db.add("leads", id="l9", tenant_id=T, name="Priya", phone=None, wa_user_id=WA_ID, opt_in_source="whatsapp_chat")
    db.add("deals", tenant_id=T, lead_id="l9", stage="won", won_at=(DAYTIME - timedelta(days=90)).isoformat())
    with _waba(), patch("app.services.meta_cloud.send_template_message", new=AsyncMock(return_value=OK)) as send:
        assert co.send_comeback_offers(db, DAYTIME) == 1
    assert send.call_args_list[0].args[0] == WA_ID
    assert db.rows("comeback_offer_sends")[0]["phone"] == WA_ID


def test_comeback_offer_to_a_lead_with_a_phone_is_unchanged():
    from app.services import comeback_offer as co
    db = _ready()
    db.add("leads", id="l8", tenant_id=T, name="Ravi", phone="+919000000008", wa_user_id=None, opt_in_source="whatsapp_chat")
    db.add("deals", tenant_id=T, lead_id="l8", stage="won", won_at=(DAYTIME - timedelta(days=90)).isoformat())
    with _waba(), patch("app.services.meta_cloud.send_template_message", new=AsyncMock(return_value=OK)) as send:
        assert co.send_comeback_offers(db, DAYTIME) == 1
    assert send.call_args_list[0].args[0] == "+919000000008"
