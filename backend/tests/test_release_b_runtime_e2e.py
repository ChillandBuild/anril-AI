"""Offline end-to-end tests for Release B runtime integration (Workstreams A & D).

Drives real `engine.reply(...)`, `ReleaseBRuntime`, and `memory_sweep`
with mocked `UnifiedGateway` offline transports — ZERO real network or paid API calls.
"""

from __future__ import annotations

import asyncio
import dataclasses
import concurrent.futures
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.companion import agent_config as ac
from app.companion import config_catalog as catalog
from app.companion import engine, memory_refresh, memory_sweep, release_b_runtime, store
from app.companion.gateway import (
    AdapterRawResponse,
    CredentialVault,
    InMemorySecretBackend,
    RouteCapabilities,
    SpendingLedger,
    UnifiedGateway,
    build_default_adapters,
)
from app.companion.lifecycle import (
    ForgettingStore,
    MemoryPauseTracker,
    PendingExchange,
    SharingStore,
    TemporalRecord,
)
from app.companion.release_b_runtime import (
    QueuedWriterJob,
    ReleaseBDispatchBlockedError,
    ReleaseBRuntime,
    SharedSubscription,
)
from app.services import ai_reply

ADMIN = ac.Actor(user_id="admin-rb", role="system_admin")
USD = ac.UNITS_PER_USD


# ---------------------------------------------------------------------------
# Offline fakes: gateway transport, companion store & legacy spy guards
# ---------------------------------------------------------------------------

# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


class RecordingTransport:
    """Thread-safe offline adapter transport recording every outbound request."""

    def __init__(self, *, reply_text: str = "[mood: calm] [used: talk] Vanakkam! Ready to help.", writer_records: list[dict] | None = None):
        self._lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []
        self.reply_text = reply_text
        self.writer_records = list(writer_records or [])

    def __call__(self, adapter_req) -> AdapterRawResponse:
        with self._lock:
            self.calls.append({
                "route_id": adapter_req.route_id,
                "model_id": adapter_req.model_id,
                "role": adapter_req.role,
                "body": dict(adapter_req.body),
                "expected_funding_source": adapter_req.expected_funding_source,
            })

        if adapter_req.role == "writer":
            payload = {
                "model": adapter_req.model_id,
                "structured": {"memories": list(self.writer_records)},
                "usage": {"prompt_tokens": 80, "completion_tokens": 40, "cost": 0.0001, "is_byok": False},
            }
        elif adapter_req.role == "embedding":
            payload = {
                "model": adapter_req.model_id,
                "embedding": [0.0] * catalog.FIXED_EMBEDDING_DIMS,
                "usage": {"prompt_tokens": 20, "completion_tokens": 0, "cost": 0.00001, "is_byok": False},
            }
        else:
            payload = {
                "model": adapter_req.model_id,
                "content": self.reply_text,
                "usage": {"prompt_tokens": 120, "completion_tokens": 30, "cost": 0.0002, "is_byok": False},
            }

        return AdapterRawResponse(
            http_status=200,
            payload=payload,
            payer_owner_type=adapter_req.expected_funding_source,
        )


def _build_gateway(transport: RecordingTransport, cfg_store: ac.AgentConfigStore, tmp_path, tenants: list[str]):
    secrets = InMemorySecretBackend()
    vault = CredentialVault(config_store=cfg_store, secret_backend=secrets)
    ledger = SpendingLedger(tmp_path / "ledger.sqlite")
    for tid in tenants:
        ledger.configure_budget(
            tid,
            daily_limit_pico=10 * USD,
            monthly_limit_pico=100 * USD,
            emergency_allowance_pico=0,
            budget_timezone="UTC",
        )

    transports = {
        route: transport
        for route in (
            "openrouter",
            "openrouter_standard",
            "google_byok",
            "anthropic_byok",
            "direct_google",
            "direct_anthropic",
        )
    }
    caps = {
        route: RouteCapabilities(
            route_id=route,
            supports_reply=True,
            supports_tools=True,
            supports_structured_output=True,
            supports_embedding=route in ("google_byok", "direct_google"),
            embedding_model_id=(catalog.FIXED_EMBEDDING_MODEL if route in ("google_byok", "direct_google") else None),
            embedding_dims=(catalog.FIXED_EMBEDDING_DIMS if route in ("google_byok", "direct_google") else None),
            verified=True,
        )
        for route in transports
    }
    adapters = build_default_adapters(transports=transports, capabilities_overrides=caps)
    return UnifiedGateway(vault=vault, ledger=ledger, adapters=adapters), ledger, vault


