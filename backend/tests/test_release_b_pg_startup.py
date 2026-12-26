"""Release B in production keeps everything in Postgres: what start-up requires, what it refuses, and proof that
it never opens a local store (no SQLite file, no data directory, no Mem0 history folder, no mounted disk)."""
from __future__ import annotations

import asyncio
from contextlib import closing
import base64
import logging
import os
import sqlite3
from pathlib import Path

import pytest

from app.companion import release_b_bootstrap as boot
from app.companion import release_b_pg
from app.config import settings
from app.routes import release_b_config

KEY = base64.b64encode(b"k" * 32).decode()
STORES = [
    ("app.companion.gateway.ledger", "SpendingLedger"),
    ("app.companion.agent_config", "AgentConfigStore"),
    ("app.companion.release_b_engines.secrets", "EncryptedSecretBackend"),
    ("app.companion.release_b_engines.jobs", "JobQueue"),
    ("app.companion.release_b_engines.upkeep", "UpkeepStore"),
    ("app.companion.lifecycle.forgetting", "ForgettingStore"),
    ("app.companion.lifecycle.sharing", "SharingStore"),
    ("app.companion.lifecycle.runtime_router", "MemoryPauseTracker"),
    ("app.companion.migration.service", "MigrationService"),
]


class StubEngine:
    """Start-up only needs an engine to exist and close; no memory is read or written here."""
    closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def production(monkeypatch, tmp_path):
    for name in ("ANRIL_RELEASE_B_DATA_DIR", "ANRIL_RELEASE_B_CONFIG_DB", "ANRIL_RELEASE_B_MIGRATION_DB",
                 "MEM0_HISTORY_ROOT", "MEM0_QDRANT_URL", "MEM0_STORAGE_ENV", "ANRIL_RELEASE_B_STORAGE",
                 "ANRIL_MEM0_NATIVE_AGENTS", "ENVIRONMENT", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANRIL_ENV", "production")
    monkeypatch.setenv(boot.RUNTIME_FLAG, "1")
    monkeypatch.setenv("ANRIL_RELEASE_B_SECRET_KEY", KEY)
    monkeypatch.setattr(settings, "database_url", None)
    release_b_config.set_config_store_for_tests(None)
    release_b_config.set_migration_service_for_tests(None)
    monkeypatch.chdir(tmp_path)
    yield tmp_path
    asyncio.run(boot.stop())
    release_b_config.set_config_store_for_tests(None)
    release_b_config.set_migration_service_for_tests(None)


@pytest.fixture
def pg_database(pg_cluster, monkeypatch, production):
    name = pg_cluster.new_database()
    monkeypatch.setattr(settings, "database_url", pg_cluster.dsn(name))
    yield pg_cluster, name
    release_b_pg.close_all()
    pg_cluster.drop(name)


def test_production_without_database_url_refuses_to_start(production):
    with pytest.raises(boot.ReleaseBStartupError, match="DATABASE_URL"):
        boot.start(False, engines={"mem0_oss": StubEngine()})
    assert boot.services() is None


def test_production_refuses_a_database_without_the_schema(pg_database):
    cluster, name = pg_database
    cluster.psql(name, "-c", "DROP SCHEMA release_b CASCADE")
    with pytest.raises(boot.ReleaseBStartupError, match="schema 'release_b' is missing"):
        boot.start(False, engines={"mem0_oss": StubEngine()})


def test_production_refuses_a_missing_or_older_version(pg_database):
    cluster, name = pg_database
    cluster.psql(name, "-c", "DELETE FROM release_b.schema_version WHERE component = 'queue'")
    with pytest.raises(boot.ReleaseBStartupError, match="component 'queue' is at version missing"):
        boot.start(False, engines={"mem0_oss": StubEngine()})
    queue_version = release_b_pg.EXPECTED_VERSIONS["queue"]
    cluster.psql(name, "-c",
                 f"INSERT INTO release_b.schema_version (component, version) VALUES ('queue', {queue_version})")
    ledger_version = release_b_pg.EXPECTED_VERSIONS["ledger"]
    cluster.psql(name, "-c", f"UPDATE release_b.schema_version SET version = {ledger_version - 1}"
                 " WHERE component = 'ledger'")
    release_b_pg.close_all()
    with pytest.raises(boot.ReleaseBStartupError,
                       match=f"component 'ledger' is at version {ledger_version - 1}, this server needs {ledger_version}"):
        boot.start(False, engines={"mem0_oss": StubEngine()})


def test_production_refuses_the_wrong_role(pg_database, monkeypatch):
    cluster, name = pg_database
    superuser = release_b_pg.PgTarget(cluster.dsn(name), role=None)
    monkeypatch.setattr(boot, "storage_target", lambda: superuser)
    with pytest.raises(boot.ReleaseBStartupError, match="non-owner, NOBYPASSRLS role"):
        boot.start(False, engines={"mem0_oss": StubEngine()})


def test_production_local_storage_mode_is_refused(production, monkeypatch):
    monkeypatch.setenv("ANRIL_RELEASE_B_STORAGE", "local")
    with pytest.raises(boot.ReleaseBStartupError, match="Postgres"):
        boot.start(False, engines={"mem0_oss": StubEngine()})


def test_start_or_stay_off_says_why_in_the_log_and_never_uses_a_file(production, caplog):
    caplog.set_level(logging.ERROR)
    assert boot.start_or_stay_off(False) is None
    assert "DATABASE_URL" in caplog.text and "NOT started" in caplog.text
    assert list(production.iterdir()) == []                 # nothing was created anywhere in the working folder


def test_production_needs_no_disk_data_dir_history_root_or_qdrant(pg_database, monkeypatch):
    """Nothing but DATABASE_URL: the old disk, data-dir, mount and Mem0 folder requirements are gone."""
    tmp = Path(os.getcwd())            # the fixture's empty working folder
    def no_sqlite(*a, **k):
        raise AssertionError(f"production opened a local SQLite file: {a[:1]}")
    monkeypatch.setattr(sqlite3, "connect", no_sqlite)
    monkeypatch.setattr(boot.os.path, "ismount", lambda p: pytest.fail("a mount point was consulted"))
    svc = boot.start(False, engines={"mem0_oss": StubEngine()})
    try:
        assert svc is not None and svc.pg is not None and svc.data_dir is None
        assert boot.services() is svc and boot.has_turn_records()
        assert svc.tasks == []
        assert svc.ledger.recover_on_restart() is not None
        assert list(tmp.iterdir()) == []                      # still nothing on this server's disk
    finally:
        asyncio.run(boot.stop())


@pytest.mark.parametrize("module, name", STORES)
def test_every_store_refuses_a_local_file_in_production(production, module, name, tmp_path):
    import importlib
    cls = getattr(importlib.import_module(module), name)
    args = (tmp_path / f"{name}.sqlite3",) if name != "EncryptedSecretBackend" else (tmp_path / "s.sqlite3", b"k" * 32)
    with pytest.raises(boot.ReleaseBStartupError, match="refused in production"):
        cls(*args)
    assert list(tmp_path.glob("*.sqlite3")) == []


def test_production_never_opens_a_local_store_even_with_the_old_disk_settings(pg_database, monkeypatch, tmp_path):
    """Old disk-era environment left behind is ignored: the data dir, config file and Mem0 folder are not touched."""
    disk = tmp_path / "old-disk"
    monkeypatch.setenv("ANRIL_RELEASE_B_DATA_DIR", str(disk))
    monkeypatch.setenv("ANRIL_RELEASE_B_CONFIG_DB", str(disk / "config.sqlite3"))
    monkeypatch.setenv("ANRIL_RELEASE_B_MIGRATION_DB", str(disk / "migration.sqlite3"))
    monkeypatch.setenv("MEM0_HISTORY_ROOT", str(disk / "history"))
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("a local SQLite file was opened"))
    svc = boot.start(False, engines={"mem0_oss": StubEngine()})
    try:
        assert svc.data_dir is None and not disk.exists()
    finally:
        asyncio.run(boot.stop())


