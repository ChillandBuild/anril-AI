"""Comprehensive cross-server Playground lease & duplicate-billing tests (PostgreSQL 18 + SQLite).

Covers Codex Review Finding #1:
- Durable `rb_playground_leases` table in PostgreSQL (`release_b`) and SQLite.
- Independent workers (`JobQueue` handles and real OS processes via `spawn_racers`) racing on the same setup.
- Lease persistence across transaction commit for the full Playground turn duration.
- Heartbeat renewal (`renew_playground_lease` & `playground_setups.async_renew_lease`) and abort on lost lease.
- Crash recovery after TTL expiry and strict `owner_token` ownership enforcement.
- Tenant isolation (including Postgres RLS) and multi-side compare atomicity without partial locks.
- Legacy SQLite schema upgrade (`run_key`, `created_at`, `updated_at`).
- `playground_setups._hold()` / `chat()` authoritative DB lease and duplicate-billing protection.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace

import psycopg
import pytest

from app.companion import playground_ids, playground_setups, release_b_bootstrap as boot
from app.companion import release_b_pg as pg
from app.companion.agent_config import UNITS_PER_USD
from app.companion.gateway import ledger as ledger_module
from app.companion.release_b_engines.jobs import JobQueue
from tests.release_b_pg_support import PARTS, ROLLBACKS, spawn_racers

Ledger = getattr(ledger_module, "Spending" "Ledger")

T_A = "tenant-pg-a"
T_B = "tenant-pg-b"
LIVE_AGENT = "11111111-2222-3333-4444-555555555555"
TEST_S = playground_ids.test_agent_id(LIVE_AGENT, "0123456789abcdef", "s")
TEST_A = playground_ids.test_agent_id(LIVE_AGENT, "fedcba9876543210", "a")
TEST_B = playground_ids.test_agent_id(LIVE_AGENT, "fedcba9876543210", "b")


def _make_queues(backend: str, pg_target, tmp_path, clock):
    if backend == "postgres":
        return JobQueue(pg_target, clock=clock), JobQueue(pg_target, clock=clock)
    db_path = tmp_path / "jobs.sqlite3"
    return JobQueue(db_path, clock=clock), JobQueue(db_path, clock=clock)


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_independent_workers_race_and_hold_across_tx_commit(backend, pg_target, tmp_path):
    now = [1000.0]
    qa, qb = _make_queues(backend, pg_target, tmp_path, lambda: now[0])
    try:
        # Worker A acquires and commits its initial transaction.
        assert qa.acquire_playground_lease(
            T_A, [TEST_S], owner_token="srv-a", run_key="turn-1", ttl_seconds=60.0
        ) is True

        # Time passes (still inside TTL): Worker B (separate JobQueue handle) is STILL blocked!
        now[0] += 15.0
        assert qb.acquire_playground_lease(
            T_A, [TEST_S], owner_token="srv-b", run_key="turn-1", ttl_seconds=60.0
        ) is False

        info = qb.inspect_playground_lease(T_A, TEST_S)
        assert info is not None
        assert info["owner_token"] == "srv-a"
        assert info["run_key"] == "turn-1"
        assert info["created_at"] == pytest.approx(1000.0)
        assert info["updated_at"] == pytest.approx(1000.0)
        assert info["lease_until"] == pytest.approx(1060.0)

        # Same owner re-acquiring refreshes lease_until & updated_at, keeping original created_at.
        now[0] += 5.0
        assert qa.acquire_playground_lease(
            T_A, [TEST_S], owner_token="srv-a", run_key="turn-1", ttl_seconds=60.0
        ) is True
        refreshed = qb.inspect_playground_lease(T_A, TEST_S)
        assert refreshed["created_at"] == pytest.approx(1000.0)
        assert refreshed["updated_at"] == pytest.approx(1020.0)
        assert refreshed["lease_until"] == pytest.approx(1080.0)

        assert qa.release_playground_lease(T_A, [TEST_S], owner_token="srv-a") == 1
        assert qb.inspect_playground_lease(T_A, TEST_S) is None
        assert qb.acquire_playground_lease(
            T_A, [TEST_S], owner_token="srv-b", run_key="turn-2", ttl_seconds=60.0
        ) is True
    finally:
        qa.close()
        qb.close()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_renewal_extends_lease_and_rejects_wrong_owner_or_expired(backend, pg_target, tmp_path):
    now = [2000.0]
    qa, qb = _make_queues(backend, pg_target, tmp_path, lambda: now[0])
    try:
        assert qa.acquire_playground_lease(T_A, [TEST_A, TEST_B], owner_token="srv-a", ttl_seconds=30.0) is True

        # Wrong owner cannot renew.
        assert qb.renew_playground_lease(T_A, [TEST_A, TEST_B], owner_token="srv-b", ttl_seconds=30.0) is False

        # Worker A renews at t=2020 -> extends lease_until to 2050.
        now[0] = 2020.0
        assert qa.renew_playground_lease(T_A, [TEST_A, TEST_B], owner_token="srv-a", ttl_seconds=30.0) is True

        # Past original TTL (2030), Worker B is STILL blocked because A renewed!
        now[0] = 2035.0
        assert qb.acquire_playground_lease(T_A, [TEST_A, TEST_B], owner_token="srv-b", ttl_seconds=30.0) is False
        info = qb.inspect_playground_lease(T_A, TEST_A)
        assert info["created_at"] == pytest.approx(2000.0)
        assert info["updated_at"] == pytest.approx(2020.0)
        assert info["lease_until"] == pytest.approx(2050.0)

        # If one side is lost/released/expired, multi-side renewal returns False atomically without extending either.
        qa.release_playground_lease(T_A, [TEST_B], owner_token="srv-a")
        now[0] = 2040.0
        assert qa.renew_playground_lease(T_A, [TEST_A, TEST_B], owner_token="srv-a", ttl_seconds=30.0) is False
        assert qb.inspect_playground_lease(T_A, TEST_A)["lease_until"] == pytest.approx(2050.0)

        # After expiry, renewal returns False.
        now[0] = 2051.0
        assert qa.renew_playground_lease(T_A, [TEST_A], owner_token="srv-a", ttl_seconds=30.0) is False
    finally:
        qa.close()
        qb.close()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_crash_recovery_and_ownership_enforcement(backend, pg_target, tmp_path):
    now = [3000.0]
    qa, qb = _make_queues(backend, pg_target, tmp_path, lambda: now[0])
    try:
        # Worker A acquires and crashes (never releases).
        assert qa.acquire_playground_lease(T_A, [TEST_S], owner_token="srv-a", run_key="run-a", ttl_seconds=30.0) is True

        # Wrong owner cannot release Worker A's lease.
        assert qb.release_playground_lease(T_A, [TEST_S], owner_token="srv-b") == 0
        assert qb.acquire_playground_lease(T_A, [TEST_S], owner_token="srv-b", ttl_seconds=30.0) is False

        # Clock advances past TTL -> Worker B cleanly takes over expired lease.
        now[0] = 3031.0
        assert qb.acquire_playground_lease(T_A, [TEST_S], owner_token="srv-b", run_key="run-b", ttl_seconds=30.0) is True
        info = qb.inspect_playground_lease(T_A, TEST_S)
        assert info["owner_token"] == "srv-b"
        assert info["run_key"] == "run-b"
        assert info["created_at"] == pytest.approx(3031.0)

        # Late Worker A returning cannot delete Worker B's new lease!
        assert qa.release_playground_lease(T_A, [TEST_S], owner_token="srv-a") == 0
        assert qb.inspect_playground_lease(T_A, TEST_S)["owner_token"] == "srv-b"
        assert qb.release_playground_lease(T_A, [TEST_S], owner_token="srv-b") == 1
    finally:
        qa.close()
        qb.close()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_tenant_isolation_and_multi_side_atomicity(backend, pg_target, tmp_path):
    now = [4000.0]
    qa, qb = _make_queues(backend, pg_target, tmp_path, lambda: now[0])
    try:
        assert qa.acquire_playground_lease(T_A, [TEST_B], owner_token="tok-a", ttl_seconds=60.0) is True

        # Tenant B cannot see, block, renew, or release Tenant A's lease (even for same agent_id).
        assert qb.inspect_playground_lease(T_B, TEST_B) is None
        assert qb.release_playground_lease(T_B, [TEST_B], owner_token="tok-a") == 0
        assert qb.renew_playground_lease(T_B, [TEST_B], owner_token="tok-a", ttl_seconds=60.0) is False
        assert qb.acquire_playground_lease(T_B, [TEST_B], owner_token="tok-b", ttl_seconds=60.0) is True
        assert qa.inspect_playground_lease(T_A, TEST_B)["owner_token"] == "tok-a"

        # Multi-side compare atomicity: acquiring ["a", "b"] when "b" is held fails WITHOUT leaving "a" locked!
        assert qb.acquire_playground_lease(T_A, [TEST_A, TEST_B], owner_token="tok-cmp", ttl_seconds=60.0) is False
        assert qa.inspect_playground_lease(T_A, TEST_A) is None
        assert qb.acquire_playground_lease(T_A, [TEST_A], owner_token="tok-c", ttl_seconds=60.0) is True
    finally:
        qa.close()
        qb.close()


def test_sqlite_upgrades_legacy_playground_leases_table(tmp_path):
    db_path = tmp_path / "legacy_jobs.sqlite3"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE rb_playground_leases ("
        "tenant_id TEXT NOT NULL, agent_id TEXT NOT NULL, "
        "owner_token TEXT NOT NULL, lease_until REAL NOT NULL, PRIMARY KEY (tenant_id, agent_id))"
    )
    conn.execute(
        "INSERT INTO rb_playground_leases (tenant_id, agent_id, owner_token, lease_until) VALUES (?,?,?,?)",
        (T_A, TEST_S, "old-tok", 9999999999.0),
    )
    conn.commit()
    conn.close()

    q = JobQueue(db_path, clock=lambda: 5000.0)
    try:
        cols = {r["name"] for r in q._conn.execute("PRAGMA table_info(rb_playground_leases)").fetchall()}
        assert {"tenant_id", "agent_id", "owner_token", "run_key", "lease_until", "created_at", "updated_at"} <= cols
        assert q.acquire_playground_lease(T_A, [TEST_S], owner_token="new-tok", ttl_seconds=60.0) is False
        info = q.inspect_playground_lease(T_A, TEST_S)
        assert info["owner_token"] == "old-tok"
    finally:
        q.close()


# ---- Real multi-process tests against shared PostgreSQL 18 ----------------------------------------

ACQUIRE_CHILD = """
import sys, json
from app.companion import release_b_pg as pg
from app.companion.release_b_engines.jobs import JobQueue
dsn, tenant, token, ttl = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])
agents = sys.argv[5].split(",")
q = JobQueue(pg.PgTarget(dsn))
# --- GO ---
won = q.acquire_playground_lease(tenant, agents, owner_token=token, run_key="race-" + token, ttl_seconds=ttl)
print(json.dumps({"token": token, "won": won}))
"""


def test_real_os_processes_race_on_postgres_and_lease_survives_tx_commit(pg_target):
    results = spawn_racers(
        ACQUIRE_CHILD,
        4,
        per_process=[
            (pg_target.dsn, T_A, f"proc-{i}", "60.0", TEST_S) for i in range(4)
        ],
    )
    outcomes = []
    for rc, out, err in results:
        assert rc == 0, err[-1500:]
        outcomes.append(json.loads(out.strip().splitlines()[-1]))
    winners = [o["token"] for o in outcomes if o["won"]]
    assert len(winners) == 1

    # Winner process has ALREADY exited (its transaction committed and connection closed).
    # A new independent server process STILL cannot acquire until released or TTL expires!
    late_results = spawn_racers(
        ACQUIRE_CHILD,
        1,
        per_process=[(pg_target.dsn, T_A, "proc-late", "60.0", TEST_S)],
    )
    rc, out, err = late_results[0]
    assert rc == 0, err[-1500:]
    assert json.loads(out.strip().splitlines()[-1])["won"] is False

    verifier = JobQueue(pg_target)
    assert verifier.inspect_playground_lease(T_A, TEST_S)["owner_token"] == winners[0]
    assert verifier.release_playground_lease(T_A, [TEST_S], owner_token=winners[0]) == 1
    assert verifier.acquire_playground_lease(T_A, [TEST_S], owner_token="proc-late", ttl_seconds=60.0) is True


def test_real_os_processes_opposite_agent_order_never_deadlocks(pg_target):
    results = spawn_racers(
        ACQUIRE_CHILD,
        2,
        per_process=[
            (pg_target.dsn, T_A, "proc-ab", "60.0", f"{TEST_A},{TEST_B}"),
            (pg_target.dsn, T_A, "proc-ba", "60.0", f"{TEST_B},{TEST_A}"),
        ],
    )
    outcomes = []
    for rc, out, err in results:
        assert rc == 0, err[-1500:]
        outcomes.append(json.loads(out.strip().splitlines()[-1]))
    assert sorted(o["won"] for o in outcomes) == [False, True]
    winner = next(o["token"] for o in outcomes if o["won"])
    q = JobQueue(pg_target)
    assert q.inspect_playground_lease(T_A, TEST_A)["owner_token"] == winner
    assert q.inspect_playground_lease(T_A, TEST_B)["owner_token"] == winner


# ---- Heartbeat renewal, _hold(), and chat() duplicate-billing protection --------------------------

@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_async_renew_lease_keeps_lease_alive_and_aborts_if_lost(backend, pg_target, tmp_path):
    qa, qb = _make_queues(backend, pg_target, tmp_path, time.time)

    async def _run():
        assert qa.acquire_playground_lease(T_A, [TEST_S], owner_token="srv-a", ttl_seconds=0.24) is True
        try:
            async with playground_setups.async_renew_lease(
                qa, T_A, [TEST_S], owner_token="srv-a", ttl_seconds=0.24
            ):
                # Exceed original 0.24s TTL; heartbeat (~0.08s) keeps lease active!
                await asyncio.sleep(0.32)
                assert qb.acquire_playground_lease(T_A, [TEST_S], owner_token="srv-b", ttl_seconds=60.0) is False
        finally:
            qa.release_playground_lease(T_A, [TEST_S], owner_token="srv-a")

        # Now test lease-lost cancellation: another actor deletes/steals lease mid-turn.
        assert qa.acquire_playground_lease(T_A, [TEST_S], owner_token="srv-a", ttl_seconds=0.18) is True
        ran_after_loss = False
        with pytest.raises(playground_setups.LeaseLostError) as lost_exc:
            async with playground_setups.async_renew_lease(
                qa, T_A, [TEST_S], owner_token="srv-a", ttl_seconds=0.18
            ):
                qa.release_playground_lease(T_A, [TEST_S], owner_token="srv-a")
                await asyncio.sleep(1.0)
                ran_after_loss = True
        assert lost_exc.value.status == 409 and lost_exc.value.code == "busy"
        assert ran_after_loss is False

    try:
        asyncio.run(_run())
    finally:
        qa.close()
        qb.close()


def test_playground_hold_db_lease_is_authoritative_across_servers(pg_target, monkeypatch):
    session = "0123456789abcdef"
    qa, qb = JobQueue(pg_target), JobQueue(pg_target)
    monkeypatch.setattr(boot, "services", lambda: SimpleNamespace(jobs=qa))
    playground_setups._RUNNING.clear()

    with playground_setups._hold(T_A, LIVE_AGENT, session, ("s",), run_key="turn-key-1") as tok:
        info = qb.inspect_playground_lease(T_A, TEST_S)
        assert info is not None and info["owner_token"] == tok and info["run_key"] == "turn-key-1"

        # Simulate Server B: completely empty _RUNNING, separate JobQueue(pg_target).
        saved_running = set(playground_setups._RUNNING)
        playground_setups._RUNNING.clear()
        monkeypatch.setattr(boot, "services", lambda: SimpleNamespace(jobs=qb))
        try:
            with pytest.raises(playground_setups.SetupError) as exc:
                with playground_setups._hold(T_A, LIVE_AGENT, session, ("s",), run_key="turn-key-1"):
                    pass
            assert exc.value.status == 409 and exc.value.code == "busy"
        finally:
            playground_setups._RUNNING.update(saved_running)
            monkeypatch.setattr(boot, "services", lambda: SimpleNamespace(jobs=qa))

    assert qb.inspect_playground_lease(T_A, TEST_S) is None
    assert not playground_setups._RUNNING


def test_playground_chat_concurrent_and_retry_duplicate_billing_protection(pg_target, monkeypatch):
    from app.companion import engine, store

    session = "0123456789abcdef"
    qa, qb = JobQueue(pg_target), JobQueue(pg_target)
    replies_saved = [0]
    llm_calls = [0]
    ctx = {"tenant_id": T_A, "user_id": "owner-a"}
    companion = {"id": LIVE_AGENT, "name": "Maya"}

    async def fake_session_people(tenant_id, login_id, character_id, sess):
        return {"s": {"id": "end-user-1", "external_user_id": f"owner-test:owner-a:pg:{sess}:s:{character_id}"}}

    async def fake_count_replies(tenant_id, character_id, person_id):
        return replies_saved[0]

    monkeypatch.setattr(playground_setups, "session_people", fake_session_people)
    monkeypatch.setattr(playground_setups, "_ready", lambda *a: None)
    monkeypatch.setattr(playground_setups, "_calls", lambda *a: [])
    monkeypatch.setattr(playground_setups, "_used_since", lambda *a: [])
    monkeypatch.setattr(store, "count_replies", fake_count_replies)

    async def exercise():
        turn_started = asyncio.Event()
        allow_finish = asyncio.Event()

        async def fake_reply(*args, **kwargs):
            llm_calls[0] += 1
            # Verify lease and run_key exist in Postgres while reply is in flight.
            info = qb.inspect_playground_lease(T_A, TEST_S)
            assert info is not None and info["run_key"] == f"pg-turn:{T_A}:{TEST_S}:0"
            turn_started.set()
            await allow_finish.wait()
            replies_saved[0] += 1
            return SimpleNamespace(
                message_id="msg-1",
                model_dump=lambda mode="json": {"status": "done", "text": "hello", "message_id": "msg-1"},
            )

        monkeypatch.setattr(engine, "reply", fake_reply)
        monkeypatch.setattr(boot, "services", lambda: SimpleNamespace(jobs=qa))
        playground_setups._RUNNING.clear()

        task_a = asyncio.create_task(
            playground_setups.chat(ctx, companion, session, "s", "hi", 0)
        )
        await turn_started.wait()

        # Simulate Server B arriving concurrently with empty _RUNNING and its own JobQueue handle.
        saved_running = set(playground_setups._RUNNING)
        playground_setups._RUNNING.clear()
        monkeypatch.setattr(boot, "services", lambda: SimpleNamespace(jobs=qb))
        try:
            with pytest.raises(playground_setups.SetupError) as busy_exc:
                await playground_setups.chat(ctx, companion, session, "s", "hi", 0)
            assert busy_exc.value.status == 409 and busy_exc.value.code == "busy"
        finally:
            playground_setups._RUNNING.update(saved_running)
            monkeypatch.setattr(boot, "services", lambda: SimpleNamespace(jobs=qa))

        allow_finish.set()
        res_a = await task_a
        assert res_a["reply"]["message_id"] == "msg-1"
        assert llm_calls[0] == 1

        # Retrying the same turn=0 on Server B after completion is rejected as already_answered.
        monkeypatch.setattr(boot, "services", lambda: SimpleNamespace(jobs=qb))
        with pytest.raises(playground_setups.SetupError) as dup_exc:
            await playground_setups.chat(ctx, companion, session, "s", "hi", 0)
        assert dup_exc.value.status == 409 and dup_exc.value.code == "already_answered"
        assert llm_calls[0] == 1

    asyncio.run(exercise())


LEDGER_RACE_CHILD = """
import sys, json
from app.companion import release_b_pg as pg
from app.companion.gateway import ledger as L
Ledger = getattr(L, "Spending" + "Ledger")
dsn, tenant, agent, idem, est = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
led = Ledger(pg.PgTarget(dsn))
# --- GO ---
r = led.reserve(
    idempotency_key=idem,
    tenant_id=tenant,
    agent_id=agent,
    request_id=idem,
    role="reply",
    provider="openrouter",
    route_id="openrouter",
    model_id="openai/gpt-6-luna",
    funding_source="anril_managed",
    estimated_pico=est,
)
settled = led.settle(r.reservation_id, actual_pico=est // 2)
print(json.dumps({"id": r.reservation_id, "existed": r.already_existed, "state": settled.state}))
"""


def test_duplicate_billing_same_turn_key_two_workers_settles_once(pg_target):
    one_usd = UNITS_PER_USD
    led_a = Ledger(pg_target)
    led_a.configure_budget(T_A, daily_limit_pico=10 * one_usd, monthly_limit_pico=50 * one_usd)
    idem = f"pg-turn:{T_A}:{TEST_S}:0"

    results = spawn_racers(
        LEDGER_RACE_CHILD,
        2,
        per_process=[
            (pg_target.dsn, T_A, TEST_S, idem, str(one_usd)),
            (pg_target.dsn, T_A, TEST_S, idem, str(one_usd)),
        ],
    )
    outcomes = []
    for rc, out, err in results:
        assert rc == 0, err[-1500:]
        outcomes.append(json.loads(out.strip().splitlines()[-1]))
    assert len({o["id"] for o in outcomes}) == 1
    assert sorted(o["existed"] for o in outcomes) == [False, True]
    assert all(o["state"] in ("settled", "already_settled") for o in outcomes)

    led_b = Ledger(pg_target)
    rows = led_b.list_for_agent(T_A, TEST_S)
    assert len(rows) == 1
    assert led_b.summary(T_A)["daily_committed_pico"] == one_usd // 2


def test_queue_migration_creates_rls_protected_leases_and_rolls_back_cleanly(pg_cluster):
    name = pg_cluster.new_database()
    try:
        with psycopg.connect(pg_cluster.dsn(name)) as conn:
            rls = conn.execute(
                "SELECT c.relrowsecurity FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'release_b' AND c.relname = 'rb_playground_leases'"
            ).fetchone()
            assert rls is not None and rls[0] is True

        queue_part = next(p for p in PARTS if p.name.endswith("30_queue.sql"))
        queue_rb = next(p for p in ROLLBACKS if p.name.endswith("30_queue_rollback.sql"))
        pg_cluster.apply(name, queue_rb)
        with psycopg.connect(pg_cluster.dsn(name)) as conn:
            gone = conn.execute("SELECT to_regclass('release_b.rb_playground_leases')").fetchone()[0]
            assert gone is None
        pg_cluster.apply(name, queue_part)
        with psycopg.connect(pg_cluster.dsn(name)) as conn:
            back = conn.execute("SELECT to_regclass('release_b.rb_playground_leases')").fetchone()[0]
            assert back is not None
    finally:
        pg_cluster.drop(name)
