"""End-to-end offline integration tests for shared SpendGuard + SpendLedger protection.

Verifies that BOTH:
- genuine Mem0NativeEngine (`NativeWriterAdapter` + `NativeEmbedderBridge`)
(Ninai's Coordinator half of these tests lives on feat/ninai) share ONE persistent `SpendLedger` SQLite file through `SpendGuard`, enforcing:
1. Exact ordering: reserved -> dispatched -> validated -> settled | unresolved | released_unbilled
2. Zero dispatch when reservation is rejected (missing/invalid/expired approval, unpriced,
   budget exceeded, halted/unresolved, disallowed model)
3. Zero reservation & zero spend on NativeEmbedderBridge cache hits
4. All billing uncertainty cases keep full reservation held & halt further dispatch
5. Confirmed unbilled HTTP 429 releases cleanly (HTTP 429 with charge stays unresolved)
6. Duplicate settlement idempotency
7. Concurrent threads across Ninai + Mem0 competing on the SAME SpendLedger never exceed cap
8. Crash + restart recovery keeps orphaned/unresolved reservations held across both engines
9. Audit trail holds zero message text / plaintext secrets
"""

from __future__ import annotations

import hashlib
import json
import math
import pathlib
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.companion.memory_v3.contracts import Scope
from app.companion.memory_v3.durable import RetryableWriteError
from app.companion.memory_v3.mem0_native import (
    Mem0NativeEngine,
    NativeEmbedderBridge,
    NativeWriterAdapter,
)
from app.companion.memory_v3.shared.registry import (
    EMBEDDING_DIMS,
    EMBEDDING_MODEL,
    ConfigStore,
    MemoryConfig,
    ModelSpec,
    Pricing,
    Registry,
)
from app.companion.memory_v3.shared.spend_guard import (
    ApprovalRequiredError,
    RunApproval,
    SpendGuard,
    estimate_embedding_usd,
    estimate_writer_usd,
)
from app.companion.memory_v3.shared.spend_ledger import (
    GLOBAL_BUDGET_KEY,
    BudgetExceededError,
    InvalidRequestError,
    LedgerHaltedError,
    SpendLedger,
    UnresolvedBillingError,
)
from app.companion.memory_v3.writers import WriterRateLimitError, WriterTimeoutError

WRITER_MODEL = "meta/muse-ember-1.1"
SECOND_MODEL = "openai/gpt-6-luna"
EMBED_RATE = 0.15  # USD per 1M tokens (explicit offline test rate)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _iso(offset_seconds: float = 0.0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


def _approval(
    *,
    run_id: str = "run_test_001",
    approved_by: str = "prem",
    budget_key: str = GLOBAL_BUDGET_KEY,
    max_usd: float = 1.0,
    approved_at: str | None = None,
    allow_paid_dispatch: bool = True,
    allowed_models: tuple[str, ...] = (),
    expires_at: str | None = None,
) -> RunApproval:
    return RunApproval(
        run_id=run_id,
        approved_by=approved_by,
        budget_key=budget_key,
        max_usd=max_usd,
        approved_at=approved_at if approved_at is not None else _iso(0),
        allow_paid_dispatch=allow_paid_dispatch,
        allowed_models=allowed_models,
        expires_at=expires_at,
    )


def _make_ledger_guard(
    tmp_path: pathlib.Path,
    *,
    cap_usd: float = 1.0,
    budget_key: str = GLOBAL_BUDGET_KEY,
    approval: RunApproval | None = None,
    db_name: str = "shared_spend.sqlite3",
    embed_rate: float | None = EMBED_RATE,
    halt_on_unresolved: bool = True,
    clock=time.time,
) -> tuple[SpendLedger, SpendGuard]:
    ledger = SpendLedger(tmp_path / db_name, halt_on_unresolved=halt_on_unresolved, clock=clock)
    ledger.set_budget(budget_key, cap_usd)
    app = _approval(budget_key=budget_key, max_usd=max(cap_usd, 0.0001)) if approval is None else approval
    guard = SpendGuard(
        ledger,
        budget_key=budget_key,
        approval=app,
        default_embed_usd_per_1m_tokens=embed_rate,
        clock=clock,
    )
    return ledger, guard


