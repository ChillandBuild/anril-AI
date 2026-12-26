"""A small durable to-do list in front of Mem0: one row per saved message, on the same disk as its history.

queued -> writing -> done | parked | erased. Text is wiped as soon as a row leaves the queue, except in
parked rows, which keep it for a person to retry until ``prune``. A row that was "writing" when the
process died is parked, never re-sent: the provider may already have charged for it.
"""
import contextlib
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE,
  tenant TEXT NOT NULL, agent TEXT NOT NULL, person TEXT NOT NULL,
  payload TEXT, state TEXT NOT NULL DEFAULT 'queued'
    CHECK (state IN ('queued', 'writing', 'done', 'parked', 'erased')),
  attempts INTEGER NOT NULL DEFAULT 0, code TEXT, created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS deliveries_state ON deliveries (state, seq);
CREATE INDEX IF NOT EXISTS deliveries_owner ON deliveries (tenant, agent, person);
CREATE TABLE IF NOT EXISTS barriers (
  tenant TEXT NOT NULL, agent TEXT NOT NULL, person TEXT NOT NULL, at REAL NOT NULL,
  PRIMARY KEY (tenant, agent, person));
"""


class Deliveries:
    def __init__(self, path, clock=time.time):
        self._clock, self._lock = clock, threading.RLock()
        path = Path(path)
        # Only one process may own the list: a second one would take a write still running for a dead one.
        self._owner = sqlite3.connect(f"{path}.lock", timeout=0, check_same_thread=False, isolation_level=None)
        try:
            self._owner.execute("BEGIN EXCLUSIVE")   # held until close, or until this process dies
        except sqlite3.OperationalError:
            self._owner.close()
            raise RuntimeError("Another process is already saving memories from this folder") from None
        os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA secure_delete = ON")
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.executescript(_SCHEMA)
        self.interrupted = self._db.execute(
            "UPDATE deliveries SET state='parked', code='interrupted', updated=? WHERE state='writing'",
            (clock(),)).rowcount

    @contextlib.contextmanager
    def _change(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def add(self, token, tenant, agent, person, payload, *, said_at) -> str:
        """'queued', 'duplicate', or 'erased' when the person was forgotten after this was said."""
        now = self._clock()
        with self._change() as db:
            if db.execute("SELECT 1 FROM deliveries WHERE token=?", (token,)).fetchone():
                return "duplicate"
            if db.execute("SELECT 1 FROM barriers WHERE tenant=? AND agent IN ('', ?) AND person IN ('', ?) "
                          "AND at >= ?", (tenant, agent, person, said_at)).fetchone():
                return "erased"
            db.execute("INSERT INTO deliveries (token, tenant, agent, person, payload, created, updated) "
                       "VALUES (?,?,?,?,?,?,?)", (token, tenant, agent, person,
                                                  json.dumps(payload, ensure_ascii=False), now, now))
        return "queued"

    def waiting(self):
        """Tenants with something queued."""
        with self._change() as db:
            return [r[0] for r in db.execute("SELECT DISTINCT tenant FROM deliveries WHERE state='queued'")]

    def claim(self, skip=()):
        """The oldest queued row, in the order things were said. ``skip``: tenants that must wait."""
        with self._change() as db:
            row = db.execute("SELECT seq, tenant, agent, person, payload, attempts FROM deliveries WHERE state='queued' "
                             f"AND tenant NOT IN ({','.join('?' * len(skip))}) ORDER BY seq LIMIT 1",
                             tuple(skip)).fetchone()
            if not row:
                return None
            db.execute("UPDATE deliveries SET state='writing', attempts=attempts+1, updated=? WHERE seq=?",
                       (self._clock(), row[0]))
        return row[0], row[1:4], json.loads(row[4]), row[5] + 1

    def finish(self, seq, state, code=None):
        """``queued`` puts it back in its old place; ``done`` wipes the text."""
        with self._change() as db:
            db.execute("UPDATE deliveries SET state=?, code=?, updated=?, "
                       "payload=CASE WHEN ? = 'done' THEN NULL ELSE payload END "
                       "WHERE seq=? AND state='writing'", (state, code, self._clock(), state, seq))

    def erase(self, tenant, agent="", person=""):
        """Wipe waiting text and refuse anything said before now. An empty agent or person means all."""
        if not tenant:
            raise ValueError("Erasing needs a tenant")
        now = self._clock()
        with self._change() as db:
            db.execute("INSERT INTO barriers VALUES (?,?,?,?) ON CONFLICT DO UPDATE SET at=MAX(at, excluded.at)",
                       (tenant, agent, person, now))
            return db.execute(
                "UPDATE deliveries SET payload=NULL, updated=?, "
                "state=CASE WHEN state='done' THEN 'done' ELSE 'erased' END, agent='', person='' "
                "WHERE tenant=? AND (?='' OR agent=?) AND (?='' OR person=?)",
                (now, tenant, agent, agent, person, person)).rowcount

    def retry_parked(self, seq, tenant) -> bool:
        """A person's decision only: this may pay for the same message twice."""
        with self._change() as db:
            return db.execute("UPDATE deliveries SET state='queued', code=NULL, updated=? WHERE seq=? "
                              "AND tenant=? AND state='parked' AND payload IS NOT NULL",
                              (self._clock(), seq, tenant)).rowcount == 1

    def prune(self, *, parked_days=7, done_days=90):
        """Parked text goes after a week. Finished tokens stay longer, so late repeats are still caught."""
        now = self._clock()
        with self._change() as db:
            db.execute("UPDATE deliveries SET payload=NULL WHERE state='parked' AND updated < ?",
                       (now - parked_days * 86400,))
            db.execute("DELETE FROM deliveries WHERE state IN ('done', 'erased', 'parked') AND payload IS NULL "
                       "AND updated < ?", (now - done_days * 86400,))

    def counts(self) -> dict:
        with self._lock:
            return dict(self._db.execute("SELECT state, COUNT(*) FROM deliveries GROUP BY state").fetchall())

    def parked(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT seq, tenant, code, attempts, updated FROM deliveries "
                                    "WHERE state='parked' ORDER BY seq").fetchall()
        return [dict(zip(("seq", "tenant", "code", "attempts", "updated"), row)) for row in rows]

    def close(self):
        with self._lock:
            self._db.close()
            self._owner.close()
