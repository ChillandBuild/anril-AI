"""The three changes taken from PR 37's extras (reviewed 2026-12-07): Anril-only settings,
the Facebook/Instagram/Telegram handshakes, and which websites the server trusts."""
import asyncio
import logging
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.routes import app_settings, facebook, instagram, telegram
from app.services import meta_webhook_verify
from tests.fake_supabase import FakeSupabase

TENANT = "87ade391-3047-4624-8784-10ea8c6a47d1"
ANRIL_ONLY = (
    "catalog_ai_max_images_ceiling",
    "ai_media_recommendations_enabled",
    "kb_retrieval_mode",
    "telecmi_recording_base_url",
    "astro_bridge_url",
    "astro_bridge_secret",
    "astro_bridge_api_key",
    "public_base_url",
    "meta_app_id",
)


# ---------- Anril-only settings -------------------------------------------------

def _save(monkeypatch, updates: dict, db: FakeSupabase | None = None) -> tuple[dict, FakeSupabase]:
    db = db or FakeSupabase()
    monkeypatch.setattr(app_settings, "get_supabase", lambda: db)
    result = asyncio.run(app_settings.update_settings(
        app_settings.SettingsUpdate(updates=updates),
        BackgroundTasks(),
        ctx={"tenant_id": TENANT, "role": "owner", "user_id": "u1"},
        user={"user_id": "u1"},
    ))
    return result, db


@pytest.mark.parametrize("key", ANRIL_ONLY)
@pytest.mark.parametrize("value", ["https://attacker.example/x", ""])  # "" deletes the row
def test_client_cannot_write_or_clear_an_anril_only_setting(monkeypatch, key, value):
    with pytest.raises(HTTPException) as err:
        _save(monkeypatch, {key: value})
    assert err.value.status_code == 403
    assert "managed by Anril" in err.value.detail


def test_a_mixed_save_writes_nothing(monkeypatch):
    db = FakeSupabase()
    with pytest.raises(HTTPException) as err:
        _save(monkeypatch, {"scoring_rubric": "x", "astro_bridge_url": "https://a.example"}, db)
    assert err.value.status_code == 403
    assert db.rows("app_settings") == []


def test_an_ordinary_setting_still_saves(monkeypatch):
    result, db = _save(monkeypatch, {"scoring_rubric": "hot if they ask the price"})
    assert result == {"updated": ["scoring_rubric"]}
    assert [r["key"] for r in db.rows("app_settings")] == ["scoring_rubric"]


# ---------- Handshakes ----------------------------------------------------------

def _handshake(module, monkeypatch, sent: str | None, stored: str | None):
    monkeypatch.setattr(module, "get_setting", lambda key, tenant_id=None, fallback=None: stored)
    params = {"hub.mode": "subscribe", "hub.challenge": "42"}
    if sent is not None:
        params["hub.verify_token"] = sent
    fn = module.verify_facebook_webhook if module is facebook else module.verify_instagram_webhook
    return asyncio.run(fn(TENANT, SimpleNamespace(query_params=params)))


@pytest.mark.parametrize("module", [facebook, instagram])
@pytest.mark.parametrize("sent,stored", [(None, None), ("", ""), ("x", None), (None, "secret"), ("wrong", "secret")])
def test_handshake_refuses_empty_or_wrong_tokens(module, monkeypatch, sent, stored):
    assert _handshake(module, monkeypatch, sent, stored).status_code == 403


@pytest.mark.parametrize("module", [facebook, instagram])
def test_handshake_answers_the_right_token(module, monkeypatch):
    res = _handshake(module, monkeypatch, "secret", "secret")
    assert res.status_code == 200 and res.body == b"42"


@pytest.mark.parametrize("module", [facebook, instagram])
def test_handshake_non_ascii_token_is_refused_not_crashed(module, monkeypatch):
    assert _handshake(module, monkeypatch, "sécret", "secret").status_code == 403


@pytest.mark.parametrize("module", [facebook, instagram])
def test_a_refused_token_is_not_written_to_the_log(module, monkeypatch, caplog):
    with caplog.at_level(logging.WARNING):
        _handshake(module, monkeypatch, "almost-the-real-token", "secret")
    assert "almost-the-real-token" not in caplog.text


def test_shared_handshake_non_ascii_token_is_refused_not_crashed(monkeypatch):
    db = FakeSupabase()
    db.table("app_settings").insert({"tenant_id": TENANT, "key": "meta_webhook_verify_token", "value": "secret"}).execute()
    monkeypatch.setattr("app.db.supabase.get_supabase", lambda: db)
    monkeypatch.setattr("app.config.settings.meta_verify_token", "env-secret", raising=False)
    assert meta_webhook_verify.matches_any_tenant_verify_token("sécret") is False
    assert meta_webhook_verify.matches_any_tenant_verify_token("secret") is True
    assert meta_webhook_verify.matches_any_tenant_verify_token("env-secret") is True


@pytest.mark.parametrize("sent", [None, "", "wrong", "sécret"])
def test_telegram_refuses_a_missing_or_wrong_secret(monkeypatch, sent):
    monkeypatch.setattr(telegram, "get_setting", lambda key, tenant_id=None, fallback=None: "secret")
    headers = {} if sent is None else {"X-Telegram-Bot-Api-Secret-Token": sent}
    res = asyncio.run(telegram.telegram_webhook(TENANT, SimpleNamespace(headers=headers), BackgroundTasks()))
    assert res.status_code == 403


# ---------- Trusted websites ----------------------------------------------------

@pytest.mark.parametrize("origin", [
    "https://aira-ai-someoneelse.vercel.app",  # anyone can register this name
    "https://anril-39j86ttvg-premkannan.vercel.app",  # our previews were already refused
])
def test_no_vercel_address_is_trusted(origin):
    res = TestClient(app).get("/health", headers={"Origin": origin})
    assert res.headers.get("access-control-allow-origin") is None