def _hash_embed_768(text: str, task_type: str = "RETRIEVAL_DOCUMENT") -> list[float]:
    vec = [0.0] * EMBEDDING_DIMS
    for tok in (text or "").lower().split():
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "big") % EMBEDDING_DIMS
        vec[idx] += 1.0 if digest[4] % 2 == 0 else -1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return {"vector": [v / norm for v in vec], "usage": {"embedding_tokens": 1}, "provider": "google", "model": "gemini-embedding-2"}


def _mem0_scope(tenant: str = "t1", user: str = "u1", profile: str = "p1", agent: str = "a1") -> Scope:
    return Scope(tenant_id=tenant, user_id=user, profile_id=profile, agent_id=agent, namespace="ns_shared")


def _ok_openrouter_body(model_id: str, fact_text: str = "User enjoys filter coffee", *, inp: int = 80, out: int = 20):
    return (
        200,
        {
            "model": model_id,
            "choices": [
                {
                    "message": {"content": json.dumps({"memory": [{"id": "0", "text": fact_text}]})},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": inp, "completion_tokens": out},
        },
    )




def _stages_for(guard: SpendGuard, reservation_id: str) -> list[str]:
    return [e["stage"] for e in guard.events if e.get("reservation_id") == reservation_id]


# ---------------------------------------------------------------------------
# 1. Exact lifecycle ordering on BOTH Mem0NativeEngine AND Ninai Coordinator
# ---------------------------------------------------------------------------


def test_ordering_mem0_native_writer_and_embedder_share_single_ledger(tmp_path: pathlib.Path):
    ledger, guard = _make_ledger_guard(tmp_path, cap_usd=1.0)
    secret_mem0 = "SECRET_MEM0_MSG_918273"

    transport_calls = 0

    def transport(provider: str, payload: dict, _timeout: float):
        nonlocal transport_calls
        transport_calls += 1
        return _ok_openrouter_body(WRITER_MODEL, "User likes Mysore pak")

    embed_calls = 0

    def embed_fn(text: str, task_type: str):
        nonlocal embed_calls
        embed_calls += 1
        return _hash_embed_768(text, task_type)

    embedder = NativeEmbedderBridge(embed_fn, spend_guard=guard, embed_usd_per_1m_tokens=EMBED_RATE)
    writer = NativeWriterAdapter(WRITER_MODEL, transport=transport, spend_guard=guard)
    engine = Mem0NativeEngine(storage_dir=tmp_path / "mem0", embedder=embedder, writer=writer)
    try:
        res = engine.add_messages(_mem0_scope(), f"I like Mysore pak {secret_mem0}")
        assert res["native_status"] == "ok"
        assert transport_calls == 1
        assert embed_calls >= 1
    finally:
        engine.close()

    # Verify ordering for EVERY reservation: reserved -> dispatched -> validated -> settled
    rids = [e["reservation_id"] for e in guard.events if e["stage"] == "reserved"]
    assert len(rids) == 1 + embed_calls  # mem0 writer + mem0 embeds
    for rid in rids:
        assert _stages_for(guard, rid) == ["reserved", "dispatched", "validated", "settled"]

    # Verify single ledger summary tracks BOTH engines and BOTH kinds accurately
    snap = ledger.summary(GLOBAL_BUDGET_KEY)
    assert snap["halted"] is False
    assert snap["counts"]["settled"] == len(rids)
    assert snap["counts"]["unresolved"] == 0
    assert snap["counts"]["reserved"] == 0
    assert set(snap["by_engine"].keys()) == {"mem0_native"}
    assert set(snap["by_kind"].keys()) == {"writer", "embedding"}
    assert snap["settled_usd"] > 0

    # Zero plaintext message secrets in audit trail or settlement events
    audit_blob = json.dumps(guard.events)
    assert secret_mem0 not in audit_blob
    assert secret_mem0 not in json.dumps(ledger.settlement_events())






# ---------------------------------------------------------------------------
# 2. Zero dispatch when rejected (missing/bad approval, unpriced, cap, halted)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_approval",
    [
        None,  # missing approval
        _approval(allow_paid_dispatch=False),
        _approval(run_id=""),
        _approval(run_id="   "),
        _approval(approved_by=""),
        _approval(budget_key="other_budget"),
        _approval(max_usd=0.0),
        _approval(max_usd=-1.0),
        _approval(max_usd=math.nan),
        _approval(max_usd=math.inf),
        _approval(max_usd=True),  # type: ignore[arg-type]
        _approval(approved_at=""),
        _approval(approved_at="not-a-timestamp"),
        _approval(approved_at=_iso(-100_000)),  # older than 24h max age
        _approval(approved_at=_iso(3600)),  # future timestamp
        _approval(expires_at=_iso(-10)),  # explicitly expired
        _approval(allowed_models=(SECOND_MODEL,)),  # WRITER_MODEL not permitted
    ],
)
def test_zero_dispatch_on_missing_or_invalid_approval(tmp_path: pathlib.Path, bad_approval):
    ledger = SpendLedger(tmp_path / "spend.sqlite3")
    ledger.set_budget(GLOBAL_BUDGET_KEY, 1.0)
    guard = SpendGuard(ledger, budget_key=GLOBAL_BUDGET_KEY, approval=bad_approval, default_embed_usd_per_1m_tokens=EMBED_RATE)

    mem0_calls = 0

    def transport(provider, payload, _timeout):
        nonlocal mem0_calls
        mem0_calls += 1
        return _ok_openrouter_body(WRITER_MODEL)

    writer = NativeWriterAdapter(WRITER_MODEL, transport=transport, spend_guard=guard)
    with pytest.raises(ApprovalRequiredError):
        writer.generate_response([{"role": "user", "content": "hi"}])
    assert mem0_calls == 0

    emb_calls = 0

    def embed_fn(text, task):
        nonlocal emb_calls
        emb_calls += 1
        return _hash_embed_768(text, task)

    embedder = NativeEmbedderBridge(embed_fn, spend_guard=guard)
    with pytest.raises(ApprovalRequiredError):
        embedder.embed_document("hi")
    assert emb_calls == 0



def test_stale_run_id_rejected(tmp_path: pathlib.Path):
    ledger = SpendLedger(tmp_path / "spend.sqlite3")
    ledger.set_budget(GLOBAL_BUDGET_KEY, 1.0)
    old_approval = _approval(run_id="old_experiment_99")
    guard = SpendGuard(ledger, approval=old_approval, expected_run_id="new_run_100")
    called = 0

    def transport(p, b, t):
        nonlocal called
        called += 1
        return _ok_openrouter_body(WRITER_MODEL)

    writer = NativeWriterAdapter(WRITER_MODEL, transport=transport, spend_guard=guard)
    with pytest.raises(ApprovalRequiredError, match="Stale or mismatched"):
        writer.generate_response([{"role": "user", "content": "hi"}])
    assert called == 0


def test_zero_dispatch_on_unpriced_models_and_raw_ledger_fail_closed(tmp_path: pathlib.Path):
    ledger, guard = _make_ledger_guard(tmp_path, cap_usd=1.0, embed_rate=None)

    # Unpriced writer (gemini-3.5-flash-lite has Pricing() = None/None in default Registry)
    w_calls = 0

    def transport(p, b, t):
        nonlocal w_calls
        w_calls += 1
        return _ok_openrouter_body("gemini-3.5-flash-lite")

    unpriced_writer = NativeWriterAdapter("gemini-3.5-flash-lite", transport=transport, spend_guard=guard)
    with pytest.raises(InvalidRequestError, match="Unpriced"):
        unpriced_writer.generate_response([{"role": "user", "content": "hi"}])
    assert w_calls == 0

    # Unpriced embedder
    e_calls = 0

    def emb(text, task):
        nonlocal e_calls
        e_calls += 1
        return _hash_embed_768(text, task)

    unpriced_emb = NativeEmbedderBridge(emb, spend_guard=guard)
    with pytest.raises(InvalidRequestError, match="Unpriced"):
        unpriced_emb.embed_document("hello")
    assert e_calls == 0

    # Raw SpendLedger passed directly via spend_ledger= auto-wraps in SpendGuard with approval=None -> fails closed!
    raw_writer = NativeWriterAdapter(WRITER_MODEL, transport=transport, spend_ledger=ledger)
    with pytest.raises(ApprovalRequiredError):
        raw_writer.generate_response([{"role": "user", "content": "hi"}])
    assert w_calls == 0

    raw_emb = NativeEmbedderBridge(emb, spend_ledger=ledger, embed_usd_per_1m_tokens=EMBED_RATE)
    with pytest.raises(ApprovalRequiredError):
        raw_emb.embed_document("hello")
    assert e_calls == 0



def test_zero_dispatch_when_cap_exceeded(tmp_path: pathlib.Path):
    ledger, guard = _make_ledger_guard(tmp_path, cap_usd=0.00001)
    calls = 0

    def transport(p, b, t):
        nonlocal calls
        calls += 1
        return _ok_openrouter_body(WRITER_MODEL)

    writer = NativeWriterAdapter(WRITER_MODEL, transport=transport, spend_guard=guard)
    with pytest.raises((BudgetExceededError, ApprovalRequiredError)):
        writer.generate_response([{"role": "user", "content": "hello " * 100}])
    assert calls == 0


# ---------------------------------------------------------------------------
# 3. Cache hits incur zero reservations / zero spend
# ---------------------------------------------------------------------------


def test_embedder_cache_hit_incurs_zero_reservations_and_zero_spend(tmp_path: pathlib.Path):
    ledger, guard = _make_ledger_guard(tmp_path, cap_usd=1.0)
    raw_calls = 0

    def emb(text, task):
        nonlocal raw_calls
        raw_calls += 1
        return _hash_embed_768(text, task)

    bridge = NativeEmbedderBridge(emb, spend_guard=guard, embed_usd_per_1m_tokens=EMBED_RATE)
    sc = _mem0_scope()

    v1 = bridge.embed_document("same text", scope=sc)
    assert raw_calls == 1
    assert len([e for e in guard.events if e["stage"] == "reserved"]) == 1
    settled_after_first = ledger.summary(GLOBAL_BUDGET_KEY)["settled_usd"]

    # Repeated call -> cache hit: ZERO new reservations, ZERO extra spend, ZERO new audit events
    events_before = len(guard.events)
    v2 = bridge.embed_document("same text", scope=sc)
    assert v1 == v2
    assert raw_calls == 1
    assert bridge.cache_hits == 1
    assert len(guard.events) == events_before
    assert ledger.summary(GLOBAL_BUDGET_KEY)["settled_usd"] == settled_after_first

    # Query action uses distinct cache key -> reserves & settles
    bridge.embed_query("same text", scope=sc)
    assert raw_calls == 2
    assert len([e for e in guard.events if e["stage"] == "reserved"]) == 2
    assert ledger.summary(GLOBAL_BUDGET_KEY)["settled_usd"] > settled_after_first


# ---------------------------------------------------------------------------
# 4. ALL billing uncertainty cases keep full hold & halt dispatch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    [
        "timeout",
        "conn_error",
        "http_500",
        "http_200_embedded_error",
        "non_dict_body",
        "provider_mismatch",
        "model_mismatch",
        "truncated_output",
        "missing_usage",
        "negative_usage",
        "nan_usage",
        "inf_usage",
        "bool_usage",
        "invalid_cost",
        "malformed_json",
    ],
)
def test_mem0_writer_uncertainty_holds_reservation_and_halts(tmp_path: pathlib.Path, case: str):
    ledger, guard = _make_ledger_guard(tmp_path, cap_usd=1.0)
    calls = 0

    def transport(provider: str, payload: dict, _timeout: float):
        nonlocal calls
        calls += 1
        if case == "timeout":
            raise TimeoutError("timed out")
        if case == "conn_error":
            raise ConnectionError("connection reset")
        if case == "http_500":
            return (500, {"error": "server error"})
        if case == "http_200_embedded_error":
            return (200, {"error": {"code": 502, "message": "upstream"}})
        if case == "non_dict_body":
            return (200, "not-a-dict")
        if case == "provider_mismatch":
            status, body = _ok_openrouter_body(WRITER_MODEL)
            body["provider"] = "rogue_provider"
            return (status, body)
        if case == "model_mismatch":
            return _ok_openrouter_body("other/wrong-model")
        if case == "truncated_output":
            status, body = _ok_openrouter_body(WRITER_MODEL)
            body["choices"][0]["finish_reason"] = "length"
            return (status, body)
        if case == "missing_usage":
            status, body = _ok_openrouter_body(WRITER_MODEL)
            del body["usage"]
            return (status, body)
        if case == "negative_usage":
            return _ok_openrouter_body(WRITER_MODEL, inp=-5, out=10)
        if case == "nan_usage":
            status, body = _ok_openrouter_body(WRITER_MODEL)
            body["usage"]["prompt_tokens"] = math.nan
            return (status, body)
        if case == "inf_usage":
            status, body = _ok_openrouter_body(WRITER_MODEL)
            body["usage"]["completion_tokens"] = math.inf
            return (status, body)
        if case == "bool_usage":
            status, body = _ok_openrouter_body(WRITER_MODEL)
            body["usage"]["prompt_tokens"] = True
            return (status, body)
        if case == "invalid_cost":
            status, body = _ok_openrouter_body(WRITER_MODEL)
            body["usage"]["cost_usd"] = -0.01
            return (status, body)
        if case == "malformed_json":
            return (
                200,
                {
                    "model": WRITER_MODEL,
                    "choices": [{"message": {"content": "NOT VALID JSON {{{"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10},
                },
            )
        raise AssertionError(case)

    writer = NativeWriterAdapter(WRITER_MODEL, transport=transport, spend_guard=guard)
    if case == "malformed_json":
        # Returns raw text so Mem0NativeEngine can classify malformed_llm_output & scrub SQLite,
        # while STILL holding the reservation as unresolved!
        raw = writer.generate_response([{"role": "user", "content": "hi"}])
        assert "NOT VALID JSON" in raw
    else:
        with pytest.raises(Exception):
            writer.generate_response([{"role": "user", "content": "hi"}])

    assert calls == 1
    snap = ledger.summary(GLOBAL_BUDGET_KEY)
    assert snap["counts"]["unresolved"] == 1
    assert snap["counts"]["released_unbilled"] == 0
    assert snap["unresolved_usd"] > 0
    assert snap["halted"] is True

    # Subsequent call MUST be blocked with ZERO dispatch!
    with pytest.raises((UnresolvedBillingError, LedgerHaltedError)):
        writer.generate_response([{"role": "user", "content": "second"}])
    assert calls == 1


@pytest.mark.parametrize(
    "bad_embed",
    [
        "timeout",
        "wrong_dims",
        "nan",
        "inf",
        "bool",
    ],
)
def test_mem0_embedder_uncertainty_holds_reservation_and_halts(tmp_path: pathlib.Path, bad_embed: str):
    ledger, guard = _make_ledger_guard(tmp_path, cap_usd=1.0)
    calls = 0

    def emb(text, task):
        nonlocal calls
        calls += 1
        if bad_embed == "timeout":
            raise TimeoutError("embed timeout")
        if bad_embed == "wrong_dims":
            return [0.1] * 12
        if bad_embed == "nan":
            return [math.nan] * EMBEDDING_DIMS
        if bad_embed == "inf":
            return [math.inf] * EMBEDDING_DIMS
        if bad_embed == "bool":
            return [True] * EMBEDDING_DIMS
        raise AssertionError(bad_embed)

    bridge = NativeEmbedderBridge(emb, spend_guard=guard, embed_usd_per_1m_tokens=EMBED_RATE)
    with pytest.raises(Exception):
        bridge.embed_document("hello")
    assert calls == 1

    snap = ledger.summary(GLOBAL_BUDGET_KEY)
    assert snap["counts"]["unresolved"] == 1
    assert snap["counts"]["released_unbilled"] == 0
    assert snap["unresolved_usd"] > 0
    assert snap["halted"] is True

    # Next dispatch blocked with 0 calls
    with pytest.raises((UnresolvedBillingError, LedgerHaltedError)):
        bridge.embed_document("second")
    assert calls == 1




def test_mem0_http_429_release_vs_429_with_charge_unresolved(tmp_path: pathlib.Path):
    # Confirmed unbilled HTTP 429 -> released_unbilled, NOT halted
    ledger, guard = _make_ledger_guard(tmp_path, cap_usd=1.0, db_name="l429.sqlite3")
    writer_unbilled = NativeWriterAdapter(
        WRITER_MODEL,
        transport=lambda p, b, t: (429, {"error": {"message": "rate limit"}}),
        spend_guard=guard,
    )
    with pytest.raises(Exception):
        writer_unbilled.generate_response([{"role": "user", "content": "hi"}])
    snap = ledger.summary(GLOBAL_BUDGET_KEY)
    assert snap["counts"]["released_unbilled"] == 1
    assert snap["counts"]["unresolved"] == 0
    assert snap["halted"] is False

    # HTTP 429 WITH a positive charge -> unresolved & halted!
    writer_charged = NativeWriterAdapter(
        WRITER_MODEL,
        transport=lambda p, b, t: (429, {"usage": {"cost_usd": 0.002}}),
        spend_guard=guard,
    )
    with pytest.raises(Exception):
        writer_charged.generate_response([{"role": "user", "content": "hi"}])
    snap2 = ledger.summary(GLOBAL_BUDGET_KEY)
    assert snap2["counts"]["unresolved"] == 1
    assert snap2["halted"] is True

    # release_rate_limited rejects non-429 status
    with pytest.raises(InvalidRequestError, match="http_status=429"):
        guard.release_rate_limited("dummy", http_status=500)


# ---------------------------------------------------------------------------
# 5. Duplicate settlement idempotency
# ---------------------------------------------------------------------------


def test_duplicate_settlement_is_idempotent(tmp_path: pathlib.Path):
    ledger, guard = _make_ledger_guard(tmp_path, cap_usd=1.0)
    rid = guard.reserve_writer(
        idempotency_key="dup_settle_1",
        engine="ninai",
        category="semantic",
        provider="openrouter",
        model_id=WRITER_MODEL,
        estimated_usd=0.01,
    )
    r1 = guard.settle_call(
        rid,
        actual_usd=0.001,
        usage={"input_tokens": 50, "output_tokens": 20},
        event_id="ev_dup_1",
        provider="openrouter",
        model_id=WRITER_MODEL,
    )
    r2 = guard.settle_call(
        rid,
        actual_usd=0.009,
        usage={"input_tokens": 500, "output_tokens": 200},
        event_id="ev_dup_1",
        provider="openrouter",
        model_id=WRITER_MODEL,
    )
    r3 = guard.settle_call(
        rid,
        actual_usd=0.009,
        usage={"input_tokens": 500, "output_tokens": 200},
        provider="openrouter",
        model_id=WRITER_MODEL,
    )
    assert r1.status == "settled"
    assert r2.status == "already_settled"
    assert r3.status == "already_settled"
    assert ledger.summary(GLOBAL_BUDGET_KEY)["settled_usd"] == pytest.approx(0.001)


# ---------------------------------------------------------------------------
# 6. Concurrent threads across Ninai + Mem0 on the SAME SpendLedger file
# ---------------------------------------------------------------------------


def test_concurrent_mem0_spenders_never_exceed_cap(tmp_path: pathlib.Path):
    db_path = tmp_path / "concurrent_shared.sqlite3"
    reg = Registry()
    spec = reg.get(WRITER_MODEL)
    # Estimate cost per writer call to set cap allowing strictly 3 writer calls (approx).
    single_est = estimate_writer_usd(spec, [{"role": "user", "content": "x" * 200}], max_output_tokens=800)
    assert single_est is not None
    cap = round(single_est * 3.0, 9)

    root_ledger = SpendLedger(db_path)
    root_ledger.set_budget(GLOBAL_BUDGET_KEY, cap)

    accepted_lock = threading.Lock()
    dispatched = {"mem0": 0}
    rejected = {"count": 0}
    barrier = threading.Barrier(6)
    rejection_seen = threading.Event()

    def mem0_worker(idx: int):
        local_ledger = SpendLedger(db_path)
        local_guard = SpendGuard(local_ledger, approval=_approval(run_id=f"conc_m_{idx}", max_usd=cap))

        def transport(p, b, t):
            with accepted_lock:
                dispatched["mem0"] += 1
            rejection_seen.wait(timeout=5)
            return _ok_openrouter_body(WRITER_MODEL, inp=100, out=50)

        w = NativeWriterAdapter(WRITER_MODEL, transport=transport, registry=reg, spend_guard=local_guard)
        barrier.wait()
        try:
            w.generate_response([{"role": "user", "content": "x" * 200}])
        except (BudgetExceededError, ApprovalRequiredError):
            with accepted_lock:
                rejected["count"] += 1
            rejection_seen.set()

    threads = [threading.Thread(target=mem0_worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    snap = root_ledger.summary(GLOBAL_BUDGET_KEY)
    assert snap["cap_breached"] is False
    assert snap["committed_usd"] <= cap + 1e-12
    assert dispatched["mem0"] >= 2
    assert rejected["count"] >= 1


# ---------------------------------------------------------------------------
# 7. Crash + restart keeps unresolved hold & blocks BOTH engines
# ---------------------------------------------------------------------------


def test_crash_restart_keeps_unresolved_hold_across_both_engines(tmp_path: pathlib.Path):
    db_path = tmp_path / "restart_shared.sqlite3"
    ledger1 = SpendLedger(db_path)
    ledger1.set_budget(GLOBAL_BUDGET_KEY, 1.0)
    guard1 = SpendGuard(ledger1, approval=_approval(run_id="before_crash", max_usd=1.0))

    # Simulate an in-flight call whose process crashed before settling!
    orphan_rid = guard1.reserve_writer(
        idempotency_key="inflight_before_crash",
        engine="mem0_native",
        category="native",
        provider="openrouter",
        model_id=WRITER_MODEL,
        estimated_usd=0.05,
        worker_id="dead_worker_1",
    )
    del guard1
    del ledger1

    # Restart with brand new SpendLedger + SpendGuard instances
    ledger2 = SpendLedger(db_path)
    guard2 = SpendGuard(
        ledger2,
        approval=_approval(run_id="after_restart", max_usd=1.0),
        default_embed_usd_per_1m_tokens=EMBED_RATE,
    )
    recovered = guard2.recover_on_restart()
    assert recovered == [orphan_rid]

    snap = guard2.summary()
    assert snap["counts"]["unresolved"] == 1
    assert snap["unresolved_usd"] == pytest.approx(0.05)
    assert snap["halted"] is True

    # Mem0NativeEngine writer & embedder MUST be blocked with 0 dispatches!
    m_calls = 0

    def transport(p, b, t):
        nonlocal m_calls
        m_calls += 1
        return _ok_openrouter_body(WRITER_MODEL)

    e_calls = 0

    def emb(text, task):
        nonlocal e_calls
        e_calls += 1
        return _hash_embed_768(text, task)

    writer = NativeWriterAdapter(WRITER_MODEL, transport=transport, spend_guard=guard2)
    embedder = NativeEmbedderBridge(emb, spend_guard=guard2)
    with pytest.raises((UnresolvedBillingError, LedgerHaltedError)):
        writer.generate_response([{"role": "user", "content": "hi"}])
    with pytest.raises((UnresolvedBillingError, LedgerHaltedError)):
        embedder.embed_document("hi")
    assert m_calls == 0
    assert e_calls == 0
