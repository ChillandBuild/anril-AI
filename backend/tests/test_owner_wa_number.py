"""Anril in WhatsApp on the business's own primary number: who is claimed where, customer mode, and roles."""
import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from owner_wa_kit import (OTHER, OTHER_PNID, OWNER, PHONE, PNID, SHOP, STAFF, STANDBY, add, connect, customer, give_role, iso,
                          item, picks, running, send_in, tap, text, world)
from app.owner_wa import links

OWNER_CTX = {"tenant_id": SHOP, "user_id": OWNER, "role": "owner", "permissions": []}


def staff_ctx(*permissions) -> dict:
    return {"tenant_id": SHOP, "user_id": STAFF, "role": "member", "permissions": list(permissions)}


# ── which number ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_connected_phone_is_anril_on_the_primary_number_and_replies_come_from_it():
    db = world()
    connect(db)
    with running(db) as phone:
        assert await send_in(db, text("help")) is True
    assert phone.last["phone_number_id"] == PNID and phone.last["tenant_id"] == SHOP


@pytest.mark.asyncio
@pytest.mark.parametrize("number,tenant", [(STANDBY, SHOP), (OTHER_PNID, OTHER)])
async def test_the_same_phone_on_a_standby_or_another_business_is_just_a_customer(number, tenant):
    db = world()
    connect(db)
    with running(db) as phone:
        assert await send_in(db, text("help"), number=number, tenant=tenant) is False
    assert phone.seen == []


@pytest.mark.asyncio
async def test_no_primary_number_or_feature_off_means_everyone_is_a_customer():
    db = world()
    connect(db)
    next(r for r in db.rows("phone_numbers") if r["meta_phone_number_id"] == PNID)["status"] = "restricted"
    with running(db):
        assert await send_in(db, text("help")) is False
    db = world(features=())
    connect(db)
    with running(db):
        assert await send_in(db, text("help")) is False


@pytest.mark.asyncio
async def test_a_code_works_only_on_its_own_business_number_and_is_not_used_up_elsewhere():
    from app.routes import owner_whatsapp as route
    db = world()
    with running(db) as phone:
        started = route.start(OWNER_CTX)
        assert started["number"] == "919880880000"                   # the shop's own primary number, not Anril's
        assert await send_in(db, text(started["text"]), number=OTHER_PNID, tenant=OTHER) is True
        assert "didn't work" in phone.last["text"] and phone.last["phone_number_id"] == OTHER_PNID
        assert db.rows("owner_wa_links") == []
        assert await send_in(db, text(started["text"])) is True       # still good on the shop's number
        assert db.rows("owner_wa_links")[0]["tenant_id"] == SHOP


@pytest.mark.asyncio
async def test_settings_says_to_connect_a_number_first():
    from fastapi import HTTPException
    from app.routes import owner_whatsapp as route
    db = world()
    for row in db.rows("phone_numbers"):
        if row["tenant_id"] == SHOP:
            row["role"] = "standby"
    with running(db):
        assert route.status(OWNER_CTX) == {"on": True, "number": None, "mode": "ai", "connected": None, "waiting": None,
                                           "recent": [], "alerts_approved": False}
        with pytest.raises(HTTPException) as e:
            route.start(OWNER_CTX)
    assert e.value.status_code == 409 and "WhatsApp number" in e.value.detail


# ── customer mode ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_customer_mode_passes_messages_to_the_business_until_owner_mode():
    db = world()
    link = connect(db)
    with running(db) as phone:
        assert await send_in(db, text("Customer mode")) is True
        assert "owner mode" in phone.last["text"]
        assert await send_in(db, text("hi, is parotta available?")) is False      # the shop's AI answers this one
        assert link["customer_mode_at"] and link["last_inbound_at"]
        assert await send_in(db, tap("ow:show")) is True                         # an alert's button still works
        assert await send_in(db, text("owner mode")) is True
        assert link["customer_mode_at"] is None
        assert await send_in(db, text("help")) is True


@pytest.mark.asyncio
async def test_customer_mode_ends_by_itself_after_two_quiet_hours():
    db = world()
    connect(db, customer_mode_at=iso(hours=2, minutes=1))
    with running(db):
        assert await send_in(db, text("help")) is True
    db = world()
    connect(db, customer_mode_at=iso(hours=1, minutes=50))
    with running(db):
        assert await send_in(db, text("help")) is False


