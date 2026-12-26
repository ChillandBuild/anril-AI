"""Exercise schema and data restore with actual PostgreSQL and pgvector."""

from pathlib import Path

import pytest

from app.companion import release_b_pg
from app.companion.release_b_pg_restore import RestoreDrillError, capture_backup, restore_backup


@pytest.fixture
def drill(pg_cluster, pg_target):
    source = pg_target.dsn.split("dbname=")[1].split()[0]
    destination = pg_cluster.new_database()
    try:
        # The destination already has pgvector and a table outside Release B.
        pg_cluster.psql(destination, "-c", """
            DROP SCHEMA release_b CASCADE;
            CREATE TABLE public.unrelated (id integer PRIMARY KEY);
            INSERT INTO public.unrelated VALUES (7);
        """)
        pg_cluster.psql(source, "-c", """
            INSERT INTO release_b.mem0_vectors VALUES
                ('bcfcf202-4236-4fc4-a62b-3ca4a638dce9',
                 (ARRAY[1.0] || array_fill(0.0, ARRAY[767]))::extensions.vector,
                 '{"anril_tenant_id":"synthetic-a","data":"synthetic memory"}');
            INSERT INTO release_b.mem0_history (id, tenant_id, memory_id, new_memory, event)
                VALUES ('synthetic-history', 'synthetic-a',
                        'bcfcf202-4236-4fc4-a62b-3ca4a638dce9', 'synthetic memory', 'ADD');
            INSERT INTO release_b.mem0_messages (id, tenant_id, session_scope, content)
                VALUES ('synthetic-message', 'synthetic-a', 'session-a', 'synthetic chat');
            INSERT INTO release_b.deletion_markers
                (marker_id, tenant_id, end_user_id, action_kind, cutoff_at, status, created_at)
                VALUES ('synthetic-marker', 'synthetic-a', 'synthetic-user',
                        'suppress', '2026-12-24T00:00:00Z', 'verified', '2026-12-24T00:00:00Z');
        """)
        yield pg_cluster, source, destination
    finally:
        pg_cluster.drop(destination)


def _backup(cluster, source):
    return capture_backup(socket_dir=Path(cluster.root), pg_bin=cluster.bin, source_database=source)


def test_backup_restore_preserves_data_vector_queries_and_tenant_policies(drill):
    cluster, source, destination = drill
    with _backup(cluster, source) as backup:
        archive = backup.archive
        counts = restore_backup(backup, pg_bin=cluster.bin, target_database=destination)
        assert counts["mem0_vectors"] == 1
        assert counts["mem0_history"] == 1
        assert counts["mem0_messages"] == 1
        assert counts["deletion_markers"] == 1
        assert counts["gateway_reservations"] == 0
    assert not archive.exists()
    assert cluster.psql(destination, "-c", "SELECT id FROM public.unrelated").strip() == "7"
    target = release_b_pg.PgTarget(cluster.dsn(destination))
    try:
        store = release_b_pg.open_db(target)
        for tenant, expected in (("synthetic-a", [("synthetic memory", 0.0)]), ("synthetic-b", [])):
            with store.tx(tenant) as tx:
                rows = tx.execute("""
                    SELECT payload->>'data', vector OPERATOR(extensions.<=>)
                        (ARRAY[1.0] || array_fill(0.0, ARRAY[767]))::extensions.vector
                    FROM release_b.mem0_vectors
                """).fetchall()
                assert rows == expected
        assert cluster.psql(destination, "-c", """
            INSERT INTO release_b.mem0_messages (id, tenant_id, session_scope)
                VALUES ('new', 'synthetic-a', 'session-a') RETURNING seq
        """).strip() == "2"
    finally:
        release_b_pg.close_target(target)


@pytest.mark.parametrize("change", [
    "UPDATE release_b.deletion_markers SET status = 'failed'",
    """INSERT INTO release_b.deletion_markers
        (marker_id, tenant_id, end_user_id, action_kind, cutoff_at, status, created_at)
        VALUES ('new-marker', 'synthetic-a', 'synthetic-user', 'forget_all',
                '2026-12-25T00:00:00Z', 'verified', '2026-12-25T00:00:00Z');
        DELETE FROM release_b.mem0_vectors;
        DELETE FROM release_b.mem0_history;
        DELETE FROM release_b.mem0_messages""",
    "DELETE FROM release_b.mem0_messages",
])
def test_backup_with_post_snapshot_changes_is_refused(drill, change):
    cluster, source, destination = drill
    with _backup(cluster, source) as backup:
        cluster.psql(source, "-c", change)
        with pytest.raises(RestoreDrillError, match="backup is stale"):
            restore_backup(backup, pg_bin=cluster.bin, target_database=destination)
    assert cluster.psql(destination, "-c", "SELECT to_regnamespace('release_b') IS NULL").strip() == "t"


