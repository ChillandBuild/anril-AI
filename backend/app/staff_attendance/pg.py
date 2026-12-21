"""The connection to the attendance tables: our own Postgres, schema "attendance", over DATABASE_URL (the session pooler
string the job queue already uses). PostgREST cannot see this schema on purpose, so this is the only way in; db.py holds
every query and this file only runs them.

    one(sql, *args)   the first row (dict) or None        rows(...)   every row
    val(...)          the first column of the first row   col(...)    the first column of every row
    count(...)        how many rows changed               hit(...)    True when exactly one did (ours)
    insert(...)       the new row's id                    run(...)    just do it

Three helpers, because the database is a network trip away:
    with tx(key):     several writes as one. key = what is locked meanwhile (a company id): two with the same key wait.
    with scope():     one request / one WhatsApp message / one job: the same read asked twice is answered from memory.
    with serial(key): one at a time per key in this process (two quick taps by one person).

Every connection works as the database role attendance_app, which owns this schema and has no rights on any other table
of ours: a mistake here can't touch leads, chats or payments.

Everything here is blocking: call it from a plain `def` route or asyncio.to_thread, never on the event loop."""
import hashlib
import logging
import threading
from contextlib import contextmanager
from contextvars import ContextVar

import psycopg
from psycopg.adapt import Loader
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import settings

logger = logging.getLogger(__name__)

SCHEMA = "attendance"
ROLE: str | None = "attendance_app"  # tests on an empty database set it to None
URL: str | None = None               # tests set it; else settings.database_url

_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()
_conn: ContextVar[psycopg.Connection | None] = ContextVar("attendance_tx", default=None)
_cache: ContextVar[dict | None] = ContextVar("attendance_cache", default=None)
_writes = 0  # +1 at every write in this process: whatever was read before it is asked again
_NO_SUCH_VALUE = (psycopg.errors.InvalidTextRepresentation, psycopg.errors.NumericValueOutOfRange)


class NotConfigured(RuntimeError):
    """DATABASE_URL is not set on this server."""


class _Number(Loader):
    """NUMERIC and DOUBLE PRECISION as plain numbers, whole ones as int: a pay factor of 2 prints as "2", not "2.0"."""

    def load(self, data):
        value = float(bytes(data))
        return int(value) if value.is_integer() else value


def _configure(conn: psycopg.Connection) -> None:
    for name in ("numeric", "float8"):  # on this connection only: the job queue's own are left alone
        conn.adapters.register_loader(name, _Number)
    conn.execute(f"SET search_path TO {SCHEMA}" + (f"; SET ROLE {ROLE}" if ROLE else ""))  # one trip, no parameters
    conn.commit()


def configured() -> bool:
    return bool(URL or settings.database_url)


def _connect() -> ConnectionPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                if not configured():
                    raise NotConfigured("DATABASE_URL is not set on this server.")
                # min_size=0: a server where no client uses attendance keeps no connection open
                _pool = ConnectionPool(
                    URL or settings.database_url, min_size=0, max_size=6, max_idle=120, timeout=15, open=True,
                    configure=_configure, name="attendance",
                    kwargs={"row_factory": dict_row, "prepare_threshold": None, "application_name": "attendance"},
                )
    return _pool


def close() -> None:
    global _pool
    pool, _pool = _pool, None
    if pool:
        pool.close()


# ---------- running ----------

def _wrote() -> None:
    global _writes
    _writes += 1


def _run(sql: str, args: tuple):
    """(rows, how many changed). A write outside tx() is its own transaction."""
    # Postgres text can't hold a zero character, or half an emoji (a cut-off JSON "\ud83e")
    args = tuple(a.replace("\0", "").encode("utf-8", "replace").decode() if isinstance(a, str)
                 else int(a) if isinstance(a, bool) else a for a in args)
    reading = sql.lstrip()[:6].upper() == "SELECT"
    conn = _conn.get()
    if conn is not None:
        cur = conn.execute(sql, args)
        out = (cur.fetchall() if cur.description else [], cur.rowcount)
    else:
        with _connect().connection() as c:
            try:
                cur = c.execute(sql, args)
                out = (cur.fetchall() if cur.description else [], cur.rowcount)
            except _NO_SUCH_VALUE:
                if not reading:
                    raise
                c.rollback()  # "abc" compared with a number column: no such row (a hand-made link), not an error
                out = ([], 0)
    if not reading:
        _wrote()
    return out


