"""Meta's messaging limit belongs to the business portfolio that owns the WABA. Sync saves that portfolio's id per
client (shown on Connect Channels), so we can see when two Anril clients share one limit. Meta: GET /{waba}?fields=owner_business_info."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import number_sync
from app.services.meta_cloud import get_waba_owner_business


def _response(ok, body):
    r = MagicMock()
    r.is_success = ok
    r.json.return_value = body
    return r


async def _owner(response):
    with patch("httpx.AsyncClient") as client:
        get = AsyncMock(return_value=response)
        client.return_value.__aenter__.return_value.get = get
        with patch("app.services.meta_cloud.get_setting", return_value="token"):
            return await get_waba_owner_business("waba-1", tenant_id="t1"), get


@pytest.mark.asyncio
async def test_reads_the_portfolio_from_owner_business_info():
    owner, get = await _owner(_response(True, {"owner_business_info": {"id": "5069", "name": "Kelir"}, "id": "waba-1"}))
    assert owner == {"id": "5069", "name": "Kelir"}
    assert get.call_args.args[0].endswith("/waba-1")
    assert get.call_args.kwargs["params"] == {"fields": "owner_business_info"}


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    _response(False, {"error": {"message": "(#200) Permissions error"}}),
    _response(True, {"id": "waba-1"}),
    _response(True, {"owner_business_info": None}),
    _response(True, {"owner_business_info": {"name": "No id"}}),
])
async def test_no_id_when_meta_refuses_or_leaves_it_out(response):
    owner, _ = await _owner(response)
    assert owner is None


def _settings(saved):
    return patch.object(number_sync, "get_setting", side_effect=lambda key, tenant_id=None: saved.get(key))


def _saved_values(save):
    return {c.args[0]: c.args[1] for c in save.call_args_list}


@pytest.mark.asyncio
async def test_sync_saves_the_portfolio_name_id_and_which_waba_it_was_for():
    fetch = AsyncMock(return_value={"id": "5069", "name": "Kelir"})
    with _settings({}), patch.object(number_sync, "get_waba_owner_business", fetch), \
         patch.object(number_sync, "save_setting") as save:
        await number_sync.remember_portfolio("t1", "waba-1")
    fetch.assert_awaited_once_with("waba-1", tenant_id="t1")
    assert _saved_values(save) == {"meta_business_portfolio_id": "5069", "meta_business_portfolio_name": "Kelir",
                                   "meta_business_portfolio_waba": "waba-1"}
    assert all(c.kwargs == {"tenant_id": "t1"} for c in save.call_args_list)


@pytest.mark.asyncio
async def test_sync_skips_meta_when_this_wabas_portfolio_is_saved():
    saved = {"meta_business_portfolio_id": "5069", "meta_business_portfolio_name": "Kelir",
             "meta_business_portfolio_waba": "waba-1"}
    with _settings(saved), patch.object(number_sync, "get_waba_owner_business", AsyncMock()) as fetch, \
         patch.object(number_sync, "save_setting") as save:
        await number_sync.remember_portfolio("t1", "waba-1")
    fetch.assert_not_awaited()
    save.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [
    {"meta_business_portfolio_id": "5069"},  # saved before names were kept (Astro Tamil - ORG, 2026-12-15)
    {"meta_business_portfolio_id": "5069", "meta_business_portfolio_name": "Kelir",
     "meta_business_portfolio_waba": "old-waba"},  # client reconnected a different WhatsApp account
])
async def test_sync_looks_again_when_the_name_is_missing_or_the_waba_changed(saved):
    fetch = AsyncMock(return_value={"id": "7777", "name": "New Co"})
    with _settings(saved), patch.object(number_sync, "get_waba_owner_business", fetch), \
         patch.object(number_sync, "save_setting") as save:
        await number_sync.remember_portfolio("t1", "waba-1")
    assert _saved_values(save)["meta_business_portfolio_id"] == "7777"
    assert _saved_values(save)["meta_business_portfolio_waba"] == "waba-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("fetch", [AsyncMock(return_value=None), AsyncMock(side_effect=RuntimeError("meta down"))])
async def test_sync_never_fails_on_the_portfolio(fetch):
    with _settings({}), patch.object(number_sync, "get_waba_owner_business", fetch), \
         patch.object(number_sync, "save_setting") as save:
        await number_sync.remember_portfolio("t1", "waba-1")
    save.assert_not_called()


def test_disconnecting_whatsapp_forgets_the_portfolio():
    from app.routes.app_settings import _DISCONNECT_PLAN
    assert set(number_sync.PORTFOLIO_KEYS) <= set(_DISCONNECT_PLAN["whatsapp"]["keys"])
