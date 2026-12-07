"""P2-28: an Instagram customer shows as their @username, else "Instagram customer ·0858"."""
import asyncio

import httpx
import pytest

from app.services import instagram_profile as ip
from tests.fake_supabase import FakeSupabase

T = "tenant-1"


def _meta(monkeypatch, status=200, body=None, token="tok"):
    """Meta's profile endpoint answers with this; records what was asked."""
    asked = []

    async def get(self, url, params=None):
        asked.append((url, params))
        return httpx.Response(status, json=body or {}, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setattr(ip, "get_setting", lambda key, fallback=None, tenant_id=None: token)
    return asked


def _db(monkeypatch, name):
    db = FakeSupabase()
    db.table("leads").insert({"id": "L1", "tenant_id": T, "name": name}).execute()
    monkeypatch.setattr(ip, "get_supabase", lambda: db)
    return db


def _name(db):
    return db.table("leads").select("name").eq("id", "L1").execute().data[0]["name"]


def test_fallback_keeps_the_last_four_digits():
    assert ip.fallback_name("17841400000000858") == "Instagram customer ·0858"


@pytest.mark.parametrize("name,placeholder,lookup", [
    (None, True, True),
    ("Instagram User 178414", True, True),
    ("Instagram customer ·0858", True, False),
    ("@priya.k", False, False),
    ("Priya", False, False),
])
def test_which_names_are_placeholders(name, placeholder, lookup):
    assert ip.is_placeholder(name) is placeholder
    assert ip.needs_lookup(name) is lookup


def test_username_from_meta_replaces_the_placeholder(monkeypatch):
    asked = _meta(monkeypatch, body={"username": "priya.k"})
    db = _db(monkeypatch, "Instagram User 178414")
    asyncio.run(ip.fill_name("L1", "17841400000000858", T))
    assert _name(db) == "@priya.k"
    assert asked[0][1]["fields"] == "username"


def test_meta_refusing_gives_the_fallback(monkeypatch):
    _meta(monkeypatch, status=400, body={"error": {"message": "no permission"}})
    db = _db(monkeypatch, "Instagram User 178414")
    asyncio.run(ip.fill_name("L1", "17841400000000858", T))
    assert _name(db) == "Instagram customer ·0858"


def test_a_name_the_team_typed_is_never_replaced(monkeypatch):
    _meta(monkeypatch, body={"username": "priya.k"})
    db = _db(monkeypatch, "Priya Kumar")
    asyncio.run(ip.fill_name("L1", "17841400000000858", T))
    assert _name(db) == "Priya Kumar"


def test_no_token_means_no_call(monkeypatch):
    asked = _meta(monkeypatch, token=None)
    db = _db(monkeypatch, "Instagram User 178414")
    asyncio.run(ip.fill_name("L1", "17841400000000858", T))
    assert asked == []
    assert _name(db) == "Instagram customer ·0858"
