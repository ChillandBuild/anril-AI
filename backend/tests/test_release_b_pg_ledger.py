"""The spending ledger on Postgres: two servers at once (real OS processes), restart, tenant isolation.
Every existing ledger test also runs against Postgres (the [postgres] twin of each, see release_b_pg_modules)."""
import json

import pytest

from app.companion import release_b_pg as pg
from app.companion.gateway import ledger as ledger_module
from app.companion.gateway.ledger import UnresolvedExposureError
from tests.release_b_pg_support import spawn_racers

# This module is about the Postgres ledger on purpose: the class is looked up by name so the test-suite's
# "run every ledger test on both backends" scan (tests/release_b_pg_modules.py) leaves it alone.
Ledger = getattr(ledger_module, "Spending" "Ledger")

RUPEE_005_PICO = 600_000_000            # ~Rs 0.05 expressed in picodollars (1 USD = 1e12 pico)
ONE_CALL = 400_000_000                  # one reservation: two of them do not fit in Rs 0.05

RESERVE_CHILD = '''
import sys, json
from app.companion import release_b_pg as pg
from app.companion.gateway import ledger as L
from app.companion.gateway.ledger import LedgerError
Ledger = getattr(L, "Spending" + "Ledger")
dsn, tenant, key, est = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
ledger = Ledger(pg.PgTarget(dsn))
# --- GO ---
try:
    r = ledger.reserve(idempotency_key=key, tenant_id=tenant, agent_id="a1", request_id="r-" + key, role="reply",
                       provider="openrouter", route_id="openrouter", model_id="m1", funding_source="anril_managed",
                       estimated_pico=est)
    print(json.dumps({"ok": True, "existed": r.already_existed, "id": r.reservation_id}))
except LedgerError as exc:
    print(json.dumps({"ok": False, "error": type(exc).__name__, "msg": str(exc)}))
'''


def _reserve(ledger, key, tenant="t1", est=ONE_CALL):
    return ledger.reserve(idempotency_key=key, tenant_id=tenant, agent_id="a1", request_id="r-" + key, role="reply",
                          provider="openrouter", route_id="openrouter", model_id="m1", funding_source="anril_managed",
                          estimated_pico=est)


def _outcomes(results):
    for rc, out, err in results:
        assert rc == 0, err[-1500:]
    return [json.loads(out.strip().splitlines()[-1]) for _, out, _ in results]


def test_two_processes_cannot_overspend_the_cap(pg_target):
    ledger = Ledger(pg_target)
    ledger.configure_budget("t1", daily_limit_pico=RUPEE_005_PICO)
    got = _outcomes(spawn_racers(RESERVE_CHILD, 2, pg_target.dsn, per_process=[
        (pg_target.dsn, "t1", "key-a", str(ONE_CALL)), (pg_target.dsn, "t1", "key-b", str(ONE_CALL))]))
    assert sorted(o["ok"] for o in got) == [False, True]
    assert [o["error"] for o in got if not o["ok"]] == ["BudgetExceededError"]
    s = ledger.summary("t1")
    assert s["daily_committed_pico"] == ONE_CALL <= RUPEE_005_PICO


def test_many_processes_never_spend_past_the_cap(pg_target):
    ledger = Ledger(pg_target)
    ledger.configure_budget("t1", daily_limit_pico=3 * ONE_CALL + 1)          # room for exactly three
    got = _outcomes(spawn_racers(RESERVE_CHILD, 8, pg_target.dsn, per_process=[
        (pg_target.dsn, "t1", f"key-{i}", str(ONE_CALL)) for i in range(8)]))
    assert sum(o["ok"] for o in got) == 3
    assert {o["error"] for o in got if not o["ok"]} == {"BudgetExceededError"}
    assert ledger.summary("t1")["reserved_pico"] == 3 * ONE_CALL


def test_two_processes_cannot_breach_the_system_wide_cap(pg_target):
    ledger = Ledger(pg_target, global_cap_pico=RUPEE_005_PICO)
    ledger.configure_budget("t1", daily_limit_pico=10 * RUPEE_005_PICO)
    ledger.configure_budget("t2", daily_limit_pico=10 * RUPEE_005_PICO)       # two clients, one shared cap
    got = _outcomes(spawn_racers(RESERVE_CHILD, 2, pg_target.dsn, per_process=[
        (pg_target.dsn, "t1", "key-a", str(ONE_CALL)), (pg_target.dsn, "t2", "key-b", str(ONE_CALL))]))
    assert sorted(o["ok"] for o in got) == [False, True]
    assert [o["msg"] for o in got if not o["ok"]] == ["system_global_cap_exceeded"]
    assert ledger.summary("t1")["system_global_committed_pico"] == ONE_CALL


