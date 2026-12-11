"""P1-12: Settings > Auto-Reply shows a row that isn't connected as "Not connected", its switches
off. Display only: the reply guards never check it (a message can only arrive on a working channel),
so a tenant's real chats can't be silenced by a missing setting. services/automation_guards.py."""
import asyncio
from unittest.mock import patch

from app.services import automation_guards as guards

TENANT = "tenant-1"
ALL_KEYS = {k for keys in guards.CONNECTION_KEYS.values() for k in keys}


def _rows(keys, numbers=False):
    from app.routes.app_settings import get_auto_reply_sources
    with patch.object(guards, "_filled_setting_keys", return_value=set(keys)), \
         patch.object(guards, "_has_whatsapp_number", return_value=numbers):
        out = asyncio.run(get_auto_reply_sources(ctx={"tenant_id": TENANT}))
    return {s["key"]: s["connected"] for s in out["sources"]}


def test_auto_reply_sources_marks_unconnected_channels():
    assert _rows(ALL_KEYS - {"telegram_bot_token"})["telegram"] is False
    assert _rows(ALL_KEYS)["telegram"] is True
    gone = _rows(ALL_KEYS - {"indiamart_ingest_token", "facebook_access_token"})
    assert gone["indiamart"] is False and gone["justdial"] is True
    assert gone["instant_forms"] is False and gone["facebook"] is False


def test_whatsapp_connected_by_its_settings_or_a_number():
    assert _rows(ALL_KEYS - {"meta_access_token"})["whatsapp"] is False
    assert _rows(ALL_KEYS - {"meta_access_token"}, numbers=True)["whatsapp"] is True  # shared business line
    assert _rows({"meta_phone_number_id", "meta_access_token"})["whatsapp"] is True


def test_rows_with_nothing_to_connect_always_count():
    rows = _rows(set())
    assert rows["website"] is True and rows["partner"] is True and rows["meta_ads"] is True


def test_reply_guards_never_check_connection():
    on = patch.object(guards, "get_setting", side_effect=lambda key, fallback=None, tenant_id=None: fallback)
    with on, patch.object(guards, "channel_connections", side_effect=AssertionError("guard read connections")):
        assert guards.ai_replies_allowed(TENANT, "telegram", "indiamart", from_meta_ad=True)
        assert guards.instant_template_allowed(TENANT, "indiamart")
        assert guards.ai_reply_block_reason(TENANT, "telegram", None) is None


def test_failed_read_unlocks_every_switch():
    with patch.object(guards, "_filled_setting_keys", side_effect=RuntimeError("db down")):
        assert all(guards.channel_connections(TENANT).values())
