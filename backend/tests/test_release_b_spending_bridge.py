"""Comprehensive offline tests for Release B SpendingBridge & SpendingLedger enhancements.

Run with network blocked via:
  cd backend && ../offline-baseline/run-tests.sh "/Users/prem/Documents/anril AI/backend/.venv/bin/python" -q --no-header tests/test_release_b_gateway.py tests/test_release_b_spending_bridge.py
"""

from __future__ import annotations

import dataclasses
import logging
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal

import pytest

from app.companion import config_catalog as cat
from app.companion.agent_config import UNITS_PER_USD
from app.companion.gateway.alerts import AlertEvent
from app.companion.gateway.ledger import (
    BudgetExceededError,
    BudgetNotConfiguredError,
    LedgerValidationError,
    SpendingLedger,
    UnresolvedExposureError,
    usd_to_pico_ceil,
)
from app.companion.gateway.spending_bridge import (
    PAID_OPERATION_KINDS,
    BridgePermissionError,
    BridgePolicyError,
    DuplicateDispatchOnResumeError,
    LedgerPersistenceError,
    LegacyExemptError,
    ModelPricing,
    SpendingBridge,
    UnpricedModelError,
    build_idempotency_key,
    estimate_max_cost_pico,
    is_legacy_exempt,
    validate_production_ledger_path,
)

ALL_12_OPS = (
    "reply",
    "small_talk",
    "tools",
    "writer",
    "specialist_writer",
    "embedding",
    "re_embedding",
    "retry",
    "fallback",
    "background_job",
    "migration_embed",
    "migration_write",
    "auxiliary",            # a Release B turn's knowledge-search, rewrite and chip calls (24 Dec)
)


class FakeClock:
    def __init__(self, iso_utc: str = "2026-12-23T10:00:00+00:00"):
        self._ts = datetime.fromisoformat(iso_utc).timestamp()

    def __call__(self) -> float:
        return self._ts

    def set_iso(self, iso_utc: str) -> None:
        self._ts = datetime.fromisoformat(iso_utc).timestamp()


def _make_bridge(tmp_path, *, clock=None, budget_kwargs=None, pricing_table=None, sink=None, env="development", safety_margin=Decimal("1.0"), global_cap_pico=None):
    clk = clock or FakeClock()
    ledger = SpendingLedger(tmp_path / "ledger.db", global_cap_pico=global_cap_pico, clock=clk)
    bkw = dict(
        daily_limit_pico=10 * UNITS_PER_USD,
        monthly_limit_pico=100 * UNITS_PER_USD,
        emergency_allowance_pico=0,
        budget_timezone="UTC",
    )
    if budget_kwargs:
        bkw.update(budget_kwargs)
    ledger.configure_budget("tenant-a", **bkw)
    bridge = SpendingBridge(
        ledger,
        alert_sink=sink,
        pricing_table=pricing_table,
        env=env,
        safety_margin=safety_margin,
    )
    return clk, ledger, bridge


# ---------------------------------------------------------------------------
# 1. All 12 paid operation kinds & metadata recording
# ---------------------------------------------------------------------------


