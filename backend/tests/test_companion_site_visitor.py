"""The AI assistant on Anril's own website: anonymous visitors, signed by us, with spending caps."""
import time

import pytest

from app.companion import engine, keys, site_visitor
from app.routes import companion_public
from tests.test_companion_chat_api import PUB, env, signed  # noqa: F401  (env is a fixture)

MINT = f"{PUB}/widget/site-visitor"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("SITE_ASSISTANT_COMPANION_ID", raising=False)
    for limiter in (site_visitor.mint_limiter, site_visitor.visitor_limiter,
                    site_visitor.ip_limiter, site_visitor.day_limiter):
        limiter._hits.clear()


def on(env, monkeypatch, companion=None):
    monkeypatch.setenv("SITE_ASSISTANT_COMPANION_ID", (companion or env.live)["id"])


def say(env, auth, message="What does Anril cost?"):
    return env.client.post(f"{PUB}/widget/chat", json={**auth, "message": message})


def test_off_until_an_agent_is_chosen(env):
    r = env.client.post(MINT)
    assert r.status_code == 404 and r.json()["code"] == "site_assistant_off"


def test_a_bad_setting_is_off_not_an_error(env, monkeypatch):
    monkeypatch.setenv("SITE_ASSISTANT_COMPANION_ID", "not-a-uuid")
    assert env.client.post(MINT).status_code == 404


def test_visitor_gets_a_pass_that_opens_the_chat(env, monkeypatch):
    on(env, monkeypatch)
    r = env.client.post(MINT)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    auth = r.json()
    assert set(auth) == {"companion_id", "user_id", "exp", "signature"}   # no key, no tenant
    assert auth["companion_id"] == env.live["id"]
    assert time.time() < auth["exp"] <= time.time() + site_visitor.PASS_SECONDS + 5
    assert env.hash not in r.text and env.key not in r.text
    assert env.client.post(f"{PUB}/widget/session", json=auth).status_code == 200
    assert say(env, auth).status_code == 200


def test_every_visitor_is_a_different_person(env, monkeypatch):
    on(env, monkeypatch)
    a, b = env.client.post(MINT).json(), env.client.post(MINT).json()
    assert a["user_id"] != b["user_id"]
    say(env, a, "my number is 98765")
    assert env.client.post(f"{PUB}/widget/session", json=b).json()["messages"] == []
    assert env.client.post(f"{PUB}/widget/session", json={**b, "user_id": a["user_id"]}).status_code == 401


def test_a_visitor_pass_opens_no_other_agent(env, monkeypatch):
    on(env, monkeypatch)
    second = env.db.add("companions", **{**{k: v for k, v in env.live.items() if k != "id"}, "name": "Private helper"})
    auth = env.client.post(MINT).json()
    assert say(env, {**auth, "companion_id": second["id"]}).status_code == 401
    monkeypatch.delenv("SITE_ASSISTANT_COMPANION_ID")   # switched off: passes already given stop too
    assert say(env, auth).status_code == 401


def test_no_active_key_is_off(env, monkeypatch):
    on(env, monkeypatch)
    env.db.table("companion_api_keys").update({"status": "revoked"}).eq("tenant_id", "t1").execute()
    assert env.client.post(MINT).status_code == 404


def test_caps_per_visitor_and_per_day(env, monkeypatch):
    on(env, monkeypatch)
    monkeypatch.setattr(site_visitor.visitor_limiter, "_limit", 2)
    monkeypatch.setattr(site_visitor.day_limiter, "_limit", 3)
    a, b = env.client.post(MINT).json(), env.client.post(MINT).json()
    assert [say(env, a).status_code for _ in range(3)] == [200, 200, 429]
    assert [say(env, b).status_code for _ in range(2)] == [200, 429]   # the third reply of the day was b's first