def test_restore_refuses_overwrite_and_corrupt_archive(drill, pg_target):
    cluster, source, destination = drill
    with _backup(cluster, source) as backup:
        with pytest.raises(RestoreDrillError, match="separate from the source"):
            restore_backup(backup, pg_bin=cluster.bin, target_database=source)
        other = cluster.new_database()
        try:
            with pytest.raises(RestoreDrillError, match="already contains Release B"):
                restore_backup(backup, pg_bin=cluster.bin, target_database=other)
        finally:
            cluster.drop(other)
        with backup.archive.open("ab") as archive:
            archive.write(b"corruption")
        with pytest.raises(RestoreDrillError, match="archive has changed"):
            restore_backup(backup, pg_bin=cluster.bin, target_database=destination)


def test_restore_failure_rolls_back_entire_schema(drill):
    cluster, source, destination = drill
    cluster.psql(destination, "-c", "DROP EXTENSION vector")
    with _backup(cluster, source) as backup:
        with pytest.raises(RestoreDrillError, match="pg_restore failed"):
            restore_backup(backup, pg_bin=cluster.bin, target_database=destination)
    assert cluster.psql(destination, "-c", "SELECT to_regnamespace('release_b') IS NULL").strip() == "t"
    assert cluster.psql(destination, "-c", "SELECT id FROM public.unrelated").strip() == "7"


def test_backup_refuses_an_ordinary_directory(tmp_path):
    with pytest.raises(RestoreDrillError, match="private throwaway PostgreSQL"):
        with capture_backup(socket_dir=tmp_path, pg_bin=tmp_path, source_database="t1_1"):
            pytest.fail("Backup unexpectedly used an unapproved directory")


def test_loss_recovery_requires_separate_current_manifest_and_keeps_deletions(drill, tmp_path):
    from cryptography.fernet import Fernet
    from app.companion import release_b_pg_restore as recovery
    cluster, source, destination = drill
    key = Fernet.generate_key()
    older, latest = tmp_path / "older", tmp_path / "latest"
    with _backup(cluster, source) as backup:
        recovery.seal_backup(backup, older, key=key)
    cluster.psql(source, "-c", """
        DELETE FROM release_b.mem0_vectors;
        DELETE FROM release_b.mem0_messages;
        DELETE FROM release_b.mem0_history;
    """)
    with _backup(cluster, source) as backup:
        expected = recovery.seal_backup(backup, latest, key=key)
    assert b"synthetic" not in latest.read_bytes()
    assert latest.stat().st_mode & 0o077 == 0
    cluster.drop(source)

    def recover(path, secret):
        return recovery.restore_sealed(path, key=secret, expected=expected,
                                       socket_dir=Path(cluster.root), pg_bin=cluster.bin,
                                       target_database=destination)

    with pytest.raises(recovery.RestoreDrillError):
        recover(older, key)
    with pytest.raises(recovery.RestoreDrillError):
        recover(latest, Fernet.generate_key())
    assert cluster.psql(destination, "-c", "SELECT to_regnamespace('release_b')").strip() == ""
    result = recover(latest, key)
    assert result["mem0_vectors"] == result["mem0_history"] == result["mem0_messages"] == 0
    assert result["deletion_markers"] == 1
    assert cluster.psql(destination, "-c", "SELECT id FROM public.unrelated").strip() == "7"
    with pytest.raises(recovery.RestoreDrillError):
        recover(latest, key)


def test_drill_rejects_libpq_routing_override(pg_cluster, monkeypatch):
    from app.companion.release_b_pg_restore import _socket_dir
    monkeypatch.setenv("PGHOSTADDR", "127.0.0.1")
    with pytest.raises(RestoreDrillError, match="routing"):
        _socket_dir(Path(pg_cluster.root))
