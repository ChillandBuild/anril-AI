"""Release B's Postgres storage layer: schema "release_b" in our own database, over DATABASE_URL.

Why this exists: a deploy wipes the server's own disk, so none of Release B's state may live in a local file
(SQLite). Every store (spending ledger, settings, secrets, job queue, forgetting, sharing, pause, upkeep,
migration journal) keeps its rows in this schema instead, and two server instances can run at once.

How the stores use it (the shape is deliberately the same as the SQLite one they replaced, so each store's
SQL stays readable):

    db = open_db(target)                       a shared connection pool for one database
    with db.tx(tenant="t1") as tx:             one transaction; RLS sees tenant t1 only
        tx.lock("config:t1:agent-9")           wait here while another process holds the same key
        row = tx.execute("SELECT ... WHERE a = ?", (x,)).fetchone()
    db.execute("SELECT ...", (x,)).fetchall()  one statement in its own transaction (autocommit)

SQL is written with "?" placeholders; they are rewritten to psycopg's. A row reads like sqlite3.Row:
row["name"], row[0], dict(row), tuple(row).

Safety, in one place:
  * Every connection runs as the role release_b_runtime (non-owner, NOBYPASSRLS). Row-level security on every
    table compares tenant_id to the transaction-local setting app.tenant_id, or lets "system" scope see all.
    A transaction opened with tenant=... can neither read nor write another tenant's rows. System scope is for
    work that spans tenants (the worker claiming a job, restart recovery). It is a guard against a query
    that forgot its tenant filter, not against code that deliberately asks for system scope.
  * Nothing here creates or alters tables. A human applies backend/supabase/migrations_draft/DRAFT_release_b_*.sql;
    check_ready() refuses to start when the schema, a component version or the role is wrong.
  * No silent fallback: a store given a PgTarget never opens a local file, and production without a working
    Postgres target stops at start-up (see release_b_bootstrap).
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

import psycopg
import psycopg.conninfo
from psycopg_pool import ConnectionPool

logger = logging.getLogger(__name__)

SCHEMA = "release_b"
RUNTIME_ROLE = "release_b_runtime"
# libpq reads these even when a connection string names its own host; offline tools refuse to start with them set.
LIBPQ_ROUTING_ENV = ("PGHOSTADDR", "PGSERVICE")
# One row per component in release_b.schema_version; each DRAFT_release_b_postgres_NN_*.sql sets its own.
EXPECTED_VERSIONS: dict[str, int] = {
    "core": 1, "ledger": 2, "config": 1, "queue": 1, "lifecycle": 2, "migration": 1, "mem0": 1, "lab": 2,
}
# No statement or lock wait may hang a server for ever (a normal claim or reservation takes milliseconds).
STATEMENT_TIMEOUT, LOCK_TIMEOUT = "120s", "30s"
# Small on purpose: the job queue (5) and attendance (6) share the same session pooler, and a deploy briefly runs two
# servers. The spending ledger holds one more connection of its own.
POOL_MAX = int(os.getenv("ANRIL_RELEASE_B_PG_POOL_MAX", "4") or 4)


def _startup_error(message: str) -> Exception:
    from app.companion.release_b_bootstrap import ReleaseBStartupError
    return ReleaseBStartupError(message)


def require_local_allowed(store: str) -> None:
    """Every store calls this before it opens a local (SQLite) file. Production never may: its data lives in
    Postgres, and a file on the server's own disk would vanish at the next deploy."""
    from app.companion.release_b_bootstrap import is_production
    if is_production():
        raise _startup_error(f"{store}: a local SQLite file is refused in production; Release B keeps its data in "
                             "Postgres (DATABASE_URL)")


@dataclass(frozen=True)
class PgTarget:
    """Where Release B's rows live. Passing one to a store in place of a file path selects Postgres."""
    dsn: str
    schema: str = SCHEMA
    role: str | None = RUNTIME_ROLE

    def __repr__(self) -> str:    # the connection string can hold a password: never print it
        return f"PgTarget(schema={self.schema!r}, role={self.role!r})"

    @classmethod
    def from_settings(cls) -> "PgTarget":
        from app.config import settings
        dsn = (settings.database_url or os.getenv("DATABASE_URL") or "").strip()
        if not dsn:
            raise _startup_error("Release B stores its data in Postgres: DATABASE_URL is not set on this server")
        return cls(dsn)


class Row(tuple):
    """A result row that reads like sqlite3.Row: row["name"], row[0], row.keys(), dict(row)."""
    def __new__(cls, names: tuple[str, ...], values):
        row = super().__new__(cls, values)
        row._names = names
        return row

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return tuple.__getitem__(self, self._names.index(key))
            except ValueError:
                raise IndexError(f"No item with that key: {key}") from None
        return tuple.__getitem__(self, key)

    def keys(self) -> list[str]:
        return list(self._names)


def _row_factory(cursor):
    names = tuple(c.name for c in (cursor.description or ()))
    return lambda values: Row(names, values)


