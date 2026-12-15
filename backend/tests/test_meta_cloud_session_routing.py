"""A free-text WhatsApp message with no sending number given goes from the business number whose 24-hour window
with that customer is open (Meta refuses free text from any other number, error 131047)."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import meta_cloud


def _ok():
    r = MagicMock()
    r.is_success = True
    r.json.return_value = {"messages": [{"id": "wamid.1"}]}
    return r


async def _send(call, open_number="B"):
    with patch("httpx.AsyncClient") as client, \
         patch.object(meta_cloud, "get_setting", side_effect=lambda k, *a, **kw: {"meta_phone_number_id": "MAIN",
                                                                                  "meta_access_token": "tok"}.get(k)), \
         patch.object(meta_cloud, "guard_whatsapp_recipient", AsyncMock()), \
         patch("app.db.supabase.get_supabase", return_value=MagicMock()), \
         patch("app.services.wa_windows.open_number_for", return_value=open_number) as route:
        post = AsyncMock(return_value=_ok())
        client.return_value.__aenter__.return_value.post = post
        await call()
    return post.call_args.args[0], route


@pytest.mark.asyncio
async def test_text_with_no_number_goes_from_the_open_window_number():
    url, route = await _send(lambda: meta_cloud.send_text_message("+919876543210", "hi", tenant_id="t1"))
    assert "/B/messages" in url
    assert route.call_args.args[1:4] == ("t1", "+919876543210", "MAIN")


@pytest.mark.asyncio
async def test_buttons_and_links_are_routed_too():
    url, _ = await _send(lambda: meta_cloud.send_interactive_buttons(
        "+919876543210", "Confirm?", [{"id": "y", "title": "Yes"}], tenant_id="t1"))
    assert "/B/messages" in url
    url, _ = await _send(lambda: meta_cloud.send_media_message(
        "+919876543210", wa_type="document", media_link="https://x.test/bill.pdf", tenant_id="t1"))
    assert "/B/messages" in url


@pytest.mark.asyncio
async def test_no_open_window_keeps_the_main_number():
    url, _ = await _send(lambda: meta_cloud.send_text_message("+919876543210", "hi", tenant_id="t1"), open_number=None)
    assert "/MAIN/messages" in url


@pytest.mark.asyncio
async def test_a_number_the_caller_chose_is_kept():
    url, route = await _send(lambda: meta_cloud.send_text_message(
        "+919876543210", "hi", tenant_id="t1", phone_number_id="C"))
    assert "/C/messages" in url
    route.assert_not_called()


@pytest.mark.asyncio
async def test_uploaded_media_is_never_moved_to_another_number():
    """A media id was uploaded under one number; sending it from another may not resolve."""
    url, route = await _send(lambda: meta_cloud.send_media_message(
        "+919876543210", wa_type="image", media_id="m1", tenant_id="t1"))
    assert "/MAIN/messages" in url
    route.assert_not_called()


@pytest.mark.asyncio
async def test_a_bill_inside_the_window_is_uploaded_and_sent_from_the_open_window_number():
    """The file is uploaded under the number that sends it, so the media id resolves there."""
    from app.services import orders
    upload, send = AsyncMock(return_value="m1"), AsyncMock(return_value={"messages": [{"id": "wamid.9"}]})
    with patch.object(meta_cloud, "open_window_number", AsyncMock(return_value="B")), \
         patch.object(meta_cloud, "upload_media_to_meta", upload), patch.object(meta_cloud, "send_media_message", send), \
         patch.object(orders, "bill_file", return_value=(b"%PDF", "application/pdf", "bill.pdf")), \
         patch.object(orders, "bill_file_url", return_value="https://x.test/b"):
        out = await orders._send_bill_file(MagicMock(), "t1", {"bill_token": "tk", "bill_type": "gst"},
                                           "+919876543210", "Your bill", "Priya", True)
    assert out[0] == "wamid.9"
    assert upload.call_args.kwargs["phone_number_id"] == "B"
    assert send.call_args.kwargs["phone_number_id"] == "B"


@pytest.mark.asyncio
async def test_a_purchase_order_pdf_goes_from_the_open_window_number():
    from app.services import purchases
    upload, send = AsyncMock(return_value="m1"), AsyncMock(return_value={})
    with patch.object(meta_cloud, "open_window_number", AsyncMock(return_value="B")), \
         patch.object(meta_cloud, "upload_media_to_meta", upload), patch.object(meta_cloud, "send_media_message", send), \
         patch.object(purchases, "po_pdf", return_value=(b"%PDF", "PO-1.pdf")):
        await purchases._send_po_pdf(MagicMock(), "t1", "+919876543210", "po-1")
    assert upload.call_args.kwargs["phone_number_id"] == "B"
    assert send.call_args.kwargs["phone_number_id"] == "B"
