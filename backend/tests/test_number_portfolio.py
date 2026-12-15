"""Meta's messaging limit belongs to the business portfolio that owns the WABA. Sync saves that portfolio's id per
client, so we can see when two Anril clients share one limit. Meta: GET /{waba}?fields=owner_business_info."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import number_sync
from app.services.meta_cloud import get_waba_owner_business_id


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
            return await get_waba_owner_business_id("waba-1", tenant_id="t1"), get


@pytest.mark.asyncio
async def test_reads_the_portfolio_id_from_owner_business_info():
    owner, get = await _owner(_response(True, {"owner_business_info": {"id": "5069", "name": "Kelir"}, "id": "waba-1"}))
    assert owner == "5069"
    assert get.call_args.args[0].endswith("/waba-1")
    assert get.call_args.kwargs["params"] == {"fields": "owner_business_info"}


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    _response(False, {"error": {"message": "(#200) Permissions error"}}),
    _response(True, {"id": "waba-1"}),
    _response(True, {"owner_business_info": None}),
])
async def test_no_id_when_meta_refuses_or_leaves_it_out(response):
    owner, _ = await _owner(response)
    assert owner is None


@pytest.mark.asyncio
async def test_sync_saves_the_portfolio_id_once():
    saved = MagicMock()
    with patch.object(number_sync, "get_setting", return_value=None), \
         patch.object(number_sync, "get_waba_owner_business_id", AsyncMock(return_value="5069")) as fetch, \
         patch.object(number_sync, "save_setting", saved):
        await number_sync.remember_portfolio_id("t1", "waba-1")
    fetch.assert_awaited_once_with("waba-1", tenant_id="t1")
    saved.assert_called_once_with("meta_business_portfolio_id", "5069", tenant_id="t1")


@pytest.mark.asyncio
async def test_sync_skips_meta_when_the_id_is_already_saved():
    with patch.object(number_sync, "get_setting", return_value="5069"), \
         patch.object(number_sync, "get_waba_owner_business_id", AsyncMock()) as fetch, \
         patch.object(number_sync, "save_setting") as saved:
        await number_sync.remember_portfolio_id("t1", "waba-1")
    fetch.assert_not_awaited()
    saved.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("fetch", [AsyncMock(return_value=None), AsyncMock(side_effect=RuntimeError("meta down"))])
async def test_sync_never_fails_on_the_portfolio_id(fetch):
    with patch.object(number_sync, "get_setting", return_value=None), \
         patch.object(number_sync, "get_waba_owner_business_id", fetch), \
         patch.object(number_sync, "save_setting") as saved:
        await number_sync.remember_portfolio_id("t1", "waba-1")
    saved.assert_not_called()
