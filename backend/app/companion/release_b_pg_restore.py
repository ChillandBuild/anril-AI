"""Offline backup and restore rehearsal for Release B's PostgreSQL schema.

Use two disposable databases on the private PostgreSQL test cluster. The archive is
temporary and can contain forgotten plaintext. A restore requires the original
source database to be available and its rows to still match the archive snapshot.
This deliberately refuses stale archives, including changes to deletion markers,
chat history, vectors, replay checkpoints and the spending ledger.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app.companion import release_b_pg

_ENV = {"LC_ALL": "C", "PATH": "/usr/bin:/bin"}
_ROLE = "rbtest"


class RestoreDrillError(RuntimeError):
    """The sandbox, archive, or restored data failed a rehearsal check."""


@dataclass(frozen=True)
class DrillBackup:
    source_database: str
    socket_dir: Path
    archive: Path = field(repr=False)
    archive_sha256: str = field(repr=False)
    tables: dict[str, tuple[int, str]] = field(repr=False)


def _socket_dir(path: Path) -> Path:
    release_b_pg.require_local_allowed("PostgreSQL restore rehearsal")
    # libpq obeys these ahead of the socket path given below: they could send the drill to another server.
    if any(os.getenv(name) for name in release_b_pg.LIBPQ_ROUTING_ENV):
        raise RestoreDrillError("Refusing a PostgreSQL routing override in the environment")
    directory = path.resolve(strict=True)
    if (
        directory.parent != Path("/tmp").resolve()
        or not directory.name.startswith("rbpg-")
        or not directory.is_dir()
        or directory.stat().st_mode & 0o077
        or directory.stat().st_uid != os.getuid()
    ):
        raise RestoreDrillError("A private throwaway PostgreSQL test cluster is required")
    return directory


def _dsn(directory: Path, database: str) -> str:
    if not re.fullmatch(r"t[0-9]+_[0-9]+", database):
        raise RestoreDrillError("A dedicated test database is required")
    return make_conninfo(host=str(directory), dbname=database, user=_ROLE, connect_timeout=5)


@contextmanager
def _connect(
    directory: Path, database: str, *, read_snapshot: bool = False,
) -> Iterator[psycopg.Connection]:
    _socket_dir(directory)
    with psycopg.connect(_dsn(directory, database)) as connection:
        if read_snapshot:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        listen, data_dir, local_socket = connection.execute(
            "SELECT current_setting('listen_addresses'), current_setting('data_directory'),"
            " inet_server_addr() IS NULL"
        ).fetchone()
        if listen or Path(data_dir).resolve() != directory / "data" or not local_socket:
            raise RestoreDrillError("The PostgreSQL server is outside the rehearsal cluster")
        connection.execute("SET LOCAL statement_timeout TO '60s'")
        connection.execute("SET LOCAL TIME ZONE 'UTC'")
        yield connection


def _tables(connection: psycopg.Connection) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'release_b' ORDER BY tablename"
        )
    ]


def _fingerprint(connection: psycopg.Connection, tables: list[str]) -> dict[str, tuple[int, str]]:
    fingerprints = {}
    with connection.cursor() as cursor:
        for table in tables:
            relation = sql.Identifier(release_b_pg.SCHEMA, table)
            query = sql.SQL(
                'COPY (SELECT to_jsonb(row)::text COLLATE "C" FROM {} AS row ORDER BY 1) TO STDOUT'
            ).format(relation)
            digest = hashlib.sha256()
            count = 0
            with cursor.copy(query) as contents:
                for row in contents:
                    digest.update(row)
                    count += 1
            fingerprints[table] = (count, digest.hexdigest())
    return fingerprints


def _file_digest(path: Path) -> str:
    with path.open("rb") as archive:
        return hashlib.file_digest(archive, "sha256").hexdigest()


def _run(executable: Path, *args: str) -> None:
    try:
        subprocess.run(
            [str(executable.resolve(strict=True)), *args],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=_ENV,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        raise RestoreDrillError(f"{executable.name} failed in the local PostgreSQL drill") from None


@contextmanager
def capture_backup(*, socket_dir: Path, pg_bin: Path, source_database: str) -> Iterator[DrillBackup]:
    """Capture the Release B schema and data using one consistent snapshot."""
    directory = _socket_dir(socket_dir)
    target = release_b_pg.PgTarget(_dsn(directory, source_database))
    try:
        with _connect(directory, source_database):
            release_b_pg.check_ready(target)
    finally:
        release_b_pg.close_target(target)

    with tempfile.TemporaryDirectory(prefix="rbpg-archive-", dir=directory) as scratch:
        archive = Path(scratch) / "release_b.dump"
        with _connect(directory, source_database, read_snapshot=True) as snapshot:
            snapshot_id = snapshot.execute("SELECT pg_export_snapshot()").fetchone()[0]
            fingerprints = _fingerprint(snapshot, _tables(snapshot))
            _run(
                pg_bin / "pg_dump", "--format=custom", "--schema=release_b", "--no-password",
                f"--snapshot={snapshot_id}", f"--file={archive}", f"--dbname={target.dsn}",
            )
        yield DrillBackup(source_database, directory, archive, _file_digest(archive), fingerprints)


def restore_backup(backup: DrillBackup, *, pg_bin: Path, target_database: str) -> dict[str, int]:
    """Restore to an empty test database and verify each Release B table."""
    directory = _socket_dir(backup.socket_dir)
    if backup.source_database == target_database:
        raise RestoreDrillError("Restore requires a database separate from the source")
    if _file_digest(backup.archive) != backup.archive_sha256:
        raise RestoreDrillError("The PostgreSQL rehearsal archive has changed")

    target = release_b_pg.PgTarget(_dsn(directory, target_database))
    with _connect(directory, target_database) as destination:
        existing_schema = destination.execute("SELECT to_regnamespace('release_b')").fetchone()[0]
        if existing_schema:
            raise RestoreDrillError("The restore destination already contains Release B")

    with _connect(directory, backup.source_database) as source:
        tables = _tables(source)
        if tables != sorted(backup.tables):
            raise RestoreDrillError("The authoritative source schema has changed since backup")
        # Block changes to the authoritative rows while checking and restoring the archive.
        relations = sql.SQL(", ").join(sql.Identifier(release_b_pg.SCHEMA, name) for name in tables)
        source.execute(sql.SQL("LOCK TABLE {} IN SHARE MODE").format(relations))
        if _fingerprint(source, tables) != backup.tables:
            raise RestoreDrillError("The backup is stale. The authoritative source changed after backup")

        return _load_verified(backup, pg_bin, target_database)


def _load_verified(backup: DrillBackup, pg_bin: Path, target_database: str) -> dict[str, int]:
    directory = _socket_dir(backup.socket_dir)
    target = release_b_pg.PgTarget(_dsn(directory, target_database))
    _run(
        pg_bin / "pg_restore", "--single-transaction", "--no-password",
        f"--dbname={target.dsn}", str(backup.archive),
    )
    try:
        release_b_pg.check_ready(target)
        with _connect(directory, target_database) as destination:
            if _fingerprint(destination, _tables(destination)) != backup.tables:
                raise RestoreDrillError("The restored PostgreSQL table data differs from the backup")
    except Exception:
        with _connect(directory, target_database) as destination:
            destination.execute("DROP SCHEMA release_b CASCADE")
        raise
    finally:
        release_b_pg.close_target(target)

    return {name: rows for name, (rows, _) in backup.tables.items()}


def seal_backup(backup: DrillBackup, destination: Path, *, key: bytes) -> str:
    """Seal a small offline fixture. Keep the returned latest receipt separately from the archive."""
    from cryptography.fernet import Fernet
    _socket_dir(backup.socket_dir)
    data = backup.archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != backup.archive_sha256:
        raise RestoreDrillError("Backup changed before sealing")
    header = json.dumps({"version": 1, "source": backup.source_database, "tables": backup.tables},
                        sort_keys=True, separators=(",", ":")).encode()
    sealed = Fernet(key).encrypt(header + b"\n" + data)
    with os.fdopen(os.open(destination, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "wb") as handle:
        handle.write(sealed)
        handle.flush()
        os.fsync(handle.fileno())
    return hashlib.sha256(sealed).hexdigest()


def restore_sealed(path: Path, *, key: bytes, expected: str, socket_dir: Path,
                   pg_bin: Path, target_database: str) -> dict[str, int]:
    """Loss drill only. A separate trusted receipt must identify the final, quiesced snapshot.

    This does not establish freshness if writes continued after the receipt was recorded.
    Never promote such a snapshot or infer freshness from the archive itself.
    """
    from cryptography.fernet import Fernet, InvalidToken
    directory = _socket_dir(socket_dir)
    sealed = path.read_bytes()
    if hashlib.sha256(sealed).hexdigest() != expected:
        raise RestoreDrillError("Archive differs from the independent recovery receipt")
    try:
        header, data = Fernet(key).decrypt(sealed).split(b"\n", 1)
        manifest = json.loads(header)
    except (InvalidToken, ValueError):
        raise RestoreDrillError("Invalid recovery archive") from None
    if manifest["version"] != 1 or target_database == manifest["source"]:
        raise RestoreDrillError("Require a new recovery database and a supported archive")
    with _connect(directory, target_database) as db:
        if db.execute("SELECT to_regnamespace('release_b')").fetchone()[0]:
            raise RestoreDrillError("The restore destination already contains Release B")
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        archive = Path(scratch) / "release_b.dump"
        archive.write_bytes(data)
        backup = DrillBackup(manifest["source"], directory, archive, _file_digest(archive),
                             {name: tuple(values) for name, values in manifest["tables"].items()})
        return _load_verified(backup, pg_bin, target_database)