def test_every_paid_operation_kind_reserves_records_and_settles(tmp_path):
    assert set(ALL_12_OPS) == PAID_OPERATION_KINDS
    pricing = {
        "gemini-embedding-2": ModelPricing(
            input_usd_per_1m=Decimal("0.15"),
            output_usd_per_1m=Decimal("0"),
            verified=True,
            source="test_admin",
        ),
        "deepseek/deepseek-v4.1-flash-1214": ModelPricing(
            input_usd_per_1m=Decimal("0.036"),
            output_usd_per_1m=Decimal("0.35"),
            verified=True,
            source="test_admin",
        ),
    }
    _, ledger, bridge = _make_bridge(tmp_path, pricing_table=pricing)

    total_cached_tokens = 0
    for idx, op in enumerate(ALL_12_OPS):
        is_emb = op in ("embedding", "re_embedding", "migration_embed")
        model_id = "gemini-embedding-2" if is_emb else "deepseek/deepseek-v4.1-flash-1214"
        route_id = "google_byok" if is_emb else "openrouter"
        provider = "google" if is_emb else "openrouter"
        funding = "customer_byok" if is_emb else "anril_managed"
        owner = "customer_byok" if is_emb else "anril_managed"
        cached = 10 * (idx + 1)
        total_cached_tokens += cached

        res = bridge.reserve_before_dispatch(
            tenant_id="tenant-a",
            agent_id="agent-1",
            operation_kind=op,
            request_id=f"req-{idx}",
            model_id=model_id,
            route_id=route_id,
            provider=provider,
            funding_source=funding,
            owner_type=owner,
            max_input_tokens=1000,
            max_output_tokens=0 if is_emb else 500,
            batch_key=f"batch-{op}",
        )
        assert res.operation_kind == op
        assert res.model_id == model_id
        assert res.route_id == route_id
        assert res.owner_type == owner
        assert res.funding_source == funding
        assert res.provider == provider
        assert res.batch_key == f"batch-{op}"
        assert res.estimated_pico > 0

        settled = bridge.settle_from_usage(
            res.reservation_id,
            usage={
                "prompt_tokens": 1000,
                "completion_tokens": 0 if is_emb else 100,
                "cached_input_tokens": cached,
                "cost": 0.00001,
            },
            actual_pico=1_000_000,
            upstream_byok_cost_pico=700_000 if is_emb else 0,
            gateway_fee_pico=300_000 if is_emb else 0,
            cache_cost_pico=50_000,
        )
        assert settled.state == "settled"
        stored = ledger.get_reservation(res.reservation_id)
        assert stored.cached_input_tokens == cached
        assert stored.upstream_byok_cost_pico == (700_000 if is_emb else 0)
        assert stored.gateway_fee_pico == (300_000 if is_emb else 0)

    snap = ledger.summary("tenant-a")
    assert snap["cached_input_tokens"] == total_cached_tokens
    assert snap["upstream_byok_cost_pico"] == 3 * 700_000
    assert snap["gateway_fee_pico"] == 3 * 300_000
    assert snap["cache_cost_pico"] == len(ALL_12_OPS) * 50_000


# ---------------------------------------------------------------------------
# 2. Fail-closed conservative reservation cost estimator
# ---------------------------------------------------------------------------


def test_estimator_uses_catalog_or_injected_and_fails_closed_on_unknown_or_unpriced(tmp_path, monkeypatch):
    # Known catalog reference pricing (DeepSeek 1214: 0.15 in / 0.60 out per 1M)
    est = estimate_max_cost_pico("deepseek/deepseek-v4.1-flash-1214", 1_000_000, 1_000_000, "reply")
    assert est == usd_to_pico_ceil(Decimal("0.75"))

    # Safety margin scales conservatively upward with ROUND_CEILING
    est_m = estimate_max_cost_pico(
        "deepseek/deepseek-v4.1-flash-1214", 1_000, 500, "reply", safety_margin=Decimal("1.25")
    )
    base = estimate_max_cost_pico("deepseek/deepseek-v4.1-flash-1214", 1_000, 500, "reply")
    assert est_m >= base

    with pytest.raises(LedgerValidationError):
        estimate_max_cost_pico("deepseek/deepseek-v4.1-flash-1214", 100, 100, "reply", safety_margin=Decimal("0.9"))

    # Unknown model -> UnpricedModelError
    with pytest.raises(UnpricedModelError):
        estimate_max_cost_pico("vendor/nonexistent-model-xyz", 100, 100, "reply")

    # Known catalog model WITHOUT reference prices -> UnpricedModelError
    # Every real entry now carries a reference price, so take one away to keep the refusal tested.
    entry = cat.get_model("anthropic/claude-haiku-5.5")
    with monkeypatch.context() as patched:
        patched.setitem(cat._MODELS_BY_ID, entry.model_id,
                        dataclasses.replace(entry, ref_input_usd_per_1m=None, ref_output_usd_per_1m=None))
        with pytest.raises(UnpricedModelError):
            estimate_max_cost_pico(entry.model_id, 100, 100, "reply")

    # Gemini 3.8 Flash has Google's checked price (24 Dec 2026) and doubles on 1 Jan 2027: an estimate made
    # now already reserves at the doubled price ($1.50 in, $7.50 out per 1M), margin included.
    flash = estimate_max_cost_pico("google/gemini-3.8-flash", 1_000_000, 1_000_000, "reply")
    assert flash >= 9 * 10**12

    # Embedding model without injected pricing -> UnpricedModelError
    with pytest.raises(UnpricedModelError):
        estimate_max_cost_pico("gemini-embedding-2", 500, 0, "embedding")

    # Unverified catalog ref rejected when env="production"
    _, _, prod_bridge = _make_bridge(tmp_path / "prod", env="production")
    with pytest.raises(UnpricedModelError, match="not verified"):
        prod_bridge.estimate_max_cost_pico("meta/muse-ember-1.1", 100, 100, "reply")

    # Admin-injected pricing marked verified=False -> UnpricedModelError
    with pytest.raises(UnpricedModelError, match="unverified"):
        estimate_max_cost_pico(
            "custom/model", 100, 100, "reply",
            pricing_table={"custom/model": ModelPricing(1.0, 2.0, verified=False)},
        )

    # Zero / NaN / Inf / negative / bool rates rejected — never default to $0!
    for bad_in, bad_out in [(0, 1.0), (1.0, 0), (-1, 1), (float("nan"), 1), (float("inf"), 1), (True, 1)]:
        with pytest.raises(UnpricedModelError):
            estimate_max_cost_pico(
                "custom/model", 100, 100, "reply",
                pricing_table={"custom/model": ModelPricing(bad_in, bad_out, verified=True)},
            )

    # Invalid token counts rejected
    for bad_tok in (-1, True, False, 1.5, "100"):
        with pytest.raises(LedgerValidationError):
            estimate_max_cost_pico("deepseek/deepseek-v4.1-flash-1214", bad_tok, 10, "reply")  # type: ignore[arg-type]

    # Missing tenant budget fails closed
    unconf_ledger = SpendingLedger(tmp_path / "unconf.db")
    unconf_bridge = SpendingBridge(unconf_ledger)
    with pytest.raises(BudgetNotConfiguredError):
        unconf_bridge.check_budget_available(tenant_id="missing-tenant", estimated_pico=1)