def test_settings_routes_use_postgres_in_production_and_refuse_when_it_is_not_ready(pg_database):
    cluster, name = pg_database
    store = release_b_config.get_config_store()
    assert store.has_agent_configs("tenant-a") is False
    release_b_config.set_config_store_for_tests(None)
    cluster.psql(name, "-c", "DROP SCHEMA release_b CASCADE")
    with pytest.raises(boot.ReleaseBStartupError):
        release_b_config.get_config_store()


def test_native_postgres_startup_and_migration_journal_without_disk(pg_database, monkeypatch):
    """Use the native engine and HTTP route wiring, not the stub used in the settings checks."""
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("SQLite opened"))
    svc = boot.start(False)
    try:
        assert svc.pg is not None and svc.data_dir is None
        runner = release_b_config._live_runner(svc)
        assert runner.ctx.config_target == svc.pg
        with closing(runner._importer()):
            assert list(Path.cwd().iterdir()) == []
    finally:
        asyncio.run(boot.stop())


def test_legacy_hosts_cannot_open_local_storage_on_render(production, monkeypatch):
    from app.companion.memory_v3 import pilot, mem0_host
    monkeypatch.setenv("ANRIL_MEMORY_DIR", str(production / "old"))
    monkeypatch.setenv("MEM0_HISTORY_ROOT", str(production / "history"))
    for host in (pilot, mem0_host):
        with pytest.raises(boot.ReleaseBStartupError):
            host.start(False)
    assert not list(production.iterdir())