def _seed_policy_and_creds(
    cfg_store: ac.AgentConfigStore,
    tenant_id: str,
    *,
    vault: CredentialVault | None = None,
    allow_specialised: bool = True,
    allow_small_talk: bool = True,
    allow_sharing: bool = True,
    allow_advanced_timing: bool = True,
    allow_unverified_models: bool = False,
    allowed_reply_models: tuple[str, ...] = (
        "deepseek/deepseek-v4.1-flash-1214",
        "openai/gpt-6-luna",
        "anthropic/claude-haiku-5.5",
        "anthropic/claude-sonnet-5.5",
        "google/gemini-3.8-flash",
    ),
    allowed_writer_models: tuple[str, ...] = (
        "openai/gpt-6-luna",
        "deepseek/deepseek-v4.1-flash-1214",
        "anthropic/claude-haiku-5.5",
        "anthropic/claude-sonnet-5.5",
    ),
    register_creds: bool = True,
) -> None:
    cfg_store.put_policy(
        ac.ClientPolicy(
            tenant_id=tenant_id,
            allowed_reply_models=allowed_reply_models,
            allowed_writer_models=allowed_writer_models,
            allowed_engines=("mem0_oss",),
            allowed_presets=("balanced", "economy", "claude", "custom"),
            allow_specialised_writers=allow_specialised,
            allow_small_talk=allow_small_talk,
            allow_sharing=allow_sharing,
            allow_advanced_timing=allow_advanced_timing,
            allow_unverified_models=allow_unverified_models,
        ),
        ADMIN,
    )
    if register_creds:
        for route, provider in (
            ("openrouter", "openrouter"),
            ("openrouter_standard", "openrouter"),
            ("google_byok", "openrouter"),
            ("anthropic_byok", "openrouter"),
            ("direct_google", "google"),
            ("direct_anthropic", "anthropic"),
        ):
            if vault is not None:
                vault.store_credential(
                    tenant_id=tenant_id,
                    owner_type="anril_managed",
                    provider=provider,  # type: ignore[arg-type]
                    route_id=route,  # type: ignore[arg-type]
                    plaintext_key=f"sk-fake-{tenant_id}-{route}-1234",
                    actor=ADMIN,
                    workspace_tag=f"ws-{tenant_id}-{route}",
                    isolation_verified=True,
                )
            else:
                cfg_store.register_credential_ref(
                    ac.CredentialRef(
                        id=f"cred-{tenant_id}-{route}",
                        tenant_id=tenant_id,
                        owner_type="anril_managed",
                        provider=provider,  # type: ignore[arg-type]
                        route_id=route,  # type: ignore[arg-type]
                        secret_ref=f"vault://test/{tenant_id}/{route}",
                        masked_tail="1234",
                        isolation_verified=True,
                    ),
                    ADMIN,
                )


class FakeCompanionStore:
    """Minimal in-memory fake for `app.companion.store` used by engine/sweep/save_job tests."""

    def __init__(self, companions: list[dict]):
        self.companions = {c["id"]: dict(c) for c in companions}
        self.people: dict[tuple[str, str], dict] = {}
        self.conversations: dict[str, dict] = {}
        self.messages: list[dict] = []
        self.states: dict[tuple[str, str, str], dict] = {}
        self._seq = 0

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"

    def install(self, monkeypatch) -> None:
        monkeypatch.setattr(store, "get_companion", self.get_companion)
        monkeypatch.setattr(store, "level2_companions", self.level2_companions)
        monkeypatch.setattr(store, "find_or_create_end_user", self.find_or_create_end_user)
        monkeypatch.setattr(store, "open_conversation", self.open_conversation)
        monkeypatch.setattr(store, "recent_messages", self.recent_messages)
        monkeypatch.setattr(store, "save_message", self.save_message)
        monkeypatch.setattr(store, "set_conversation_mood", self.set_conversation_mood)
        monkeypatch.setattr(store, "person_verdicts", self.person_verdicts)
        monkeypatch.setattr(store, "memory_states", self.memory_states)
        monkeypatch.setattr(store, "active_conversations", self.active_conversations)
        monkeypatch.setattr(store, "pairs_with_skipped", self.pairs_with_skipped)
        monkeypatch.setattr(store, "memory_states_full", self.memory_states_full)
        monkeypatch.setattr(store, "claim_pair", self.claim_pair)
        monkeypatch.setattr(store, "release_pair", self.release_pair)

    async def get_companion(self, tenant_id: str, companion_id: str):
        c = self.companions.get(companion_id)
        return dict(c) if c and c["tenant_id"] == tenant_id else None

    async def level2_companions(self):
        return [dict(c) for c in self.companions.values() if (c.get("memory_level") or 1) >= 2]

    async def find_or_create_end_user(self, tenant_id, external_user_id, display_name=None, timezone_name=None, profile_name=None):
        key = (tenant_id, external_user_id)
        if key not in self.people:
            self.people[key] = {
                "id": self._next_id("usr"),
                "tenant_id": tenant_id,
                "external_user_id": external_user_id,
                "display_name": display_name,
                "profile_name": profile_name,
                "timezone": timezone_name or "Asia/Kolkata",
                "chat_facts": {},
            }
        elif timezone_name:
            self.people[key]["timezone"] = timezone_name
        return dict(self.people[key])

    async def open_conversation(self, tenant_id, companion_id, end_user_id, default_mood="calm"):
        for conv in self.conversations.values():
            if conv["tenant_id"] == tenant_id and conv["companion_id"] == companion_id and conv["end_user_id"] == end_user_id:
                return dict(conv)
        cid = self._next_id("conv")
        conv = {
            "id": cid,
            "tenant_id": tenant_id,
            "companion_id": companion_id,
            "end_user_id": end_user_id,
            "mood": default_mood,
            "last_message_at": datetime.now(timezone.utc).isoformat(),
        }
        self.conversations[cid] = conv
        return dict(conv)

    async def recent_messages(self, tenant_id, companion_id, end_user_id, limit=10, after=None):
        return [
            m for m in self.messages
            if m["tenant_id"] == tenant_id and m["companion_id"] == companion_id and m["end_user_id"] == end_user_id
        ][-limit:]

    async def save_message(self, tenant_id, conversation, role, content, **extra):
        mid = self._next_id("msg")
        ts = datetime.now(timezone.utc).isoformat()
        row = {
            "id": mid,
            "tenant_id": tenant_id,
            "companion_id": conversation["companion_id"],
            "conversation_id": conversation["id"],
            "end_user_id": conversation["end_user_id"],
            "role": role,
            "content": content,
            "created_at": ts,
            **extra,
        }
        self.messages.append(row)
        self.conversations[conversation["id"]]["last_message_at"] = ts
        return dict(row)

    async def set_conversation_mood(self, tenant_id, conversation_id, mood):
        if conversation_id in self.conversations:
            self.conversations[conversation_id]["mood"] = mood

    async def person_verdicts(self, tenant_id, companion_id, end_user_id, after=None):
        return []

    async def memory_states(self, tenant_id, companion_id):
        return {
            uid: (s.get("last_message_at"), s.get("failures") or 0)
            for (tid, cid, uid), s in self.states.items()
            if tid == tenant_id and cid == companion_id
        }

    async def active_conversations(self, tenant_id, companion_id, since):
        return [
            dict(c) for c in self.conversations.values()
            if c["tenant_id"] == tenant_id and c["companion_id"] == companion_id
        ]

    async def pairs_with_skipped(self, tenant_id):
        return [
            {"companion_id": cid, "end_user_id": uid, "skipped": s.get("skipped") or []}
            for (tid, cid, uid), s in self.states.items()
            if tid == tenant_id and s.get("skipped")
        ]

    async def memory_states_full(self, tenant_id, companion_id):
        return [
            {"companion_id": cid, "end_user_id": uid, **s}
            for (tid, cid, uid), s in self.states.items()
            if tid == tenant_id and cid == companion_id
        ]

    async def claim_pair(self, tenant_id, companion_id, end_user_id, seconds):
        return True

    async def release_pair(self, tenant_id, companion_id, end_user_id):
        return None