# ── the free 24 hours belong to a number ──────────────────────────────────────

def test_the_window_is_closed_when_the_primary_number_changed():
    from app.owner_wa import send
    db = world()
    link = connect(db, last_number_id=PNID)
    assert send.window_open(db, link) is True
    for row in db.rows("phone_numbers"):
        if row["tenant_id"] == SHOP:
            row["role"] = "primary" if row["meta_phone_number_id"] == STANDBY else "standby"
    links.forget_cache()
    assert send.window_open(db, link) is False


# ── roles ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_staff_with_the_permission_connect_and_staff_without_it_cannot():
    from fastapi import HTTPException
    from app.dependencies.tenant import _has_permission
    from app.routes import owner_whatsapp as route
    db = world()
    assert not _has_permission(staff_ctx(), "owner_whatsapp.use")
    with running(db) as phone:
        started = route.start(staff_ctx("owner_whatsapp.use"))
        give_role(db, permissions=())                                # the role changed before the code was sent
        await send_in(db, text(started["text"]))
        assert "didn't work" in phone.last["text"] and db.rows("owner_wa_links") == []
        give_role(db)
        started = route.start(staff_ctx("owner_whatsapp.use"))
        await send_in(db, text(started["text"]))
        assert db.rows("owner_wa_links")[0]["user_id"] == STAFF
    with pytest.raises(HTTPException):
        route._allowed(staff_ctx("catalog.manage"))


@pytest.mark.asyncio
async def test_staff_only_get_the_changes_their_role_allows():
    from app.owner_wa.actions import ACTIONS, Owner, offered
    db = world()
    give_role(db, permissions=("owner_whatsapp.use", "conversations.reply"))
    connect(db, user=STAFF)
    item(db, "Parotta", 2000)
    o = Owner(db, SHOP, STAFF)
    with running(db, picks(("set_price", {"item": "parotta", "rupees": 25}))) as phone:
        names = {a.name for a in offered(o)}
        assert "reply_to_customer" in names and "set_price" not in names
        await send_in(db, text("parotta now 25"))
    assert "role" in phone.last["text"] and not db.rows("owner_wa_actions")
    assert next(r for r in db.rows("catalog_items"))["price_paise"] == 2000
    assert all(a.needs for a in ACTIONS.values())


@pytest.mark.asyncio
async def test_a_yes_is_checked_again_after_the_role_changed():
    db = world()
    give_role(db, permissions=("owner_whatsapp.use", "catalog.manage"))
    connect(db, user=STAFF)
    item(db, "Parotta", 2000)
    with running(db, picks(("set_price", {"item": "parotta", "rupees": 25}))) as phone:
        await send_in(db, text("parotta now 25"))
        yes = phone.button("Yes")
        next(r for r in db.rows("tenant_roles"))["permissions"] = ["owner_whatsapp.use"]
        await send_in(db, tap(yes))
    assert next(r for r in db.rows("catalog_items"))["price_paise"] == 2000


@pytest.mark.asyncio
async def test_accepting_an_order_needs_deals_manage():
    db = world()
    give_role(db, permissions=("owner_whatsapp.use", "deals.view"))
    connect(db, user=STAFF)
    req = add(db, "shop_order_requests", id="00000000-0000-0000-0000-0000000000aa", tenant_id=SHOP, status="waiting")
    decide = AsyncMock(return_value={"status": "accepted", "told": True})
    with running(db) as phone, patch("app.services.shop_accept.decide", decide):
        await send_in(db, tap(f"ow:go:accept_request:{req['id']}"))
    decide.assert_not_called()
    assert "role" in phone.last["text"]


@pytest.mark.asyncio
async def test_a_caller_sees_only_their_own_customers():
    from app.owner_wa.actions import Owner, chats
    db = world()
    next(r for r in db.rows("tenant_users") if r["user_id"] == STAFF)["role"] = "caller"
    give_role(db, permissions=("owner_whatsapp.use", "conversations.reply"), caller_id="caller-1")
    mine, theirs = customer(db, "Meena", assigned_to="caller-1"), customer(db, "Ravi", assigned_to="caller-2")
    for lead in (mine, theirs):
        add(db, "chat_handovers", tenant_id=SHOP, lead_id=lead["id"], status="pending", reason="asked", opened_at=iso(),
            assigned_to=lead["assigned_to"])
    o = Owner(db, SHOP, STAFF)
    with running(db):
        said = await chats.who_is_waiting(o, {})
        assert "1 customer is waiting" in said.text
        with pytest.raises(chats.Refused):
            chats.get_lead(o, theirs["id"])


