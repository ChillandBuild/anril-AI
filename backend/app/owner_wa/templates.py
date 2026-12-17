"""The three messages that may go when a team member hasn't written for 24 hours. They go from the business's own
number, so they live in the business's own WhatsApp account: sent for approval when its first phone connects
(submit_for), and billed to the business. Until WhatsApp approves them, alerts wait for the person to write."""
import asyncio
import logging

from app.owner_wa import links, send
from app.services import meta_cloud

logger = logging.getLogger(__name__)

LANGUAGE = "en"
BUTTON = "Show me"
SPECS = {
    "customer": {"name": "owner_customer_waiting", "examples": ["Meena Textiles", "Ravi Kumar"],
                 "body": "Update for {{1}}: a customer is waiting for your reply in Anril.\nCustomer: {{2}}\nTap below to see the message."},
    "order": {"name": "owner_new_order", "examples": ["Meena Textiles", "New order AST-1043: ₹540"],
              "body": "Update for {{1}}: an order in your Anril account needs your attention.\nDetails: {{2}}\nTap below to open it."},
    "update": {"name": "owner_account_update", "examples": ["Meena Textiles", "3 updates are waiting"],
               "body": "Update for {{1}}: there is news in your Anril account.\nDetails: {{2}}\nTap below to see it."},
}


def approved(db, tenant_id: str, kind: str) -> bool:
    from app.services.fee_plans import template_status
    return template_status(db, tenant_id, SPECS[kind]["name"]) == "APPROVED"


async def nudge(db, link: dict, kind: str, business: str, detail: str) -> bool:
    """One paid message with a "Show me" button, from the business's primary number. Tapping it opens the free 24 hours."""
    tenant, wa_id = link["tenant_id"], link["wa_id"]
    number = await asyncio.to_thread(links.primary_number, db, tenant)
    if not number:
        return False
    values = [send.cut(business, 60), send.cut(detail, 120)]
    components = [{"type": "body", "parameters": [{"type": "text", "text": v} for v in values]},
                  {"type": "button", "sub_type": "quick_reply", "index": "0",
                   "parameters": [{"type": "payload", "payload": "ow:show"}]}]
    try:
        resp = await meta_cloud.send_template_message(f"+{wa_id}", SPECS[kind]["name"], LANGUAGE, components,
                                                      phone_number_id=number["id"], tenant_id=tenant)
    except Exception as e:
        send.logger.error("owner_wa: template to the owner failed: %s", type(e).__name__)
        return False
    await asyncio.to_thread(send.log_out, db, link["id"], wa_id, "template", ": ".join(values), send._meta_id(resp))
    return True


async def submit_for(db, tenant_id: str) -> None:
    """Send the three for approval in this business's WhatsApp account, each only if it isn't there already (or was
    rejected). Runs after a phone connects. Never raises: a template that didn't go only means alerts wait for a
    message from the person, and the next phone connected tries again."""
    from app.routes.templates import CreateTemplate, create_template
    from app.services.fee_plans import template_status
    for spec in SPECS.values():
        try:
            if await asyncio.to_thread(template_status, db, tenant_id, spec["name"]) not in (None, "REJECTED"):
                continue
            await create_template(CreateTemplate(name=spec["name"], category="UTILITY", language=LANGUAGE, body_text=spec["body"],
                                                 body_examples=spec["examples"], buttons=[{"type": "QUICK_REPLY", "text": BUTTON}]),
                                  tenant_id=tenant_id, _ctx={})
        except Exception as e:
            logger.warning("owner_wa: template %s not sent for approval for %s: %s", spec["name"], tenant_id,
                           str(getattr(e, "detail", e))[:200])