def _make_companion(tenant_id: str, companion_id: str, name: str, *, memory_engine: str = "card", memory_level: int = 2, language: str = "ta-en", model: str | None = None) -> dict:
    return {
        "id": companion_id,
        "tenant_id": tenant_id,
        "name": name,
        "status": "live",
        "language": language,
        "default_mood": "calm",
        "memory_level": memory_level,
        "memory_engine": memory_engine,
        "model": model,
        "system_prompt": f"You are {name}.",
    }


@pytest.fixture
def rb_env(tmp_path, monkeypatch):
    transport = RecordingTransport()
    cfg_store = ac.AgentConfigStore()
    gateway, ledger, vault = _build_gateway(transport, cfg_store, tmp_path, ["t-kelir", "t-jothidar", "t-saas", "t-legacy"])
    diag_events: list[dict] = []
    rt = ReleaseBRuntime(
        config_store=cfg_store,
        gateway=gateway,
        pause_tracker=MemoryPauseTracker(tmp_path / "pause.sqlite"),
        sharing_store=SharingStore(tmp_path / "sharing.sqlite"),
        forgetting_store=ForgettingStore(tmp_path / "forgetting.sqlite"),
        lab_sink=diag_events.append,
    )
    release_b_runtime.set_runtime_for_tests(rt)

    legacy_llm_calls: list[dict] = []
    legacy_refresh_calls: list[tuple[str, str]] = []

    async def fake_legacy_chat(prompt, **kwargs):
        legacy_llm_calls.append({"prompt": prompt, **kwargs})
        return "[mood: calm] [used: talk] Legacy card reply."

    monkeypatch.setattr(ai_reply, "_provider_for", lambda tid, model=None: ("google", "fake-legacy-key"))
    monkeypatch.setattr(ai_reply, "_llm_chat", fake_legacy_chat)
    monkeypatch.setattr(memory_refresh, "schedule", lambda comp, uid: legacy_refresh_calls.append((comp["id"], uid)))

    monkeypatch.setattr(memory_sweep, "zone_of", lambda comp, uid: asyncio.sleep(0))

    yield {
        "runtime": rt,
        "cfg_store": cfg_store,
        "vault": vault,
        "transport": transport,
        "ledger": ledger,
        "diag": diag_events,
        "legacy_llm_calls": legacy_llm_calls,
        "legacy_refresh_calls": legacy_refresh_calls,
    }
    release_b_runtime.set_runtime_for_tests(None)


# ---------------------------------------------------------------------------
# 1. Mem0 OSS Native Balanced agent end-to-end (no duplicate legacy card work)
# ---------------------------------------------------------------------------