# ---------------------------------------------------------------------------
# 3. Credit fallback cap, emergency allowance separation & check_budget_available
# ---------------------------------------------------------------------------


def test_credit_fallback_cap_and_emergency_allowance_are_strictly_separate(tmp_path):
    _, ledger, bridge = _make_bridge(
        tmp_path,
        budget_kwargs={
            "daily_limit_pico": 2 * UNITS_PER_USD,
            "monthly_limit_pico": 5 * UNITS_PER_USD,
            "emergency_allowance_pico": 1 * UNITS_PER_USD,
            "credit_fallback_limit_pico": 1 * UNITS_PER_USD,
        },
    )

    # Use up ordinary daily cap (2 USD)
    r1 = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="q1",
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=2 * UNITS_PER_USD,
    )
    bridge.settle_from_usage(r1.reservation_id, actual_pico=2 * UNITS_PER_USD)

    chk_ord = bridge.check_budget_available(tenant_id="tenant-a", estimated_pico=1 * UNITS_PER_USD, allow_emergency=False)
    assert chk_ord.allowed is False
    assert chk_ord.reason == "daily_limit_exceeded"

    chk_em = bridge.check_budget_available(tenant_id="tenant-a", estimated_pico=1 * UNITS_PER_USD, allow_emergency=True)
    assert chk_em.allowed is True
    assert chk_em.allowance_bucket == "emergency"

    # Spend the 1 USD emergency allowance using credit fallback (also fills 1 USD credit_fallback_limit!)
    r_em = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="fallback", request_id="q-em",
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=1 * UNITS_PER_USD,
        allow_emergency=True, is_credit_fallback=True,
    )
    assert r_em.allowance_bucket == "emergency"
    assert r_em.is_credit_fallback is True
    bridge.settle_from_usage(r_em.reservation_id, actual_pico=1 * UNITS_PER_USD)

    # Even next day when daily cap resets, credit fallback cap stays exhausted!
    bridge._ledger.clock.set_iso("2026-12-24T12:00:00+00:00")
    chk_cfb = bridge.check_budget_available(
        tenant_id="tenant-a", estimated_pico=1, is_credit_fallback=True
    )
    assert chk_cfb.allowed is False
    assert chk_cfb.reason == "credit_fallback_limit_exceeded"

    with pytest.raises(BudgetExceededError, match="credit_fallback_limit_exceeded"):
        bridge.reserve_before_dispatch(
            tenant_id="tenant-a", agent_id="a1", operation_kind="fallback", request_id="q-cfb-2",
            model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
            funding_source="anril_managed", estimated_pico=1, is_credit_fallback=True,
        )

    # Ordinary non-fallback call on the new day STILL succeeds!
    r_next = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="q-next",
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=1 * UNITS_PER_USD,
    )
    assert r_next.allowance_bucket == "ordinary"


