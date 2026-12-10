"""Anril remembers whether WhatsApp was connected with coexistence (`whatsapp_mode`).

The Channels page reads it to show the right WhatsApp row and the right Reconnect button.
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _upserted(db):
    rows = []
    for call in db.table.return_value.upsert.call_args_list:
        payload = call.args[0]
        rows.extend(payload if isinstance(payload, list) else [payload])
    return {row["key"]: row for row in rows if "key" in row}


class _StubResponse:
    def __init__(self, data: dict):
        self._data = data

    def json(self):
        return self._data


class _StubMetaClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def post(self, url, **_):
        return _StubResponse({"success": True})

    async def get(self, url, **_):
        return _StubResponse({"display_phone_number": "+919999999999", "verified_name": "Bloom"})


async def _complete_whatsapp_only_signup(is_coexistence: str, holds_primary: bool = True):
    from app.routes.app_settings import UnifiedMetaSignupCompleteRequest, complete_unified_meta_signup

    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.maybe_single.return_value.execute.return_value.data = None
    staged = {
        "meta_business_onboarding_token": "business-token",
        "meta_business_onboarding_session_id": "session-1",
        "meta_business_onboarding_expires_at": "2999-01-01T00:00:00+00:00",
        "meta_business_onboarding_waba_id": "waba-1",
        "meta_business_onboarding_phone_number_id": "phone-1",
        "meta_business_onboarding_is_coexistence": is_coexistence,
    }
    register = AsyncMock(return_value={"success": True})
    with patch("app.routes.app_settings.get_supabase", return_value=db), \
         patch("app.routes.app_settings._get_setting_value", side_effect=lambda _db, _t, key: staged.get(key)), \
         patch("app.services.meta_cloud.discover_business_login_assets",
               new=AsyncMock(return_value={"pages": [], "ad_accounts": [], "catalogs": []})), \
         patch("app.services.meta_cloud.verify_waba_phone_number", new=AsyncMock(return_value=True)), \
         patch("app.services.meta_cloud.register_phone_number", new=register), \
         patch("app.services.meta_cloud.request_coexistence_sync", new=AsyncMock()), \
         patch("app.routes.app_settings.httpx.AsyncClient", return_value=_StubMetaClient()), \
         patch("app.routes.app_settings._upsert_onboarded_phone_number", return_value=holds_primary), \
         patch("app.routes.app_settings.record_audit_event"):
        await complete_unified_meta_signup(
            UnifiedMetaSignupCompleteRequest(session_id="session-1", page_id=None, ad_account_id=None),
            ctx={"tenant_id": "tenant-1"},
            user={"user_id": "user-1"},
        )
    return _upserted(db), register


@pytest.mark.asyncio
async def test_unified_signup_saves_whatsapp_mode_coexistence():
    rows, register = await _complete_whatsapp_only_signup("true")
    assert rows["whatsapp_mode"]["value"] == "coexistence"
    register.assert_not_awaited()


@pytest.mark.asyncio
async def test_unified_signup_saves_whatsapp_mode_cloud_api():
    rows, register = await _complete_whatsapp_only_signup("false")
    assert rows["whatsapp_mode"]["value"] == "cloud_api"
    register.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_second_number_that_is_not_primary_leaves_whatsapp_mode_alone():
    """The mode describes the primary number; adding another one must not flip it."""
    rows, _ = await _complete_whatsapp_only_signup("true", holds_primary=False)
    assert "whatsapp_mode" not in rows


def test_whatsapp_disconnect_clears_whatsapp_mode():
    from app.routes.app_settings import _DISCONNECT_PLAN

    assert "whatsapp_mode" in _DISCONNECT_PLAN["whatsapp"]["keys"]