def test_mem0_balanced_agent_routes_exact_models_and_skips_legacy(rb_env, monkeypatch):
    rt = rb_env["runtime"]
    cfg_store = rb_env["cfg_store"]
    transport = rb_env["transport"]
    transport.writer_records = [{"id": "m1", "text": "User prefers Tamil tea at 5pm"}]
    _seed_policy_and_creds(cfg_store, "t-kelir", vault=rb_env["vault"])
    cfg_store.create_agent_config("t-kelir", "kelir-main", ADMIN, language="ta-en", overrides=PICKS)

    kelir = _make_companion("t-kelir", "kelir-main", "Kelir", memory_engine="card", memory_level=2)
    fake_store = FakeCompanionStore([kelir])
    fake_store.install(monkeypatch)

    res = asyncio.run(engine.reply("kelir-main", "t-kelir", "user-42", "Enakku evening Tamil tea romba pidikkum"))
    assert res.status == "done"
    assert res.text and "Ready to help" in res.text
    assert len(rb_env["legacy_llm_calls"]) == 0
    assert len(rb_env["legacy_refresh_calls"]) == 0

    reply_calls = [c for c in transport.calls if c["role"] == "reply"]
    writer_calls = [c for c in transport.calls if c["role"] == "writer"]
    assert len(reply_calls) == 1
    assert reply_calls[0]["model_id"] == "deepseek/deepseek-v4.1-flash-1214"
    assert len(writer_calls) == 1
    assert writer_calls[0]["model_id"] == "openai/gpt-6-luna"
    assert writer_calls[0]["route_id"] == "openrouter_standard"
    assert writer_calls[0]["body"].get("service_tier") == "default"
    # ZERO Ninai schema forced onto Mem0 OSS Native
    assert "writer_role" not in writer_calls[0]["body"]
    assert "categories" not in writer_calls[0]["body"]
    assert writer_calls[0]["body"].get("schema") == "mem0_native"
    # Check payload inside transport body / queued job
    stored = rt.memory_store.list_records("t-kelir", "kelir-main", list(fake_store.people.values())[0]["id"], "mem0_oss")
    assert len(stored) == 1
    assert stored[0].text == "User prefers Tamil tea at 5pm"
    assert rt.memory_store.get_metadata("t-kelir", "kelir-main", list(fake_store.people.values())[0]["id"], "mem0_oss", stored[0].fact_id) == {}

    # Background sweep MUST skip Release B agent
    due = asyncio.run(memory_sweep._due_pairs(datetime.now(timezone.utc)))
    assert all(c["id"] != "kelir-main" for c, *_ in due)
    assert asyncio.run(memory_sweep.run_claimed(kelir, "user-42", 60, lambda: asyncio.sleep(0))) == "busy"


def _test_only_prices(monkeypatch, *model_ids):
    """The catalogue has no reference price for these models yet, so Release B refuses them (see
    test_unpriced_reply_model_is_refused_before_sending). Tests about routing give them a made-up price."""
    from dataclasses import replace as _replace
    from app.companion import config_catalog
    for model_id in model_ids:
        entry = config_catalog._MODELS_BY_ID[model_id]
        monkeypatch.setitem(config_catalog._MODELS_BY_ID, model_id,
                            _replace(entry, ref_price_verified=True, ref_input_usd_per_1m=1.0, ref_output_usd_per_1m=5.0))


def test_unpriced_reply_model_is_refused_before_sending(rb_env, monkeypatch):
    cfg_store, transport = rb_env["cfg_store"], rb_env["transport"]
    _seed_policy_and_creds(cfg_store, "t-kelir", vault=rb_env["vault"])
    cfg_store.create_agent_config("t-kelir", "agent-p", ADMIN,
                                  overrides={**PICKS, "reply_model_id": "anthropic/claude-sonnet-5.5"})
    FakeCompanionStore([_make_companion("t-kelir", "agent-p", "Agent P")]).install(monkeypatch)
    reply = asyncio.run(engine.reply("agent-p", "t-kelir", "u-1", "Hello"))
    assert transport.calls == [] and rb_env["legacy_llm_calls"] == []
    assert reply.text   # the person still gets the character's safe line, never a legacy model's reply


def test_model_change_changes_outbound_model_without_touching_sibling(rb_env, monkeypatch):
    _test_only_prices(monkeypatch, "anthropic/claude-sonnet-5.5", "anthropic/claude-haiku-5.5")
    cfg_store = rb_env["cfg_store"]
    transport = rb_env["transport"]
    _seed_policy_and_creds(cfg_store, "t-kelir", vault=rb_env["vault"])
    cfg_store.create_agent_config("t-kelir", "agent-a", ADMIN, overrides=PICKS)
    cfg_store.create_agent_config("t-kelir", "agent-b", ADMIN, overrides=PICKS)

    comp_a = _make_companion("t-kelir", "agent-a", "Agent A")
    comp_b = _make_companion("t-kelir", "agent-b", "Agent B")
    FakeCompanionStore([comp_a, comp_b]).install(monkeypatch)

    # Change ONLY agent-a reply & writer models
    cfg_store.update_agent_config(
        "t-kelir",
        "agent-a",
        {"reply_model_id": "anthropic/claude-sonnet-5.5", "writer_model_id": "anthropic/claude-haiku-5.5"},
        ADMIN,
        expected_version=1,
    )

    asyncio.run(engine.reply("agent-a", "t-kelir", "u-1", "Hello from A"))
    asyncio.run(engine.reply("agent-b", "t-kelir", "u-2", "Hello from B"))

    assert [(c["role"], c["model_id"]) for c in transport.calls] == [
        ("reply", "anthropic/claude-sonnet-5.5"),
        ("writer", "anthropic/claude-haiku-5.5"),
        ("reply", "deepseek/deepseek-v4.1-flash-1214"),
        ("writer", "openai/gpt-6-luna"),
    ]


# ---------------------------------------------------------------------------
# 4. Unverified / missing-cred / budget-stopped refuses dispatch (no fallback!)
# ---------------------------------------------------------------------------