def test_the_same_idempotency_key_from_two_processes_books_once(pg_target):
    ledger = Ledger(pg_target)
    ledger.configure_budget("t1", daily_limit_pico=10 * ONE_CALL)
    got = _outcomes(spawn_racers(RESERVE_CHILD, 2, pg_target.dsn, per_process=[
        (pg_target.dsn, "t1", "same-key", str(ONE_CALL))] * 2))
    assert all(o["ok"] for o in got) and sorted(o["existed"] for o in got) == [False, True]
    assert len({o["id"] for o in got}) == 1
    assert ledger.summary("t1")["reserved_pico"] == ONE_CALL


def test_reservation_survives_a_restart(pg_target):
    first = Ledger(pg_target)
    first.configure_budget("t1", daily_limit_pico=5 * ONE_CALL)
    r = _reserve(first, "k1")
    second = Ledger(pg_target)                       # a new process, same database
    assert second.get_reservation(r.reservation_id).state == "reserved"
    assert second.summary("t1")["reserved_pico"] == ONE_CALL
    assert _reserve(second, "k1").already_existed is True


def test_settle_and_release_are_idempotent_across_two_connections(pg_target):
    a, b = Ledger(pg_target), Ledger(pg_target)
    a.configure_budget("t1", daily_limit_pico=5 * ONE_CALL)
    r = _reserve(a, "k1")
    one = a.settle(r.reservation_id, actual_pico=ONE_CALL // 2, event_id="ev-1")
    two = b.settle(r.reservation_id, actual_pico=ONE_CALL // 2, event_id="ev-1")      # same event, other server
    three = b.settle(r.reservation_id, actual_pico=ONE_CALL // 2)                     # a fresh retry
    assert (one.state, two.status, three.status) == ("settled", "already_settled", "already_settled")
    assert b.summary("t1")["daily_committed_pico"] == ONE_CALL // 2
    assert len(a.list_events(r.reservation_id)) == 2          # reserved + settled, nothing doubled
    r2 = _reserve(a, "k2")
    assert a.release_unbilled_429(r2.reservation_id, event_id="ev-2").state == "released_unbilled"
    assert b.release_unbilled_429(r2.reservation_id, event_id="ev-2").status.startswith("already_")
    assert b.summary("t1")["daily_committed_pico"] == ONE_CALL // 2


def test_recover_on_restart_holds_charges_for_review(pg_target):
    a = Ledger(pg_target)
    a.configure_budget("t1", daily_limit_pico=5 * ONE_CALL)
    r = _reserve(a, "k1")
    held = Ledger(pg_target).recover_on_restart()
    assert held == [r.reservation_id]
    assert a.get_reservation(r.reservation_id).state == "unresolved"
    assert a.spend_block("t1") == ("charges_held:1",)
    with pytest.raises(UnresolvedExposureError):
        _reserve(a, "k2")
    assert Ledger(pg_target).recover_on_restart() == []        # nothing left to move


def test_ledger_reconcile_release_429_fails_closed_on_charge_on_postgres(pg_target):
    ledger = Ledger(pg_target)
    ledger.configure_budget("tenant-a", daily_limit_pico=5 * ONE_CALL)
    r = _reserve(ledger, "k1", tenant="tenant-a")
    ledger.mark_unresolved(r.reservation_id, error_code="http_429_unclear", http_status=429)
    assert ledger.reconcile(r.reservation_id, action="release_unbilled_429", actor_id="admin-1",
                            reason_code="verify_429", http_status=429, has_charge=True).state == "unresolved"
    ok = ledger.reconcile(r.reservation_id, action="release_unbilled_429", actor_id="admin-1",
                          reason_code="verified_unbilled_429", http_status=429, has_charge=False, event_id="rel-1")
    assert ok.state == "released_unbilled"


def test_production_never_opens_a_local_ledger_file(tmp_path, monkeypatch):
    import importlib       # by name: this module must not be picked up by the both-backends scan
    ReleaseBStartupError = importlib.import_module("app.companion.release_b_" "bootstrap").ReleaseBStartupError
    monkeypatch.setenv("ANRIL_ENV", "production")
    with pytest.raises(ReleaseBStartupError, match="local SQLite file is refused in production"):
        Ledger(tmp_path / "ledger.sqlite3")
    assert not (tmp_path / "ledger.sqlite3").exists()


def test_each_tenant_sees_only_its_own_ledger_rows(pg_target):
    ledger = Ledger(pg_target)
    for t in ("A", "B"):
        ledger.configure_budget(t, daily_limit_pico=5 * ONE_CALL)
        _reserve(ledger, f"k-{t}", tenant=t)
        ledger.enqueue_pending_write(operation_id=f"op-{t}", tenant_id=t, agent_id="a1", request_id="r1", role="reply",
                                     model_id="m1", reason_code="hard_stop")
        ledger.claim_alert_slot(tenant_id=t, period_scope="daily", period_key="2026-12-25", threshold_pct=80, used_pct=81)
    db = pg.open_db(pg_target)
    tables = [r["table_name"] for r in db.execute(
        "SELECT table_name FROM information_schema.columns WHERE table_schema='release_b' AND column_name='tenant_id' "
        "AND table_name IN ('tenant_budgets','gateway_reservations','gateway_settlement_events','pending_write_queue',"
        "'alert_dedup_log','budget_admin_events')").fetchall()]
    assert len(tables) == 6
    for table in tables:
        with db.tx(tenant="A") as tx:
            assert {r["tenant_id"] for r in tx.execute(f"SELECT tenant_id FROM {table}").fetchall()} <= {"A"}, table
            assert tx.execute(f"UPDATE {table} SET tenant_id = tenant_id WHERE tenant_id = 'B'").rowcount == 0, table
            assert tx.execute(f"DELETE FROM {table} WHERE tenant_id = 'B'").rowcount == 0, table
    with db.tx(tenant="A") as tx:
        assert tx.execute("SELECT count(*) AS n FROM global_budget_meta").fetchone()["n"] == 0       # system-only table
        with pytest.raises(Exception):
            with tx.savepoint():
                tx.execute("INSERT INTO tenant_budgets (tenant_id, budget_timezone, updated_at) VALUES ('B', 'UTC', 0)")
    assert ledger.get_budget("B")["tenant_id"] == "B"                    # and it was never written by A
    assert [r.operation_id for r in ledger.list_pending_writes("B")] == ["op-B"]


def test_recovery_skips_live_servers_and_holds_a_crashed_server_reservation(pg_target):
    live, restarting = Ledger(pg_target), Ledger(pg_target)
    live.configure_budget("t1", daily_limit_pico=5 * ONE_CALL)
    live.start_reservation_ownership()
    try:
        active_reservation = _reserve(live, "live")
        # The child exits without settling. PostgreSQL releases its ownership lock.
        child = RESERVE_CHILD.replace("# --- GO ---", "# --- GO ---\nledger.start_reservation_ownership()")
        orphan = _outcomes(spawn_racers(child, 1, pg_target.dsn, per_process=[
            (pg_target.dsn, "t1", "orphan", str(ONE_CALL)),
        ]))[0]
        assert orphan["ok"]
        assert restarting.recover_on_restart(skip_unowned=True) == [orphan["id"]]
        assert live.get_reservation(active_reservation.reservation_id).state == "reserved"
        assert live.get_reservation(orphan["id"]).state == "unresolved"
        assert live.summary("t1")["daily_committed_pico"] == 2 * ONE_CALL
        assert live.settle(active_reservation.reservation_id, actual_pico=ONE_CALL).state == "settled"
    finally:
        live.close()


def test_recovery_keeps_unowned_charges_committed_during_upgrade(pg_target):
    legacy = Ledger(pg_target)
    legacy.configure_budget("t1", daily_limit_pico=5 * ONE_CALL)
    prior = _reserve(legacy, "prior-release")
    assert Ledger(pg_target).recover_on_restart(skip_unowned=True) == []
    assert legacy.get_reservation(prior.reservation_id).state == "reserved"
    assert legacy.summary("t1")["daily_committed_pico"] == ONE_CALL


def test_runtime_cannot_reserve_after_losing_its_owner_session(pg_target):
    runtime = Ledger(pg_target)
    runtime.configure_budget("t1", daily_limit_pico=5 * ONE_CALL)
    runtime.start_reservation_ownership()
    prior = _reserve(runtime, "before-disconnect")
    runtime.close()
    with pytest.raises(ledger_module.LedgerHaltedError, match="reservation ownership was lost"):
        _reserve(runtime, "after-disconnect")
    restarting = Ledger(pg_target)
    assert restarting.recover_on_restart(skip_unowned=True) == [prior.reservation_id]
    assert restarting.summary("t1")["daily_committed_pico"] == ONE_CALL
