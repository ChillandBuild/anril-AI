"""Shared pieces for the owner-WhatsApp tests: two businesses, one connected owner, and a fake WhatsApp that
keeps what was sent instead of sending it."""
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from fake_supabase import FakeSupabase

ANRIL, SHOP, OTHER = (str(uuid.UUID(int=i)) for i in (1, 2, 3))       # ANRIL: a business with the feature off
OWNER, STAFF = str(uuid.UUID(int=11)), str(uuid.UUID(int=12))
PNID, PHONE = "shop-primary-pnid", "919000000001"                    # PNID: SHOP's primary number, where its team writes
STANDBY, OTHER_PNID = "shop-standby-pnid", "other-primary-pnid"
NOW = lambda: datetime.now(timezone.utc)  # noqa: E731


def iso(**ago) -> str:
    return (NOW() - timedelta(**ago)).isoformat()


def add(db, table, **row) -> dict:
    """The stored row itself (FakeSupabase.add gives back a copy), so a test can see or change it."""
    db.add(table, **row)
    return db.rows(table)[-1]


def world(features=("owner_whatsapp",), mode="ai") -> FakeSupabase:
    """mode: the Anril admin's Menus / AI choice for both businesses; None leaves it unset."""
    db = FakeSupabase()
    db._stamp = iso                                                  # real times: cards and codes run out
    db.add("tenants", id=ANRIL, name="Anril", status="active", enabled_features=[])
    db.add("tenants", id=SHOP, name="Meena Foods", status="active", enabled_features=list(features))
    db.add("tenants", id=OTHER, name="Other Shop", status="active", enabled_features=list(features))
    db.add("phone_numbers", meta_phone_number_id="anril-pnid", tenant_id=ANRIL, number="+919047370380", role="primary",
           status="active")
    db.add("phone_numbers", meta_phone_number_id=PNID, tenant_id=SHOP, number="+919880880000", role="primary", status="active")
    db.add("phone_numbers", meta_phone_number_id=STANDBY, tenant_id=SHOP, number="+919810880000", role="standby", status="active")
    db.add("phone_numbers", meta_phone_number_id=OTHER_PNID, tenant_id=OTHER, number="+919700000000", role="primary",
           status="active")
    db.add("tenant_users", tenant_id=SHOP, user_id=OWNER, role="owner")
    db.add("tenant_users", tenant_id=SHOP, user_id=STAFF, role="member", role_id=None)
    for tenant in (SHOP, OTHER) if mode else ():
        db.add("app_settings", tenant_id=tenant, key="owner_whatsapp_mode", value=mode)
    return db


def give_role(db, user=STAFF, permissions=("owner_whatsapp.use",), tenant=SHOP, caller_id=None) -> str:
    """A Settings › Roles role with these permissions, given to this person."""
    role_id = str(uuid.uuid4())
    db.add("tenant_roles", id=role_id, tenant_id=tenant, name="Shop staff", slug="shop-staff", permissions=list(permissions),
           is_system_template=False)
    for row in db.rows("tenant_users"):
        if row["tenant_id"] == tenant and row["user_id"] == user:
            row["role_id"] = role_id
    if caller_id:
        db.add("callers", id=caller_id, tenant_id=tenant, user_id=user, name="Staff caller", active=True)
    return role_id


def connect(db, tenant=SHOP, user=OWNER, wa=PHONE, **more) -> dict:
    row = {"tenant_id": tenant, "user_id": user, "wa_id": wa, "status": "active", "awaiting": None,
           "last_inbound_at": iso(), "confirmed_at": iso(), "created_at": iso(),
           "last_number_id": {SHOP: PNID, OTHER: OTHER_PNID}.get(tenant), "customer_mode_at": None, **more}
    return add(db, "owner_wa_links", **row)