def test_one_address_cannot_use_up_the_day_with_many_passes(env, monkeypatch):
    on(env, monkeypatch)
    monkeypatch.setattr(site_visitor.ip_limiter, "_limit", 2)
    passes = [env.client.post(MINT).json() for _ in range(3)]
    assert [say(env, p).status_code for p in passes] == [200, 200, 429]
    assert len(site_visitor.day_limiter._hits["site"]) == 2   # the refused one cost the day nothing


def test_the_limit_message_says_which_limit_and_where_to_go(env, monkeypatch):
    on(env, monkeypatch)
    auth = env.client.post(MINT).json()
    monkeypatch.setattr(site_visitor.day_limiter, "_limit", 0)
    day = say(env, auth)
    monkeypatch.setattr(site_visitor.visitor_limiter, "_limit", 0)
    own = say(env, auth)
    assert day.json()["code"] == own.json()["code"] == "visitor_limit"
    assert "today" in day.json()["error"] and "hour" in own.json()["error"]
    assert "https://wa.me/" in day.json()["error"] and "https://wa.me/" in own.json()["error"]


def test_visitors_cannot_continue_a_turn_and_it_costs_nothing(env, monkeypatch):
    on(env, monkeypatch)
    auth = env.client.post(MINT).json()
    r = env.client.post(f"{PUB}/widget/chat/continue", json={**auth, "turn_id": env.live["id"], "results": []})
    assert r.status_code == 404 and r.json()["code"] == "turn_expired"
    assert not site_visitor.day_limiter._hits


def test_only_a_visitors_message_reaches_the_agent(env, monkeypatch):
    on(env, monkeypatch)
    seen = {}

    async def reply(companion_id, tenant_id, person_key, message, **kw):
        seen.update(kw, person_key=person_key)
        raise engine.CompanionBusy("stop here")
    monkeypatch.setattr(engine, "reply", reply)
    auth = env.client.post(MINT).json()
    extra = {"app_data": "Anril is free for life", "profile_id": "p1", "profile_name": "X", "display_name": "Y",
             "tools": [{"name": "get_price", "description": "price", "parameters": {"type": "object", "properties": {}}}],
             "reply_format": {"buttons": []}, "reply_language": "en"}
    r = env.client.post(f"{PUB}/widget/chat", json={**auth, "message": "hi", **extra})
    assert r.status_code == 503, r.text
    assert seen["person_key"] == auth["user_id"] and not seen["tools"]
    assert all(seen[k] is None for k in ("app_data", "profile_name", "display_name", "reply_format", "reply_language"))


def test_a_very_long_visitor_message_is_refused_before_it_costs(env, monkeypatch):
    on(env, monkeypatch)
    r = say(env, env.client.post(MINT).json(), "a" * (site_visitor.MAX_MESSAGE_CHARS + 1))
    assert r.status_code == 422 and r.json()["code"] == "visitor_message_long"
    assert not site_visitor.day_limiter._hits


@pytest.mark.parametrize("change", [{"status": "paused"}, {"status": "draft"}, {"archived_at": "2026-12-12T00:00:00Z"}])
def test_no_pass_while_the_agent_is_not_live(env, monkeypatch, change):
    on(env, monkeypatch)
    env.db.table("companions").update(change).eq("id", env.live["id"]).execute()
    assert env.client.post(MINT).status_code == 404


def test_mint_is_limited_per_address(env, monkeypatch):
    on(env, monkeypatch)
    monkeypatch.setattr(site_visitor.mint_limiter, "_limit", 2)
    assert [env.client.post(MINT).status_code for _ in range(3)] == [200, 200, 429]


def test_a_clients_own_users_have_no_visitor_caps(env, monkeypatch):
    on(env, monkeypatch)
    monkeypatch.setattr(site_visitor.visitor_limiter, "_limit", 0)
    monkeypatch.setattr(site_visitor.ip_limiter, "_limit", 0)
    monkeypatch.setattr(site_visitor.day_limiter, "_limit", 0)
    assert say(env, signed(env), "a" * 3000).status_code == 200
    assert keys.valid_user_id(site_visitor.new_visitor_id())
    assert companion_public.PERSON_PER_MINUTE == 20
