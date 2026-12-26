"""Phase 3A hardening regression tests:
- Queued memory saves retain their original writer across config changes and split mixed batches cleanly.
- Playground unresolved billing errors and overruns do not halt live production chats, while still counting
  against total spending caps.
- Cross-process Playground lease blocks duplicate concurrent execution and expires after TTL.
- Public jobs.has_waiting_retry(owner) replaces private jobs._q access.
- Draft memory_extraction passes through playground_setups without changing live agent settings.
"""

from __future__ import annotations

import pytest

from app.companion import config_catalog as catalog
from app.companion import playground_ids, playground_setups
from app.companion.gateway.ledger import (
    BudgetExceededError,
    SpendingLedger,
    UNITS_PER_USD,
    UnresolvedExposureError,
)
from app.companion.release_b_engines.contract import Exchange, Owner, SaveOutcome
from app.companion.release_b_engines.jobs import JobQueue
from app.companion.release_b_engines.service import (
    MemoryService,
    _writer_from_key,
    _writer_key,
    _writer_snapshot_for_job,
)

T = "tenant-3a"
LIVE_AGENT = "11111111-2222-3333-4444-555555555555"
TEST_AGENT = playground_ids.test_agent_id(LIVE_AGENT, "0123456789abcdef", "s")
OWNER_LIVE = Owner(T, LIVE_AGENT, "user-1", "conv-1")
OWNER_TEST = Owner(T, TEST_AGENT, "user-pg", "conv-pg")


def _configure_budget(ledger: SpendingLedger, daily_usd: int = 10, monthly_usd: int = 50) -> None:
    ledger.configure_budget(
        T,
        daily_limit_pico=daily_usd * UNITS_PER_USD,
        monthly_limit_pico=monthly_usd * UNITS_PER_USD,
        global_cap_pico=monthly_usd * UNITS_PER_USD,
        halt_on_unresolved=True,
    )


def test_playground_unresolved_does_not_halt_live_but_counts_in_caps(tmp_path):
    ledger = SpendingLedger(tmp_path / "ledger.sqlite3")
    try:
        _configure_budget(ledger, daily_usd=10, monthly_usd=50)
        res_pg = ledger.reserve(
            idempotency_key="pg-unres-1",
            tenant_id=T,
            agent_id=TEST_AGENT,
            request_id="r-pg-1",
            role="reply",
            provider="openrouter",
            route_id="openrouter",
            model_id="openai/gpt-6-luna",
            funding_source="anril_managed",
            estimated_pico=6 * UNITS_PER_USD,
        )
        ledger.mark_unresolved(res_pg.reservation_id, error_code="timeout")

        # 1. Another Playground call is halted by the Playground unresolved row.
        with pytest.raises(UnresolvedExposureError):
            ledger.reserve(
                idempotency_key="pg-unres-2",
                tenant_id=T,
                agent_id=TEST_AGENT,
                request_id="r-pg-2",
                role="reply",
                provider="openrouter",
                route_id="openrouter",
                model_id="openai/gpt-6-luna",
                funding_source="anril_managed",
                estimated_pico=1 * UNITS_PER_USD,
            )

        # 2. A live production call within the remaining $4 cap STILL succeeds!
        res_live = ledger.reserve(
            idempotency_key="live-ok-1",
            tenant_id=T,
            agent_id=LIVE_AGENT,
            request_id="r-live-1",
            role="reply",
            provider="openrouter",
            route_id="openrouter",
            model_id="openai/gpt-6-luna",
            funding_source="anril_managed",
            estimated_pico=3 * UNITS_PER_USD,
        )
        ledger.settle(res_live.reservation_id, actual_pico=3 * UNITS_PER_USD)

        # 3. Total spending cap safeguard STILL holds: $6 unresolved (PG) + $3 live = $9 committed,
        # so a $2 live call exceeds the $10 daily cap!
        with pytest.raises(BudgetExceededError, match="daily_limit_exceeded"):
            ledger.reserve(
                idempotency_key="live-over-cap",
                tenant_id=T,
                agent_id=LIVE_AGENT,
                request_id="r-live-2",
                role="reply",
                provider="openrouter",
                route_id="openrouter",
                model_id="openai/gpt-6-luna",
                funding_source="anril_managed",
                estimated_pico=2 * UNITS_PER_USD,
            )

        # 4. A LIVE unresolved exposure STILL halts BOTH live and Playground calls!
        res_live_u = ledger.reserve(
            idempotency_key="live-unres-1",
            tenant_id=T,
            agent_id=LIVE_AGENT,
            request_id="r-live-u",
            role="reply",
            provider="openrouter",
            route_id="openrouter",
            model_id="openai/gpt-6-luna",
            funding_source="anril_managed",
            estimated_pico=1 * UNITS_PER_USD // 2,
        )
        ledger.mark_unresolved(res_live_u.reservation_id, error_code="timeout")
        with pytest.raises(UnresolvedExposureError):
            ledger.reserve(
                idempotency_key="live-blocked-now",
                tenant_id=T,
                agent_id=LIVE_AGENT,
                request_id="r-live-3",
                role="reply",
                provider="openrouter",
                route_id="openrouter",
                model_id="openai/gpt-6-luna",
                funding_source="anril_managed",
                estimated_pico=100,
            )
    finally:
        ledger.close()