class PgResult:
    """What an execute returns. Rows are fetched eagerly, so a result outlives its connection."""

    def __init__(self, rows: list[Row], rowcount: int):
        self._rows, self.rowcount, self._at = rows, rowcount, 0

    def fetchone(self):
        if self._at >= len(self._rows):
            return None
        self._at += 1
        return self._rows[self._at - 1]

    def fetchall(self) -> list[Row]:
        rest, self._at = self._rows[self._at:], len(self._rows)
        return rest

    def __iter__(self):
        return iter(self.fetchall())


_QUOTED = re.compile(r"('(?:[^']|'')*')")
_INSERT_OR_IGNORE = re.compile(r"^(\s*)INSERT\s+OR\s+IGNORE\s+INTO\b", re.IGNORECASE)
_INSERT_OR_REPLACE = re.compile(r"^\s*INSERT\s+OR\s+REPLACE\b", re.IGNORECASE)


def translate(sql: str, has_params: bool) -> str:
    """SQLite-flavoured text to psycopg's: "?" -> "%s", INSERT OR IGNORE -> ON CONFLICT DO NOTHING.
    INSERT OR REPLACE has no safe generic form (it needs the conflict key): write ON CONFLICT yourself."""
    if _INSERT_OR_REPLACE.match(sql):
        raise ValueError("INSERT OR REPLACE is not supported on Postgres: write INSERT ... ON CONFLICT (...) DO UPDATE")
    tail = ""
    m = _INSERT_OR_IGNORE.match(sql)
    if m:
        sql = _INSERT_OR_IGNORE.sub(r"\1INSERT INTO", sql, count=1)
        if re.search(r"\bON\s+CONFLICT\b", sql, re.IGNORECASE):
            raise ValueError("INSERT OR IGNORE must not also name ON CONFLICT")
        tail = " ON CONFLICT DO NOTHING"
    if not has_params:
        return sql.rstrip().rstrip(";") + tail if tail else sql
    parts = _QUOTED.split(sql)
    out = []
    for i, part in enumerate(parts):
        part = part.replace("%", "%%")
        out.append(part if i % 2 else part.replace("?", "%s"))
    text = "".join(out)
    return text.rstrip().rstrip(";") + tail if tail else text


def _clean(value: Any) -> Any:
    if isinstance(value, bool):          # SQLite kept flags as 0/1; the columns here are integers too
        return int(value)
    if isinstance(value, str) and "\0" in value:
        return value.replace("\0", "")   # Postgres text cannot hold a NUL
    if isinstance(value, memoryview):
        return bytes(value)
    return value


def _wrap_errors(exc: psycopg.Error) -> Exception:
    """Store code written for SQLite catches sqlite3.IntegrityError for "that key exists": keep that working."""
    if isinstance(exc, psycopg.errors.IntegrityError):
        return sqlite3.IntegrityError(str(exc).splitlines()[0])
    return exc


class PgTx:
    """One open transaction. Everything run through it commits together, or not at all."""

    def __init__(self, conn: psycopg.Connection):
        self._c = conn

    def execute(self, sql: str, params=()) -> PgResult:
        args = tuple(_clean(p) for p in params) if params else None
        try:
            cur = self._c.execute(translate(sql, args is not None), args)
            return PgResult(cur.fetchall() if cur.description else [], cur.rowcount)
        except psycopg.Error as exc:
            wrapped = _wrap_errors(exc)
            if wrapped is exc:
                raise
            raise wrapped from exc

    def executemany(self, sql: str, seq) -> int:
        rows = [tuple(_clean(p) for p in params) for params in seq]
        if not rows:
            return 0
        try:
            with self._c.cursor() as cur:
                cur.executemany(translate(sql, True), rows)
                return cur.rowcount
        except psycopg.Error as exc:
            wrapped = _wrap_errors(exc)
            if wrapped is exc:
                raise
            raise wrapped from exc

    def lock(self, key: str) -> None:
        """Wait until no other transaction holds `key`, then hold it until this one ends (any process)."""
        self._c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"release_b:{key}",))

    def try_lock(self, key: str) -> bool:
        """Like lock(), but never waits: True when this transaction now holds `key`, False when another does."""
        return bool(self._c.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                                    (f"release_b:{key}",)).fetchone()[0])

    @contextmanager
    def savepoint(self) -> Iterator[None]:
        """A statement that may fail (a duplicate key) without losing the whole transaction."""
        with self._c.transaction():
            yield