def test_missing_cred_unverified_and_budget_stopped_refuse_without_fallback(rb_env, monkeypatch):
    rt = rb_env["runtime"]
    cfg_store = rb_env["cfg_store"]
    transport = rb_env["transport"]

    # Case A: missing credentials
    _seed_policy_and_creds(cfg_store, "t-jothidar", register_creds=False)
    cfg_store.create_agent_config("t-jothidar", "jothidar-nocred", ADMIN, overrides=PICKS)
    comp = _make_companion("t-jothidar", "jothidar-nocred", "Jothidar AI")
    FakeCompanionStore([comp]).install(monkeypatch)

    with pytest.raises(engine.ReleaseBNotAvailable) as exc_nocred:
        asyncio.run(engine.reply("jothidar-nocred", "t-jothidar", "u-1", "Enaku jathagam sollu"))
    assert any("missing_credential" in r for r in exc_nocred.value.__cause__.reasons)
    assert transport.calls == []
    assert rb_env["legacy_llm_calls"] == []
    assert rb_env["legacy_refresh_calls"] == []

    # Case B: budget stopped
    _seed_policy_and_creds(cfg_store, "t-saas", vault=rb_env["vault"], register_creds=True)
    cfg_store.create_agent_config("t-saas", "saas-budget", ADMIN, overrides=PICKS)
    comp_b = _make_companion("t-saas", "saas-budget", "SaaS Bot")
    FakeCompanionStore([comp_b]).install(monkeypatch)
    rt.budget_checker = lambda tid, aid: False
    with pytest.raises(engine.ReleaseBNotAvailable) as exc_budget:
        asyncio.run(engine.reply("saas-budget", "t-saas", "u-2", "Hi"))
    assert "budget_limit_reached" in exc_budget.value.__cause__.reasons
    assert rb_env["legacy_llm_calls"] == []

    # Case C: a blocked model (saved first, blocked afterwards)
    rt.budget_checker = None
    _seed_policy_and_creds(cfg_store, "t-kelir", vault=rb_env["vault"])
    cfg_store.create_agent_config(
        "t-kelir",
        "kelir-unv",
        ADMIN,
        overrides={**PICKS, "reply_model_id": "google/gemini-3.8-flash"},
    )
    from app.companion import config_catalog as cat

    entry = cat.get_model("google/gemini-3.8-flash")
    monkeypatch.setitem(cat._MODELS_BY_ID, entry.model_id, dataclasses.replace(entry, verification_status="blocked"))
    comp_u = _make_companion("t-kelir", "kelir-unv", "Kelir Unverified")
    FakeCompanionStore([comp_u]).install(monkeypatch)
    with pytest.raises(engine.ReleaseBNotAvailable) as exc_unv:
        asyncio.run(engine.reply("kelir-unv", "t-kelir", "u-3", "Hi"))
    assert any("reply_model_blocked" in r for r in exc_unv.value.__cause__.reasons)
    assert transport.calls == []
    assert rb_env["legacy_llm_calls"] == []


# ---------------------------------------------------------------------------
# 5. memory_enabled=False pause/resume (no retrieval/extraction, no retro ingest)
# ---------------------------------------------------------------------------

def test_memory_pause_stops_retrieval_and_extraction_and_skips_off_period_on_resume(rb_env, monkeypatch):
    rt = rb_env["runtime"]
    cfg_store = rb_env["cfg_store"]
    transport = rb_env["transport"]
    _seed_policy_and_creds(cfg_store, "t-kelir", vault=rb_env["vault"])
    cfg_store.create_agent_config("t-kelir", "kelir-p", ADMIN, overrides=PICKS)
    comp = _make_companion("t-kelir", "kelir-p", "Kelir")
    fake_store = FakeCompanionStore([comp])
    fake_store.install(monkeypatch)

    t0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    t_off = datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc)
    t_resume = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    t_after = datetime(2026, 12, 20, 12, 10, tzinfo=timezone.utc)

    # Seed an existing memory before pause
    uid = "usr-pause-1"
    fake_store.people[("t-kelir", "ext-p")] = {
        "id": uid,
        "tenant_id": "t-kelir",
        "external_user_id": "ext-p",
        "timezone": "UTC",
        "chat_facts": {},
    }
    rt.memory_store.put_record(
        tenant_id="t-kelir",
        agent_id="kelir-p",
        end_user_id=uid,
        engine="mem0_oss",
        record=TemporalRecord("old-1", "User loves filter coffee", t0, "UTC"),
    )

    # Pause memory
    rt.set_memory_enabled("t-kelir", "kelir-p", ADMIN, False, at=t_off - timedelta(minutes=5))
    assert rt.retrieve_context(tenant_id="t-kelir", companion=comp, end_user_id=uid, message="coffee?", observation_at=t_off) == ""
    res_reply = asyncio.run(engine.reply("kelir-p", "t-kelir", "ext-p", "Secret while memory is off"))
    assert res_reply.status == "done"
    assert [c for c in transport.calls if c["role"] == "writer"] == []
    # Stored memory preserved
    assert len(rt.memory_store.list_records("t-kelir", "kelir-p", uid)) == 1

    # Re-enable memory — old memory returns, off-period queued job is NOT ingested
    rt.set_memory_enabled("t-kelir", "kelir-p", ADMIN, True, at=t_resume)
    ctx = rt.retrieve_context(tenant_id="t-kelir", companion=comp, end_user_id=uid, message="coffee?", observation_at=t_after)
    assert "filter coffee" in ctx

    off_job = QueuedWriterJob(
        job_id="wj-off-1",
        tenant_id="t-kelir",
        agent_id="kelir-p",
        end_user_id=uid,
        conversation_id=None,
        engine="mem0_oss",
        writer_mode="single",
        writer_role="native_single",
        model_id="openai/gpt-6-luna",
        exchanges=(PendingExchange(1, "Secret while off", "ok", t_off, "UTC"),),
        observation_at=t_off,
        timezone_name="UTC",
        created_at=t_off,
        flush_reason="delayed",
        config_version=2,
        idempotency_key="idem-off-1",
        payload={"engine": "mem0_oss", "messages": []},
    )
    rt.enqueue_delayed_writer_job(off_job)
    outcomes = rt.run_queued_writer_jobs()
    assert outcomes[0].status == "skipped"
    assert outcomes[0].reason == "message_in_off_period"
    assert [c for c in transport.calls if c["role"] == "writer"] == []


