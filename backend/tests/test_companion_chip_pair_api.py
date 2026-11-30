"""A 503 on /chat with a reply_format still carries the 2 chips every reply shows (chip_pair.py, 30 Nov 2026)."""
import pytest

from app.companion import chip_pair, engine
from tests.test_companion_chat_api import PUB, bearer, env  # noqa: F401

FORMAT = {"buttons": [{"id": "astrologer", "when": "very personal", "handoff": True}]}


@pytest.fixture(autouse=True)
def seeds(monkeypatch):
    async def busy(*a, **kw):
        raise engine.CompanionBusy("all slots taken")
    monkeypatch.setattr(engine, "reply", busy)
    asked_for = []
    monkeypatch.setattr(chip_pair, "_schedule_seed", lambda *a: asked_for.append(a))
    return asked_for


def _chat(env, **extra):  # noqa: F811
    return env.client.post(f"{PUB}/chat", headers=bearer(env.key),
                           json={"companion_id": env.live["id"], "user_id": "48213", "message": "வேலை எப்போ?", **extra})


def test_a_busy_503_carries_2_chips_in_the_customers_script(env, seeds):  # noqa: F811
    r = _chat(env, reply_format=FORMAT)
    assert seeds == []   # no starter-set model call while the server is busy
    body = r.json()
    assert r.status_code == 503 and body["code"] == "busy" and r.headers["Retry-After"] == "5"
    assert len(body["chips"]) == 2 and set(body["chips"]) <= set(chip_pair.FLOOR["ta"])


def test_without_a_reply_format_the_503_is_unchanged(env):  # noqa: F811
    r = _chat(env)
    assert r.status_code == 503 and r.json() == {"error": "The companion is busy right now. Try again in a few "
                                                          "seconds.", "code": "busy"}


def test_error_chips_never_raise_and_fall_back_to_the_floor(monkeypatch):
    async def broken(*a, **kw):
        raise RuntimeError("db down")
    monkeypatch.setattr(engine.store, "get_companion", broken)
    monkeypatch.setattr(engine.store, "find_end_user", broken)
    import asyncio
    chips = asyncio.run(engine.error_chips("t1", "c1", "48213", "When will I marry?"))
    assert chips == chip_pair.FLOOR["en"][:2]
