"""The buttons / banner picture / link of what Anril sends on WhatsApp show in the chat
(meta_cloud._remember_card writes whatsapp_sent_cards, services/sent_cards.attach_cards reads it)."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import meta_cloud
from app.services.sent_cards import attach_cards
from tests.fake_supabase import FakeSupabase


async def _send(fn, *args, ok=True, wamid="wamid.1", **kwargs):
    db = FakeSupabase()
    resp = MagicMock(is_success=ok, status_code=200 if ok else 400, text="err")
    resp.json.return_value = {"messages": [{"id": wamid}]}
    with patch("httpx.AsyncClient") as client, \
         patch.object(meta_cloud, "_creds", return_value=("pid", "tok")), \
         patch.object(meta_cloud, "guard_whatsapp_recipient", new=AsyncMock()), \
         patch("app.db.supabase.get_supabase", return_value=db):
        client.return_value.__aenter__.return_value.post = AsyncMock(return_value=resp)
        try:
            await fn(*args, **kwargs)
        except Exception:
            pass
    return db.tables.get("whatsapp_sent_cards", [])


@pytest.mark.asyncio
async def test_buttons_send_remembers_card_with_banner():
    cards = await _send(meta_cloud.send_interactive_buttons, "+91999", "Welcome!",
                        [{"id": "shop:catalogue", "title": "View catalogue"}, {"id": "shop:orders", "title": "My orders"}],
                        tenant_id="t1", header_image_url="https://cdn/banner.jpg")
    assert [(c["meta_message_id"], c["tenant_id"]) for c in cards] == [("wamid.1", "t1")]
    assert cards[0]["card"] == {"kind": "buttons", "header_image": "https://cdn/banner.jpg",
                                "buttons": ["View catalogue", "My orders"]}


@pytest.mark.asyncio
async def test_cta_card_has_label_not_url():
    cards = await _send(meta_cloud.send_cta_url_message, "+91999", "Here's our shop", "Open shop",
                        "https://shop.example/s/SECRET-TOKEN", tenant_id="t1")
    assert cards[0]["card"] == {"kind": "cta", "cta_label": "Open shop", "footer": None}
    assert "SECRET-TOKEN" not in str(cards)


@pytest.mark.asyncio
async def test_list_card_keeps_row_titles():
    sections = [{"title": "Rooms", "rows": [{"id": "a", "title": "Deluxe"}, {"id": "b", "title": "Suite"}]}]
    cards = await _send(meta_cloud.send_list_message, "+91999", "Pick one", "See rooms", sections, tenant_id="t1")
    assert cards[0]["card"] == {"kind": "list", "header_text": None, "footer": None, "list_button": "See rooms",
                                "rows": ["Deluxe", "Suite"]}


@pytest.mark.asyncio
async def test_failed_send_remembers_nothing():
    assert await _send(meta_cloud.send_interactive_buttons, "+91999", "Hi", [{"id": "x", "title": "X"}],
                       tenant_id="t1", ok=False) == []


@pytest.mark.asyncio
async def test_no_tenant_remembers_nothing():
    assert await _send(meta_cloud.send_interactive_buttons, "+91999", "Hi", [{"id": "x", "title": "X"}]) == []


def test_attach_cards_only_same_tenant_and_outbound():
    db = FakeSupabase()
    db.add("whatsapp_sent_cards", meta_message_id="w1", tenant_id="t1", card={"kind": "buttons", "buttons": ["A"]})
    db.add("whatsapp_sent_cards", meta_message_id="w2", tenant_id="t2", card={"kind": "buttons", "buttons": ["B"]})
    rows = [
        {"id": 1, "direction": "outbound", "meta_message_id": "w1"},
        {"id": 2, "direction": "outbound", "meta_message_id": "w2"},
        {"id": 3, "direction": "inbound", "meta_message_id": "w1"},
        {"id": 4, "direction": "outbound", "meta_message_id": None},
    ]
    out = attach_cards(db, "t1", rows)
    assert out[0]["card"] == {"kind": "buttons", "buttons": ["A"]}
    assert all("card" not in r for r in out[1:])


def test_attach_cards_survives_a_read_failure():
    db = MagicMock()
    db.table.side_effect = RuntimeError("down")
    rows = [{"direction": "outbound", "meta_message_id": "w1"}]
    assert attach_cards(db, "t1", rows) == rows