# ---------------------------------------------------------------------------
# 6. Queued background writer job cannot resurrect deleted / suppressed facts
# ---------------------------------------------------------------------------

def test_queued_job_cannot_resurrect_deleted_or_suppressed_fact(rb_env):
    rt = rb_env["runtime"]
    cfg_store = rb_env["cfg_store"]
    transport = rb_env["transport"]
    _seed_policy_and_creds(cfg_store, "t-kelir", vault=rb_env["vault"])
    cfg_store.create_agent_config("t-kelir", "kelir-f", ADMIN, overrides=PICKS)

    t0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    uid = "usr-forget-1"
    rt.memory_store.put_record(
        tenant_id="t-kelir",
        agent_id="kelir-f",
        end_user_id=uid,
        engine="mem0_oss",
        record=TemporalRecord("fact-debt", "User had a loan dispute", t0, "UTC"),
    )

    # Queue a delayed job that WOULD re-emit the deleted fact
    delayed_job = QueuedWriterJob(
        job_id="wj-res-1",
        tenant_id="t-kelir",
        agent_id="kelir-f",
        end_user_id=uid,
        conversation_id=None,
        engine="mem0_oss",
        writer_mode="single",
        writer_role="native_single",
        model_id="openai/gpt-6-luna",
        exchanges=(PendingExchange(1, "Talking about old things", "sure", t0, "UTC"),),
        observation_at=t0,
        timezone_name="UTC",
        created_at=t0,
        flush_reason="delayed",
        config_version=1,
        idempotency_key="idem-res-1",
        payload={"engine": "mem0_oss", "messages": []},
    )
    transport.writer_records = [
        {"id": "fact-debt", "text": "User had a loan dispute"},
        {"id": "fact-ok", "text": "User likes Carnatic music"},
    ]

    # User forgets the fact (even if memory is later disabled, forget still works!)
    f_res = rt.forget(
        tenant_id="t-kelir",
        end_user_id=uid,
        actor_id=uid,
        action_kind="forget_fact",
        target_text="User had a loan dispute",
        target_id="fact-debt",
        now=t0 + timedelta(minutes=5),
    )
    assert f_res.status == "verified"

    rt.enqueue_delayed_writer_job(delayed_job)
    outcomes = rt.run_queued_writer_jobs()
    assert outcomes[0].status == "dispatched"
    assert outcomes[0].blocked_resurrection_count == 1
    assert outcomes[0].stored_count == 1

    recs = rt.memory_store.list_records("t-kelir", "kelir-f", uid)
    assert [r.text for r in recs] == ["User likes Carnatic music"]


# ---------------------------------------------------------------------------
# 7. Cross-tenant isolation + directional sharing (source & target) + revocation
# ---------------------------------------------------------------------------

def test_sharing_requires_both_source_and_target_and_revokes_immediately(rb_env):
    rt = rb_env["runtime"]
    cfg_store = rb_env["cfg_store"]
    _seed_policy_and_creds(cfg_store, "t-kelir", vault=rb_env["vault"], allow_sharing=True)
    _seed_policy_and_creds(cfg_store, "t-saas", vault=rb_env["vault"], allow_sharing=True)

    cfg_store.create_agent_config("t-kelir", "src-agent", ADMIN, overrides={**PICKS, "sharing_enabled": False})
    cfg_store.create_agent_config("t-kelir", "dst-agent", ADMIN, overrides={**PICKS, "sharing_enabled": True})

    t0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    uid = "shared-user-1"
    rt.memory_store.put_record(
        tenant_id="t-kelir",
        agent_id="src-agent",
        end_user_id=uid,
        engine="mem0_oss",
        record=TemporalRecord("mem-src-1", "User prefers evening reminders", t0, "UTC"),
    )
    rt.sharing_store.register_reference(
        tenant_id="t-kelir",
        end_user_id=uid,
        profile_id="default",
        source_agent_id="src-agent",
        source_memory_id="mem-src-1",
        data_category="preference",
    )
    grant = rt.sharing_store.grant_consent(
        tenant_id="t-kelir",
        end_user_id=uid,
        profile_id="default",
        source_agent_id="src-agent",
        target_agent_id="dst-agent",
        data_category="preference",
        purpose="personalization",
        consent_scope="agent_read",
        granted_by=uid,
    )
    rt.register_shared_subscription(
        "t-kelir",
        "dst-agent",
        SharedSubscription("src-agent", "preference", "personalization", "agent_read"),
    )

    # Source sharing_enabled=False MUST block access even when target sharing_enabled=True (Medium #12)!
    assert "evening reminders" not in rt.retrieve_context(
        tenant_id="t-kelir", companion={"id": "dst-agent"}, end_user_id=uid, message="hi", observation_at=t0
    )

    # Enable source -> access works directionally (src -> dst)
    cfg_store.update_agent_config("t-kelir", "src-agent", {"sharing_enabled": True}, ADMIN, expected_version=1)
    ctx = rt.retrieve_context(
        tenant_id="t-kelir", companion={"id": "dst-agent"}, end_user_id=uid, message="hi", observation_at=t0
    )
    assert "evening reminders" in ctx

    # Cross-tenant MUST be denied even with identical end_user_id
    d_cross = rt.sharing_store.check_access(
        tenant_id="t-kelir",
        target_tenant_id="t-saas",
        end_user_id=uid,
        profile_id="default",
        source_agent_id="src-agent",
        target_agent_id="dst-agent",
        data_category="preference",
        purpose="personalization",
        consent_scope="agent_read",
        sharing_enabled=True,
    )
    assert d_cross.allowed is False
    assert d_cross.reason == "cross_tenant_denied"

    # Reverse direction (dst -> src) MUST be denied
    d_rev = rt.sharing_store.check_access(
        tenant_id="t-kelir",
        end_user_id=uid,
        profile_id="default",
        source_agent_id="dst-agent",
        target_agent_id="src-agent",
        data_category="preference",
        purpose="personalization",
        consent_scope="agent_read",
        source_config=rt.resolve_effective("t-kelir", {"id": "dst-agent"}),
        target_config=rt.resolve_effective("t-kelir", {"id": "src-agent"}),
    )
    assert d_rev.allowed is False

    # Immediate revocation stops access on the very next retrieval
    rt.sharing_store.revoke_grant(tenant_id="t-kelir", grant_id=grant.grant_id, revoked_by=uid)
    assert "evening reminders" not in rt.retrieve_context(
        tenant_id="t-kelir", companion={"id": "dst-agent"}, end_user_id=uid, message="hi", observation_at=t0
    )