# ---------------------------------------------------------------------------
# 4. Duplicate-dispatch prevention on resume
# ---------------------------------------------------------------------------


def test_duplicate_dispatch_prevention_on_resume_strict_5_tuple(tmp_path):
    _, ledger, bridge = _make_bridge(tmp_path)

    k1 = build_idempotency_key(tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="req-99", attempt=1)
    k2 = build_idempotency_key(tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="req-99", attempt=2)
    k3 = build_idempotency_key(tenant_id="tenant-a", agent_id="a1", operation_kind="retry", request_id="req-99", attempt=1)
    assert len({k1, k2, k3}) == 3

    # Very long key deterministically hashes to rbh:<sha256>
    long_id = "x" * 100
    kh1 = build_idempotency_key(tenant_id="tenant-a", agent_id=long_id, operation_kind="writer", request_id=long_id, attempt=1)
    kh2 = build_idempotency_key(tenant_id="tenant-a", agent_id=long_id, operation_kind="writer", request_id=long_id, attempt=1)
    kh3 = build_idempotency_key(tenant_id="tenant-a", agent_id=long_id, operation_kind="writer", request_id=long_id, attempt=2)
    assert kh1 == kh2 and kh1 != kh3 and kh1.startswith("rbh:")

    r1 = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="req-99", attempt=1,
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=1_000,
    )
    bridge.settle_from_usage(r1.reservation_id, actual_pico=1_000)

    # Resuming exact same 5-tuple MUST be blocked!
    with pytest.raises(DuplicateDispatchOnResumeError) as exc:
        bridge.reserve_before_dispatch(
            tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="req-99", attempt=1,
            model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
            funding_source="anril_managed", estimated_pico=1_000,
        )
    assert exc.value.reservation_id == r1.reservation_id

    # Explicit new attempt=2 is allowed.
    r2 = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="retry", request_id="req-99", attempt=2,
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=1_000,
    )
    assert r2.reservation_id != r1.reservation_id


# ---------------------------------------------------------------------------
# 5. Strict numeric validation holds unresolved instead of releasing!
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "settle_kwargs",
    [
        {"actual_pico": float("nan")},
        {"actual_pico": float("inf")},
        {"actual_pico": float("-inf")},
        {"actual_pico": -1},
        {"actual_pico": True},
        {"actual_pico": False},
        {"actual_pico": "100"},
        {"actual_pico": 1.5},
        {"actual_pico": 100, "cached_input_tokens": -5},
        {"actual_pico": 100, "cached_input_tokens": True},
        {"actual_pico": 100, "upstream_byok_cost_pico": float("nan")},
        {"actual_pico": 100, "gateway_fee_pico": -1},
        {"actual_pico": 100, "cache_cost_pico": False},
        {"actual_pico": 100, "http_status": True},
        {"actual_pico": 100, "http_status": 500},
        {"actual_pico": 100, "embedded_error": True},
        {"usage": {"prompt_tokens": float("nan"), "cost": 0.01}},
        {"usage": {"prompt_tokens": float("inf"), "cost": 0.01}},
        {"usage": {"prompt_tokens": -10, "cost": 0.01}},
        {"usage": {"prompt_tokens": True, "cost": 0.01}},
        {"usage": {"custom_metric": Decimal("NaN")}},
        {"usage": {"custom_metric": Decimal("Infinity")}},
        {"usage": {"cost": -0.01}},
        {"usage": "not-a-dict"},
        {"usage": {}},
    ],
)
def test_invalid_or_malformed_usage_holds_reservation_unresolved(tmp_path, settle_kwargs):
    _, ledger, bridge = _make_bridge(tmp_path, budget_kwargs={"halt_on_unresolved": False})
    r = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="bad-1",
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=1 * UNITS_PER_USD,
    )
    res = bridge.settle_from_usage(r.reservation_id, **settle_kwargs)
    assert res.state == "unresolved"
    assert ledger.get_reservation(r.reservation_id).state == "unresolved"
    assert ledger.summary("tenant-a")["unresolved_exposure_pico"] == 1 * UNITS_PER_USD


