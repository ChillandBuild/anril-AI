"""A WhatsApp ID (BSUID) goes to Meta as `recipient`, a phone as `to`; never both, never mixed up."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app.services import meta_cloud


async def _sent_payload(send, **kwargs) -> dict:
    resp = MagicMock(is_success=True)
    resp.json.return_value = {"messages": [{"id": "wamid.1"}]}
    with patch("httpx.AsyncClient") as client, \
            patch("app.services.meta_cloud._creds", return_value=("pid-1", "tok-1")), \
            patch("app.services.meta_cloud.guard_whatsapp_recipient", new=AsyncMock()):
        post = client.return_value.__aenter__.return_value.post = AsyncMock(return_value=resp)
        await send(tenant_id="tenant-1", **kwargs)
    return post.call_args.kwargs["json"]


@pytest.mark.asyncio
async def test_text_to_a_whatsapp_id_uses_recipient():
    payload = await _sent_payload(meta_cloud.send_text_message, to_number="IN.13491208655302741918", text="hi")
    assert payload["recipient"] == "IN.13491208655302741918" and "to" not in payload


@pytest.mark.asyncio
async def test_text_to_a_phone_uses_to():
    payload = await _sent_payload(meta_cloud.send_text_message, to_number="+919876543210", text="hi")
    assert payload["to"] == "+919876543210" and "recipient" not in payload


@pytest.mark.asyncio
async def test_template_to_a_whatsapp_id_uses_recipient():
    payload = await _sent_payload(meta_cloud.send_template_message, to_number="IN.77",
                                  template_name="hello", lang_code="en")
    assert payload["recipient"] == "IN.77" and "to" not in payload


@pytest.mark.asyncio
async def test_buttons_to_a_whatsapp_id_use_recipient():
    payload = await _sent_payload(meta_cloud.send_interactive_buttons, to_number="IN.77", body_text="Pick",
                                  buttons=[{"id": "a", "title": "A"}])
    assert payload["recipient"] == "IN.77" and "to" not in payload


@pytest.mark.asyncio
async def test_request_contact_info_sends_whatsapps_share_number_button():
    payload = await _sent_payload(meta_cloud.send_request_contact_info, to_number="IN.77",
                                  body_text="Could you share your number?")
    assert payload["recipient"] == "IN.77"
    assert payload["type"] == "interactive"
    assert payload["interactive"] == {
        "type": "request_contact_info",
        "body": {"text": "Could you share your number?"},
        "action": {"name": "request_contact_info"},
    }


def test_every_send_builds_its_address_through_to_fields():
    """No sender may hand-build `"to": to_number` again: that would send a WhatsApp ID as a phone."""
    source = Path(meta_cloud.__file__).read_text(encoding="utf-8")
    assert source.count('"to": to_number') == 1  # the one inside _to_fields


def test_a_whatsapp_id_is_its_own_unique_person_key():
    from app.services.outbound_router import recipient_key
    assert recipient_key("IN.13491208655302741918") == "IN.13491208655302741918"
    assert recipient_key("+919876543210") == "+919876543210"