def rows(sql: str, *args) -> list[dict]:
    cache = _cache.get()
    if cache is None or _conn.get() is not None or sql.lstrip()[:6].upper() != "SELECT":
        return _run(sql, args)[0]
    key = (sql, repr(args))
    had = cache.get(key)
    if had is None or had[0] != _writes:
        now = _writes  # before the read: a write meanwhile makes this answer old
        had = cache[key] = (now, _run(sql, args)[0])
    return [dict(r) for r in had[1]]  # the caller may change its rows


def one(sql: str, *args) -> dict | None:
    found = rows(sql, *args)
    return found[0] if found else None


def val(sql: str, *args):
    row = one(sql, *args)
    return next(iter(row.values())) if row else None


def col(sql: str, *args) -> list:
    return [next(iter(r.values())) for r in rows(sql, *args)]


def count(sql: str, *args) -> int:
    return _run(sql, args)[1]


def hit(sql: str, *args) -> bool:
    return count(sql, *args) == 1


def insert(sql: str, *args) -> int:
    return _run(f"{sql} RETURNING id", args)[0][0]["id"]


def run(sql: str, *args) -> None:
    _run(sql, args)


# ---------- transactions, one request's memory, taking turns ----------

def _lock_number(key: object) -> int:
    return int.from_bytes(hashlib.sha256(f"{SCHEMA}:{key}".encode()).digest()[:4], "big", signed=True)


@contextmanager
def tx(key: object = "all"):
    if _conn.get() is not None:  # a nested one joins the outer one
        yield
        return
    with _connect().connection() as conn:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (_lock_number("lock"), _lock_number(key)))
            token = _conn.set(conn)
            try:
                yield
            finally:
                _conn.reset(token)
                _wrote()
    _wrote()  # after the commit too: another request may have read the old rows meanwhile


@contextmanager
def scope():
    if _cache.get() is not None or _conn.get() is not None:
        yield
        return
    token = _cache.set({})
    try:
        yield
    finally:
        _cache.reset(token)


_turns: dict[str, list] = {}  # key -> [lock, how many hold or wait for it]
_turns_lock = threading.Lock()


@contextmanager
def serial(key: str):
    with _turns_lock:
        turn = _turns.setdefault(key, [threading.Lock(), 0])
        turn[1] += 1
    try:
        with turn[0]:
            yield
    finally:
        with _turns_lock:
            turn[1] -= 1
            if not turn[1]:
                _turns.pop(key, None)


# ---------- the same question about many people, asked once ----------

_crew: ContextVar[tuple | None] = ContextVar("attendance_crew", default=None)


@contextmanager
def crew(ids):
    """Inside, a `for_person` query about one of these people is asked for all of them at once and remembered."""
    token = _crew.set((frozenset(ids), {}))
    try:
        yield
    finally:
        _crew.reset(token)


def for_person(name: str, load, staff_id: int, *rest) -> list[dict]:
    """load(ids, *rest) → rows with staff_id. → the rows of this one person."""
    crew_now = _crew.get()
    if crew_now is None or staff_id not in crew_now[0]:
        return load([staff_id], *rest)
    ids, memory = crew_now
    key = (name, rest)
    had = memory.get(key)
    if had is None or had[0] != _writes:
        now, by = _writes, {}
        for row in load(sorted(ids), *rest):
            by.setdefault(row["staff_id"], []).append(row)
        had = memory[key] = (now, by)
    return [dict(r) for r in had[1].get(staff_id, [])]