# ---------------------------------------------------------------------------
# 6. Concurrent workers racing shared daily / monthly / credit fallback caps
# ---------------------------------------------------------------------------


def test_concurrent_workers_race_against_shared_daily_monthly_and_fallback_caps(tmp_path):
    _, ledger, bridge = _make_bridge(
        tmp_path,
        budget_kwargs={
            "daily_limit_pico": 4 * UNITS_PER_USD,
            "monthly_limit_pico": 4 * UNITS_PER_USD,
            "credit_fallback_limit_pico": 2 * UNITS_PER_USD,
            "halt_on_unresolved": False,
        },
    )

    def worker_ordinary(i: int) -> bool:
        try:
            bridge.reserve_before_dispatch(
                tenant_id="tenant-a", agent_id="a1", operation_kind="background_job",
                request_id=f"ord-{i}", model_id="deepseek/deepseek-v4.1-flash-1214",
                route_id="openrouter", provider="openrouter", funding_source="anril_managed",
                estimated_pico=1 * UNITS_PER_USD,
            )
            return True
        except BudgetExceededError:
            return False

    with ThreadPoolExecutor(max_workers=16) as pool:
        ord_ok = sum(pool.map(worker_ordinary, range(16)))
    assert ord_ok == 4

    # Reset tenant budget to test credit fallback cap under concurrency
    ledger.configure_budget(
        "tenant-a",
        daily_limit_pico=100 * UNITS_PER_USD,
        monthly_limit_pico=100 * UNITS_PER_USD,
        credit_fallback_limit_pico=2 * UNITS_PER_USD,
        halt_on_unresolved=False,
    )

    def worker_fallback(i: int) -> bool:
        try:
            bridge.reserve_before_dispatch(
                tenant_id="tenant-a", agent_id="a1", operation_kind="fallback",
                request_id=f"fb-{i}", model_id="deepseek/deepseek-v4.1-flash-1214",
                route_id="openrouter", provider="openrouter", funding_source="anril_managed",
                estimated_pico=1 * UNITS_PER_USD, is_credit_fallback=True,
            )
            return True
        except BudgetExceededError:
            return False

    with ThreadPoolExecutor(max_workers=12) as pool:
        fb_ok = sum(pool.map(worker_fallback, range(12)))
    assert fb_ok == 2
    assert ledger.summary("tenant-a")["credit_fallback_committed_pico"] == 2 * UNITS_PER_USD


# ---------------------------------------------------------------------------
# 7. Restart preserves unresolved holds & legacy exemption + persistence guard
# ---------------------------------------------------------------------------


def test_restart_preserves_unresolved_holds_and_admin_reconcile(tmp_path):
    db_path = tmp_path / "restart_bridge.db"
    clk = FakeClock("2026-12-23T23:50:00+00:00")
    ledger1 = SpendingLedger(db_path, clock=clk)
    ledger1.configure_budget("tenant-a", daily_limit_pico=10 * UNITS_PER_USD, monthly_limit_pico=100 * UNITS_PER_USD)
    bridge1 = SpendingBridge(ledger1)

    r_hold = bridge1.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="migration_write", request_id="mw-1",
        model_id="openai/gpt-6-luna", route_id="openrouter_standard", provider="openrouter",
        funding_source="anril_managed", estimated_pico=2 * UNITS_PER_USD,
    )
    r_orphan = bridge1.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="migration_embed", request_id="me-1",
        model_id="gemini-embedding-2", route_id="google_byok", provider="google",
        funding_source="customer_byok", estimated_pico=1 * UNITS_PER_USD, worker_id="dead-w",
    )
    bridge1.hold_uncertain(r_hold.reservation_id, error_code="timeout")

    # Restart across midnight UTC
    clk.set_iso("2026-12-24T00:10:00+00:00")
    ledger2 = SpendingLedger(db_path, clock=clk)
    bridge2 = SpendingBridge(ledger2)
    moved = ledger2.recover_on_restart(active_worker_ids=())
    assert moved == [r_orphan.reservation_id]
    assert ledger2.summary("tenant-a")["unresolved_exposure_pico"] == 3 * UNITS_PER_USD
    assert bridge2.check_budget_available(tenant_id="tenant-a", estimated_pico=1).allowed is False

    # Non-admin denied reconcile_admin
    with pytest.raises(BridgePermissionError):
        bridge2.reconcile_admin(
            r_hold.reservation_id, action="reconcile_actual", actor_id="owner-a",
            actor_role="tenant_owner", reason_code="nope", actual_pico=1_000,
        )

    # Admin reconciles both unresolved holds
    s1 = bridge2.reconcile_admin(
        r_hold.reservation_id, action="reconcile_actual", actor_id="admin-1",
        actor_role="system_admin", reason_code="invoice_ok", actual_pico=1 * UNITS_PER_USD, event_id="ev-1",
    )
    assert s1.state == "settled"
    s2 = bridge2.reconcile_admin(
        r_orphan.reservation_id, action="accept_full", actor_id="admin-1",
        actor_role="system_admin", reason_code="accept_full", event_id="ev-2",
    )
    assert s2.state == "settled"
    assert ledger2.summary("tenant-a")["unresolved_exposure_pico"] == 0
    assert bridge2.check_budget_available(tenant_id="tenant-a", estimated_pico=1).allowed is True