def test_staff_alerts_follow_their_permissions():
    from app.owner_wa import alerts
    db = world()
    give_role(db, permissions=("owner_whatsapp.use", "conversations.view"))
    connect(db, user=STAFF)
    lead = customer(db)
    with running(db):
        assert alerts.enqueue(SHOP, STAFF, "order_new", "New order", "₹540", "/dashboard/deals/orders/x", db=db) is False
        assert alerts.enqueue(SHOP, STAFF, "handover_new", "Needs you", "help", f"/dashboard/conversations?lead={lead['id']}",
                              db=db) is True


@pytest.mark.asyncio
async def test_the_menus_show_staff_only_what_their_role_allows_and_a_made_up_tap_is_refused():
    db = world(mode="menus")
    give_role(db, permissions=("owner_whatsapp.use", "conversations.reply", "deals.view"))
    connect(db, user=STAFF)
    item(db, "Parotta", 2000)
    add(db, "deals", tenant_id=SHOP, deal_number=1, stage="won", total_paise=1, paid_paise=0, delivery_status="working")
    with running(db) as phone:
        await send_in(db, text("menu"))
        areas = [r["title"] for r in phone.last["rows"]]
        assert "Orders" in areas and "Stock & prices" not in areas
        await send_in(db, tap("ow:m:a:orders"))
        assert [r["title"] for r in phone.last["rows"]][:1] == ["Open orders"]
        assert "Mark ready" not in [r["title"] for r in phone.last["rows"]]
        await send_in(db, tap("ow:m:do:orders:1"))                   # Mark ready, never shown to them
        assert "role" in phone.last["text"]
        await send_in(db, tap("ow:m:r:sales_today"))
        assert "Sales today" in phone.last["text"] or "₹" in phone.last["text"]
        await send_in(db, tap("ow:m:r:leads_week"))
        assert phone.last["text"] == "That report is not here."      # needs leads.view


@pytest.mark.asyncio
async def test_confirming_a_phone_sends_no_template_for_approval():
    """Set up templates is the only place templates go to WhatsApp (Prem, 2026-12-20)."""
    from app.routes import owner_whatsapp as route
    db = world()
    made = AsyncMock()
    with running(db), patch("app.routes.templates.create_template", made), \
            patch("app.routes.templates.create_template_record", made):
        started = route.start(OWNER_CTX)
        await send_in(db, text(started["text"]))
        result = await route.confirm(route.ConfirmBody(id=db.rows("owner_wa_links")[0]["id"]), OWNER_CTX)
    assert result["connected"]
    made.assert_not_called()
    from app.owner_wa import templates
    assert not hasattr(templates, "submit_for")


def test_status_says_whether_all_three_alerts_are_approved():
    from app.routes import owner_whatsapp as route
    db = world()
    for name in ("owner_customer_waiting", "owner_new_order"):
        add(db, "message_templates", tenant_id=SHOP, name=name, status="APPROVED", meta_waba_id=None)
    with running(db), patch("app.config_dynamic.get_setting", return_value=None):
        assert route.status(OWNER_CTX)["alerts_approved"] is False
        add(db, "message_templates", tenant_id=SHOP, name="owner_account_update", status="APPROVED", meta_waba_id=None)
        assert route.status(OWNER_CTX)["alerts_approved"] is True
        add(db, "message_templates", tenant_id=OTHER, name="owner_customer_waiting", status="APPROVED", meta_waba_id=None)
        assert route.status(OWNER_CTX)["alerts_approved"] is True


@pytest.mark.asyncio
async def test_a_team_message_keeps_every_business_number_remembered():
    db = world()
    connect(db)
    with running(db):
        assert links.live_number(db, OTHER) == OTHER_PNID
        await send_in(db, text("help"))
        assert ("number", OTHER) in links._cache
