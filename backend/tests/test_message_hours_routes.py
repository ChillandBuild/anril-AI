"""GET/PUT /api/v1/settings/message-hours: tenant from the auth context, server-side validation."""
import json

import pytest
from fastapi import HTTPException

from app.routes import app_settings
from app.services import message_hours as mh

CTX = {"tenant_id": "t-1", "role": "owner", "user_id": "u", "permissions": ["settings.manage"]}


class _DB:
    def __init__(self, stored=None):
        self.stored, self.upserts = stored, []
        self._last = None

    def table(self, _):
        return self

    def select(self, *a, **k):
        return self

    def eq(self, *a, **k):
        return self

    def maybe_single(self):
        return self

    def upsert(self, row, **k):
        self.upserts.append((row, k))
        self._last = "upsert"
        return self

    def execute(self):
        class R:
            pass
        r = R()
        r.data = {"value": self.stored} if self.stored is not None and self._last != "upsert" else None
        return r


@pytest.fixture
def db(monkeypatch):
    d = _DB()
    monkeypatch.setattr(app_settings, "get_supabase", lambda: d)
    return d


@pytest.mark.asyncio
async def test_get_default_when_nothing_saved(db):
    assert await app_settings.get_message_hours_route(CTX) == mh.default_hours()


@pytest.mark.asyncio
async def test_get_returns_saved(db):
    db.stored = json.dumps({"on": False, "days": [0, 1], "start": "08:00", "end": "09:00"})
    out = await app_settings.get_message_hours_route(CTX)
    assert out["on"] is False and out["days"] == [0, 1]


@pytest.mark.asyncio
async def test_put_saves_for_the_context_tenant(db):
    body = {"on": True, "days": [3, 1, 1], "start": "20:00", "end": "02:00", "tenant_id": "evil"}
    out = await app_settings.put_message_hours_route(body, CTX)
    assert out == {"on": True, "days": [1, 3], "start": "20:00", "end": "02:00"}
    row, kw = db.upserts[0]
    assert row["tenant_id"] == "t-1" and row["key"] == "message_hours"
    assert json.loads(row["value"]) == out
    assert kw["on_conflict"] == "tenant_id,key"


@pytest.mark.asyncio
async def test_put_off_may_have_no_days_or_equal_times(db):
    out = await app_settings.put_message_hours_route({"on": False, "days": [], "start": "09:00", "end": "09:00"}, CTX)
    assert out["on"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"on": True, "days": [], "start": "09:00", "end": "21:00"},
    {"on": True, "days": [0], "start": "09:00", "end": "09:00"},
    {"on": True, "days": [0], "start": "24:00", "end": "21:00"},
    {"on": True, "days": [0], "start": "9:00", "end": "21:00"},
    {"on": True, "days": [0], "start": "09:00", "end": "09:60"},
    {"on": True, "days": [7], "start": "09:00", "end": "21:00"},
    {"on": True, "days": ["Mon"], "start": "09:00", "end": "21:00"},
    {"on": "yes", "days": [0], "start": "09:00", "end": "21:00"},
    {"days": [0], "start": "09:00", "end": "21:00"},
])
async def test_put_rejects_bad_input_with_422(db, body):
    with pytest.raises(HTTPException) as exc:
        await app_settings.put_message_hours_route(body, CTX)
    assert exc.value.status_code == 422
    assert db.upserts == []