def test_legacy_exempt_guard_and_production_persistence_validation(tmp_path, caplog):
    # Legacy Gemini-only Companion operations are exempt
    assert is_legacy_exempt(engine="card") is True
    assert is_legacy_exempt(engine="card_v2") is False   # retired: no longer exempt
    assert is_legacy_exempt(mode="legacy_pinned") is True
    assert is_legacy_exempt(config_present=False) is True

    # Release B / unknown operations are NOT exempt
    assert is_legacy_exempt(engine="mem0_oss") is False
    assert is_legacy_exempt(engine="ninai") is False
    assert is_legacy_exempt(mode="release_b") is False
    assert is_legacy_exempt() is False

    # Contradictory flags raise
    with pytest.raises(BridgePolicyError):
        is_legacy_exempt(engine="mem0_oss", mode="legacy_pinned")
    with pytest.raises(BridgePolicyError):
        is_legacy_exempt(engine="card", mode="release_b")

    # SpendingBridge refuses to reserve for legacy-exempt calls
    _, ledger, bridge = _make_bridge(tmp_path)
    with pytest.raises(LegacyExemptError):
        bridge.reserve_before_dispatch(
            tenant_id="tenant-a", agent_id="legacy-agent", operation_kind="reply", request_id="leg-1",
            model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
            funding_source="anril_managed", estimated_pico=1_000, engine="card",
        )
    assert ledger.summary("tenant-a")["reserved_pico"] == 0

    # Production persistence validation refuses :memory:, blank, None, relative paths
    for bad_path in (":memory:", "file::memory:?cache=shared", "", "   ", None, "relative/ledger.db"):
        with pytest.raises(LedgerPersistenceError):
            validate_production_ledger_path(bad_path, "production")

    # Production accepts absolute persistent path and explicit postgres backend / DSN
    abs_path = tmp_path / "prod_ledger.db"
    assert validate_production_ledger_path(abs_path, "production") == abs_path
    assert validate_production_ledger_path(None, "production", backend="postgres") == "postgres"
    assert validate_production_ledger_path("postgresql://user:pass@host/db", "production") == "postgres"

    # Dev allows :memory: with warning
    with caplog.at_level(logging.WARNING):
        assert validate_production_ledger_path(":memory:", "development") == ":memory:"
    assert "non-persistent" in caplog.text


# ---------------------------------------------------------------------------
# 8. Alert dedup hook safety, release_unbilled & legacy SQLite migration
# ---------------------------------------------------------------------------


def test_alert_hook_dedup_and_sink_failure_never_blocks_ledger_safety(tmp_path):
    events: list[AlertEvent] = []
    fail = {"on": False}

    def sink(ev: AlertEvent):
        if fail["on"]:
            raise RuntimeError("sink down")
        events.append(ev)

    _, ledger, bridge = _make_bridge(
        tmp_path,
        budget_kwargs={"daily_limit_pico": 10 * UNITS_PER_USD, "monthly_limit_pico": 100 * UNITS_PER_USD},
        sink=sink,
    )
    r1 = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="a1",
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=8 * UNITS_PER_USD,
    )
    bridge.settle_from_usage(r1.reservation_id, actual_pico=8 * UNITS_PER_USD)
    assert len(events) == 1 and events[0].threshold_pct == 80

    # Sink failure at 100% must NOT block ledger settlement!
    fail["on"] = True
    r2 = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="a2",
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=2 * UNITS_PER_USD,
    )
    s2 = bridge.settle_from_usage(r2.reservation_id, actual_pico=2 * UNITS_PER_USD)
    assert s2.state == "settled"
    assert ledger.summary("tenant-a")["daily_committed_pico"] == 10 * UNITS_PER_USD