# ---------------------------------------------------------------------------
# 8. Small-talk local routing (OFF default, 0 extra classifier calls)
# ---------------------------------------------------------------------------

def test_small_talk_routing_off_default_and_safe_when_enabled(rb_env, monkeypatch):
    _test_only_prices(monkeypatch, "anthropic/claude-haiku-5.5")
    cfg_store = rb_env["cfg_store"]
    transport = rb_env["transport"]
    _seed_policy_and_creds(cfg_store, "t-kelir", vault=rb_env["vault"], allow_small_talk=True)
    cfg_store.create_agent_config("t-kelir", "kelir-st", ADMIN, overrides=PICKS)
    comp = _make_companion("t-kelir", "kelir-st", "Kelir")
    FakeCompanionStore([comp]).install(monkeypatch)

    # Default OFF: even "vanakkam" uses primary model
    asyncio.run(engine.reply("kelir-st", "t-kelir", "u-st", "vanakkam"))
    assert [c["model_id"] for c in transport.calls if c["role"] in ("reply", "small_talk")] == [
        "deepseek/deepseek-v4.1-flash-1214"
    ]

    # Turn ON small-talk routing
    transport.calls.clear()
    cfg_store.update_agent_config(
        "t-kelir",
        "kelir-st",
        {"small_talk_enabled": True, "small_talk_model_id": "anthropic/claude-haiku-5.5"},
        ADMIN,
        expected_version=1,
    )
    for text, expect_model in (
        ("வணக்கம்", "anthropic/claude-haiku-5.5"),
        ("thanks", "anthropic/claude-haiku-5.5"),
        ("actually remember I moved to Coimbatore", "deepseek/deepseek-v4.1-flash-1214"),
        ("I feel pain and need emergency help", "deepseek/deepseek-v4.1-flash-1214"),
    ):
        before = len(transport.calls)
        asyncio.run(engine.reply("kelir-st", "t-kelir", "u-st", text))
        turn_calls = [c for c in transport.calls[before:] if c["role"] in ("reply", "small_talk")]
        # The fake repeats itself, so the engine's no-repeat rewrite may call again: same model each time.
        assert {c["model_id"] for c in turn_calls} == {expect_model}

    # Zero classifier calls ever recorded in diagnostics
    assert all(e.get("classifierModelCalls", 0) == 0 for e in rb_env["diag"])


# ---------------------------------------------------------------------------
# 9. Legacy Card V1 agent still takes unchanged legacy path
# ---------------------------------------------------------------------------

def test_legacy_card_v1_agent_stays_on_legacy_path(rb_env, monkeypatch):
    transport = rb_env["transport"]
    legacy = _make_companion("t-legacy", "legacy-card-1", "Legacy Buddy", memory_engine="card", memory_level=2)
    fake_store = FakeCompanionStore([legacy])
    fake_store.install(monkeypatch)

    res = asyncio.run(engine.reply("legacy-card-1", "t-legacy", "old-u-1", "Hi legacy"))
    assert res.status == "done"
    assert "Legacy card reply." in res.text
    assert transport.calls == []
    assert len(rb_env["legacy_llm_calls"]) == 1
    assert len(rb_env["legacy_refresh_calls"]) == 1

    # Legacy agent is still returned by memory_sweep._due_pairs
    due = asyncio.run(memory_sweep._due_pairs(datetime.now(timezone.utc)))
    assert any(c["id"] == "legacy-card-1" for c, *_ in due)