def test_playground_overrun_does_not_halt_live_tenant_budget(tmp_path):
    ledger = SpendingLedger(tmp_path / "ledger2.sqlite3")
    try:
        _configure_budget(ledger, daily_usd=10, monthly_usd=50)
        res_pg = ledger.reserve(
            idempotency_key="pg-over-1",
            tenant_id=T,
            agent_id=TEST_AGENT,
            request_id="r-pg-o1",
            role="reply",
            provider="openrouter",
            route_id="openrouter",
            model_id="openai/gpt-6-luna",
            funding_source="anril_managed",
            estimated_pico=1 * UNITS_PER_USD,
        )
        settled = ledger.settle(res_pg.reservation_id, actual_pico=2 * UNITS_PER_USD)
        assert settled.state == "overrun"
        assert ledger.is_halted(T) is False
    finally:
        ledger.close()


def test_jobs_waiting_retry_and_cross_process_playground_leases(tmp_path):
    now = [1000.0]
    q = JobQueue(tmp_path / "jobs.sqlite3", clock=lambda: now[0])
    try:
        assert q.has_waiting_retry(OWNER_TEST) is False
        assert q.enqueue("k1", OWNER_TEST, "mem0_oss", {"exchange_id": "e1", "user": "hi", "assistant": "yo",
                                                       "observed_at": "2026-12-25T10:00:00+00:00",
                                                       "tz": "UTC", "said_on": "2026-12-25"})
        batch = q.claim_batch("w1", only=OWNER_TEST)
        assert len(batch) == 1
        q.retry_later(batch, "w1", "busy")
        assert q.has_waiting_retry(OWNER_TEST) is True

        # Cross-server Playground lease blocks a second server token until released or expired.
        assert q.acquire_playground_lease(T, [TEST_AGENT], owner_token="srv-a", ttl_seconds=60.0) is True
        assert q.acquire_playground_lease(T, [TEST_AGENT], owner_token="srv-b", ttl_seconds=60.0) is False
        q.release_playground_lease(T, [TEST_AGENT], owner_token="srv-b")   # wrong owner cannot release
        assert q.acquire_playground_lease(T, [TEST_AGENT], owner_token="srv-b", ttl_seconds=60.0) is False
        q.release_playground_lease(T, [TEST_AGENT], owner_token="srv-a")
        assert q.acquire_playground_lease(T, [TEST_AGENT], owner_token="srv-b", ttl_seconds=60.0) is True
        now[0] += 61.0
        assert q.acquire_playground_lease(T, [TEST_AGENT], owner_token="srv-c", ttl_seconds=60.0) is True
    finally:
        q.close()