def test_release_unbilled_modes_and_sqlite_column_migration(tmp_path):
    _, ledger, bridge = _make_bridge(tmp_path)
    r_cancel = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="tools", request_id="c1",
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=1_000,
    )
    assert bridge.release_unbilled(r_cancel.reservation_id, mode="pre_dispatch_cancelled").state == "released_unbilled"

    r_429 = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="r429",
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=1_000,
    )
    assert bridge.release_unbilled(r_429.reservation_id, mode="http_429_unbilled", http_status=429, has_charge=False).state == "released_unbilled"

    r_429_charged = bridge.reserve_before_dispatch(
        tenant_id="tenant-a", agent_id="a1", operation_kind="reply", request_id="r429c",
        model_id="deepseek/deepseek-v4.1-flash-1214", route_id="openrouter", provider="openrouter",
        funding_source="anril_managed", estimated_pico=1_000,
    )
    assert bridge.release_unbilled(r_429_charged.reservation_id, mode="http_429_unbilled", http_status=429, has_charge=True).state == "unresolved"

    # Pre-existing older SQLite DB missing new columns upgrades cleanly on open
    old_db = tmp_path / "old_ledger.db"
    with sqlite3.connect(str(old_db)) as conn:
        conn.executescript(
            """
            CREATE TABLE tenant_budgets (
                tenant_id TEXT PRIMARY KEY,
                daily_limit_pico INTEGER,
                monthly_limit_pico INTEGER,
                global_cap_pico INTEGER,
                emergency_allowance_pico INTEGER NOT NULL DEFAULT 0,
                budget_timezone TEXT NOT NULL DEFAULT 'UTC',
                halt_on_unresolved INTEGER NOT NULL DEFAULT 1,
                halted INTEGER NOT NULL DEFAULT 0,
                halt_reason TEXT,
                updated_at REAL NOT NULL
            );
            CREATE TABLE gateway_reservations (
                reservation_id TEXT PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                tenant_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                worker_id TEXT,
                request_id TEXT NOT NULL,
                batch_key TEXT,
                role TEXT NOT NULL,
                provider TEXT NOT NULL,
                route_id TEXT NOT NULL,
                model_id TEXT NOT NULL,
                funding_source TEXT NOT NULL,
                allowance_bucket TEXT NOT NULL,
                budget_timezone TEXT NOT NULL,
                day_key TEXT NOT NULL,
                month_key TEXT NOT NULL,
                estimated_pico INTEGER NOT NULL,
                actual_pico INTEGER,
                upstream_byok_cost_pico INTEGER NOT NULL DEFAULT 0,
                gateway_fee_pico INTEGER NOT NULL DEFAULT 0,
                cache_cost_pico INTEGER NOT NULL DEFAULT 0,
                fx_currency TEXT NOT NULL DEFAULT 'USD',
                fx_rate_to_usd TEXT NOT NULL DEFAULT '1',
                fx_source TEXT NOT NULL DEFAULT 'identity',
                fx_effective_at TEXT,
                state TEXT NOT NULL,
                usage_json TEXT,
                error_code TEXT,
                http_status INTEGER,
                reconciliation_action TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            """
        )
    migrated = SpendingLedger(old_db)
    migrated.configure_budget("tenant-old", daily_limit_pico=UNITS_PER_USD, credit_fallback_limit_pico=UNITS_PER_USD // 2)
    r_old = migrated.reserve(
        idempotency_key="old-1", tenant_id="tenant-old", agent_id="a1", request_id="rq-1",
        role="reply", operation_kind="specialist_writer", provider="openrouter",
        route_id="openrouter", model_id="openai/gpt-6-luna", funding_source="anril_managed",
        estimated_pico=1_000, is_credit_fallback=True,
    )
    assert r_old.operation_kind == "specialist_writer"
    assert r_old.is_credit_fallback is True
