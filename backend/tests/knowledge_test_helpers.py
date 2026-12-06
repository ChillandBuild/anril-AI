"""Shared fixtures for the knowledge tests: an in-memory database and in-memory settings."""
from types import SimpleNamespace

import pytest

from app.services import knowledge_versions as kv
from fake_supabase import FakeSupabase

T = "tenant-1"


@pytest.fixture
def env(monkeypatch):
    store: dict = {}
    monkeypatch.setattr(kv, "get_setting", lambda key, fallback=None, tenant_id=None: store.get((tenant_id, key), fallback))
    monkeypatch.setattr(kv, "save_setting", lambda key, value, tenant_id=None: store.__setitem__((tenant_id, key), value))
    monkeypatch.setattr(kv, "invalidate_cache", lambda key=None: None)
    db = FakeSupabase()

    def set_description(text: str):
        store[(T, "business_description")] = text

    def description() -> str:
        return store.get((T, "business_description"), "")

    return SimpleNamespace(db=db, store=store, set_description=set_description, description=description)


def add_doc(db, **row) -> dict:
    return db.add("knowledge_documents", **{"tenant_id": T, "name": "doc.txt", **row})