def customer(db, name="Lakshmi", tenant=SHOP, **more) -> dict:
    return add(db, "leads", **{"tenant_id": tenant, "name": name, "phone": "+919111111111", "wa_username": None, "wa_user_id": None,
                              "source": "whatsapp", "ai_enabled": True, "last_inbound_at": iso(minutes=5), "blocked_at": None,
                              "opted_out": False, "deleted_at": None, "id": str(uuid.uuid4()), **more})


def item(db, name, price=3000, stock=None, tenant=SHOP, **more) -> dict:
    return add(db, "catalog_items", **{"tenant_id": tenant, "name": name, "price_paise": price, "stock_quantity": stock,
                                      "item_type": "product", "status": "ready", **more})


def text(body, mid=None, wa=PHONE) -> dict:
    return {"id": mid or f"wamid.{uuid.uuid4()}", "from": wa, "type": "text", "text": {"body": body}}


def tap(button_id, mid=None, wa=PHONE) -> dict:
    return {"id": mid or f"wamid.{uuid.uuid4()}", "from": wa, "type": "interactive",
            "interactive": {"type": "button_reply", "button_reply": {"id": button_id, "title": "x"}}}


class Phone:
    """What the owner's phone shows."""
    def __init__(self):
        self.seen: list[dict] = []
        self.fail = False

    def _got(self, kind):
        async def send(to, *args, **kw):
            if self.fail:
                raise RuntimeError("refused")
            row = {"kind": kind, "to": to, "args": args, "text": args[0] if args else "", "buttons": [], "rows": [], **kw}
            if kind == "buttons":
                row["buttons"] = args[1]
            if kind == "list":
                row["rows"] = args[2][0]["rows"]
            self.seen.append(row)
            return {"messages": [{"id": f"wamid.out.{len(self.seen)}"}]}
        return send

    @property
    def last(self) -> dict:
        return self.seen[-1]

    def button(self, title: str) -> str:
        for row in reversed(self.seen):
            for b in row["buttons"] + row["rows"]:
                if b["title"] == title:
                    return b["id"]
        raise AssertionError(f"no button {title!r} on the phone")


def picks(*calls):
    """The AI's answer: [("set_price", {...}), ...]"""
    import json
    return AsyncMock(return_value=("", [{"function": {"name": n, "arguments": json.dumps(a)}} for n, a in calls]))


@contextmanager
def running(db, ai=None):
    from app.owner_wa import actions, links
    phone = Phone()
    actions._parts.clear()
    links.forget_cache()
    ai = ai or AsyncMock(side_effect=AssertionError("the AI was called"))
    chat = AsyncMock(side_effect=AssertionError("the AI wrote an answer"))
    names = ("app.db.supabase", "app.routes.catalog", "app.routes.leads", "app.routes.chat_handovers", "app.routes.lead_notes",
             "app.routes.owner_whatsapp", "app.owner_wa.links", "app.owner_wa.alerts", "app.services.notify")
    patches = [patch(f"{n}.get_supabase", return_value=db) for n in names]
    patches += [patch("app.services.meta_cloud.send_text_message", phone._got("text")),
                patch("app.services.meta_cloud.send_interactive_buttons", phone._got("buttons")),
                patch("app.services.meta_cloud.send_list_message", phone._got("list")),
                patch("app.services.meta_cloud.send_template_message", phone._got("template")),
                patch("app.services.ai_reply._llm_chat_with_tools", ai),
                patch("app.services.ai_reply._llm_chat", chat),
                patch("app.services.audit_log.record_audit_event", MagicMock())]
    for p in patches:
        p.start()
    phone.ai, phone.chat = ai, chat
    try:
        yield phone
    finally:
        for p in reversed(patches):
            p.stop()
        links.forget_cache()


async def send_in(db, msg, number=PNID, tenant=SHOP) -> bool:
    """One message through the same two steps the webhook uses, on this business's number. Returns whether it was ours."""
    from app.owner_wa import inbound
    ours, came = inbound.claim(db, {"metadata": {"phone_number_id": number}}, msg, tenant)
    if came:
        await inbound.handle(db, came)
    return ours
