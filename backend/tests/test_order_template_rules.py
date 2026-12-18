"""Set up templates, phase 1 (plan board 18 Dec 2026): three order templates ended on a {{5}} blank, which
Meta refuses and our own CreateTemplate validator rejects with a pydantic ValidationError. submit_missing_templates
only caught HTTPException, so Orders > Set up WhatsApp messages stopped at the first template and the rest
never went to Meta. Anril serves every kind of business, so the not-yet-submitted ones greet in plain English."""
from unittest.mock import AsyncMock, patch

import pytest

from app.routes import orders as order_routes
from app.routes.templates import CreateTemplate
from app.services import orders
from app.services.template_rules import body_problems
from tests.shop_fixture import SETTINGS, T1, make_db

# Approved on Meta for a live business (message_templates, checked 18 Dec 2026): its wording must stay
# exactly as approved, so it keeps its greeting until it is re-submitted through the Set up page.
APPROVED_LIVE = {"cod_confirm"}


@pytest.mark.parametrize("key", list(orders.ORDER_TEMPLATES))
def test_every_order_template_passes_metas_rules(key):
    spec = orders.ORDER_TEMPLATES[key]
    assert body_problems(spec["body"]) == []
    assert spec["body"].count("{{") == len(spec["examples"])
    CreateTemplate(name=spec["name"], category="UTILITY", language="en", body_text=spec["body"],
                   body_examples=spec["examples"], footer_text=spec.get("footer"))


@pytest.mark.parametrize("key", [k for k in orders.ORDER_TEMPLATES if k not in APPROVED_LIVE])
def test_order_templates_greet_in_plain_english(key):
    spec = orders.ORDER_TEMPLATES[key]
    words = f"{spec['body']} {spec.get('footer') or ''}".lower()
    assert not {"vanakkam", "nandri", "vaanga"} & set(words.replace("!", " ").replace(",", " ").split())


@pytest.mark.asyncio
async def test_one_template_meta_would_refuse_does_not_stop_the_rest(monkeypatch):
    broken = {**orders.ORDER_TEMPLATES["bill"], "body": "Hi {{1}}, your bill from {{2}} for {{3}} {{4}} is here: {{5}}"}
    monkeypatch.setitem(orders.ORDER_TEMPLATES, "bill", broken)
    made = AsyncMock(return_value={})
    with patch("app.config_dynamic.get_setting", return_value=None), \
         patch("app.services.shop_settings.get_shop_settings", return_value={**SETTINGS, "cod_enabled": False}), \
         patch.object(order_routes, "_sample_header_handle", AsyncMock(return_value="handle")), \
         patch("app.routes.templates.create_template_record", made):
        problems = await order_routes.submit_missing_templates(make_db(), T1)
    assert len(problems) == 1 and problems[0].startswith("anril_order_bill: ")
    assert "end of the template" in problems[0]
    submitted = {call.args[0].name for call in made.await_args_list}
    assert "anril_order_bill" not in submitted and {"anril_order_update", "anril_payment_reminder"} <= submitted