class ReleaseBPg:
    """A pool of connections to one Release B database, all running as the runtime role."""

    def __init__(self, target: PgTarget):
        self.target = target
        self._pool = ConnectionPool(
            target.dsn, min_size=0, max_size=POOL_MAX, max_idle=120, timeout=20, open=True,
            configure=self._configure, check=ConnectionPool.check_connection, name="release_b",
            kwargs={"row_factory": _row_factory, "prepare_threshold": None, "application_name": "anril_release_b"})

    def _configure(self, conn: psycopg.Connection) -> None:
        schema = self.target.schema
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", schema) or not (self.target.role is None or re.fullmatch(
                r"[a-z_][a-z0-9_]*", self.target.role)):
            raise ValueError("unsafe schema or role name")
        conn.execute(f"SET search_path TO {schema}, extensions, public")
        if self.target.role:
            conn.execute(f"SET ROLE {self.target.role}")
        conn.execute("SELECT set_config('statement_timeout', %s, false), set_config('lock_timeout', %s, false)",
                     (STATEMENT_TIMEOUT, LOCK_TIMEOUT))
        # Default scope for a bare statement is "system"; tx(tenant=...) narrows it for that transaction only.
        conn.execute("SELECT set_config('app.scope', 'system', false), set_config('app.tenant_id', '', false)")
        conn.commit()

    @contextmanager
    def tx(self, tenant: str | None = None, *, lock: str | None = None) -> Iterator[PgTx]:
        """One transaction. With tenant=..., row-level security shows and accepts that tenant's rows only."""
        with self._pool.connection() as conn:
            with conn.transaction():
                if tenant is not None:
                    conn.execute("SELECT set_config('app.scope', 'tenant', true), set_config('app.tenant_id', %s, true)",
                                 (str(tenant),))
                tx = PgTx(conn)
                if lock:
                    tx.lock(lock)
                yield tx

    def execute(self, sql: str, params=()) -> PgResult:
        """One statement in its own transaction (system scope)."""
        with self.tx() as tx:
            return tx.execute(sql, params)

    def executemany(self, sql: str, seq) -> int:
        with self.tx() as tx:
            return tx.executemany(sql, seq)

    # Stand-ins so code (and tests) written against a sqlite3 connection keep working.
    def commit(self) -> None:
        return None

    def close(self) -> None:
        return None

    def __enter__(self) -> "ReleaseBPg":
        return self

    def __exit__(self, *exc) -> None:
        return None

    def shutdown(self) -> None:
        self._pool.close()


_dbs: dict[PgTarget, ReleaseBPg] = {}
_dbs_lock = threading.Lock()


def open_db(target: PgTarget) -> ReleaseBPg:
    """The shared pool for this target (every store of one server uses the same one)."""
    with _dbs_lock:
        db = _dbs.get(target)
        if db is None:
            db = _dbs[target] = ReleaseBPg(target)
        return db


def close_target(target: PgTarget) -> None:
    with _dbs_lock:
        db = _dbs.pop(target, None)
    if db is not None:
        db.shutdown()


def close_all() -> None:
    with _dbs_lock:
        dbs, _dbs_snapshot = list(_dbs.values()), _dbs.clear()
    for db in dbs:
        try:
            db.shutdown()
        except Exception:
            logger.debug("release_b_pg: a pool did not close cleanly", exc_info=True)


def _refuse_transaction_pooler(target: PgTarget) -> None:
    """Supabase's port 6543 hands every transaction another connection. The role, the tenant scope and the
    crash-detection locks live on one connection, so there they would silently stop protecting anything."""
    try:
        ports = str(psycopg.conninfo.conninfo_to_dict(target.dsn).get("port") or "")
    except psycopg.Error:       # its message can quote the connection string, password included
        raise _startup_error("DATABASE_URL is not a valid Postgres connection string") from None
    if "6543" in ports.split(","):
        raise _startup_error("DATABASE_URL points at the transaction pooler (port 6543). Release B needs the session "
                             "pooler or a direct connection (port 5432)")


def check_ready(target: PgTarget) -> ReleaseBPg:
    """Start-up check. Raises ReleaseBStartupError, in plain words, when the schema, a component version or the
    role is wrong; returns the open db when all is well. Never creates or changes anything."""
    _refuse_transaction_pooler(target)
    try:
        db = open_db(target)
        with db.tx() as tx:
            if tx.execute("SELECT to_regnamespace(?)::text", (target.schema,)).fetchone()[0] is None:
                raise _startup_error(f"Postgres schema {target.schema!r} is missing: apply the "
                                     "DRAFT_release_b_postgres_*.sql migrations")
            have = {r["component"]: r["version"] for r in tx.execute(
                f"SELECT component, version FROM {target.schema}.schema_version").fetchall()}
            for component, wanted in EXPECTED_VERSIONS.items():
                if have.get(component) != wanted:       # newer is refused too: this code does not know its rules
                    raise _startup_error(f"Release B Postgres component {component!r} is at version "
                                         f"{have.get(component, 'missing')}, this server needs {wanted}: apply the "
                                         "matching DRAFT_release_b_postgres_*.sql, or run the matching server")
            who = tx.execute("SELECT r.rolname, r.rolsuper, r.rolbypassrls, "
                             "(SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = ?) AS owner "
                             "FROM pg_roles r WHERE r.rolname = current_user", (target.schema,)).fetchone()
            if who is None or who["rolsuper"] or who["rolbypassrls"] or who["rolname"] == who["owner"] or (
                    target.role and who["rolname"] != target.role):
                raise _startup_error(
                    "Release B must run as the non-owner, NOBYPASSRLS role "
                    f"{target.role or RUNTIME_ROLE!r}; the connection is running as {who['rolname'] if who else '?'!r}")
        return db
    except psycopg.Error as exc:
        close_target(target)
        raise _startup_error(f"Release B cannot use its Postgres storage ({type(exc).__name__}): "
                             f"{str(exc).splitlines()[0][:200]}") from exc
