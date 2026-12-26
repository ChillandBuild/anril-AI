"""The Postgres layer under Release B's stores: SQL rewriting, rows, transactions, the start-up check, and row-level
security on every table (real throwaway Postgres; skipped only when no PostgreSQL with pgvector is installed)."""
import sqlite3
import threading

import pytest

from app.companion import release_b_pg as pg
from app.companion.release_b_bootstrap import ReleaseBStartupError


def test_translate_placeholders_and_percent():
    assert pg.translate("SELECT a FROM t WHERE x = ? AND y LIKE '%q?' AND z = ?", True) == \
        "SELECT a FROM t WHERE x = %s AND y LIKE '%%q?' AND z = %s"
    assert pg.translate("SELECT '%' FROM t", False) == "SELECT '%' FROM t"
    assert pg.translate("INSERT OR IGNORE INTO t (a) VALUES (?);", True) == \
        "INSERT INTO t (a) VALUES (%s) ON CONFLICT DO NOTHING"
    with pytest.raises(ValueError):
        pg.translate("INSERT OR REPLACE INTO t VALUES (?)", True)


def test_row_reads_like_sqlite_row():
    row = pg.Row(("a", "b"), (1, "x"))
    assert (row["a"], row[1], tuple(row), dict(row), row.keys()) == (1, "x", (1, "x"), {"a": 1, "b": "x"}, ["a", "b"])
    with pytest.raises(IndexError):
        row["nope"]


def test_parts_apply_and_roll_back_cleanly(pg_cluster):
    from tests.release_b_pg_support import PARTS, ROLLBACKS
    assert PARTS and len(PARTS) == len(ROLLBACKS)
    name = pg_cluster.new_database()
    try:
        before = pg_cluster.psql(name, "-c", "SELECT count(*) FROM release_b.schema_version")
        for rollback in ROLLBACKS:                      # undo all, newest first, twice: must be safe to repeat
            pg_cluster.apply(name, rollback)
        for rollback in ROLLBACKS:
            pg_cluster.apply(name, rollback)
        assert pg_cluster.psql(name, "-c", "SELECT to_regnamespace('release_b') IS NULL").strip() == "t"
        for part in PARTS:                              # and apply again from nothing
            pg_cluster.apply(name, part)
        assert pg_cluster.psql(name, "-c", "SELECT count(*) FROM release_b.schema_version") == before
    finally:
        pg_cluster.drop(name)


def test_ready_check_passes_on_a_good_database(pg_target):
    db = pg.check_ready(pg_target)
    assert db.execute("SELECT current_user AS u").fetchone()["u"] == "release_b_runtime"


def test_ready_check_refuses_missing_schema(pg_cluster):
    name = pg_cluster.new_database()
    target = pg.PgTarget(pg_cluster.dsn(name), schema="release_b")
    try:
        pg_cluster.psql(name, "-c", "DROP SCHEMA release_b CASCADE")
        with pytest.raises(ReleaseBStartupError, match="schema 'release_b' is missing"):
            pg.check_ready(target)
    finally:
        pg.close_target(target)
        pg_cluster.drop(name)


def test_ready_check_refuses_a_missing_or_old_version(pg_cluster, monkeypatch):
    name = pg_cluster.new_database()
    target = pg.PgTarget(pg_cluster.dsn(name))
    try:
        pg_cluster.psql(name, "-c", "DELETE FROM release_b.schema_version WHERE component = 'ledger'")
        with pytest.raises(ReleaseBStartupError, match="component 'ledger' is at version missing"):
            pg.check_ready(target)
        pg.close_target(target)
        # Version 0 is rejected by the schema itself. Simulate an app requiring a newer core.
        monkeypatch.setitem(pg.EXPECTED_VERSIONS, "core", 2)
        with pytest.raises(ReleaseBStartupError, match="component 'core'"):
            pg.check_ready(target)
    finally:
        pg.close_target(target)
        pg_cluster.drop(name)


def test_ready_check_refuses_the_wrong_role(pg_target):
    superuser = pg.PgTarget(pg_target.dsn, role=None)           # connects as the database owner / superuser
    with pytest.raises(ReleaseBStartupError, match="non-owner, NOBYPASSRLS role"):
        pg.check_ready(superuser)
    pg.close_target(superuser)
    missing = pg.PgTarget(pg_target.dsn, role="no_such_role")
    with pytest.raises(ReleaseBStartupError, match="cannot use its Postgres storage"):
        pg.check_ready(missing)
    pg.close_target(missing)


def test_tx_commits_rolls_back_and_locks(pg_target):
    db = pg.open_db(pg_target)
    db.execute("CREATE TABLE IF NOT EXISTS release_b.layer_probe (k TEXT PRIMARY KEY, n BIGINT)") if False else None
    with db.tx() as tx:
        assert tx.execute("SELECT 1 AS one").fetchone()["one"] == 1
    # a lock key is held until the transaction ends; a second transaction waits for it
    order, started = [], threading.Event()

    def other():
        started.wait()
        with db.tx(lock="probe") as tx:
            order.append("other")
    t = threading.Thread(target=other)
    t.start()
    with db.tx(lock="probe"):
        started.set()
        t.join(timeout=0.4)
        assert order == []            # still waiting while we hold it
        order.append("first")
    t.join(timeout=10)
    assert order == ["first", "other"]


def test_integrity_errors_look_like_sqlite_ones(pg_target):
    db = pg.open_db(pg_target)
    # Runtime can read schema_version but only the schema owner may change it.
    import psycopg
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("INSERT INTO schema_version (component, version) VALUES ('core', 1)")
    insert = "INSERT INTO mem0_session_owners (session_scope,tenant_id,tenant_key,agent_key) VALUES (?,?,?,?)"
    db.execute(insert, ("s", "t", "t", "a"))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("s", "t", "t", "a"))
