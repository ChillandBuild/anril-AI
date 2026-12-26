"""Offline tests for the persistent SQLite aggregate spending reservation ledger.

Covers all 12 required scenarios plus writer vs embedding accounting, specialised
writers, native Mem0 internal calls, no auto cap increase, no provider substitution,
and zero plaintext persistence.
"""

from __future__ import annotations

import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.companion.memory_v3.shared.spend_ledger import (
    GLOBAL_BUDGET_KEY,
    BudgetCapError,
    BudgetExceededError,
    IdempotencyConflictError,
    InvalidRequestError,
    LedgerHaltedError,
    SpendLedger,
    UnresolvedBillingError,
)


def _ledger(tmp_path, cap_usd: float = 1.0, *, halt_on_unresolved: bool = True, clock=None):
    kw = {"halt_on_unresolved": halt_on_unresolved}
    if clock is not None:
        kw["clock"] = clock
    ledger = SpendLedger(tmp_path / "spend.sqlite3", **kw)
    ledger.set_budget(GLOBAL_BUDGET_KEY, cap_usd)
    return ledger


def _reserve(ledger: SpendLedger, key: str, est: float = 0.10, **overrides):
    params = dict(
        idempotency_key=key,
        budget_key=GLOBAL_BUDGET_KEY,
        kind="writer",
        engine="ninai",
        category="semantic",
        provider="openrouter",
        model_id="openai/gpt-6-luna",
        estimated_usd=est,
    )
    params.update(overrides)
    return ledger.reserve(**params)


def _usage(inp: int = 100, out: int = 50, cost_usd: float | None = None):
    data = {"input_tokens": inp, "output_tokens": out}
    if cost_usd is not None:
        data["cost_usd"] = cost_usd
    return data


# ---------------------------------------------------------------------------
# 1. Concurrent batches/threads competing for remaining budget (strictly <= cap)
# ---------------------------------------------------------------------------


