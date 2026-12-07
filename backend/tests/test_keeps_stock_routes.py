"""GET/PUT /api/v1/settings/keeps-stock: tenant from the auth context, only true/false accepted."""
import pytest
from fastapi import HTTPException

import app.config_dynamic as config_dynamic
from app.routes import app_settings
from app.services import keeps_stock as ks

CTX = {"tenant_id": "t-1", "role": "owner", "user_id": "u", "permissions": ["settings.manage"]}


class _DB:
    def __init__(self):
        self.upserts = []

    def table(self, _):
        return self

    def upsert(self, row, **k):
        self.upserts.append((row, k))
        return self

    def execute(self):
        return self


@pytest.fixture
def db(monkeypatch):
    d = _DB()
    monkeypatch.setattr(app_settings, "get_supabase", lambda: d)
    return d


def _stored(monkeypatch, value):
    monkeypatch.setattr(config_dynamic, "get_setting", lambda key, fallback=None, tenant_id=None: value if value is not None else fallback)


def test_missing_row_means_off(monkeypatch):
    _stored(monkeypatch, None)
    assert ks.keeps_stock("t-1") is False


def test_only_true_is_on(monkeypatch):
    _stored(monkeypatch, "true")
    assert ks.keeps_stock("t-1") is True
    _stored(monkeypatch, "false")
    assert ks.keeps_stock("t-1") is False


@pytest.mark.asyncio
async def test_get_reads_the_setting(monkeypatch):
    _stored(monkeypatch, "true")
    assert await app_settings.get_keeps_stock_route(CTX) == {"keeps_stock": True}


@pytest.mark.asyncio
async def test_put_saves_for_the_context_tenant(db):
    out = await app_settings.put_keeps_stock_route({"keeps_stock": True, "tenant_id": "evil"}, CTX)
    assert out == {"keeps_stock": True}
    row, kw = db.upserts[0]
    assert row["tenant_id"] == "t-1" and row["key"] == "keeps_stock" and row["value"] == "true"
    assert kw["on_conflict"] == "tenant_id,key"


@pytest.mark.asyncio
async def test_put_false_stores_false(db):
    await app_settings.put_keeps_stock_route({"keeps_stock": False}, CTX)
    assert db.upserts[0][0]["value"] == "false"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{}, {"keeps_stock": "yes"}, {"keeps_stock": 1}, {"keeps_stock": None}])
async def test_put_refuses_anything_but_a_bool(db, bad):
    with pytest.raises(HTTPException) as e:
        await app_settings.put_keeps_stock_route(bad, CTX)
    assert e.value.status_code == 422 and not db.upserts


def _read_fails(monkeypatch):
    def boom(key, fallback=None, tenant_id=None):
        raise config_dynamic.SettingReadError("db down")
    monkeypatch.setattr(config_dynamic, "get_setting_strict", boom)


def test_a_failed_read_is_unknown_not_off(monkeypatch):
    _read_fails(monkeypatch)
    assert ks.keeps_stock_or_unknown("t-1") is None


def test_the_ai_keeps_its_stock_tool_when_the_read_fails(monkeypatch):
    _read_fails(monkeypatch)
    assert ks.stock_features_on("t-1") is True
    monkeypatch.setattr(config_dynamic, "get_setting_strict", lambda key, fallback=None, tenant_id=None: "false")
    assert ks.stock_features_on("t-1") is False


def test_team_me_sends_null_when_the_read_fails(monkeypatch):
    from app.routes import team
    _read_fails(monkeypatch)
    assert team.keeps_stock_or_unknown("t-1") is None
