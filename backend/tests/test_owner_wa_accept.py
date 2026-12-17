"""Part 2, step 6, owner side in WhatsApp: a new order to accept comes as an alert with Accept / Decline buttons;
the tap decides it (shop_accept.decide), only for the owner's own business, and only once."""
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from owner_wa_kit import OTHER, OWNER, SHOP, add, connect, customer, running, send_in, tap, world
from app.owner_wa import alerts
from app.owner_wa.actions.base import Owner
from app.services import alert_events


def request(db, tenant=SHOP, status="waiting") -> dict:
    lead = customer(db, "Priya", tenant=tenant)
    return add(db, "shop_order_requests", id=str(uuid.uuid4()), tenant_id=tenant, lead_id=lead["id"],
               lines=[{"item_id": "geo", "variant_id": None, "qty": 2}], ship={"ship": "pickup"}, total_paise=16000,
               status=status, accept_by=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat())


@pytest.fixture
def customer_side():
    with patch("app.services.shop_chat_menu.pay_options", AsyncMock(return_value=True)) as pay, \
         patch("app.services.shop_chat_menu.to_catalogue", AsyncMock(return_value=True)) as sorry, \
         patch("app.services.shop_accept.get_shop_settings", return_value={"accept_first": True}):
        yield {"pay": pay, "sorry": sorry}


def shop():
    db = world(mode="menus")
    connect(db)
    return db


@pytest.mark.asyncio
async def test_accept_tap_accepts_and_sends_the_customer_the_pay_buttons(customer_side):
    db = shop()
    req = request(db)
    with running(db) as phone:
        await send_in(db, tap(f"ow:go:accept_request:{req['id']}"))
        assert "Accepted" in phone.last["text"]
    assert req["status"] == "accepted" and customer_side["pay"].await_count == 1


@pytest.mark.asyncio
async def test_decline_tap_declines_and_tells_the_customer(customer_side):
    db = shop()
    req = request(db)
    with running(db) as phone:
        await send_in(db, tap(f"ow:go:decline_request:{req['id']}"))
        assert "Declined" in phone.last["text"]
    assert req["status"] == "declined" and customer_side["sorry"].await_count == 1


@pytest.mark.asyncio
async def test_another_businesss_request_is_not_found(customer_side):
    db = shop()
    theirs = request(db, tenant=OTHER)
    with running(db) as phone:
        await send_in(db, tap(f"ow:go:accept_request:{theirs['id']}"))
        assert "too old" in phone.last["text"]
    assert theirs["status"] == "waiting" and not customer_side["pay"].called


@pytest.mark.asyncio
async def test_an_accept_the_customer_never_got_tells_the_owner_to_call(customer_side):
    db = shop()
    req = request(db)
    with patch("app.services.shop_accept.decide", AsyncMock(return_value={"status": "accepted", "told": False})), \
         running(db) as phone:
        await send_in(db, tap(f"ow:go:accept_request:{req['id']}"))
        assert "didn't reach" in phone.last["text"]


@pytest.mark.asyncio
async def test_a_request_already_answered_says_so(customer_side):
    db = shop()
    req = request(db, status="declined")
    with running(db) as phone:
        await send_in(db, tap(f"ow:go:accept_request:{req['id']}"))
        assert "already answered" in phone.last["text"]
    assert req["status"] == "declined"


def test_the_alert_names_its_request_and_carries_accept_and_decline():
    rid = str(uuid.uuid4())
    url = alert_events.request_url(rid)
    assert alerts._subject("order_request", "New order to accept", url) == f"request:{rid}:order_request"
    assert alerts.KINDS["order_request"] == "order" and "order_request" in alerts.URGENT
    row = {"subject": f"request:{rid}:order_request", "title": "New order to accept", "body": "Priya, ₹160",
           "url": url, "alert_type": "order_request"}
    [say] = alerts._says(Owner(world(), SHOP, OWNER), [row])
    assert say.buttons == [(f"ow:go:accept_request:{rid}", "Accept"), (f"ow:go:decline_request:{rid}", "Decline")]