def test_queued_jobs_retain_original_writer_and_split_mixed_batches(tmp_path):
    from datetime import datetime, timezone
    from app.companion.agent_config import Actor, AgentConfigStore
    from app.companion.lifecycle.forgetting import ForgettingStore
    from app.companion.lifecycle.runtime_router import MemoryPauseTracker
    from tests.test_release_b_config import ADMIN, OWNER_A, _base_policy, _register_anril_creds

    store = AgentConfigStore(":memory:")
    store.put_policy(_base_policy(tenant_id=T), ADMIN)
    _register_anril_creds(store, tenant_id=T)
    w1 = "openai/gpt-6-luna"
    w2 = "deepseek/deepseek-v4.1-flash-1214"
    cfg = store.create_agent_config(
        T, LIVE_AGENT, Actor(OWNER_A.user_id, "tenant_owner", T),
        overrides={"engine": "mem0_oss", "writer_model_id": w1, "reply_model_id": w2},
    )
    eff1 = store.resolve_effective(T, LIVE_AGENT, budget_ok=True)
    assert _writer_snapshot_for_job(eff1)["writer_model_id"] == w1

    writers_seen: list[tuple[str, list[str]]] = []

    class _FakeEngine:
        engine_id = "mem0_oss"

        def list_records(self, owner):
            return []

        def save_exchanges(self, owner, exchanges, *, writer, calls):
            writers_seen.append((writer.model_for("single"), [e.exchange_id for e in exchanges]))
            return SaveOutcome(status="nothing_to_store", completed_exchange_ids=[e.exchange_id for e in exchanges])

    class _FakeGateway:
        pass

    q = JobQueue(tmp_path / "q.sqlite3")
    fg = ForgettingStore(tmp_path / "fg.sqlite3")
    pause = MemoryPauseTracker(tmp_path / "pause.sqlite3")
    try:
        svc = MemoryService(
            engines={"mem0_oss": _FakeEngine()},
            jobs=q,
            config_store=store,
            gateway=_FakeGateway(),
            ledger=None,
            forgetting=fg,
            pause=pause,
        )
        svc.calls_for = lambda owner, engine_id, worker_id=None: type("_C", (), {"calls": []})()
        now = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
        assert svc.record(eff1, OWNER_LIVE, Exchange("e1", "msg1", "rep1", now, "UTC", "2026-12-25"), flush_now=True) == "queued"

        # Now switch the live agent's writer to w2 BEFORE the worker runs e1!
        store.update_agent_config(T, LIVE_AGENT, {"writer_model_id": w2}, Actor(OWNER_A.user_id, "tenant_owner", T),
                                  expected_version=cfg.config_version)
        eff2 = store.resolve_effective(T, LIVE_AGENT, budget_ok=True)
        assert svc.record(eff2, OWNER_LIVE, Exchange("e2", "msg2", "rep2", now, "UTC", "2026-12-25"), flush_now=True) == "queued"

        # First worker run executes ONLY e1 on its original writer w1, requeuing e2!
        r1 = svc.run_once("w-a", only=OWNER_LIVE)
        assert r1.status == "nothing_to_store" and r1.jobs == 1
        # Second worker run executes e2 on w2!
        r2 = svc.run_once("w-b", only=OWNER_LIVE)
        assert r2.status == "nothing_to_store" and r2.jobs == 1
        assert writers_seen == [(w1, ["e1"]), (w2, ["e2"])]
    finally:
        q.close()
        fg.close()
        pause.close()


def test_playground_overrides_support_draft_memory_extraction():
    from app.companion.agent_config import AgentConfig, MemoryExtractionConfig

    base = AgentConfig(
        tenant_id=T,
        agent_id=LIVE_AGENT,
        engine="mem0_oss",
        writer_model_id="openai/gpt-6-luna",
        reply_model_id="deepseek/deepseek-v4.1-flash-1214",
        memory_enabled=True,
    )
    draft = MemoryExtractionConfig(
        mode="guided",
        customer_instructions="Only save confirmed city and dietary rules.",
        languages=("ta", "ta-en", "en"),
        detail_level="concise",
    ).to_dict()
    patch = playground_setups._overrides(
        base,
        {
            "engine": "mem0_oss",
            "writer_model_id": "openai/gpt-6-luna",
            "reply_model_id": "deepseek/deepseek-v4.1-flash-1214",
            "reply_fallback_chain": [],
            "memory_extraction": draft,
        },
    )
    assert patch["memory_extraction"]["customer_instructions"] == "Only save confirmed city and dietary rules."
    assert patch["memory_extraction"]["detail_level"] == "concise"
