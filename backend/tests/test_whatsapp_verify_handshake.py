"""WhatsApp's setup check (GET /webhook/whatsapp): which tokens it accepts, and that a refused
token is never written to the log (a nearly right one would sit there for anyone reading logs)."""
import asyncio
import logging
from types import SimpleNamespace

import pytest

from app.routes import webhook
from tests.fake_supabase import FakeSupabase


@pytest.fixture(autouse=True)
def _tokens(monkeypatch):
    db = FakeSupabase()
    db.rows("app_settings").append(
        {"tenant_id": "t1", "key": "meta_webhook_verify_token", "value": "stored-token"})
    monkeypatch.setattr("app.db.supabase.get_supabase", lambda: db)
    monkeypatch.setattr("app.config.settings.meta_verify_token", "env-token", raising=False)


def _check(token: str | None, mode: str = "subscribe"):
    params = {"hub.mode": mode, "hub.challenge": "42"}
    if token is not None:
        params["hub.verify_token"] = token
    return asyncio.run(webhook.verify_webhook(SimpleNamespace(query_params=params)))


@pytest.mark.parametrize("token", ["stored-token", "env-token"])
def test_a_known_token_gets_the_challenge_back(token):
    res = _check(token)
    assert res.status_code == 200 and res.body == b"42"


@pytest.mark.parametrize("token,mode", [
    (None, "subscribe"),
    ("", "subscribe"),
    ("wrong", "subscribe"),
    ("stored-tokén", "subscribe"),
    ("stored-token", "unsubscribe"),
])
def test_anything_else_is_refused(token, mode):
    assert _check(token, mode).status_code == 403


def test_a_refused_token_is_not_written_to_the_log(caplog):
    with caplog.at_level(logging.DEBUG):
        _check("almost-the-stored-token")
    assert "verification failed" in caplog.text
    assert "almost-the-stored-token" not in caplog.text
