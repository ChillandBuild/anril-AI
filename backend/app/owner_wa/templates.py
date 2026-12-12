"""The three messages that may go when the owner hasn't written for 24 hours. WhatsApp must approve each one
first, and charges for each one sent. Sending them for approval is a person's decision:
    cd backend && .venv/bin/python -m app.owner_wa.templates submit
"""
import asyncio
import sys

from app.owner_wa import links, send
from app.services import meta_cloud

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


def approved(db, kind: str) -> bool:
    from app.services.fee_plans import template_status
    tenant = send.assistant_tenant(db)
    return bool(tenant) and template_status(db, tenant, SPECS[kind]["name"]) == "APPROVED"


async def nudge(db, wa_id: str, kind: str, business: str, detail: str, link_id: str) -> bool:
    """One paid message with a "Show me" button. Tapping it opens the free 24 hours."""
    tenant = await asyncio.to_thread(send.assistant_tenant, db)
    values = [send.cut(business, 60), send.cut(detail, 120)]
    components = [{"type": "body", "parameters": [{"type": "text", "text": v} for v in values]},
                  {"type": "button", "sub_type": "quick_reply", "index": "0",
                   "parameters": [{"type": "payload", "payload": "ow:show"}]}]
    try:
        resp = await meta_cloud.send_template_message(f"+{wa_id}", SPECS[kind]["name"], LANGUAGE, components,
                                                      phone_number_id=links.assistant_number_id(), tenant_id=tenant)
    except Exception as e:
        send.logger.error("owner_wa: template to the owner failed: %s", type(e).__name__)
        return False
    await asyncio.to_thread(send.log_out, db, link_id, wa_id, "template", ": ".join(values), send._meta_id(resp))
    return True


async def submit() -> None:
    from app.db.supabase import get_supabase
    from app.routes.templates import CreateTemplate, create_template
    db = get_supabase()
    tenant = send.assistant_tenant(db)
    if not tenant:
        sys.exit("Set OWNER_ASSISTANT_PHONE_NUMBER_ID to a number connected in Anril first.")
    for spec in SPECS.values():
        await create_template(CreateTemplate(name=spec["name"], category="UTILITY", language=LANGUAGE, body_text=spec["body"],
                                             body_examples=spec["examples"], buttons=[{"type": "QUICK_REPLY", "text": BUTTON}]),
                              tenant_id=tenant, _ctx={})
        print("sent for approval:", spec["name"])


if __name__ == "__main__":
    if sys.argv[1:] != ["submit"]:
        sys.exit(__doc__)
    asyncio.run(submit())