def test_production_card_copy_refused_before_loading_any_facts(production, monkeypatch):
    from fastapi import HTTPException
    monkeypatch.setattr(release_b_config, "_running_services", lambda: pytest.fail("accessed legacy source"))
    with pytest.raises(HTTPException) as error:
        asyncio.run(release_b_config.prepare_live_migration("tenant", "agent", admin={}))
    assert error.value.status_code == 409
    assert error.value.detail["code"] == "chat_replay_required"


def test_memory_lab_uses_pg_even_with_legacy_file_setting(pg_database, production, monkeypatch):
    from app.companion import memory_lab
    monkeypatch.setenv("MEMORY_LAB_V2", "1")
    monkeypatch.setenv("MEMORY_LAB_V2_DB", str(production / "old.db"))
    memory_lab.configure_release_b_store(None)
    try:
        store = memory_lab.get_release_b_store()
        assert store is not None
        assert store.list_records(tenant_id="empty") == []
        assert not list(production.iterdir())
    finally:
        memory_lab.configure_release_b_store(None)


def test_legacy_string_target_cannot_select_qdrant_in_production(production):
    from app.companion.release_b_engines.mem0_engine import Mem0ReleaseBEngine
    with pytest.raises(RuntimeError, match="Legacy Qdrant"):
        Mem0ReleaseBEngine.open_production("production")


