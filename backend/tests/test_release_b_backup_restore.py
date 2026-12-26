"""Coordinated backup and restore of the Release B on-disk state, on the real stores and the real engine."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("mem0")

from app.companion import release_b_backup as rbb
from app.companion import release_b_bootstrap as boot
from app.companion.agent_config import UNITS_PER_USD
from app.companion.release_b_engines.contract import Exchange, Owner
from app.companion.release_b_engines.jobs import JobQueue
from app.companion.release_b_pg_restore import capture_backup, restore_backup
from tests.test_release_b_gateway import ADMIN, _policy
from tests.test_release_b_pg_restore import drill as _postgres_archive_drill  # noqa: F401
from tests.test_release_b_startup import NOW, Network, _configure, _save, _start, env  # noqa: F401

ENGINE = "mem0_oss"
U1 = Owner("tenant-a", "agent-1", "user-1", "conv-1")
U2 = Owner("tenant-a", "agent-1", "user-2", "conv-1")


@pytest.fixture(autouse=True)
def release_b_backend(request):
    """Run the file assertions on their actual stores in both variants.

    The Postgres variant also runs a real schema-and-data restore in a separate
    test database. Redirecting the SQLite constructors would remove the files
    that these tests back up, damage, and restore.
    """
    mode = getattr(request, "param", "sqlite")
    if mode == "postgres":
        cluster, source, destination = request.getfixturevalue("_postgres_archive_drill")
        with capture_backup(socket_dir=Path(cluster.root), pg_bin=cluster.bin,
                            source_database=source) as backup:
            counts = restore_backup(backup, pg_bin=cluster.bin, target_database=destination)
            assert counts["mem0_vectors"] == 1
            assert counts["mem0_history"] == 1
            assert counts["mem0_messages"] == 1
            assert counts["deletion_markers"] == 1
    return mode


def _texts(svc, owner):
    return " | ".join(r.text for r in svc.engines[ENGINE].list_records(owner))


def _later_save(svc, eid, fact, user):
    """A save said after 'now' (so after any forget-me recorded so far)."""
    owner = Owner("tenant-a", "agent-1", user, "conv-1")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    said = datetime.now(timezone.utc) + timedelta(seconds=1)
    ex = Exchange(eid, f"FACT[{fact}]", "Noted.", said, "Asia/Kolkata", said.date().isoformat())
    assert svc.service.record(eff, owner, ex, flush_now=True) == "queued"
    assert svc.service.run_once("w", only=owner).status == "stored"


def _seed(env_path):
    """Two people with memories, plus one queued exchange with chat text, then a clean stop."""
    svc = _start(Network())
    _configure(svc, ENGINE)
    _save(svc, ENGINE, "a1", "Allergic to peanuts")
    _save(svc, ENGINE, "a2", "Prefers filter coffee")
    _save(svc, ENGINE, "b1", "Owns a bakery", user="user-2")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    svc.service.record(eff, U2, Exchange("b-queued", "FACT[Has two cats]", "Ok.", NOW, "Asia/Kolkata", "2026-12-23"))
    svc.service.record(eff, U1, Exchange("a-queued", "FACT[Peanuts are an allergen for me]", "Ok.", NOW,
                                         "Asia/Kolkata", "2026-12-23"))
    held = {"policy": svc.config_store.resolve_effective("tenant-a", "agent-1").writer_model_id,
            "budget": svc.ledger.get_budget("tenant-a")["daily_limit_pico"],
            "spend": svc.ledger.summary("tenant-a")}
    asyncio.run(boot.stop())
    return env_path / "rb", held


def _forget_after_backup():
    """The things that happen after the backup: one fact forgotten, one person erased, settings changed."""
    svc = _start(Network())
    peanut = next(r for r in svc.engines[ENGINE].list_records(U1) if "peanut" in r.text.lower())
    assert svc.service.forget_one(ENGINE, U1, peanut.record_id)
    svc.service.erase_person("tenant-a", "user-2")
    svc.config_store.put_policy(_policy(daily_limit_usd_pico=5 * UNITS_PER_USD, allow_specialised_writers=True), ADMIN)
    _later_save(svc, "a3", "Moved to Chennai", "user-1")
    asyncio.run(boot.stop())


@pytest.mark.parametrize("markers_given_to", ["restore", "replay"])
def test_old_backup_restores_and_forgotten_memories_do_not_come_back(env, monkeypatch, markers_given_to):
    data, held = _seed(env)
    manifest = rbb.backup(env / "bk", data_dir=data)
    assert manifest["created_at"] and manifest["files"]
    assert stat.S_IMODE((env / "bk").stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in (env / "bk").rglob("*") if p.is_file())
    assert rbb.verify(env / "bk")["files"] == manifest["files"]
    _forget_after_backup()

    restored = env / "restored"
    newer = data / "forgetting.sqlite3"
    rbb.restore(env / "bk", data_dir=restored,
                newer_forgetting_db=newer if markers_given_to == "restore" else None)
    monkeypatch.setenv(boot.DATA_DIR_ENV, str(restored))
    net = Network()
    svc = _start(net)
    assert svc.ledger.get_budget("tenant-a")["daily_limit_pico"] == held["budget"]
    assert svc.ledger.summary("tenant-a") == held["spend"]
    assert svc.config_store.resolve_effective("tenant-a", "agent-1").writer_model_id == held["policy"]
    if markers_given_to == "restore":
        # the markers came back with the restore, so start-up itself already replayed them
        assert "peanut" not in _texts(svc, U1).lower() and _texts(svc, U2) == ""
        report = rbb.replay_forgetting(svc)
        assert report["memories_deleted"] == 0
    else:
        # the restored store has no markers yet: the old data is really back, so the checks below mean something
        assert "peanut" in _texts(svc, U1).lower() and "bakery" in _texts(svc, U2)
        assert svc.jobs.pending_count(U2) == 1 and svc.jobs.pending_count(U1) == 1
        report = rbb.replay_forgetting(svc, newer_forgetting_db=newer)
        assert report["memories_deleted"] == 2 and report["queued_jobs_deleted"] >= 1
    assert "peanut" not in _texts(svc, U1).lower()
    assert "coffee" in _texts(svc, U1) and "Chennai" not in _texts(svc, U1)
    assert _texts(svc, U2) == "" and svc.jobs.pending_count(U2) == 0 and svc.jobs.pending_count(U1) == 0
    assert svc.service.run_once("w").status == "idle"
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    got = svc.service.retrieve(eff, U1, "How do I take my coffee?", now=NOW, turn_key="t-restored")
    assert "filter coffee" in got.context_text and "peanut" not in got.context_text.lower()
    again = rbb.replay_forgetting(svc)
    assert again["memories_deleted"] == 0 and again["queued_jobs_deleted"] == 0
    asyncio.run(boot.stop())
    svc = _start(Network())                      # the markers are now part of the restored store
    _later_save(svc, "a4", "Allergic to peanuts", "user-1")
    assert "peanut" not in _texts(svc, U1).lower()


def test_forced_restore_over_live_data_keeps_the_live_forget_markers(env):
    data, _ = _seed(env)
    rbb.backup(env / "bk", data_dir=data)
    _forget_after_backup()
    with pytest.raises(rbb.RestoreError, match="not empty"):
        rbb.restore(env / "bk", data_dir=data)
    result = rbb.restore(env / "bk", data_dir=data, force=True)
    assert result["moved_aside"]
    svc = _start(Network())                      # start-up replays the kept live markers itself
    assert "peanut" not in _texts(svc, U1).lower() and "coffee" in _texts(svc, U1)
    assert rbb.replay_forgetting(svc)["memories_deleted"] == 0
    assert _texts(svc, U2) == ""


def test_replay_keeps_what_was_learned_after_a_forget_me(env, monkeypatch):
    data, _ = _seed(env)
    svc = _start(Network())
    svc.service.erase_person("tenant-a", "user-2")
    _later_save(svc, "b-new", "Now teaches yoga", "user-2")
    asyncio.run(boot.stop())
    rbb.backup(env / "bk", data_dir=data)
    rbb.restore(env / "bk", data_dir=env / "restored")
    monkeypatch.setenv(boot.DATA_DIR_ENV, str(env / "restored"))
    svc = _start(Network())
    report = rbb.replay_forgetting(svc)
    assert report["memories_deleted"] == 0 and "yoga" in _texts(svc, U2)


@pytest.mark.parametrize("damage", ["changed", "missing", "extra"])
def test_a_damaged_backup_is_refused(env, damage):
    data, _ = _seed(env)
    rbb.backup(env / "bk", data_dir=data)
    target = env / "bk" / "data" / "pause.sqlite3"
    if damage == "changed":
        raw = bytearray(target.read_bytes())
        raw[-1] ^= 1
        target.write_bytes(bytes(raw))
    elif damage == "missing":
        target.unlink()
    else:
        (env / "bk" / "data" / "stray").write_text("x")
    with pytest.raises(rbb.BackupError):
        rbb.verify(env / "bk")
    with pytest.raises(rbb.BackupError):
        rbb.restore(env / "bk", data_dir=env / "restored")
    assert not (env / "restored").exists()


def test_backup_and_restore_are_refused_while_the_engine_is_open(env):
    data, _ = _seed(env)
    rbb.backup(env / "bk", data_dir=data)
    _start(Network())
    with pytest.raises(rbb.BackupError, match="open"):
        rbb.backup(env / "bk2", data_dir=data)
    with pytest.raises(rbb.RestoreError, match="open"):
        rbb.restore(env / "bk", data_dir=data, force=True)
    assert not (env / "bk2").exists()


@pytest.mark.parametrize("broken", ["missing_store", "corrupt_store", "symlink", "no_vectors"])
def test_anything_that_cannot_be_backed_up_fails_the_whole_backup(env, broken):
    data, _ = _seed(env)
    if broken == "missing_store":
        (data / "forgetting.sqlite3").unlink()
    elif broken == "corrupt_store":
        (data / "pause.sqlite3").write_bytes(b"not a database at all")
    elif broken == "symlink":
        (data / "link").symlink_to(data / "pause.sqlite3")
    else:
        (data / "mem0").rename(env / "elsewhere")
    with pytest.raises(rbb.BackupError):
        rbb.backup(env / "bk", data_dir=data)
    assert not [p.name for p in env.iterdir() if "bk" in p.name]


def test_backup_destination_inside_the_data_is_refused(env):
    data, _ = _seed(env)
    with pytest.raises(rbb.BackupError, match="inside"):
        rbb.backup(data / "bk", data_dir=data)


def test_settings_and_journal_outside_the_data_folder_are_restored_to_named_places(env, monkeypatch):
    monkeypatch.setenv("ANRIL_RELEASE_B_CONFIG_DB", str(env / "cfg" / "config.sqlite3"))
    monkeypatch.setenv("ANRIL_RELEASE_B_MIGRATION_DB", str(env / "mig" / "journal.sqlite3"))
    (env / "cfg").mkdir(), (env / "mig").mkdir()
    data, _ = _seed(env)
    where = {"config_db": env / "cfg" / "config.sqlite3", "migration_db": env / "mig" / "journal.sqlite3"}
    rbb.backup(env / "bk", data_dir=data, **where)
    with pytest.raises(rbb.RestoreError, match="config_db"):
        rbb.restore(env / "bk", data_dir=env / "restored")
    new = {"config_db": env / "cfg2" / "c.sqlite3", "migration_db": env / "mig2" / "j.sqlite3"}
    rbb.restore(env / "bk", data_dir=env / "restored", **new)
    assert (env / "mig2" / "j.sqlite3.cutover.sqlite").is_file()
    con = sqlite3.connect(new["config_db"])
    assert con.execute("SELECT COUNT(*) FROM agent_configs").fetchone()[0] == 1
    con.close()
    with pytest.raises(rbb.RestoreError, match="not empty"):
        rbb.restore(env / "bk", data_dir=env / "restored3", **new)
    assert not (env / "restored3").exists()


def test_remote_vectors_need_an_operator_supplied_snapshot(env):
    data, _ = _seed(env)
    history = env / "history"
    (history / "release_b" / "production").mkdir(parents=True)
    con = sqlite3.connect(history / "release_b" / "production" / "history.db")
    con.execute("CREATE TABLE history (x)"), con.execute("INSERT INTO history VALUES (7)"), con.commit()
    con.close()
    with pytest.raises(rbb.BackupError, match="Qdrant"):
        rbb.backup(env / "bk", data_dir=data, mem0_history_root=history)
    with pytest.raises(rbb.BackupError, match="Qdrant"):
        rbb.backup(env / "bk", data_dir=data, mem0_history_root=history, qdrant=lambda d: None)

    def snapshot(folder):
        (folder / "collection.snapshot").write_bytes(b"vectors")

    manifest = rbb.backup(env / "bk", data_dir=data, mem0_history_root=history, qdrant=snapshot)
    assert "qdrant/collection.snapshot" in json.dumps(manifest)
    with pytest.raises(rbb.RestoreError, match="Qdrant"):
        rbb.restore(env / "bk", data_dir=env / "restored", mem0_history_root=env / "history2")
    seen = []
    rbb.restore(env / "bk", data_dir=env / "restored", mem0_history_root=env / "history2",
                qdrant=lambda d: seen.extend(p.name for p in d.iterdir()))
    assert seen == ["collection.snapshot"]
    con = sqlite3.connect(env / "history2" / "release_b" / "production" / "history.db")
    assert con.execute("SELECT x FROM history").fetchone()[0] == 7
    con.close()


def test_uncheckpointed_writes_of_a_live_connection_are_in_the_backup(env):
    data, _ = _seed(env)
    queue = JobQueue(data / "jobs.sqlite3")      # a server still holds it, in WAL mode
    queue.enqueue("live-row", U1, ENGINE, {"observed_at": NOW.isoformat()})
    assert (data / "jobs.sqlite3-wal").stat().st_size > 0
    rbb.backup(env / "bk", data_dir=data)
    queue.close()
    rbb.verify(env / "bk")
    con = sqlite3.connect(f"{(env / 'bk' / 'data' / 'jobs.sqlite3').as_uri()}?mode=ro&immutable=1", uri=True)
    assert con.execute("SELECT COUNT(*) FROM rb_jobs WHERE key='live-row'").fetchone()[0] == 1
    con.close()


def test_a_named_migration_journal_that_is_missing_fails_the_backup(env):
    data, _ = _seed(env)
    with pytest.raises(rbb.BackupError, match="migration journal"):
        rbb.backup(env / "bk", data_dir=data, migration_db=env / "nowhere.sqlite3")


def test_a_restore_that_fails_at_the_last_step_leaves_every_target_as_it_was(env, monkeypatch):
    monkeypatch.setenv("ANRIL_RELEASE_B_CONFIG_DB", str(env / "cfg" / "config.sqlite3"))
    (env / "cfg").mkdir()
    data, _ = _seed(env)
    config = env / "cfg" / "config.sqlite3"
    history = env / "history"
    (history / "release_b" / "production").mkdir(parents=True)
    sqlite3.connect(history / "release_b" / "production" / "history.db").execute("CREATE TABLE history (x)")
    where = {"data_dir": data, "config_db": config, "mem0_history_root": history}
    rbb.backup(env / "bk", qdrant=lambda d: (d / "s.snapshot").write_bytes(b"v"), **where)

    def state():
        return {str(p.relative_to(env)): p.read_bytes() if p.is_file() else None
                for p in env.rglob("*") if "bk" not in p.relative_to(env).parts}
    before = state()

    def broken(folder):
        raise ConnectionError("qdrant is down")
    with pytest.raises(rbb.RestoreError, match="qdrant is down"):
        rbb.restore(env / "bk", qdrant=broken, force=True, **where)
    assert state() == before