def test_01_concurrent_threads_never_exceed_cap(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    db_path = tmp_path / "spend.sqlite3"
    workers = 12
    requests_per_worker = 4
    est = 0.10
    barrier = Barrier(workers)

    def run_worker(worker_idx: int):
        # Each worker uses its own SpendLedger handle against the same SQLite file.
        local = SpendLedger(db_path)
        barrier.wait()
        accepted = 0
        for j in range(requests_per_worker):
            try:
                res = _reserve(
                    local,
                    f"w{worker_idx}-req{j}",
                    est=est,
                    worker_id=f"worker-{worker_idx}",
                    batch_id=f"batch-{worker_idx}",
                )
            except BudgetExceededError:
                continue
            accepted += 1
            local.settle(res.reservation_id, actual_usd=0.10, usage=_usage(100, 50))
        return accepted

    with ThreadPoolExecutor(max_workers=workers) as pool:
        total_accepted = sum(pool.map(run_worker, range(workers)))

    assert total_accepted == 10
    s = ledger.summary(GLOBAL_BUDGET_KEY)
    assert s["settled_usd"] == pytest.approx(1.00)
    assert s["committed_usd"] == pytest.approx(1.00)
    assert s["available_usd"] == pytest.approx(0.0)
    assert s["cap_breached"] is False
    assert s["counts"]["settled"] == 10


def test_01b_concurrent_partial_settlement_and_sub_budget_against_global_cap(tmp_path):
    ledger = SpendLedger(tmp_path / "spend.sqlite3")
    ledger.set_budget(GLOBAL_BUDGET_KEY, 0.50)
    ledger.set_budget("tenant-a", 0.50)
    ledger.set_budget("tenant-b", 0.50)
    barrier = Barrier(10)

    def compete(i: int):
        local = SpendLedger(tmp_path / "spend.sqlite3")
        bkey = "tenant-a" if i % 2 == 0 else "tenant-b"
        barrier.wait()
        try:
            r = _reserve(local, f"race-{i}", est=0.10, budget_key=bkey)
            return r.reservation_id
        except BudgetExceededError:
            return None

    with ThreadPoolExecutor(max_workers=10) as pool:
        winners = [x for x in pool.map(compete, range(10)) if x is not None]

    assert len(winners) == 5
    agg = ledger.summary(None)
    assert agg["cap_usd"] == pytest.approx(0.50)
    assert agg["reserved_usd"] == pytest.approx(0.50)
    assert agg["available_usd"] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# 2. HTTP 429 response (released unbilled)
# ---------------------------------------------------------------------------


def test_02_http_429_released_unbilled(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=0.20)
    r1 = _reserve(ledger, "k-429", est=0.15)
    out = ledger.settle(r1.reservation_id, http_status=429, error_code="rate_limited")
    assert out.status == "released_unbilled"
    assert out.state == "released_unbilled"
    assert out.actual_usd == 0.0
    assert out.halted is False

    s = ledger.summary(GLOBAL_BUDGET_KEY)
    assert s["committed_usd"] == 0.0
    assert s["released_unbilled_usd"] == pytest.approx(0.15)
    assert s["available_usd"] == pytest.approx(0.20)

    # Full capacity is available again after confirmed unbilled 429.
    r2 = _reserve(ledger, "k-after-429", est=0.20)
    assert r2.state == "reserved"


# ---------------------------------------------------------------------------
# 3. HTTP 200 with embedded error (unresolved, reservation held!)
# ---------------------------------------------------------------------------


def test_03_http_200_with_embedded_error_is_unresolved(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    r1 = _reserve(ledger, "k-200-err", est=0.25)
    out = ledger.settle(
        r1.reservation_id,
        http_status=200,
        embedded_error=True,
        usage={"error": 500},
    )
    assert out.status == "unresolved"
    assert out.state == "unresolved"
    assert out.actual_usd is None
    assert out.halted is True

    s = ledger.summary(GLOBAL_BUDGET_KEY)
    assert s["unresolved_usd"] == pytest.approx(0.25)
    assert s["available_usd"] == pytest.approx(0.75)
    assert s["halted"] is True

    with pytest.raises((UnresolvedBillingError, LedgerHaltedError)):
        _reserve(ledger, "k-blocked", est=0.05)

    # Cannot silently release an unresolved reservation.
    with pytest.raises(UnresolvedBillingError):
        ledger.release_unbilled(r1.reservation_id, reason="http_429")


def test_03b_http_200_with_error_dict_in_usage_is_unresolved(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    r1 = _reserve(ledger, "k-200-usage-err", est=0.10)
    out = ledger.settle(
        r1.reservation_id,
        http_status=200,
        actual_usd=0.05,
        usage={"error": {"code": "upstream_fail"}, "input_tokens": 10},
    )
    assert out.state == "unresolved"
    assert out.actual_usd is None
    assert out.error_code == "http_200_embedded_error"


# ---------------------------------------------------------------------------
# 4. Timeout after dispatch (unresolved, reservation held!)
# ---------------------------------------------------------------------------


def test_04_timeout_after_dispatch_holds_reservation(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=0.50)
    r1 = _reserve(ledger, "k-timeout", est=0.20)

    # Attempting to release_unbilled for a timeout must be rejected.
    with pytest.raises(InvalidRequestError):
        ledger.release_unbilled(r1.reservation_id, reason="timeout_after_dispatch")

    out = ledger.mark_unresolved(r1.reservation_id, error_code="timeout_after_dispatch")
    assert out.status == "unresolved"
    assert out.state == "unresolved"
    assert out.actual_usd is None
    assert out.halted is True

    s = ledger.summary(GLOBAL_BUDGET_KEY)
    assert s["unresolved_usd"] == pytest.approx(0.20)
    assert s["reserved_usd"] == 0.0
    assert s["available_usd"] == pytest.approx(0.30)

    with pytest.raises((UnresolvedBillingError, LedgerHaltedError)):
        _reserve(ledger, "k-next", est=0.05)


# ---------------------------------------------------------------------------
# 5. Missing usage (unresolved!)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("usage", [None, {}, {"is_byok": False}])
def test_05_missing_usage_marks_unresolved(tmp_path, usage):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    r = _reserve(ledger, "k-missing", est=0.12)
    out = ledger.settle(r.reservation_id, actual_usd=0.05, usage=usage)
    assert out.state == "unresolved"
    assert out.actual_usd is None
    assert out.error_code == "missing_usage"
    assert ledger.summary(GLOBAL_BUDGET_KEY)["unresolved_usd"] == pytest.approx(0.12)


def test_05b_missing_cost_marks_unresolved(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    r = _reserve(ledger, "k-missing-cost", est=0.12)
    out = ledger.settle(r.reservation_id, actual_usd=None, usage={"input_tokens": 50, "output_tokens": 20})
    assert out.state == "unresolved"
    assert out.error_code == "missing_cost"
    assert out.actual_usd is None


# ---------------------------------------------------------------------------
# 6. Malformed usage (unresolved!)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_usage",
    [
        "not-a-dict",
        [1, 2, 3],
        42,
        {"input_tokens": "one hundred"},
        {"prompt_tokens_details": "bad"},
        {"input_tokens": {"nested": 5}},
        {"input_tokens": 12.5},
    ],
)
def test_06_malformed_usage_marks_unresolved(tmp_path, bad_usage):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    r = _reserve(ledger, "k-malformed", est=0.10)
    out = ledger.settle(r.reservation_id, actual_usd=0.05, usage=bad_usage)
    assert out.state == "unresolved"
    assert out.actual_usd is None
    assert out.error_code in ("malformed_usage", "invalid_usage_value", "usage_plaintext_rejected")
    assert ledger.summary(GLOBAL_BUDGET_KEY)["unresolved_usd"] == pytest.approx(0.10)


# ---------------------------------------------------------------------------
# 7. Invalid provider (rejected before reserve!)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_provider", ["", "   ", "evil-proxy", "unknown_llm", None, 123])
def test_07_invalid_provider_rejected_before_reserve(tmp_path, bad_provider):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    with pytest.raises(InvalidRequestError):
        _reserve(ledger, "k-bad-prov", provider=bad_provider)
    assert ledger.summary(GLOBAL_BUDGET_KEY)["counts"]["reserved"] == 0
    assert ledger.summary(GLOBAL_BUDGET_KEY)["committed_usd"] == 0.0


def test_07b_custom_provider_allowlist_and_no_substitution(tmp_path):
    ledger = SpendLedger(tmp_path / "strict.sqlite3", allowed_providers={"openrouter"})
    ledger.set_budget(GLOBAL_BUDGET_KEY, 1.00)
    with pytest.raises(InvalidRequestError):
        _reserve(ledger, "k-google-blocked", provider="google", model_id="gemini-3.5-flash-lite")

    r = _reserve(ledger, "k-or", provider="openrouter", model_id="openai/gpt-6-luna")
    # Silent provider or model substitution at settle time holds reservation as unresolved.
    out = ledger.settle(
        r.reservation_id,
        actual_usd=0.01,
        usage=_usage(10, 5),
        provider="google",
        model_id="openai/gpt-6-luna",
    )
    assert out.state == "unresolved"
    assert out.error_code == "provider_mismatch"


def test_07c_model_substitution_at_settle_is_unresolved(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    r = _reserve(ledger, "k-model-swap", model_id="openai/gpt-6-luna")
    out = ledger.settle(
        r.reservation_id,
        actual_usd=0.01,
        usage=_usage(10, 5),
        model_id="anthropic/claude-haiku-5.5",
    )
    assert out.state == "unresolved"
    assert out.error_code == "model_mismatch"


# ---------------------------------------------------------------------------
# 8. Negative or non-finite usage (NaN, Inf, -1, bool -> rejected/unresolved!)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_amount", [math.nan, math.inf, -math.inf, -1, -0.001, True, False, None, "0.1"])
def test_08_invalid_estimated_usd_rejected_at_reserve(tmp_path, bad_amount):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    with pytest.raises(InvalidRequestError):
        _reserve(ledger, "k-bad-est", est=bad_amount)
    assert ledger.summary(GLOBAL_BUDGET_KEY)["committed_usd"] == 0.0


@pytest.mark.parametrize("bad_val", [math.nan, math.inf, -math.inf, -1, True, False])
def test_08b_invalid_usage_and_actual_usd_mark_unresolved(tmp_path, bad_val):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    r1 = _reserve(ledger, "k-bad-actual", est=0.10)
    out1 = ledger.settle(r1.reservation_id, actual_usd=bad_val, usage=_usage(10, 5))
    assert out1.state == "unresolved"
    assert out1.error_code == "invalid_actual_usd"
    assert out1.actual_usd is None

    # Reserve r2 on a separate ledger so global halt from r1 is not conflated.
    ledger2 = SpendLedger(tmp_path / "spend2.sqlite3")
    ledger2.set_budget(GLOBAL_BUDGET_KEY, 1.00)
    r2 = _reserve(ledger2, "k-bad-tok", est=0.10)
    out2 = ledger2.settle(r2.reservation_id, actual_usd=0.02, usage={"input_tokens": bad_val, "output_tokens": 5})
    assert out2.state == "unresolved"
    assert out2.error_code == "invalid_usage_value"
    assert out2.actual_usd is None


# ---------------------------------------------------------------------------
# 9. Duplicate reconciliation (idempotent, zero double charge!)
# ---------------------------------------------------------------------------


def test_09_duplicate_reconciliation_is_idempotent(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    r1 = _reserve(ledger, "k-dup-settle", est=0.10)
    first = ledger.settle(r1.reservation_id, actual_usd=0.07, usage=_usage(100, 50), event_id="ev-1")
    second = ledger.settle(r1.reservation_id, actual_usd=0.07, usage=_usage(100, 50), event_id="ev-2")
    third = ledger.settle(r1.reservation_id, actual_usd=0.09, usage=_usage(200, 50), event_id="ev-1")

    assert first.status == "settled"
    assert second.status == "already_settled"
    assert third.status == "already_settled"
    assert ledger.summary(GLOBAL_BUDGET_KEY)["settled_usd"] == pytest.approx(0.07)
    assert len(ledger.settlement_events(r1.reservation_id)) == 1

    # Duplicate release_unbilled
    r2 = _reserve(ledger, "k-dup-429", est=0.10)
    rel1 = ledger.release_unbilled(r2.reservation_id, reason="http_429", event_id="rel-1")
    rel2 = ledger.release_unbilled(r2.reservation_id, reason="http_429", event_id="rel-2")
    assert rel1.status == "released_unbilled"
    assert rel2.status == "already_released"
    assert len(ledger.settlement_events(r2.reservation_id)) == 1

    # Duplicate reserve with same idempotency key returns existing without double-reserving.
    r1_again = _reserve(ledger, "k-dup-settle", est=0.10)
    assert r1_again.already_existed is True
    assert r1_again.reservation_id == r1.reservation_id
    with pytest.raises(IdempotencyConflictError):
        _reserve(ledger, "k-dup-settle", est=0.20)


# ---------------------------------------------------------------------------
# 10. Crash during settlement (reopen + recover_on_restart keeps held!)
# ---------------------------------------------------------------------------


def test_10_crash_during_settlement_recovers_as_unresolved(tmp_path):
    now = [1000.0]
    ledger1 = _ledger(tmp_path, cap_usd=1.00, clock=lambda: now[0])
    r_done = _reserve(ledger1, "k-done", est=0.10, worker_id="w-1")
    ledger1.settle(r_done.reservation_id, actual_usd=0.06, usage=_usage(50, 20))
    r_orphaned = _reserve(ledger1, "k-orphaned", est=0.25, worker_id="w-dead")
    r_alive = _reserve(ledger1, "k-alive", est=0.10, worker_id="w-live")

    # Simulate process restart by reopening a brand new SpendLedger instance.
    now[0] = 1060.0
    ledger2 = SpendLedger(tmp_path / "spend.sqlite3", clock=lambda: now[0])
    recovered = ledger2.recover_on_restart(active_worker_ids=("w-live",))
    assert recovered == [r_orphaned.reservation_id]

    assert ledger2.get_reservation(r_done.reservation_id).state == "settled"
    assert ledger2.get_reservation(r_orphaned.reservation_id).state == "unresolved"
    assert ledger2.get_reservation(r_orphaned.reservation_id).error_code == "worker_restart_orphaned"
    assert ledger2.get_reservation(r_alive.reservation_id).state == "reserved"

    s = ledger2.summary(GLOBAL_BUDGET_KEY)
    assert s["settled_usd"] == pytest.approx(0.06)
    assert s["unresolved_usd"] == pytest.approx(0.25)
    assert s["reserved_usd"] == pytest.approx(0.10)
    assert s["halted"] is True

    # New dispatch is blocked because orphaned entry became unresolved (never silently released).
    with pytest.raises((UnresolvedBillingError, LedgerHaltedError)):
        _reserve(ledger2, "k-blocked-after-crash", est=0.05)


# ---------------------------------------------------------------------------
# 11. Billing exceeding expected reservation (overrun recorded accurately, halts!)
# ---------------------------------------------------------------------------


def test_11_billing_exceeding_reservation_records_overrun_and_halts(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=0.50)
    r = _reserve(ledger, "k-overrun", est=0.10)
    out = ledger.settle(r.reservation_id, actual_usd=0.65, usage=_usage(5000, 2000))
    assert out.status == "overrun"
    assert out.state == "overrun"
    assert out.actual_usd == pytest.approx(0.65)
    assert out.halted is True
    assert out.cap_breached is True

    s = ledger.summary(GLOBAL_BUDGET_KEY)
    assert s["overrun_usd"] == pytest.approx(0.65)
    assert s["committed_usd"] == pytest.approx(0.65)
    assert s["over_cap_usd"] == pytest.approx(0.15)
    assert s["available_usd"] == 0.0
    assert s["cap_breached"] is True
    assert s["halted"] is True

    # Future dispatch halted even after reopening the DB.
    reopened = SpendLedger(tmp_path / "spend.sqlite3")
    with pytest.raises(LedgerHaltedError):
        _reserve(reopened, "k-after-overrun", est=0.01)


def test_11b_overrun_below_cap_still_halts(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=1.00)
    r = _reserve(ledger, "k-small-overrun", est=0.10)
    out = ledger.settle(r.reservation_id, actual_usd=0.12, usage=_usage(500, 200))
    assert out.state == "overrun"
    assert out.actual_usd == pytest.approx(0.12)
    assert out.halted is True
    assert out.cap_breached is False
    with pytest.raises(LedgerHaltedError):
        _reserve(ledger, "k-blocked-after-small-overrun", est=0.05)


# ---------------------------------------------------------------------------
# 12. Restart with unresolved ledger entries (preserved, blocks new dispatch!)
# ---------------------------------------------------------------------------


def test_12_restart_with_unresolved_blocks_new_dispatch(tmp_path):
    ledger1 = _ledger(tmp_path, cap_usd=1.00, halt_on_unresolved=True)
    r = _reserve(ledger1, "k-unres-persist", est=0.20)
    ledger1.mark_unresolved(r.reservation_id, error_code="timeout_after_dispatch")

    # Reopen from disk; unresolved entry persists and blocks dispatch.
    ledger2 = SpendLedger(tmp_path / "spend.sqlite3", halt_on_unresolved=True)
    s = ledger2.summary(GLOBAL_BUDGET_KEY)
    assert s["unresolved_usd"] == pytest.approx(0.20)
    assert s["halted"] is True
    with pytest.raises((UnresolvedBillingError, LedgerHaltedError)):
        _reserve(ledger2, "k-new-after-restart", est=0.05)

    # Explicit operator reconciliation unblocks only after clearing all unresolved rows.
    resolved = ledger2.resolve_unresolved(
        r.reservation_id,
        evidence_code="provider-receipt-42",
        confirmed_actual_usd=0.18,
    )
    assert resolved.status == "settled"
    assert resolved.halted is False
    r_ok = _reserve(ledger2, "k-new-after-reconcile", est=0.05)
    assert r_ok.state == "reserved"


# ---------------------------------------------------------------------------
# Separate accounting, no auto budget increase, zero plaintext leak
# ---------------------------------------------------------------------------


def test_separate_accounting_writer_embedding_engines_categories(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=2.00)
    entries = [
        ("ninai-sem", "writer", "ninai", "semantic", "openrouter", "openai/gpt-6-luna", 0.10, 0.04),
        ("ninai-epi", "writer", "ninai", "episodic", "openrouter", "deepseek/deepseek-v4.1-flash-1214", 0.10, 0.05),
        ("ninai-proc", "writer", "ninai", "procedural", "google", "gemini-3.5-flash-lite", 0.10, 0.03),
        ("mem0-native-w", "writer", "mem0_native", "native", "openai", "gpt-4o-mini", 0.15, 0.11),
        ("mem0-custom-all", "writer", "mem0_custom", "all", "openrouter", "meta/muse-ember-1.1", 0.12, 0.08),
        ("embed-1", "embedding", "ninai", "all", "google", "gemini-embedding-2", 0.05, 0.01),
        ("embed-mem0", "embedding", "mem0_native", "native", "google", "gemini-embedding-2", 0.05, 0.02),
    ]
    for key, kind, eng, cat, prov, model, est, act in entries:
        r = _reserve(
            ledger,
            key,
            est=est,
            kind=kind,
            engine=eng,
            category=cat,
            provider=prov,
            model_id=model,
        )
        ledger.settle(r.reservation_id, actual_usd=act, usage=_usage(100, 20))

    s = ledger.summary(GLOBAL_BUDGET_KEY)
    assert s["settled_usd"] == pytest.approx(0.34)
    assert s["by_kind"]["writer"]["settled_usd"] == pytest.approx(0.31)
    assert s["by_kind"]["embedding"]["settled_usd"] == pytest.approx(0.03)
    assert s["by_engine"]["ninai"]["settled_usd"] == pytest.approx(0.13)
    assert s["by_engine"]["mem0_native"]["settled_usd"] == pytest.approx(0.13)
    assert s["by_engine"]["mem0_custom"]["settled_usd"] == pytest.approx(0.08)
    assert s["by_category"]["semantic"]["settled_usd"] == pytest.approx(0.04)
    assert s["by_category"]["episodic"]["settled_usd"] == pytest.approx(0.05)
    assert s["by_category"]["procedural"]["settled_usd"] == pytest.approx(0.03)
    assert s["by_category"]["native"]["settled_usd"] == pytest.approx(0.13)
    assert s["by_category"]["all"]["settled_usd"] == pytest.approx(0.09)
    assert s["by_provider"]["openrouter"]["settled_usd"] == pytest.approx(0.17)
    assert s["by_provider"]["google"]["settled_usd"] == pytest.approx(0.06)
    assert s["by_provider"]["openai"]["settled_usd"] == pytest.approx(0.11)


def test_no_auto_budget_increase(tmp_path):
    ledger = _ledger(tmp_path, cap_usd=0.50)
    with pytest.raises(BudgetCapError):
        ledger.set_budget(GLOBAL_BUDGET_KEY, 0.51)
    # Tightening is allowed.
    tightened = ledger.set_budget(GLOBAL_BUDGET_KEY, 0.25)
    assert tightened["cap_usd"] == pytest.approx(0.25)
    with pytest.raises(BudgetCapError):
        ledger.set_budget(GLOBAL_BUDGET_KEY, 0.30)


def test_zero_plaintext_stored_in_sqlite(tmp_path):
    secret = "My private birth date is 1992-05-14 in Chennai"
    ledger = _ledger(tmp_path, cap_usd=1.00)
    r = _reserve(ledger, "k-privacy", est=0.10)
    out = ledger.settle(
        r.reservation_id,
        actual_usd=0.02,
        usage={"input_tokens": 50, "content": secret},
    )
    assert out.state == "unresolved"
    assert out.error_code == "usage_plaintext_rejected"

    with pytest.raises(InvalidRequestError):
        ledger.mark_unresolved(r.reservation_id, error_code=secret)

    # Confirm the raw SQLite file bytes never contain the plaintext secret.
    raw = (tmp_path / "spend.sqlite3").read_bytes()
    assert secret.encode() not in raw
    conn = sqlite3.connect(tmp_path / "spend.sqlite3")
    try:
        dump = "\n".join(conn.iterdump())
    finally:
        conn.close()
    assert secret not in dump
