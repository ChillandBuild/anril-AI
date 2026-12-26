"""Phase 1 early-guard tests for retired memory writers and configuration_required.

Ensures retired writers never trigger paid embedder, writer, or gateway calls in:
- MemoryService._work (parks the job instead of calling save_exchanges/_Embedder or dropping it)
- MemoryService._tidy (skips with 'writer_model_retired' before calling tidy_cards)
- ReleaseBRuntime._build_writer_jobs and execute_writer_job (refuses with 0 gateway calls)
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

pytest.importorskip("mem0")

from app.companion import agent_config as ac
from app.companion import config_catalog as cat
from app.companion.lifecycle import (
    ForgettingStore,
    MemoryPauseTracker,
    PendingExchange,
    SharingStore,
)
from app.companion.release_b_engines import upkeep as upkeep_mod
from app.companion.release_b_engines.contract import Exchange, Owner
from app.companion.release_b_runtime import (
    QueuedWriterJob,
    ReleaseBDispatchBlockedError,
    ReleaseBRuntime,
)
from tests.test_release_b_runtime_e2e import (
    PICKS as E2E_PICKS,
    RecordingTransport,
    _build_gateway,
    _seed_policy_and_creds,
)
from tests.test_release_b_startup import (
    ADMIN,
    NOW,
    OWNER_A,
    Network,
    _configure,
    _register_keys,
    _save,
    _start,
    env,  # noqa: F401
)
from tests.test_release_b_gateway import _policy

RETIRED_WRITERS = (
    "anthropic/claude-sonnet-5.5",
    "anthropic/claude-sonnet-5.6",
    "google/gemini-3.6-flash",
    "google/gemini-3.8-flash",
)
OWNER = Owner("tenant-a", "agent-1", "user-1", "conv-1")


def _overwrite_agent_payload(cfg_store: ac.AgentConfigStore, tenant_id: str, agent_id: str, **updates) -> None:
    cfg = cfg_store.get_agent_config_internal(tenant_id, agent_id).to_dict()
    with cfg_store._tx() as conn:
        conn.execute(
            "UPDATE agent_configs SET payload = ? WHERE tenant_id = ? AND agent_id = ?",
            (json.dumps({**cfg, **updates}), tenant_id, agent_id),
        )


def test_retired_writers_catalog_matches_expected_four():
    assert set(RETIRED_WRITERS) == set(cat.RETIRED_WRITERS)
    for model_id in RETIRED_WRITERS:
        assert cat.get_model(model_id).can_write is False


@pytest.mark.parametrize("retired_writer", RETIRED_WRITERS)
def test_memory_service_work_parks_retired_writer_with_zero_embed_or_writer_calls(env, monkeypatch, retired_writer):
    net = Network()
    svc = _start(net)
    svc.config_store.put_policy(
        _policy(
            daily_limit_usd_pico=2 * ac.UNITS_PER_USD,
            allowed_writer_models=(*RETIRED_WRITERS, "openai/gpt-6-luna"),
            allow_specialised_writers=True,
        ),
        ADMIN,
    )
    _register_keys(svc)
    svc.config_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=E2E_PICKS)

    eff_before = svc.config_store.resolve_effective("tenant-a", "agent-1")
    ex = Exchange("m-ret-1", "FACT[Lives in Madurai]", "Noted.", NOW, "Asia/Kolkata", "2026-12-23")
    assert svc.service.record(eff_before, OWNER, ex, flush_now=True) == "queued"

    # Writer is later retired in stored config before the worker picks up the queued job.
    _overwrite_agent_payload(svc.config_store, "tenant-a", "agent-1", writer_model_id=retired_writer)
    eff_now = svc.config_store.resolve_effective("tenant-a", "agent-1")
    assert eff_now.mode == "configuration_required"
    assert f"writer_model_retired:{retired_writer}" in eff_now.unavailable_reasons

    engine_calls = []
    engine = svc.engines["mem0_oss"]
    orig_save = engine.save_exchanges
    monkeypatch.setattr(engine, "save_exchanges", lambda *a, **kw: (engine_calls.append(a), orig_save(*a, **kw))[1])

    result = svc.service.run_once("w-retired")

    assert result.status == "blocked"
    assert result.code == f"writer_model_retired:{retired_writer}"
    assert result.calls == []
    assert engine_calls == []
    assert net.requests == []   # 0 embedder calls, 0 writer calls
    assert engine.list_records(OWNER) == []

    # Job is parked and preserved (not silently dropped as 'done' or marked learned).
    assert svc.jobs.counts("tenant-a") == {"parked": 1}
    parked = svc.jobs.parked("tenant-a")
    assert len(parked) == 1
    assert parked[0]["code"] == f"writer_model_retired:{retired_writer}"
    assert svc.jobs.unsaved_for_agent("tenant-a", "agent-1", "mem0_oss") == {
        "user-1": {"leased": 0, "waiting": 1, "earliest_observed_at": NOW.isoformat()}
    }
    assert svc.jobs.turn_states("tenant-a", "agent-1", ["m-ret-1"]) == {}
    assert svc.service.run_once("w-retired-2").status == "idle"


def test_memory_service_work_parks_configuration_required_without_embed_calls(env):
    net = Network()
    svc = _start(net)
    _configure(svc, "mem0_oss")

    eff_before = svc.config_store.resolve_effective("tenant-a", "agent-1")
    ex = Exchange("m-cfg-1", "FACT[Drinks filter coffee]", "Noted.", NOW, "Asia/Kolkata", "2026-12-23")
    assert svc.service.record(eff_before, OWNER, ex, flush_now=True) == "queued"

    _overwrite_agent_payload(svc.config_store, "tenant-a", "agent-1", writer_model_id=None)
    eff_now = svc.config_store.resolve_effective("tenant-a", "agent-1")
    assert eff_now.mode == "configuration_required"

    result = svc.service.run_once("w-cfg")

    assert result.status == "blocked"
    assert result.code == "writer_model_not_chosen"
    assert result.calls == []
    assert net.requests == []
    assert svc.jobs.counts("tenant-a") == {"parked": 1}


@pytest.mark.parametrize("retired_writer", [*RETIRED_WRITERS, "unknown/missing-writer"])
def test_memory_service_tidy_skips_retired_or_missing_writer_without_spending(env, monkeypatch, retired_writer):
    net = Network()
    svc = _start(net)
    svc.config_store.put_policy(
        _policy(
            daily_limit_usd_pico=2 * ac.UNITS_PER_USD,
            allowed_writer_models=(*RETIRED_WRITERS, "openai/gpt-6-luna"),
            allow_specialised_writers=True,
        ),
        ADMIN,
    )
    _register_keys(svc)
    svc.config_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=E2E_PICKS)
    _save(svc, "mem0_oss", "e-tidy-1", "Has a dog")

    req_before = len(net.requests)
    spent_before = svc.ledger.summary("tenant-a")
    _overwrite_agent_payload(svc.config_store, "tenant-a", "agent-1", writer_model_id=retired_writer)

    tidy_calls = []
    monkeypatch.setattr(upkeep_mod, "tidy_cards", lambda *a, **kw: tidy_calls.append(a))
    events = []
    svc.service.lab = events.append

    status = svc.service.run_upkeep_once("w-tidy", now=datetime.now(timezone.utc))

    assert status == "skipped"
    assert tidy_calls == []
    assert len(net.requests) == req_before
    assert svc.ledger.summary("tenant-a") == spent_before
    assert any(e.get("stage") == "upkeep" and e.get("outcome") == "skipped" and e.get("code") == "writer_model_retired"
               for e in events)


def _runtime_env(tmp_path):
    cfg_store = ac.AgentConfigStore()
    transport = RecordingTransport(writer_records=[{"text": "Should never run"}])
    gateway, ledger, vault = _build_gateway(transport, cfg_store, tmp_path, ["t-ret"])
    _seed_policy_and_creds(
        cfg_store,
        "t-ret",
        vault=vault,
        allowed_writer_models=(*RETIRED_WRITERS, "openai/gpt-6-luna"),
    )
    cfg_store.create_agent_config("t-ret", "agent-ret", ADMIN, overrides=E2E_PICKS)
    rt = ReleaseBRuntime(
        config_store=cfg_store,
        gateway=gateway,
        forgetting_store=ForgettingStore(),
        pause_tracker=MemoryPauseTracker(),
        sharing_store=SharingStore(),
    )
    return rt, cfg_store, transport


@pytest.mark.parametrize("retired_writer", RETIRED_WRITERS)
def test_runtime_build_writer_jobs_refuses_retired_writer_with_zero_gateway_calls(tmp_path, retired_writer):
    rt, cfg_store, transport = _runtime_env(tmp_path)
    _overwrite_agent_payload(cfg_store, "t-ret", "agent-ret", writer_model_id=retired_writer)
    eff = rt.resolve_effective("t-ret", {"id": "agent-ret"})
    assert eff is not None
    assert eff.mode == "configuration_required"

    exchanges = (PendingExchange(1, "Remember I live in Chennai", "Noted.", NOW, "UTC"),)
    with pytest.raises(ReleaseBDispatchBlockedError) as exc_info:
        rt._build_writer_jobs(
            effective=eff,
            end_user_id="u-1",
            conversation_id="c-1",
            exchanges=exchanges,
            flush_reason="manual",
        )

    assert f"writer_model_retired:{retired_writer}" in exc_info.value.reasons
    assert transport.calls == []


def test_runtime_build_writer_jobs_refuses_configuration_required_with_zero_gateway_calls(tmp_path):
    rt, cfg_store, transport = _runtime_env(tmp_path)
    _overwrite_agent_payload(cfg_store, "t-ret", "agent-ret", writer_model_id=None)
    eff = rt.resolve_effective("t-ret", {"id": "agent-ret"})
    assert eff is not None
    assert eff.mode == "configuration_required"

    exchanges = (PendingExchange(1, "Remember I live in Chennai", "Noted.", NOW, "UTC"),)
    with pytest.raises(ReleaseBDispatchBlockedError) as exc_info:
        rt._build_writer_jobs(
            effective=eff,
            end_user_id="u-1",
            conversation_id="c-1",
            exchanges=exchanges,
            flush_reason="manual",
        )

    assert "writer_model_not_chosen" in exc_info.value.reasons
    assert transport.calls == []


@pytest.mark.parametrize("retired_writer", RETIRED_WRITERS)
@pytest.mark.parametrize("config_still_retired", [True, False])
def test_runtime_execute_writer_job_blocks_retired_writer_with_zero_gateway_calls(
    tmp_path, retired_writer, config_still_retired
):
    rt, cfg_store, transport = _runtime_env(tmp_path)
    if config_still_retired:
        _overwrite_agent_payload(cfg_store, "t-ret", "agent-ret", writer_model_id=retired_writer)

    job = QueuedWriterJob(
        job_id="wj-ret-1",
        tenant_id="t-ret",
        agent_id="agent-ret",
        end_user_id="u-1",
        conversation_id="c-1",
        engine="mem0_oss",
        writer_mode="single",
        writer_role="native_single",
        model_id=retired_writer,
        exchanges=(PendingExchange(1, "Remember I live in Chennai", "Noted.", NOW, "UTC"),),
        observation_at=NOW,
        timezone_name="UTC",
        created_at=NOW,
        flush_reason="delayed",
        config_version=1,
        idempotency_key=f"idem-ret-{retired_writer}",
        payload={"engine": "mem0_oss", "messages": [{"turn_seq": 1, "user": "Remember I live in Chennai", "assistant": "Noted."}]},
    )
    rt.enqueue_delayed_writer_job(job)
    outcomes = rt.run_queued_writer_jobs()

    assert len(outcomes) == 1
    assert outcomes[0].status == "blocked"
    assert outcomes[0].reason == f"writer_model_retired:{retired_writer}"
    assert transport.calls == []
    assert rt.memory_store.list_records("t-ret", "agent-ret", "u-1") == []


def test_runtime_execute_writer_job_blocks_configuration_required_with_zero_gateway_calls(tmp_path):
    rt, cfg_store, transport = _runtime_env(tmp_path)
    # Remove embedding credential -> configuration_required even though writer model is valid.
    for cred in cfg_store.list_credential_refs_internal("t-ret"):
        if cred.route_id in ("google_byok", "direct_google"):
            cfg_store.revoke_credential_ref("t-ret", cred.id, ADMIN)

    eff = rt.resolve_effective("t-ret", {"id": "agent-ret"})
    assert eff is not None and eff.mode == "configuration_required"

    job = QueuedWriterJob(
        job_id="wj-cfg-1",
        tenant_id="t-ret",
        agent_id="agent-ret",
        end_user_id="u-1",
        conversation_id="c-1",
        engine="mem0_oss",
        writer_mode="single",
        writer_role="native_single",
        model_id="openai/gpt-6-luna",
        exchanges=(PendingExchange(1, "Remember I live in Chennai", "Noted.", NOW, "UTC"),),
        observation_at=NOW,
        timezone_name="UTC",
        created_at=NOW,
        flush_reason="delayed",
        config_version=1,
        idempotency_key="idem-cfg-1",
        payload={"engine": "mem0_oss", "messages": [{"turn_seq": 1, "user": "Remember I live in Chennai", "assistant": "Noted."}]},
    )
    outcome = rt.execute_writer_job(job)

    assert outcome.status == "blocked"
    assert outcome.reason and outcome.reason.startswith("embedding:")
    assert transport.calls == []