# ---------------------------------------------------------------------------
# 10. Tamil, Tanglish, English & mixed-language across Kelir, Jothidar, SaaS
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("tenant_id", "agent_id", "name", "lang", "message"),
    [
        ("t-kelir", "kelir-ta", "Kelir", "ta", "எனக்கு இன்று காலை நல்லா தூக்கம் வந்தது"),
        ("t-jothidar", "jothidar-tg", "Jothidar AI", "ta-en", "Enaku adutha maasam job change chance irukka?"),
        ("t-saas", "saas-en", "Harbor Dental", "en", "Please remind me about my Thursday cleaning"),
        ("t-kelir", "kelir-mix", "Kelir", "ta-en", "Naan tomorrow morning சென்னைக்கு poren"),
    ],
)
def test_multilingual_turns_across_businesses(rb_env, monkeypatch, tenant_id, agent_id, name, lang, message):
    cfg_store = rb_env["cfg_store"]
    transport = rb_env["transport"]
    if cfg_store.get_policy_internal(tenant_id) is None:
        _seed_policy_and_creds(cfg_store, tenant_id, vault=rb_env["vault"])
    cfg_store.create_agent_config(tenant_id, agent_id, ADMIN, language=lang, overrides=PICKS)
    comp = _make_companion(tenant_id, agent_id, name, language=lang)
    FakeCompanionStore([comp]).install(monkeypatch)

    res = asyncio.run(engine.reply(agent_id, tenant_id, "multi-u", message))
    assert res.status == "done"
    reply_calls = [c for c in transport.calls if c["role"] == "reply"]
    assert reply_calls[-1]["model_id"] == "deepseek/deepseek-v4.1-flash-1214"


# ---------------------------------------------------------------------------
# 11. Diagnostic safety + failing lab_sink never crashes chat + lock hygiene
# ---------------------------------------------------------------------------

def test_diagnostics_are_metadata_only_and_never_crash_chat(rb_env, monkeypatch):
    rt = rb_env["runtime"]
    cfg_store = rb_env["cfg_store"]
    _seed_policy_and_creds(cfg_store, "t-kelir", vault=rb_env["vault"])
    cfg_store.create_agent_config("t-kelir", "kelir-diag", ADMIN, overrides=PICKS)
    comp = _make_companion("t-kelir", "kelir-diag", "Kelir")
    FakeCompanionStore([comp]).install(monkeypatch)

    secret_msg = "My secret code is sk-1234567890abcdef and my bank is ABC"
    res = asyncio.run(engine.reply("kelir-diag", "t-kelir", "diag-u", secret_msg))
    assert res.status == "done"
    assert len(rb_env["diag"]) > 0
    serialized = str(rb_env["diag"])
    assert "sk-1234567890abcdef" not in serialized
    assert "my bank is ABC" not in serialized

    # Crashing sink must NEVER crash reply()
    def boom(_rec):
        raise RuntimeError("telemetry exploded")

    rt.lab_sink = boom
    res2 = asyncio.run(engine.reply("kelir-diag", "t-kelir", "diag-u", "Still works"))
    assert res2.status == "done"


def test_lifecycle_stores_concurrent_read_write_thread_safety(rb_env):
    rt = rb_env["runtime"]
    t0 = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
    errors: list[Exception] = []

    def worker(i: int):
        try:
            rt.pause_tracker.record_pause("t-kelir", f"a-{i % 2}", t0)
            _ = rt.pause_tracker.is_in_off_period("t-kelir", f"a-{i % 2}", t0 + timedelta(minutes=1))
            _ = rt.pause_tracker.list_windows("t-kelir", f"a-{i % 2}")
            _ = rt.forgetting_store.is_blocked("t-kelir", "u-1", source="cache", text=f"fact-{i}")
            _ = rt.forgetting_store.list_markers("t-kelir", "u-1")
            _ = rt.forgetting_store.list_pending_or_failed("t-kelir")
            _ = rt.sharing_store.check_access(
                tenant_id="t-kelir",
                end_user_id="u-1",
                profile_id="default",
                source_agent_id="a-0",
                target_agent_id="a-1",
                data_category="pref",
                purpose="chat",
                consent_scope="read",
                sharing_enabled=True,
            )
        except Exception as exc:
            errors.append(exc)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(40)))
    assert errors == []


@pytest.mark.parametrize("enabled", ["1", "0"])
def test_runtime_turn_reaches_memory_lab_v2_without_conversation_text(rb_env, monkeypatch, tmp_path, enabled):
    from app.companion import memory_lab
    from app.companion.memory_lab_v2 import ReleaseBDiagnosticStore

    monkeypatch.setenv("MEMORY_LAB_V2", enabled)
    monkeypatch.setenv("MEMORY_LAB_EVENTS", enabled)
    monkeypatch.setenv("MEMORY_LAB_EVENT_KEY", "k" * 32)
    monkeypatch.setenv("MEMORY_LAB_TENANTS", '{"t-kelir": "Kelir"}')
    monkeypatch.setenv("MEMORY_LAB_CONNECTED_TENANTS", "t-kelir")
    store = ReleaseBDiagnosticStore(str(tmp_path / "lab.db"))
    memory_lab.set_release_b_store_for_tests(store)
    try:
        cfg_store = rb_env["cfg_store"]
        _seed_policy_and_creds(cfg_store, "t-kelir", vault=rb_env["vault"])
        cfg_store.create_agent_config("t-kelir", "kelir-main", ADMIN, language="ta-en", overrides=PICKS)
        FakeCompanionStore([_make_companion("t-kelir", "kelir-main", "Kelir")]).install(monkeypatch)
        with memory_lab.chat("t-kelir", "user-42"):
            res = asyncio.run(engine.reply("kelir-main", "t-kelir", "user-42", "Enakku secret-plan romba pidikkum"))
        assert res.status == "done"
        items = store.list_diagnostics(tenant_id="t-kelir", source="connected_api", engine="mem0_oss", limit=10)
        if enabled == "0":
            assert items == []
            return
        assert items
        blob = str(items)
        assert "deepseek/deepseek-v4.1-flash-1214" in blob
        assert "secret-plan" not in blob and "Ready to help" not in blob
    finally:
        memory_lab.set_release_b_store_for_tests(None)
