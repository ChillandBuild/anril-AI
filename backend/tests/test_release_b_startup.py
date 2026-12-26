"""Release B start-up, shut-down and restart, on real stores, real engines and the real HTTP adapters.

Only the network is fake (httpx.MockTransport). Nothing here can reach a provider.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

os.environ["MEM0_TELEMETRY"] = "false"
os.environ.setdefault("MEM0_DIR", tempfile.mkdtemp(prefix="anril-mem0-test-"))
pytest.importorskip("mem0")

from app.companion import release_b_bootstrap as boot
from app.companion import release_b_runtime
from app.companion.agent_config import UNITS_PER_USD
from app.companion.release_b_engines.contract import Exchange, Owner
from app.companion.release_b_engines.secrets import SecretKeyMissing
from app.routes import release_b_config
from tests.test_release_b_gateway import ADMIN, OWNER_A, _policy

KEY = base64.b64encode(b"k" * 32).decode()
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


class Network:
    """Answers like OpenRouter. Writer: one memory per FACT[...] in the new messages."""

    def __init__(self):
        self.requests: list[dict] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if req.url.path.endswith(":embedContent"):
            assert req.url.host == "generativelanguage.googleapis.com"
            assert req.headers["x-goog-api-key"] == "google-direct-test-only-5678"
            assert "authorization" not in req.headers
            assert body["model"] == "models/gemini-embedding-2"
            assert body["outputDimensionality"] == 768
            assert "taskType" not in body
            text = body["content"]["parts"][0]["text"]
            assert text.startswith(("task: search result | query: ", "title: none | text: "))
            self.requests.append({"url": str(req.url), "body": body, "auth": req.headers["x-goog-api-key"]})
            seed = sum(text.encode()) % 97 + 1
            return httpx.Response(200, json={
                "embedding": {"values": [((i * seed) % 13) / 13.0 + 0.01 for i in range(768)]},
                "usageMetadata": {"promptTokenCount": 8}})
        assert req.url.host == "openrouter.ai" and not req.url.path.endswith("/embeddings")
        assert "x-goog-api-key" not in req.headers
        self.requests.append({"url": str(req.url), "body": body, "auth": req.headers.get("authorization", "")})
        prompt = body["messages"][-1]["content"].split("## New Messages")[-1].split("## Observation Date")[0]
        facts = re.findall(r"FACT\[([^\]]+)\]", prompt)
        content = json.dumps({"memory": [{"text": f} for f in facts]})
        return httpx.Response(200, json={
            "model": body["model"], "provider": "OpenAI",
            "choices": [{"message": {"role": "assistant", "content": content},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 12, "cost": 0.0002, "is_byok": False}})


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in ("RENDER", "ANRIL_ENV", "ENVIRONMENT", "ANRIL_MEM0_NATIVE_AGENTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(boot.RUNTIME_FLAG, "1")
    monkeypatch.setenv(boot.DATA_DIR_ENV, str(tmp_path / "rb"))
    monkeypatch.setenv("ANRIL_RELEASE_B_SECRET_KEY", KEY)
    monkeypatch.setenv("ANRIL_RELEASE_B_EMBED_USD_PER_1M", "0.20")
    yield tmp_path
    asyncio.run(boot.stop())
    release_b_config.set_config_store_for_tests(None)


def _has_correct_key(request):
    if request["url"].endswith(":embedContent"):
        return request["auth"] == "google-direct-test-only-5678"
    return request["auth"] == "Bearer sk-or-test-only-1234"


def _start(net: Network):
    transports = {provider: httpx.MockTransport(net.handler) for provider in ("openrouter", "google")}
    return boot.start(False, http_transports=transports)


def _configure(svc, engine="mem0_oss"):
    svc.config_store.put_policy(_policy(daily_limit_usd_pico=2 * UNITS_PER_USD, allow_specialised_writers=True), ADMIN)
    _register_keys(svc)
    svc.config_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides={**PICKS, "engine": engine})


def test_switched_off_by_default_nothing_is_built(tmp_path, monkeypatch):
    monkeypatch.delenv(boot.RUNTIME_FLAG, raising=False)
    monkeypatch.setenv(boot.DATA_DIR_ENV, str(tmp_path / "rb"))
    assert boot.start(True) is None
    assert release_b_runtime.get_runtime() is None and not (tmp_path / "rb").exists()


def test_switched_on_without_a_data_directory_refuses_to_start(env, monkeypatch):
    monkeypatch.delenv(boot.DATA_DIR_ENV)
    with pytest.raises(boot.ReleaseBStartupError):
        _start(Network())
    assert release_b_runtime.get_runtime() is None


def test_switched_on_without_the_key_encryption_secret_refuses_to_start(env, monkeypatch):
    monkeypatch.delenv("ANRIL_RELEASE_B_SECRET_KEY")
    with pytest.raises(SecretKeyMissing):
        _start(Network())
    assert release_b_runtime.get_runtime() is None


def test_production_refuses_a_temporary_directory(env, monkeypatch):
    monkeypatch.setenv("ANRIL_ENV", "production")
    monkeypatch.setenv(boot.DATA_DIR_ENV, str(Path(tempfile.gettempdir()) / "anril-rb-prod-test"))
    with pytest.raises(boot.ReleaseBStartupError):
        _start(Network())


def test_an_agent_on_both_the_legacy_mem0_host_and_release_b_refuses_to_start(env, monkeypatch):
    svc = _start(Network())
    _configure(svc)
    asyncio.run(boot.stop())
    monkeypatch.setenv("ANRIL_MEM0_NATIVE_AGENTS", json.dumps({"tenant-a": ["agent-1"]}))
    with pytest.raises(boot.ReleaseBStartupError):
        _start(Network())


@pytest.mark.parametrize("engine", ["mem0_oss"])
def test_memory_saved_before_a_restart_is_recalled_after_it(env, engine):
    net = Network()
    svc = _start(net)
    assert release_b_runtime.get_runtime() is svc.runtime
    assert release_b_config.get_config_store() is svc.config_store   # the screens edit what the runtime reads
    _configure(svc, engine)
    assert svc.ledger.get_budget("tenant-a")["daily_limit_pico"] == 2 * UNITS_PER_USD

    owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    ex = Exchange("msg-1", "FACT[Prefers filter coffee without sugar]", "Noted.", NOW, "Asia/Kolkata", "2026-12-23")
    assert svc.service.record(eff, owner, ex, flush_now=True) == "queued"
    result = svc.service.run_once("w-test")
    assert result.status == "stored", result
    writer_calls = [r for r in net.requests if ":embedContent" not in r["url"]]
    sent_models = {r["body"]["model"] for r in writer_calls}
    expected = {eff.writer_model_id}
    assert sent_models == expected      # exactly the selected writers ran, and nothing else
    assert all(_has_correct_key(r) for r in net.requests)
    spent = svc.ledger.summary("tenant-a")
    raw = _stored_secret_bytes(svc, env)
    asyncio.run(boot.stop())
    assert release_b_runtime.get_runtime() is None

    # The saved key is on disk only as ciphertext.
    assert b"sk-or-test-only-1234" not in raw

    net2 = Network()
    svc2 = _start(net2)
    assert svc2.ledger.summary("tenant-a") == spent                       # spend survives the restart
    assert svc2.ledger.get_budget("tenant-a")["daily_limit_pico"] == 2 * UNITS_PER_USD
    eff2 = svc2.config_store.resolve_effective("tenant-a", "agent-1")
    got = svc2.service.retrieve(eff2, owner, "How do I take my coffee?", now=NOW, turn_key="t-after")
    assert "filter coffee" in got.context_text
    assert net2.requests and all(_has_correct_key(r) for r in net2.requests)  # key decrypted


def test_a_release_b_agent_never_replies_through_legacy_while_release_b_is_off(env):
    svc = _start(Network())
    _configure(svc)
    companion = {"id": "agent-1", "tenant_id": "tenant-a"}
    asyncio.run(boot.stop())
    release_b_config.set_config_store_for_tests(svc.config_store)   # settings still saved; runtime off
    with pytest.raises(release_b_runtime.ReleaseBUnavailableError):
        release_b_runtime.get_active_effective("tenant-a", companion)
    assert release_b_runtime.owns_agent("tenant-a", companion)      # legacy save and sweep skip it too


# --- forgetting, relearning and retention, on the running services ------------------------------------

def _save(svc, engine, eid, fact, user="user-1", agent="agent-1", *, said=NOW):
    owner = Owner("tenant-a", agent, user, "conv-1")
    eff = svc.config_store.resolve_effective("tenant-a", agent)
    ex = Exchange(eid, f"FACT[{fact}]", "Noted.", said, "Asia/Kolkata", said.date().isoformat())
    assert svc.service.record(eff, owner, ex, flush_now=True) == "queued"
    assert svc.service.run_once("w").status in ("stored", "nothing_to_store")
    return owner


@pytest.mark.parametrize("engine", ["mem0_oss"])
def test_a_forgotten_memory_stays_forgotten_when_it_is_said_again(env, engine):
    svc = _start(Network())
    _configure(svc, engine)
    owner = _save(svc, engine, "m1", "Allergic to peanuts")
    records = svc.engines[engine].list_records(owner)
    assert [r.text for r in records] and "peanut" in records[0].text.lower()
    assert svc.service.forget_one(engine, owner, "no-such-id") is False
    assert svc.service.forget_one(engine, owner, records[0].record_id) is True
    assert svc.engines[engine].list_records(owner) == []
    _save(svc, engine, "m2", "Allergic to peanuts", said=datetime.now(timezone.utc) + timedelta(seconds=1))
    assert svc.engines[engine].list_records(owner) == []


def test_forget_me_erases_every_agent_and_every_engine(env):
    svc = _start(Network())
    _configure(svc, "mem0_oss")
    svc.config_store.create_agent_config("tenant-a", "agent-2", OWNER_A, overrides={**PICKS, "engine": "mem0_oss"})
    a1 = _save(svc, "mem0_oss", "f1", "Works night shifts")
    a2 = _save(svc, "mem0_oss", "f2", "Works night shifts", agent="agent-2")
    assert svc.engines["mem0_oss"].list_records(a1) and svc.engines["mem0_oss"].list_records(a2)
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    queued = Exchange("f3", "FACT[Has two cats]", "Okay.", NOW, "Asia/Kolkata", "2026-12-23")
    assert svc.service.record(eff, a1, queued) == "queued"            # waiting in the batch, not yet saved
    svc.service.erase_person("tenant-a", "user-1")
    assert svc.engines["mem0_oss"].list_records(a1) == [] and svc.engines["mem0_oss"].list_records(a2) == []
    assert svc.jobs.pending_count(a1) == 0
    assert svc.service.run_once("w").status == "idle"


def test_forget_me_says_try_again_when_release_b_is_down(env):
    from app.companion import engine as companion_engine
    svc = _start(Network())
    _configure(svc)
    asyncio.run(boot.stop())
    release_b_config.set_config_store_for_tests(svc.config_store)
    with pytest.raises(companion_engine.ReleaseBNotAvailable):
        asyncio.run(companion_engine._forget_release_b("tenant-a", "user-1"))


@pytest.mark.parametrize("engine", ["mem0_oss"])
def test_retention_deletes_memories_older_than_the_limit_with_no_model_call(env, engine):
    from datetime import timedelta
    from app.companion.release_b_engines.retention import run_retention
    net = Network()
    svc = _start(net)
    svc.config_store.put_policy(_policy(daily_limit_usd_pico=2 * UNITS_PER_USD, allow_specialised_writers=True,
                                        max_retention_memory_days=30), ADMIN)
    _configure_without_policy(svc, engine)
    owner = _save(svc, engine, "r1", "Takes the 8am train")
    sent = len(net.requests)
    soon = run_retention(svc, now=datetime.now(timezone.utc) + timedelta(days=29))
    assert soon.memories_removed == 0 and svc.engines[engine].list_records(owner)
    late = run_retention(svc, now=datetime.now(timezone.utc) + timedelta(days=31))
    assert late.memories_removed >= 1 and svc.engines[engine].list_records(owner) == []
    assert len(net.requests) == sent       # retention never calls a model or an embedding


def _register_keys(svc):
    for route in ("openrouter", "openrouter_standard"):
        svc.vault.store_credential(tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
                                   route_id=route, plaintext_key="sk-or-test-only-1234", actor=ADMIN)
    svc.vault.store_credential(tenant_id="tenant-a", owner_type="anril_managed", provider="google",
                               route_id="direct_google", plaintext_key="google-direct-test-only-5678", actor=ADMIN)


def _configure_without_policy(svc, engine):
    _register_keys(svc)
    svc.config_store.create_agent_config("tenant-a", "agent-1", OWNER_A,
                                         overrides={**PICKS, "engine": engine})


def test_an_unpriced_writer_is_refused_before_sending_and_the_exchange_waits(env):
    net = Network()
    svc = _start(net)
    _configure(svc, "mem0_oss")
    cfg = svc.config_store.get_agent_config_internal("tenant-a", "agent-1")
    svc.config_store.update_agent_config(
        "tenant-a", "agent-1", {"writer_model_id": "anthropic/claude-haiku-5.5"},
        ADMIN, expected_version=cfg.config_version)
    owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    ex = Exchange("p1", "FACT[Prefers tea]", "Noted.", NOW, "Asia/Kolkata", "2026-12-23")
    assert svc.service.record(eff, owner, ex, flush_now=True) == "queued"
    result = svc.service.run_once("w")
    assert (result.status, result.code) == ("blocked", "pricing_unavailable")
    assert not any(r["body"].get("model") == "anthropic/claude-haiku-5.5" for r in net.requests)
    assert svc.jobs.pending_count(owner) == 1         # kept for a retry, not lost and not paid for


@pytest.mark.parametrize("engine", ["mem0_oss"])
def test_a_save_stopped_by_the_spending_limit_goes_through_once_the_limit_is_raised(env, engine):
    net = Network()
    svc = _start(net)
    _configure(svc, engine)
    svc.config_store.put_policy(_policy(daily_limit_usd_pico=1000, allow_specialised_writers=True), ADMIN)
    owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    assert svc.service.record(eff, owner, Exchange("b1", "FACT[Plays the veena]", "Nice.", NOW, "Asia/Kolkata",
                                                   "2026-12-23"), flush_now=True) == "queued"
    assert svc.service.run_once("w").status == "blocked"
    assert net.requests == []                                     # stopped before anything was sent
    svc.config_store.put_policy(_policy(daily_limit_usd_pico=2 * UNITS_PER_USD, allow_specialised_writers=True),
                                ADMIN)
    svc.jobs._conn.execute("UPDATE rb_jobs SET not_before = 0")
    result = svc.service.run_once("w")
    assert result.status == "stored", (result.code, [(c.get("outcome"), c.get("key")) for c in result.calls])
    assert any("veena" in r.text.lower() for r in svc.engines[engine].list_records(owner))


@pytest.mark.parametrize("engine", ["mem0_oss"])
def test_after_forget_me_new_things_are_remembered_again(env, engine):
    """Forget-me erases what was said before it; it must not switch memory off for good."""
    svc = _start(Network())
    _configure(svc, engine)
    owner = _save(svc, engine, "old-1", "Lives in Madurai")
    svc.service.erase_person("tenant-a", "user-1")
    assert svc.engines[engine].list_records(owner) == []
    later = datetime.now(timezone.utc) + timedelta(minutes=1)        # said after the forget
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    ex = Exchange("new-1", "FACT[Moved to Chennai]", "Noted.", later, "Asia/Kolkata", later.date().isoformat())
    assert svc.service.record(eff, owner, ex, flush_now=True) == "queued"
    assert svc.service.run_once("w").status == "stored"
    assert [r.text for r in svc.engines[engine].list_records(owner) if "Chennai" in r.text]   # kept, not purged
    got = svc.service.retrieve(eff, owner, "Where do I live now?", now=later, turn_key="t-new")
    assert "Chennai" in got.context_text and "Madurai" not in got.context_text


def test_a_release_b_start_up_problem_leaves_the_rest_of_the_backend_running(env, monkeypatch, caplog):
    monkeypatch.delenv("ANRIL_RELEASE_B_SECRET_KEY")              # switched on but misconfigured
    assert boot.start_or_stay_off(False) is None                  # no exception reaches the lifespan
    assert release_b_runtime.get_runtime() is None and boot.services() is None
    assert any("NOT started" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("engine", ["mem0_oss"])
def test_forget_me_while_a_save_is_running_leaves_no_text_and_no_memory(env, engine):
    svc = _start(Network())
    _configure(svc, engine)
    owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    said = datetime.now(timezone.utc) - timedelta(minutes=1)                 # said before the forget
    ex = Exchange("mid-1", "FACT[Keeps a diary]", "Okay.", said, "Asia/Kolkata", said.date().isoformat())
    assert svc.service.record(eff, owner, ex, flush_now=True) == "queued"
    engine_obj = svc.engines[engine]
    real_save = engine_obj.save_exchanges

    def save_then_forget(*a, **kw):                    # the person says "forget me" while the writer runs
        out = real_save(*a, **kw)
        svc.service.erase_person("tenant-a", "user-1")
        return out
    engine_obj.save_exchanges = save_then_forget
    svc.service.run_once("w")
    assert engine_obj.list_records(owner) == []                               # purged, not kept
    rows = svc.jobs._conn.execute("SELECT COUNT(*) FROM rb_jobs WHERE user_id='user-1'").fetchone()[0]
    assert rows == 0                                                          # no chat text left behind


def test_deleting_a_character_or_a_client_removes_its_release_b_data(env):
    svc = _start(Network())
    _configure(svc, "mem0_oss")
    svc.config_store.create_agent_config("tenant-a", "agent-2", OWNER_A, overrides={**PICKS, "engine": "mem0_oss"})
    a1 = _save(svc, "mem0_oss", "d1", "Works night shifts")
    a2 = _save(svc, "mem0_oss", "d2", "Has two cats", agent="agent-2")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    svc.service.record(eff, a1, Exchange("d3", "FACT[Likes tea]", "Ok.", NOW, "Asia/Kolkata", "2026-12-23"))

    svc.service.erase_agent("tenant-a", "agent-1")                      # one character deleted
    assert svc.engines["mem0_oss"].list_records(a1) == []
    assert svc.jobs._conn.execute("SELECT COUNT(*) FROM rb_jobs WHERE agent_id='agent-1'").fetchone()[0] == 0
    assert svc.engines["mem0_oss"].list_records(a2)                        # the other character is untouched

    keys_before = _stored_secret_bytes(svc, env)
    boot.erase_tenant(svc, "tenant-a")                                  # the whole client deleted
    assert svc.engines["mem0_oss"].list_records(a2) == []
    assert all(r.status == "revoked" for r in svc.config_store.list_credential_refs_internal("tenant-a"))
    assert svc.vault._secret_backend.get(
        svc.config_store.list_credential_refs_internal("tenant-a")[0].secret_ref) is None
    assert keys_before                                                   # (it did hold ciphertext before)
    assert svc.jobs._conn.execute("SELECT COUNT(*) FROM rb_jobs WHERE tenant_id='tenant-a'").fetchone()[0] == 0


def test_deleting_a_release_b_character_is_refused_while_release_b_is_down(env, monkeypatch):
    import asyncio as aio
    from fastapi import HTTPException
    from app.routes import companions
    svc = _start(Network())
    _configure(svc, "mem0_oss")
    store = svc.config_store
    asyncio.run(boot.stop())
    release_b_config.install_config_store(store)                       # settings still on disk, runtime off
    with pytest.raises(HTTPException) as refused:
        aio.run(companions._erase_release_b_agent("tenant-a", "agent-1"))
    assert refused.value.status_code == 503
    aio.run(companions._erase_release_b_agent("tenant-a", "legacy-agent"))  # a legacy character: no-op


def test_save_now_for_one_person_never_runs_another_clients_work(env):
    import asyncio as aio
    from app.companion.release_b_memory_ops import AgentMemory
    svc = _start(Network())
    _configure(svc, "mem0_oss")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    other = Owner("tenant-a", "agent-1", "user-2", "c2")
    svc.service.record(eff, other, Exchange("o1", "FACT[Owns a bakery]", "Ok.", NOW, "Asia/Kolkata", "2026-12-23"),
                       flush_now=True)                                    # someone else's work, due now
    mine = AgentMemory(svc, "mem0_oss", "tenant-a", "agent-1")
    assert aio.run(mine.save_now("user-1")) == "idle"                     # nothing of mine queued
    assert svc.jobs.pending_count(other) == 1                             # theirs untouched
    assert aio.run(mine.save_now("user-2")) == "stored"


@pytest.mark.parametrize("engine", ["mem0_oss"])
def test_forget_me_wins_even_when_the_engine_stores_then_fails(env, engine):
    svc = _start(Network())
    _configure(svc, engine)
    owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    said = datetime.now(timezone.utc) - timedelta(minutes=1)
    ex = Exchange("raise-1", "FACT[Takes the 8 am bus]", "Okay.", said, "Asia/Kolkata", said.date().isoformat())
    svc.service.record(eff, owner, ex, flush_now=True)
    engine_obj = svc.engines[engine]
    real_save = engine_obj.save_exchanges

    def store_forget_then_raise(*a, **kw):
        real_save(*a, **kw)                              # stored...
        svc.service.erase_person("tenant-a", "user-1")   # ...the person says forget me...
        raise RuntimeError("engine failed after storing")  # ...and the engine raises
    engine_obj.save_exchanges = store_forget_then_raise
    assert svc.service.run_once("w").status == "failed"
    engine_obj.save_exchanges = real_save
    assert engine_obj.list_records(owner) == []
    got = svc.service.retrieve(eff, owner, "When is my bus?", now=datetime.now(timezone.utc), turn_key="t-r")
    assert "bus" not in got.context_text


def test_a_character_deleted_while_its_save_runs_keeps_nothing(env):
    svc = _start(Network())
    _configure(svc, "mem0_oss")
    owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    svc.service.record(eff, owner, Exchange("del-1", "FACT[Collects stamps]", "Ok.", NOW, "Asia/Kolkata",
                                            "2026-12-23"), flush_now=True)
    engine_obj = svc.engines["mem0_oss"]
    real_save = engine_obj.save_exchanges

    def save_then_delete(*a, **kw):
        out = real_save(*a, **kw)
        svc.service.erase_agent("tenant-a", "agent-1")
        return out
    engine_obj.save_exchanges = save_then_delete
    svc.service.run_once("w")
    assert engine_obj.list_records(owner) == []
    assert svc.config_store.get_agent_config_internal("tenant-a", "agent-1") is None


def test_production_refuses_both_local_and_mounted_disk(env, monkeypatch, tmp_path):
    """Production uses Postgres and refuses even a separately mounted disk."""
    monkeypatch.setenv("ANRIL_ENV", "production")
    disk = Path("/srv-test-disk")                                   # pretend mount, nothing is written there
    monkeypatch.setenv(boot.DATA_DIR_ENV, str(disk / "rb"))
    monkeypatch.setenv("ANRIL_RELEASE_B_CONFIG_DB", str(disk / "config.sqlite3"))
    monkeypatch.setattr(boot.os.path, "ismount", lambda p: str(p) == "/")   # only the root disk is a mount
    with pytest.raises(boot.ReleaseBStartupError, match="Postgres"):
        boot._data_dir()
    monkeypatch.setattr(boot.os.path, "ismount", lambda p: str(p) in ("/", "/srv-test-disk"))
    monkeypatch.setattr(boot.Path, "mkdir", lambda self, *a, **k: None)     # don't create /srv-test-disk
    monkeypatch.setattr(boot.Path, "exists", lambda self: str(self) in ("/", "/srv-test-disk"))
    monkeypatch.setattr(boot.Path, "resolve", lambda self, strict=False: self)
    with pytest.raises(boot.ReleaseBStartupError, match="Postgres"):
        boot._data_dir()


def test_a_character_delete_that_fails_midway_can_be_retried_and_leaves_nothing(env):
    svc = _start(Network())
    _configure(svc, "mem0_oss")
    owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    svc.service.record(eff, owner, Exchange("fail-1", "FACT[Plays the veena]", "Nice.", NOW, "Asia/Kolkata",
                                            "2026-12-23"), flush_now=True)
    svc.service.run_once("w")
    engine_obj = svc.engines["mem0_oss"]
    assert engine_obj.list_records(owner)
    real = engine_obj.forget_all
    engine_obj.forget_all = lambda o: (_ for _ in ()).throw(RuntimeError("disk hiccup"))
    with pytest.raises(RuntimeError):
        svc.service.erase_agent("tenant-a", "agent-1")
    # the settings stay, so the delete is still known to be unfinished and can be retried
    assert svc.config_store.get_agent_config_internal("tenant-a", "agent-1") is not None
    engine_obj.forget_all = real
    svc.service.erase_agent("tenant-a", "agent-1")
    assert engine_obj.list_records(owner) == []
    assert svc.config_store.get_agent_config_internal("tenant-a", "agent-1") is None


def test_forget_me_never_claims_success_when_settings_are_unreadable_and_release_b_is_down(env, monkeypatch):
    import asyncio as _a
    from app.companion import engine as engine_mod
    from app.routes import release_b_config
    monkeypatch.setenv("ANRIL_RELEASE_B_CONFIG_DB", "/nonexistent-dir/config.sqlite3")
    monkeypatch.setattr(boot, "services", lambda: None)
    monkeypatch.setattr(release_b_config, "get_config_store",
                        lambda: (_ for _ in ()).throw(RuntimeError("unreadable")))
    with pytest.raises(engine_mod.ReleaseBNotAvailable):
        _a.run(engine_mod._forget_release_b("tenant-a", "user-1"))


def test_production_never_starts_an_empty_settings_file_in_a_missing_folder(monkeypatch, tmp_path):
    from fastapi import HTTPException
    from app.routes import release_b_config
    monkeypatch.setenv("ANRIL_ENV", "production")
    release_b_config.set_config_store_for_tests(None)
    try:
        for bad in (str(tmp_path / "missing" / "c.sqlite3"), "relative.sqlite3"):
            monkeypatch.setenv("ANRIL_RELEASE_B_CONFIG_DB", bad)
            with pytest.raises(HTTPException) as refusal:
                release_b_config.get_config_store()
            assert refusal.value.status_code == 503
        link = tmp_path / "link.sqlite3"
        link.symlink_to(tmp_path / "nowhere.sqlite3")         # dangling symlink
        monkeypatch.setenv("ANRIL_RELEASE_B_CONFIG_DB", str(link))
        with pytest.raises(HTTPException) as refusal:
            release_b_config.get_config_store()
        assert refusal.value.status_code == 503
        assert not (tmp_path / "missing").exists() and not (tmp_path / "nowhere.sqlite3").exists()
    finally:
        release_b_config.set_config_store_for_tests(None)

def _stored_secret_bytes(svc, env):
    backend = svc.vault._secret_backend
    if backend._pg:
        rows = backend._conn.execute("SELECT nonce, ct FROM rb_secrets").fetchall()
        assert rows and all(row["ct"] for row in rows)
        return b"".join(bytes(r["nonce"]) + bytes(r["ct"]) for r in rows)
    return (env / "rb" / "secrets.sqlite3").read_bytes()


def test_every_agent_with_settings_is_listed_for_chat_retention(env):
    svc = _start(Network())
    svc.config_store.put_policy(_policy(daily_limit_usd_pico=2 * UNITS_PER_USD, allow_specialised_writers=True), ADMIN)
    _configure_without_policy(svc, "mem0_oss")
    keys = svc.config_store.list_agent_keys()
    assert keys and all(svc.config_store.get_agent_config_internal(t, a) is not None for t, a in keys)


def test_storage_and_secrets_never_start_background_jobs(monkeypatch):
    monkeypatch.delenv(boot.RUNTIME_FLAG, raising=False)
    monkeypatch.setenv(boot.STORAGE_ENV, "postgres")
    monkeypatch.delenv("ANRIL_RELEASE_B_SECRET_KEY", raising=False)
    assert not boot.runtime_enabled()
    monkeypatch.setenv("ANRIL_RELEASE_B_SECRET_KEY", KEY)
    assert not boot.runtime_enabled()
    assert boot.start(True) is None
    monkeypatch.setenv(boot.RUNTIME_FLAG, "1")
    assert boot.runtime_enabled()
    monkeypatch.setenv(boot.RUNTIME_FLAG, "0")
    assert not boot.runtime_enabled()


def test_operator_runtime_access_changes_without_restart_and_never_assigns_an_agent(env, monkeypatch):
    monkeypatch.setenv(boot.PILOT_ENV, '["tenant-b"]')
    svc = _start(Network())
    assert "tenant-a" not in svc.pilot
    assert "tenant-b" in svc.pilot
    store = svc.config_store
    store.put_policy(_policy(settings_enabled=True), ADMIN)
    assert "tenant-a" not in svc.pilot
    store.put_policy(_policy(runtime_enabled=True), ADMIN)
    assert "tenant-a" in svc.pilot
    assert "tenant-c" not in svc.pilot
    assert release_b_runtime.get_active_effective("tenant-a", {"id": "legacy"}) is None
    assert store.get_agent_config_internal("tenant-a", "legacy") is None
    store.put_policy(_policy("tenant-b"), ADMIN)
    assert "tenant-b" in svc.pilot
    store.put_policy(_policy("tenant-b", runtime_enabled=False), ADMIN)
    assert "tenant-b" not in svc.pilot
    assert "tenant-a" in svc.pilot