@pytest.mark.asyncio
async def test_scheduler_retries_spending_recovery_and_holds_only_disconnected_owners(pg_database, monkeypatch, caplog):
    from app.companion.gateway.ledger import SpendingLedger

    cluster, name = pg_database
    target = release_b_pg.PgTarget(cluster.dsn(name))
    disconnected, active, legacy = (SpendingLedger(target) for _ in range(3))
    disconnected.configure_budget("tenant-1", daily_limit_pico=10_000)

    def book(ledger, key):
        return ledger.reserve(idempotency_key=key, tenant_id="tenant-1", agent_id="agent-1", request_id=key,
                              role="reply", provider="openrouter", route_id="openrouter", model_id="model-1",
                              funding_source="anril_managed", estimated_pico=1_000).reservation_id

    disconnected.start_reservation_ownership()
    active.start_reservation_ownership()
    try:
        orphan, live, unowned = book(disconnected, "orphan"), book(active, "live"), book(legacy, "unowned")
        monkeypatch.setattr(boot, "SPEND_RECOVERY_EVERY_SECONDS", 0.02)
        svc = boot.start(True, engines={"mem0_oss": StubEngine()})
        assert svc.ledger.get_reservation(orphan).state == "reserved"
        assert any(task.get_name() == "release-b-spend-recovery" for task in svc.tasks)
        disconnected.close()

        recovered = asyncio.Event()
        event_loop = asyncio.get_running_loop()
        original = svc.ledger.recover_on_restart
        attempts = 0

        def recover(**kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("synthetic recovery failure")
            result = original(**kwargs)
            if orphan in result:
                event_loop.call_soon_threadsafe(recovered.set)
            return result

        monkeypatch.setattr(svc.ledger, "recover_on_restart", recover)
        await asyncio.wait_for(recovered.wait(), timeout=5)
        assert svc.ledger.get_reservation(orphan).state == "unresolved"
        assert svc.ledger.get_reservation(live).state == "reserved"
        assert svc.ledger.get_reservation(unowned).state == "reserved"
        assert svc.ledger.summary("tenant-1")["daily_committed_pico"] == 3_000
        assert "periodic spending recovery failed (RuntimeError)" in caplog.text
    finally:
        disconnected.close()
        active.close()
        await boot.stop()


def test_startup_replay_failure_clears_postgres_stores_before_closing(pg_database, monkeypatch):
    from app.companion import memory_lab

    monkeypatch.setenv("MEMORY_LAB_V2", "1")

    class CacheCheckingEngine(StubEngine):
        def close(self):
            assert release_b_config._store_instance is None
            assert memory_lab._release_b_store is None
            super().close()

    def fail_replay(svc):
        assert release_b_config._store_instance is svc.config_store
        assert memory_lab.get_release_b_store() is not None
        raise RuntimeError("synthetic forgetting replay failure")

    engine = CacheCheckingEngine()
    monkeypatch.setattr(boot, "_replay_forgetting", fail_replay)
    with pytest.raises(RuntimeError, match="synthetic forgetting replay failure"):
        boot.start(False, engines={"mem0_oss": engine})
    assert engine.closed
    assert boot.services() is None


def test_native_save_interrupted_before_queue_receipt_is_held_after_restart(pg_database, monkeypatch):
    from app.companion.release_b_engines.contract import Exchange, Owner
    from tests.test_release_b_startup import NOW, Network, _configure, _start

    monkeypatch.setenv("ANRIL_RELEASE_B_EMBED_USD_PER_1M", "0.20")
    net = Network()
    svc = _start(net)
    _configure(svc)
    owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
    eff = svc.config_store.resolve_effective(owner.tenant_id, owner.agent_id)
    for exchange_id, fact in (("interrupted", "Enjoys filter coffee"), ("next", "Likes classical music")):
        saved = Exchange(exchange_id, f"FACT[{fact}]", "Noted.", NOW, "Asia/Kolkata", NOW.date().isoformat())
        assert svc.service.record(eff, owner, saved, flush_now=True) == "queued"

    native = svc.engines["mem0_oss"]
    save = native._save_one

    def interrupt_after_native_write(*args, **kwargs):
        assert save(*args, **kwargs)[0] == "stored"
        raise SystemExit("worker interrupted before saving the queue receipt")

    with monkeypatch.context() as patch:
        patch.setattr(native, "_save_one", interrupt_after_native_write)
        with pytest.raises(SystemExit, match="before saving the queue receipt"):
            svc.service.run_once("interrupted-worker")

    assert svc.jobs.turn_states(owner.tenant_id, owner.agent_id, ["interrupted", "next"]) == {
        "interrupted": "writing",
    }
    assert [row.text for row in native.list_records(owner)] == ["Enjoys filter coffee"]

    asyncio.run(boot.stop())
    svc = _start(net)
    svc.jobs._conn.execute("UPDATE rb_jobs SET lease_until=0 WHERE lease_owner=?", ("interrupted-worker",))
    prior = len(net.requests)
    assert svc.service.run_once("replacement-worker").status == "stored"
    assert svc.jobs.turn_states(owner.tenant_id, owner.agent_id, ["interrupted", "next"]) == {
        "interrupted": "uncertain", "next": "learned",
    }
    assert {row.text for row in svc.engines["mem0_oss"].list_records(owner)} == {
        "Enjoys filter coffee", "Likes classical music",
    }
    writers = [r for r in net.requests[prior:] if not r["url"].endswith(":embedContent")]
    assert len(writers) == 1
    assert svc.jobs.parked(owner.tenant_id)[0]["code"] == "interrupted_write"
