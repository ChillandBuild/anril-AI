"""Mem0 production runs with no Ninai / Card V2 code at all.

A fresh interpreter blocks every Ninai import, then imports the app, starts Release B on real stores and does
one Mem0 write and retrieval. Blocked imports are also recorded, because some callers swallow exceptions.
Only the provider edge is fake; nothing here can reach a network.
"""
from __future__ import annotations

import base64
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from app.companion import config_catalog as catalog
from app.companion.agent_config import Actor, AgentConfigStore, ClientPolicy, ConfigError

BACKEND = Path(__file__).resolve().parents[1]

PROBE = """
    import asyncio, json, re, sys
    from datetime import datetime, timezone

    BANNED = ("app.companion.card_v2", "app.companion.memory_v3.standard",
              "app.companion.release_b_engines.ninai_engine")
    attempts = []

    class Block:
        def find_spec(self, name, path=None, target=None):
            if any(name == b or name.startswith(b + ".") for b in BANNED):
                attempts.append(name)
                raise ImportError("blocked: " + name)
            return None

    sys.meta_path.insert(0, Block())

    import app.main
    from app.companion import release_b_bootstrap as boot
    from app.companion.release_b_engines.contract import Exchange, Owner, WriterSelection
    from app.routes import release_b_config
    from tests.release_b_engine_fakes import FakeProviderCalls

    def scripted(messages, model_id, role):
        prompt = messages[-1]["content"].split("## New Messages")[-1].split("## Observation Date")[0]
        return json.dumps({"memory": [{"text": f} for f in re.findall(r"FACT\\[([^\\]]+)\\]", prompt)]})

    svc = boot.start(False)
    try:
        assert set(svc.engines) == {"mem0_oss"}, svc.engines
        engine = svc.engines["mem0_oss"]
        owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
        now = datetime(2026, 3, 5, 10, 0, tzinfo=timezone.utc)
        saved = engine.save_exchanges(
            owner, [Exchange("ex-1", "FACT[Likes filter coffee]", "Noted.", now, "Asia/Kolkata", "2026-03-05")],
            writer=WriterSelection(mode="single", single_model_id="vendor/writer"),
            calls=FakeProviderCalls(scripted))
        assert saved.status == "stored", saved
        found = engine.retrieve(owner, "what coffee", calls=FakeProviderCalls(), now=now)
        assert "filter coffee" in found.context_text
    finally:
        asyncio.run(boot.stop())
        release_b_config.set_config_store_for_tests(None)
    assert attempts == [], attempts
    assert not [m for m in sys.modules if m.startswith(BANNED)]
    print("PROBE-OK")
"""


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


def test_app_starts_and_mem0_works_with_ninai_imports_blocked(tmp_path):
    pytest.importorskip("mem0")
    env = {k: v for k, v in os.environ.items() if k not in ("RENDER", "ANRIL_ENV", "ENVIRONMENT",
                                                            "ANRIL_MEM0_NATIVE_AGENTS")}
    env.update(
        MEM0_TELEMETRY="false", MEM0_DIR=str(tmp_path / "mem0-home"),
        ANRIL_RELEASE_B_RUNTIME_ENABLED="1", ANRIL_RELEASE_B_DATA_DIR=str(tmp_path / "rb"),
        ANRIL_RELEASE_B_SECRET_KEY=base64.b64encode(b"k" * 32).decode(),
        ANRIL_RELEASE_B_EMBED_USD_PER_1M="0.20")
    env.pop("ANRIL_RELEASE_B_CONFIG_DB", None)
    env.pop("ANRIL_RELEASE_B_MIGRATION_DB", None)
    run = subprocess.run([sys.executable, "-c", textwrap.dedent(PROBE)], cwd=BACKEND, env=env,
                         capture_output=True, text=True, timeout=240)
    assert run.returncode == 0 and "PROBE-OK" in run.stdout, run.stderr[-4000:]


def test_mem0_is_the_only_engine_a_new_agent_can_be_given():
    payload = catalog.export_catalog()
    assert [e["id"] for e in payload["engines"] if e["new_agent_allowed"]] == ["mem0_oss"]
    assert not {"ninai", "card_v2"} & {e["id"] for e in payload["engines"]}
    assert catalog.NEW_AGENT_ALLOWED_ENGINES == ("mem0_oss",)
    assert {p["engine"] for p in payload["presets"]} <= {"mem0_oss", None}
    for engine in ("ninai", "card_v2"):
        with pytest.raises(ValueError):
            catalog.validate_engine_token(engine)


@pytest.mark.parametrize("engine", ["ninai", "card_v2"])
def test_an_unsupported_memory_engine_fails_closed(engine):
    from app.companion import memory

    with pytest.raises(memory.UnsupportedMemoryEngine):
        memory.provider_for(2, engine)
    assert type(memory.provider_for(2, "card")).__name__ == "MemoryCard"
    assert type(memory.provider_for(2)).__name__ == "MemoryCard"


@pytest.mark.parametrize("engine", ["ninai", "card_v2"])
def test_a_retired_engine_cannot_be_saved_for_an_agent(engine):
    store = AgentConfigStore()
    owner = Actor(user_id="owner-1", tenant_id="tenant-a", role="tenant_owner")
    store.put_policy(ClientPolicy(tenant_id="tenant-a", allowed_engines=("mem0_oss",),
                                  allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
                                  allowed_writer_models=("openai/gpt-6-luna",), allowed_presets=("balanced",)),
                     Actor(user_id="admin-1", role="system_admin"))
    with pytest.raises((ConfigError, ValueError), match="removed"):
        store.create_agent_config("tenant-a", "agent-1", owner, overrides={**PICKS, "engine": engine})
    assert store.get_agent_config_internal("tenant-a", "agent-1") is None
