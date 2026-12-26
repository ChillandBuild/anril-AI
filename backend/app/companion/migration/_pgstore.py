"""Postgres backing for the migration package's stores (journal, namespaces, cutover, import checkpoint).

Each store keeps its SQLite constructor; given a PgTarget instead of a path it uses this connection look-alike:
the store's own SQL (with "?" placeholders) runs unchanged. Two differences from SQLite are handled here:

  * A transaction (`with store._tx() as conn`) holds a Postgres advisory lock named for the store, so two
    processes serialise exactly as BEGIN IMMEDIATE serialised two writers of one file.
  * SQLite had ONE connection, so a read made while a transaction was open (even through another method)
    saw that transaction's uncommitted rows. Here a read made on the same thread while a transaction is open
    is routed into that transaction, which keeps that behaviour.
"""
from __future__ import annotations

import re
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from .. import release_b_pg


_QUOTED = re.compile(r"('(?:[^']|'')*')")
_NAMED = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")


def _positional(sql: str, params: Any) -> tuple[str, Any]:
    """SQLite allows :name placeholders with a dict; the Postgres layer takes "?" and a sequence."""
    if not isinstance(params, dict):
        return sql, params
    order: list[Any] = []
    parts = _QUOTED.split(sql)
    for i in range(0, len(parts), 2):
        def take(m: "re.Match[str]") -> str:
            order.append(params[m.group(1)])
            return "?"
        parts[i] = _NAMED.sub(take, parts[i])
    return "".join(parts), tuple(order)


class PgConnection:
    def __init__(self, target: release_b_pg.PgTarget, lock_key: str):
        self.target = target
        self._db = release_b_pg.open_db(target)
        self._key = f"migration:{lock_key}"
        self._local = threading.local()

    def _open_tx(self):
        return getattr(self._local, "tx", None)

    def execute(self, sql: str, params: Any = ()):
        tx = self._open_tx()
        sql, params = _positional(sql, params)
        return (tx or self._db).execute(sql, params)

    def executemany(self, sql: str, seq: Any):
        tx = self._open_tx()
        return (tx or self._db).executemany(sql, seq)

    @contextmanager
    def tx(self) -> Iterator["PgConnection"]:
        if self._open_tx() is not None:
            raise RuntimeError("a migration transaction is already open on this thread")
        with self._db.tx(lock=self._key) as tx:
            self._local.tx = tx
            try:
                yield self
            finally:
                self._local.tx = None

    # sqlite3.Connection look-alikes (autocommit; a transaction is `tx()`)
    def commit(self) -> None:
        return None

    def close(self) -> None:
        return None

    def __enter__(self) -> "PgConnection":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    @contextmanager
    def session_lock(self, name: str) -> Iterator[None]:
        """Try (never wait) for a lock that lasts as long as this block, across every server. Raises
        BlockingIOError when another holds it. Dies with its connection, so a crashed server never keeps it."""
        with self._db._pool.connection() as conn:
            key = f"release_b:{self._key}:{name}"
            got = conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS got", (key,)).fetchone()[0]
            conn.commit()
            if not got:
                raise BlockingIOError(name)
            try:
                yield
            finally:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (key,))
                conn.commit()
