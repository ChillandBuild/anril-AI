"""A pay link always goes as a Pay button, never as a bare link in the text (Prem, 26 Dec):
deal_turn.send_text_with_pay_button is the one step the order, quote and booking messages use."""
from unittest.mock import AsyncMock, patch

import pytest

from app.services import deal_turn

PAY = "https://www.anrilaitech.com/pay/Maqg5wXeBEoLHDQGVmQOsQ"


@pytest.mark.asyncio
async def test_a_message_with_a_pay_link_goes_as_a_pay_button_and_saves_the_words():
    cta = AsyncMock(return_value={"messages": [{"id": "wamid.cta"}]})
    text_send = AsyncMock(return_value="wamid.text")
    with patch("app.services.meta_cloud.send_cta_url_message", cta), \
         patch("app.services.ai_reply.send_whatsapp", text_send):
        sid, saved = await deal_turn.send_text_with_pay_button("+91", f"Order D-0014: ₹1 to pay.\nPay here: {PAY}",
                                                               tenant_id="t-1")
    assert sid == "wamid.cta" and text_send.await_count == 0
    sent = cta.await_args.kwargs
    assert sent["button_url"] == PAY and "http" not in sent["body_text"] and sent["button_text"]
    assert saved == sent["body_text"]


@pytest.mark.asyncio
async def test_a_razorpay_link_is_a_pay_button_too():
    cta = AsyncMock(return_value={"messages": [{"id": "wamid.cta"}]})
    with patch("app.services.meta_cloud.send_cta_url_message", cta):
        sid, _ = await deal_turn.send_text_with_pay_button("+91", "Pay: https://rzp.io/l/abc", tenant_id="t-1")
    assert sid == "wamid.cta" and cta.await_args.kwargs["button_url"] == "https://rzp.io/l/abc"


@pytest.mark.asyncio
async def test_a_message_without_a_pay_link_stays_plain_text():
    cta = AsyncMock()
    text_send = AsyncMock(return_value="wamid.text")
    with patch("app.services.meta_cloud.send_cta_url_message", cta), \
         patch("app.services.ai_reply.send_whatsapp", text_send):
        sid, saved = await deal_turn.send_text_with_pay_button("+91", "Ready! Map: https://maps.app.goo.gl/x",
                                                               tenant_id="t-1")
    assert sid == "wamid.text" and saved == "Ready! Map: https://maps.app.goo.gl/x" and cta.await_count == 0


@pytest.mark.asyncio
async def test_a_refused_button_sends_the_words_with_the_link_and_saves_that():
    text_send = AsyncMock(return_value="wamid.text")
    with patch("app.services.meta_cloud.send_cta_url_message", AsyncMock(side_effect=RuntimeError("no"))), \
         patch("app.services.ai_reply.send_whatsapp", text_send):
        sid, saved = await deal_turn.send_text_with_pay_button("+91", f"Pay here: {PAY}", tenant_id="t-1")
    assert sid == "wamid.text" and saved == f"Pay here: {PAY}"


def test_only_anrils_own_pay_page_gives_a_button_suffix(monkeypatch):
    from app.services import pay_page
    monkeypatch.setenv("FRONTEND_URL", "https://www.anrilaitech.com")
    assert pay_page.pay_suffix(PAY) == "Maqg5wXeBEoLHDQGVmQOsQ"
    assert pay_page.pay_suffix(pay_page.link_pay_url("t-1", "plink_ABC")).startswith("l")
    for other in ("https://rzp.io/l/abc", PAY + "?back=/shop/x/order/y", "https://evil.com/pay/Maqg5wXeBEoLHDQGVmQOsQ",
                  "https://www.anrilaitech.com/pay/", None, ""):
        assert pay_page.pay_suffix(other) is None


def test_set_up_templates_offers_each_pay_now_version_with_its_button():
    from app.services import template_setup
    entries = {e.key: e for e in template_setup._entries()}
    for key, name in (("payment_reminder_pay", "anril_payment_reminder_pay"), ("order_update_pay", "anril_order_update_pay"),
                      ("advance_due_pay", "anril_advance_due_pay"), ("fee_reminder_pay", "fee_reminder_pay")):
        e = entries[key]
        assert e.name == name and "http" not in e.spec["body"] and "{{" not in e.spec["body"][-3:]
        (button,) = [b for b in template_setup._buttons(e) if b.type == "URL"]
        assert button.text == "Pay now" and button.url.endswith("/pay/{{1}}")
        assert len(e.labels) == len(set(template_setup._VAR.findall(e.spec["body"])))


@pytest.mark.asyncio
async def test_a_booking_advance_note_uses_the_pay_now_template_once_approved(monkeypatch):
    from app.services import booking_messages as bm, pay_page
    monkeypatch.setenv("FRONTEND_URL", "https://www.anrilaitech.com")
    approved = [{"name": "anril_advance_due", "body_text": bm.BOOKING_TEMPLATES["advance_due"]["body"]},
                {"name": "anril_advance_due_pay", "body_text": bm.BOOKING_TEMPLATES["advance_due_pay"]["body"]}]
    send = AsyncMock(return_value={"messages": [{"id": "wamid.b"}]})
    with patch("app.services.call_details_share._approved_templates", return_value=approved), \
         patch("app.services.template_header.components", AsyncMock(return_value=[])), \
         patch("app.services.meta_cloud.send_template_message", send):
        sid, text = await bm._send_template(object(), "t-1", "+91", "advance_due",
                                            ["Priya", "₹200", "6 PM", "4 PM", PAY], None)
    assert sid == "wamid.b" and send.await_args.args[1] == "anril_advance_due_pay"
    body, button = send.await_args.kwargs["components"]
    assert len(body["parameters"]) == 4 and button["parameters"][0]["text"] == "Maqg5wXeBEoLHDQGVmQOsQ"
    assert "http" not in text


@pytest.mark.asyncio
async def test_a_fee_reminder_sends_the_part_link_in_a_pay_now_button(monkeypatch):
    from app.services import fee_plans
    monkeypatch.setenv("FRONTEND_URL", "https://www.anrilaitech.com")
    template = {"name": "fee_reminder_pay", "body_text": fee_plans.FEE_PAY_TEMPLATE["body"], "_pay_button": True}
    send = AsyncMock(return_value={"messages": [{"id": "wamid.f"}]})
    with patch("app.services.meta_cloud.send_template_message", send):
        sid, text = await fee_plans._send_one(object(), "t-1", template, "+91",
                                              ["Ravi", "Bright", "₹5,000", "Python", "28 Nov", PAY])
    body, button = send.await_args.kwargs["components"]
    assert sid == "wamid.f" and len(body["parameters"]) == 5 and "http" not in text
    assert button == {"type": "button", "sub_type": "url", "index": "0",
                      "parameters": [{"type": "text", "text": "Maqg5wXeBEoLHDQGVmQOsQ"}]}
