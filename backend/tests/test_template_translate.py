"""POST /templates/translate: English copy of a template. Gemini is always mocked."""
import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.services import template_ai

SOURCE = {
    "header": "வணக்கம்",
    "body": "வணக்கம் {{1}}, உங்கள் ஆர்டர் {{2}} தயார்.",
    "footer": "நன்றி",
    "buttons": [
        {"type": "URL", "text": "பார்க்க", "value": "https://shop.example/orders"},
        {"type": "PHONE_NUMBER", "text": "அழைக்க", "value": "+919876543210"},
        {"type": "QUICK_REPLY", "text": "சரி", "value": ""},
    ],
}


def _reply(body="Hi {{1}}, your order {{2}} is ready.", **over):
    data = {"header": "Hello", "body": body, "footer": "Thanks",
            "buttons": [{"text": "View"}, {"text": "Call"}, {"text": "OK"}]}
    data.update(over)
    return json.dumps(data)


@pytest.mark.asyncio
async def test_translation_keeps_placeholders_and_copies_button_values():
    ask = AsyncMock(return_value=_reply())
    with patch.object(template_ai, "_ask", ask):
        out = await template_ai.translate_template("k", SOURCE, "en")
    assert out["body"] == "Hi {{1}}, your order {{2}} is ready."
    assert out["header"] == "Hello" and out["footer"] == "Thanks"
    assert [b["text"] for b in out["buttons"]] == ["View", "Call", "OK"]
    assert [b["value"] for b in out["buttons"]] == ["https://shop.example/orders", "+919876543210", ""]
    assert [b["type"] for b in out["buttons"]] == ["URL", "PHONE_NUMBER", "QUICK_REPLY"]
    sent = json.dumps(ask.await_args.args[1])
    assert "shop.example" not in sent and "9876543210" not in sent  # values never go to the model


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    "Hi {{1}}, your order is ready.",                  # dropped one
    "Hi {{1}}, order {{2}} and {{3}} ready.",          # added one
    "Hi {{2}}, your order {{1}} is ready.",            # reordered
    "Hi {{1}} {{1}}, your order {{2}} is ready.",      # count changed
])
async def test_wrong_placeholders_are_rejected_with_422(bad):
    with patch.object(template_ai, "_ask", AsyncMock(return_value=_reply(body=bad))):
        with pytest.raises(template_ai.TemplateAiError) as e:
            await template_ai.translate_template("k", SOURCE, "en")
    assert e.value.status == 422
    assert str(e.value) == "Couldn't translate this. Try again."


@pytest.mark.asyncio
async def test_unreadable_reply_is_a_422():
    with patch.object(template_ai, "_ask", AsyncMock(return_value="not json")):
        with pytest.raises(template_ai.TemplateAiError) as e:
            await template_ai.translate_template("k", SOURCE, "en")
    assert e.value.status == 422


@pytest.mark.asyncio
async def test_route_without_key_gives_the_no_key_message():
    from app.routes.templates import TemplateTranslatePayload, translate_template_route

    with patch("app.routes.templates.get_setting", return_value=None):
        with pytest.raises(HTTPException) as e:
            await translate_template_route(TemplateTranslatePayload(body="hi"), tenant_id="t1", _ctx={})
    assert e.value.status_code == 400
    assert e.value.detail["message"] == template_ai.TRANSLATE_NO_KEY_MESSAGE
    assert "Add English version" in e.value.detail["message"]


@pytest.mark.asyncio
async def test_route_turns_a_bad_translation_into_422_and_passes_the_tenants_key():
    from app.routes.templates import TemplateTranslatePayload, translate_template_route

    payload = TemplateTranslatePayload(**SOURCE)
    with patch("app.routes.templates.get_setting", return_value="key-123456789"), \
         patch.object(template_ai, "_ask", AsyncMock(return_value=_reply(body="no tokens"))):
        with pytest.raises(HTTPException) as e:
            await translate_template_route(payload, tenant_id="t1", _ctx={})
    assert e.value.status_code == 422
    assert e.value.detail == "Couldn't translate this. Try again."

    with patch("app.routes.templates.get_setting", return_value="key-123456789"), \
         patch.object(template_ai, "_ask", AsyncMock(return_value=_reply())):
        out = await translate_template_route(payload, tenant_id="t1", _ctx={})
    assert out["body"].startswith("Hi {{1}}")
    assert out["buttons"][0]["value"] == "https://shop.example/orders"


@pytest.mark.asyncio
async def test_button_dict_without_text_keeps_the_original_label_never_none():
    reply = _reply(buttons=[{"text": "View"}, {"nope": 1}, None])
    with patch.object(template_ai, "_ask", AsyncMock(return_value=reply)):
        out = await template_ai.translate_template("k", SOURCE, "en")
    assert [b["text"] for b in out["buttons"]] == ["View", "அழைக்க", "சரி"]
    assert "None" not in [b["text"] for b in out["buttons"]]


@pytest.mark.asyncio
async def test_translate_asks_at_low_temperature():
    ask = AsyncMock(return_value=_reply())
    with patch.object(template_ai, "_ask", ask):
        await template_ai.translate_template("k", SOURCE, "en")
    assert ask.await_args.kwargs["temperature"] == 0.2


def test_translate_payload_length_limits():
    from pydantic import ValidationError
    from app.routes.templates import TemplateTranslatePayload

    TemplateTranslatePayload(body="a" * 1024, header="h" * 60, footer="f" * 60, buttons=[{"text": "b" * 25}])
    for bad in ({"body": "a" * 1025}, {"body": "x", "header": "h" * 61}, {"body": "x", "footer": "f" * 61},
                {"body": "x", "buttons": [{"text": "b" * 26}]}):
        with pytest.raises(ValidationError):
            TemplateTranslatePayload(**bad)


@pytest.mark.asyncio
async def test_failure_is_logged_with_the_check_but_not_the_template_words(caplog):
    import logging
    with caplog.at_level(logging.WARNING), patch.object(template_ai, "_ask", AsyncMock(return_value=_reply(body="no tokens"))):
        with pytest.raises(template_ai.TemplateAiError):
            await template_ai.translate_template("k", SOURCE, "en", tenant_id="t1")
    assert "body placeholders changed" in caplog.text
    assert "வணக்கம்" not in caplog.text and "no tokens" not in caplog.text
