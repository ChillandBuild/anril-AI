"""Durable queue of memory work: completed exchanges waiting for a real engine to save them.

A reply only adds a row here; a worker saves it later, so a slow memory writer never delays a reply and a
restart never loses acknowledged work. Rules:
- one row per idempotency key, so a retried request adds nothing;
- one job at a time per person and agent, oldest first, so corrections land after what they correct;
- a worker holds a lease; a crashed worker's lease runs out and the job returns to the queue. Its paid
  calls reuse the same keys, so the gateway refuses to pay twice and the job is parked for a person;
- failures retry with backoff up to MAX_ATTEMPTS, then park. Uncertain charges park at once.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app.companion import release_b_pg
from app.companion.release_b_pg import PgTarget

from .contract import Owner

# Refusals at save time that mean the turn may never be kept: the person asked to forget it,
# or said it in an off period. An operator stop (emergency off, memory switched off) only means Mem0 did not
# save it: no record, so Card V1 may still learn it after an undo.
NOT_KEPT_AT_SAVE = ("skipped:all_blocked",)
TURN_STATES = ("learned", "not_allowed", "deferred", "writing", "uncertain")
RESOLVED_FOR_REPLAY = ("learned", "not_allowed", "writing", "uncertain")
REVIEWED_ROLLBACK_JOB_CODE = "reviewed_rollback_to_card"


def turn_id(key_or_exchange_id: str) -> str:
    """The chat turn a job or exchange is about: the user message's id, the last part of
    'tenant:agent:<id>' (live chat) or 'migration:<run>:<id>' (a migration's hand-over)."""
    return str(key_or_exchange_id or "").rsplit(":", 1)[-1]


MAX_ATTEMPTS = 5
BASE_BACKOFF_SECONDS = 30
LEASE_SECONDS = 300


@dataclass(frozen=True)
class Job:
    seq: int
    key: str
    owner: Owner
    engine: str
    payload: dict[str, Any]
    attempts: int
    config_version: int | None


class JobQueue:
    def __init__(self, path: "str | Path | PgTarget", *, clock: Callable[[], float] = time.time) -> None:
        self._lock, self.clock = threading.RLock(), clock
        self._local = threading.local()          # the open Postgres transaction of this thread, if any
        self._depth = 0
        self._pg = isinstance(path, PgTarget)
        if self._pg:
            # Postgres: the tables come from DRAFT_release_b_postgres_30_queue.sql; nothing is created here.
            self._db = release_b_pg.open_db(path)
            self._conn = self._db                # so code written for a sqlite3 connection still works
            return
        release_b_pg.require_local_allowed("JobQueue")
        if str(path) == ":memory:":
            raise ValueError("The memory job queue must live on disk")
        p = Path(path)
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None, timeout=10)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS rb_jobs (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL UNIQUE,
                tenant_id TEXT NOT NULL, agent_id TEXT NOT NULL, user_id TEXT NOT NULL,
                conversation_id TEXT, engine TEXT NOT NULL, config_version INTEGER,
                payload TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending',      -- pending | leased | done | parked
                attempts INTEGER NOT NULL DEFAULT 0,
                not_before REAL NOT NULL DEFAULT 0,
                lease_owner TEXT, lease_until REAL,
                code TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS rb_jobs_owner ON rb_jobs(tenant_id, agent_id, user_id, state, seq);
            -- Everyone whose memory an engine may hold: retention and erasure walk this list.
            -- One row per chat turn (keyed by the user message's id) that an engine dealt with, kept after the
            -- job row is cleaned up: which turns another engine learned ('learned'), which could not be kept
            -- when said ('not_allowed'), through known ('deferred') and unknown ('writing', 'uncertain')
            -- pending work. Ids only; Card V1's learner and migration recovery use this without chat text.
            CREATE TABLE IF NOT EXISTS rb_turns (
                tenant_id TEXT NOT NULL, agent_id TEXT NOT NULL, user_id TEXT NOT NULL,
                message_id TEXT NOT NULL, state TEXT NOT NULL, updated_at REAL NOT NULL,
                PRIMARY KEY (tenant_id, agent_id, message_id));
            CREATE INDEX IF NOT EXISTS rb_turns_learned_by_user ON rb_turns(tenant_id, agent_id, user_id, updated_at)
                WHERE state='learned';
            CREATE TABLE IF NOT EXISTS rb_owners (
                tenant_id TEXT NOT NULL, agent_id TEXT NOT NULL, user_id TEXT NOT NULL, engine TEXT NOT NULL,
                last_seen REAL NOT NULL, PRIMARY KEY (tenant_id, agent_id, user_id, engine));
            -- Durable cross-process lease preventing duplicate Playground test runs across multiple servers.
            CREATE TABLE IF NOT EXISTS rb_playground_leases (
                tenant_id TEXT NOT NULL, agent_id TEXT NOT NULL,
                owner_token TEXT NOT NULL, run_key TEXT,
                lease_until REAL NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
                PRIMARY KEY (tenant_id, agent_id));
        """)
        lease_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(rb_playground_leases)").fetchall()}
        for col, ddl in (
            ("run_key", "TEXT"),
            ("created_at", "REAL NOT NULL DEFAULT 0"),
            ("updated_at", "REAL NOT NULL DEFAULT 0"),
        ):
            if col not in lease_cols:
                self._conn.execute(f"ALTER TABLE rb_playground_leases ADD COLUMN {col} {ddl}")

    @contextmanager
    def _tx(self, tenant: str | None = None):
        if self._pg:
            open_tx = getattr(self._local, "tx", None)
            if open_tx is not None:              # already inside one: its commit covers this work too
                yield open_tx
                return
            with self._db.tx(tenant) as tx:
                self._local.tx = tx
                try:
                    yield tx
                finally:
                    self._local.tx = None
            return
        with self._lock:
            if self._depth:                      # already inside one: its commit covers this work too
                yield self._conn
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._depth = 0

    def _q(self, sql: str, args: tuple = (), tenant: str | None = None):
        """One read. (On Postgres it joins this thread's open transaction, else runs in its own.)"""
        if not self._pg:
            with self._lock:
                cur = self._conn.execute(sql, args)
                return release_b_pg.PgResult(cur.fetchall(), cur.rowcount)
        open_tx = getattr(self._local, "tx", None)
        if open_tx is not None:
            return open_tx.execute(sql, args)
        with self._db.tx(tenant) as tx:
            return tx.execute(sql, args)

    def enqueue(self, key: str, owner: Owner, engine: str, payload: dict[str, Any], *,
                config_version: int | None = None, not_before: float | None = None) -> bool:
        """True when queued, including work resumed after a reviewed migration rollback."""
        now = self.clock()
        with self._tx(owner.tenant_id) as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO rb_jobs (key, tenant_id, agent_id, user_id, conversation_id, engine,
                   config_version, payload, not_before, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (key, owner.tenant_id, owner.agent_id, owner.user_id, owner.conversation_id, engine,
                 config_version, json.dumps(payload), now if not_before is None else not_before, now, now))
            if cur.rowcount == 0:
                # A reviewed switch can be retried. Reopen only a job the rollback closed and
                # whose turn has no completed, refused or uncertain write.
                cur = conn.execute(
                    "UPDATE rb_jobs SET state='pending', code=NULL, payload=?, conversation_id=?, "
                    "config_version=?, not_before=?, updated_at=? WHERE key=? AND tenant_id=? AND agent_id=? "
                    "AND user_id=? AND engine=? AND state='done' AND code=? AND NOT EXISTS ("
                    "SELECT 1 FROM rb_turns WHERE tenant_id=? AND agent_id=? AND message_id=? "
                    "AND state IN ('learned', 'not_allowed', 'writing', 'uncertain'))",
                    (json.dumps(payload), owner.conversation_id, config_version,
                     now if not_before is None else not_before, now, key, owner.tenant_id, owner.agent_id,
                     owner.user_id, engine, REVIEWED_ROLLBACK_JOB_CODE,
                     owner.tenant_id, owner.agent_id, turn_id(key)),
                )
            conn.execute("INSERT INTO rb_owners VALUES (?,?,?,?,?) ON CONFLICT (tenant_id, agent_id, user_id, engine) "
                         "DO UPDATE SET last_seen=excluded.last_seen",
                         (owner.tenant_id, owner.agent_id, owner.user_id, engine, now))
            return cur.rowcount == 1

    def schedule_owner(self, owner: Owner, *, at: float, cap_after_first: float | None = None) -> int:
        """Set when this person's waiting work runs (batching). ``cap_after_first`` keeps the longest wait
        from the oldest waiting exchange, so constant chatting cannot postpone saving for ever."""
        with self._tx(owner.tenant_id) as conn:
            first = conn.execute("SELECT MIN(created_at) t FROM rb_jobs WHERE tenant_id=? AND agent_id=? AND "
                                 "user_id=? AND state='pending'", (owner.tenant_id, owner.agent_id,
                                                                   owner.user_id)).fetchone()["t"]
            if first is None:
                return 0
            when = at if cap_after_first is None else min(at, first + cap_after_first)
            # work waiting out a retry keeps its later time: a new message must not cut its backoff short
            return conn.execute("UPDATE rb_jobs SET not_before=?, updated_at=? WHERE tenant_id=? AND agent_id=? "
                                "AND user_id=? AND state='pending' AND (attempts = 0 OR not_before < ?)",
                                (when, self.clock(), owner.tenant_id, owner.agent_id, owner.user_id, when)).rowcount

    def pending_count(self, owner: Owner) -> int:
        return self._q("SELECT COUNT(*) n FROM rb_jobs WHERE tenant_id=? AND agent_id=? AND "
                       "user_id=? AND state='pending'",
                       (owner.tenant_id, owner.agent_id, owner.user_id), owner.tenant_id).fetchone()["n"]

    def has_waiting_retry(self, owner: Owner) -> bool:
        """True when this owner has a queued memory save waiting out a retry backoff."""
        row = self._q(
            "SELECT 1 FROM rb_jobs WHERE tenant_id=? AND agent_id=? AND user_id=? AND "
            "state='pending' AND attempts > 0 AND not_before > ? LIMIT 1",
            (owner.tenant_id, owner.agent_id, owner.user_id, self.clock()),
            owner.tenant_id,
        ).fetchone()
        return row is not None

    def requeue_prefix_split(self, remaining: list[Job], worker_id: str) -> None:
        """Return tail jobs of a leased batch back to pending without charging an attempt."""
        if not remaining:
            return
        now = self.clock()
        with self._tx(remaining[0].owner.tenant_id) as conn:
            conn.executemany(
                "UPDATE rb_jobs SET state='pending', lease_owner=NULL, lease_until=NULL, "
                "attempts=CASE WHEN attempts > 0 THEN attempts - 1 ELSE 0 END, "
                "updated_at=? WHERE seq=? AND state='leased' AND lease_owner=?",
                [(now, j.seq, worker_id) for j in remaining],
            )

    @staticmethod
    def _playground_lease_key(tenant_id: str, agent_id: str) -> str:
        return f"pg_play:{tenant_id}\x1f{agent_id}"

    def acquire_playground_lease(self, tenant_id: str, agent_ids: list[str], *,
                                 owner_token: str, run_key: str | None = None,
                                 ttl_seconds: float = 180.0) -> bool:
        """Atomically lease all test agent ids for one Playground turn across server processes."""
        if not agent_ids:
            return True
        if not owner_token or not str(owner_token).strip():
            raise ValueError("owner_token is required")
        sorted_ids = sorted(set(agent_ids))
        placeholders = ",".join("?" * len(sorted_ids))
        now = float(self.clock())
        until = now + float(ttl_seconds)
        with self._tx(tenant_id) as conn:
            if self._pg:
                for aid in sorted_ids:
                    conn.lock(self._playground_lease_key(tenant_id, aid))
            rows = conn.execute(
                f"SELECT agent_id, owner_token, lease_until FROM rb_playground_leases "
                f"WHERE tenant_id=? AND agent_id IN ({placeholders})",
                (tenant_id, *sorted_ids),
            ).fetchall()
            for row in rows:
                if row["owner_token"] != owner_token and float(row["lease_until"]) > now:
                    return False
            conn.executemany(
                "INSERT INTO rb_playground_leases "
                "(tenant_id, agent_id, owner_token, run_key, lease_until, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT (tenant_id, agent_id) DO UPDATE SET "
                "owner_token=excluded.owner_token, run_key=excluded.run_key, "
                "lease_until=excluded.lease_until, "
                "created_at=CASE "
                "WHEN rb_playground_leases.owner_token=excluded.owner_token "
                "AND rb_playground_leases.lease_until>? "
                "THEN rb_playground_leases.created_at ELSE excluded.created_at END, "
                "updated_at=excluded.updated_at",
                [(tenant_id, aid, owner_token, run_key, until, now, now, now) for aid in sorted_ids],
            )
        return True

    def renew_playground_lease(self, tenant_id: str, agent_ids: list[str], *,
                               owner_token: str, ttl_seconds: float = 180.0) -> bool:
        """Atomically extend active leases still owned by `owner_token`; False if any was lost/expired."""
        if not agent_ids:
            return True
        if not owner_token or not str(owner_token).strip():
            raise ValueError("owner_token is required")
        sorted_ids = sorted(set(agent_ids))
        placeholders = ",".join("?" * len(sorted_ids))
        now = float(self.clock())
        until = now + float(ttl_seconds)
        with self._tx(tenant_id) as conn:
            if self._pg:
                for aid in sorted_ids:
                    conn.lock(self._playground_lease_key(tenant_id, aid))
            rows = conn.execute(
                f"SELECT agent_id, owner_token, lease_until FROM rb_playground_leases "
                f"WHERE tenant_id=? AND agent_id IN ({placeholders})",
                (tenant_id, *sorted_ids),
            ).fetchall()
            by_aid = {r["agent_id"]: r for r in rows}
            for aid in sorted_ids:
                row = by_aid.get(aid)
                if row is None or row["owner_token"] != owner_token or float(row["lease_until"]) <= now:
                    return False
            updated = conn.execute(
                f"UPDATE rb_playground_leases SET lease_until=?, updated_at=? "
                f"WHERE tenant_id=? AND owner_token=? AND lease_until>? AND agent_id IN ({placeholders})",
                (until, now, tenant_id, owner_token, now, *sorted_ids),
            ).rowcount
            return updated == len(sorted_ids)

    def release_playground_lease(self, tenant_id: str, agent_ids: list[str], *, owner_token: str) -> int:
        """Release Playground leases owned by `owner_token`. Returns count of deleted rows."""
        if not agent_ids:
            return 0
        if not owner_token or not str(owner_token).strip():
            raise ValueError("owner_token is required")
        sorted_ids = sorted(set(agent_ids))
        placeholders = ",".join("?" * len(sorted_ids))
        with self._tx(tenant_id) as conn:
            if self._pg:
                for aid in sorted_ids:
                    conn.lock(self._playground_lease_key(tenant_id, aid))
            return conn.execute(
                f"DELETE FROM rb_playground_leases WHERE tenant_id=? AND owner_token=? "
                f"AND agent_id IN ({placeholders})",
                (tenant_id, owner_token, *sorted_ids),
            ).rowcount

    def inspect_playground_lease(self, tenant_id: str, agent_id: str) -> dict[str, Any] | None:
        """Read-only inspection of a Playground lease row for diagnostics and tests."""
        row = self._q(
            "SELECT tenant_id, agent_id, owner_token, run_key, lease_until, created_at, updated_at "
            "FROM rb_playground_leases WHERE tenant_id=? AND agent_id=?",
            (tenant_id, agent_id),
            tenant_id,
        ).fetchone()
        if row is None:
            return None
        return {
            "tenant_id": row["tenant_id"],
            "agent_id": row["agent_id"],
            "owner_token": row["owner_token"],
            "run_key": row["run_key"],
            "lease_until": float(row["lease_until"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def claim_batch(self, worker_id: str, *, max_items: int = 20,
                    lease_seconds: float = LEASE_SECONDS, only: Owner | None = None) -> list[Job]:
        """All waiting work of one person whose turn has come, oldest first; [] when nothing is due.

        only: "save now" for that one person (their batch is due at once); nobody else's work is touched."""
        now = self.clock()
        with self._tx(only.tenant_id if only is not None else None) as conn:
            conn.execute("UPDATE rb_jobs SET state='pending', lease_owner=NULL, lease_until=NULL, updated_at=? "
                         "WHERE state='leased' AND lease_until < ?", (now, now))
            if only is not None:
                if self._pg and not conn.try_lock(self._claim_key(only.tenant_id, only.agent_id, only.user_id)):
                    return []                  # another server is claiming this person's work right now
                head = conn.execute(
                    "SELECT * FROM rb_jobs j WHERE state='pending' AND tenant_id=? AND agent_id=? AND user_id=? "
                    "AND NOT EXISTS (SELECT 1 FROM rb_jobs e WHERE e.tenant_id=j.tenant_id AND e.agent_id=j.agent_id "
                    "AND e.user_id=j.user_id AND e.state='leased') ORDER BY seq LIMIT 1",
                    (only.tenant_id, only.agent_id, only.user_id)).fetchone()
                if head is not None and head["attempts"] and head["not_before"] > now:
                    # the oldest waiting work is waiting out a retry (e.g. a budget stop): "save now" waits too.
                    # It only skips the batching wait, so it can't burn the 5 attempts or save out of order.
                    return []
            else:
                head = self._head_due(conn, now)
            if head is None:
                return []
            rows = conn.execute("SELECT * FROM rb_jobs WHERE tenant_id=? AND agent_id=? AND user_id=? AND "
                                "state='pending' AND (? = 0 OR attempts = 0 OR not_before <= ?) ORDER BY seq LIMIT ?",
                                (head["tenant_id"], head["agent_id"], head["user_id"], int(only is not None), now,
                                 max_items)).fetchall()   # save now: work still waiting out a retry stays put
            for i, row in enumerate(rows):
                if (row["conversation_id"], row["engine"]) != (head["conversation_id"], head["engine"]):
                    rows = rows[:i]
                    break   # older work must finish before moving to another conversation or engine
            conn.executemany("UPDATE rb_jobs SET state='leased', lease_owner=?, lease_until=?, attempts=attempts+1, "
                             "updated_at=? WHERE seq=?", [(worker_id, now + lease_seconds, now, r["seq"]) for r in rows])
        return [Job(seq=r["seq"], key=r["key"],
                    owner=Owner(r["tenant_id"], r["agent_id"], r["user_id"], r["conversation_id"]),
                    engine=r["engine"], payload=json.loads(r["payload"]), attempts=r["attempts"] + 1,
                    config_version=r["config_version"]) for r in rows]

    _DUE = """SELECT * FROM rb_jobs j WHERE state='pending' AND not_before <= ?
                   AND NOT EXISTS (SELECT 1 FROM rb_jobs e WHERE e.tenant_id=j.tenant_id AND e.agent_id=j.agent_id
                       AND e.user_id=j.user_id AND e.state='leased')
                   AND NOT EXISTS (SELECT 1 FROM rb_jobs e WHERE e.tenant_id=j.tenant_id AND e.agent_id=j.agent_id
                       AND e.user_id=j.user_id AND e.state='pending' AND e.seq < j.seq AND e.not_before > ?)"""

    @staticmethod
    def _claim_key(tenant_id: str, agent_id: str, user_id: str) -> str:
        return f"jobs:claim:{tenant_id}\x1f{agent_id}\x1f{user_id}"

    def _head_due(self, conn, now: float):
        """The oldest due job of a person nobody is saving right now, or None."""
        if not self._pg:
            return conn.execute(self._DUE + " ORDER BY seq LIMIT 1", (now, now)).fetchone()
        # Postgres: several servers poll at once. Take a lock on the person (never waiting: a person someone
        # else holds is skipped, like FOR UPDATE SKIP LOCKED), then look again, because the holder may just
        # have committed a lease that makes this person's work not due.
        tried: set[tuple[str, str, str]] = set()
        for cand in conn.execute(self._DUE + " ORDER BY seq LIMIT 200", (now, now)).fetchall():
            who = (cand["tenant_id"], cand["agent_id"], cand["user_id"])
            if who in tried:
                continue
            tried.add(who)
            if not conn.try_lock(self._claim_key(*who)):
                continue
            head = conn.execute(self._DUE + " AND j.tenant_id=? AND j.agent_id=? AND j.user_id=? ORDER BY seq LIMIT 1",
                                (now, now, *who)).fetchone()
            if head is not None:
                return head
        return None

    @staticmethod
    def _tenant_of(jobs: list[Job]) -> str | None:
        owner = getattr(jobs[0], "owner", None) if jobs else None
        return getattr(owner, "tenant_id", None)

    def _end(self, jobs: list[Job], worker_id: str, sets: str, args: tuple) -> bool:
        with self._tx(self._tenant_of(jobs)) as conn:
            n = 0
            for job in jobs:
                n += conn.execute(f"UPDATE rb_jobs SET {sets}, lease_owner=NULL, lease_until=NULL, updated_at=? "
                                  "WHERE seq=? AND state='leased' AND lease_owner=?",
                                  (*args, self.clock(), job.seq, worker_id)).rowcount
            return n == len(jobs)   # False: a lease ran out and another worker owns that job now

    def done(self, jobs: list[Job], worker_id: str, code: str | None = None) -> bool:
        """Finish a batch. A save that ran ('stored', 'nothing_to_store') marks its turns learned; one skipped
        because the memory could not be kept marks them not_allowed, in the same transaction."""
        state = ("learned" if code in ("stored", "nothing_to_store")
                 else "not_allowed" if code in NOT_KEPT_AT_SAVE else None)
        with self._tx(self._tenant_of(jobs)):
            ok = self._end(jobs, worker_id, "state='done', code=?", (code,))
            if ok and state:
                for job in jobs:
                    self.set_turns(job.owner.tenant_id, job.owner.agent_id, job.owner.user_id,
                                   [turn_id(job.key)], state)
            return ok

    def _lock_writing_lease(self, conn, job: Job, worker_id: str, now: float) -> bool:
        return conn.execute(
            "UPDATE rb_jobs SET updated_at=? WHERE seq=? AND tenant_id=? AND state='leased' "
            "AND lease_owner=? AND lease_until>=? AND attempts=?",
            (now, job.seq, job.owner.tenant_id, worker_id, now, job.attempts)).rowcount == 1

    def begin_write(self, job: Job, worker_id: str) -> bool:
        """Persist an in-progress turn before calling the native engine. A recovered write is held."""
        owner, now = job.owner, self.clock()
        with self._tx(owner.tenant_id) as conn:
            if not self._lock_writing_lease(conn, job, worker_id, now):
                return False
            self._extend_lease(conn, job, worker_id, now)
            return conn.execute(
                "INSERT INTO rb_turns VALUES (?,?,?,?,'writing',?) "
                "ON CONFLICT (tenant_id, agent_id, message_id) DO UPDATE "
                "SET state='writing', updated_at=excluded.updated_at "
                "WHERE rb_turns.user_id=excluded.user_id AND rb_turns.state='deferred'",
                (owner.tenant_id, owner.agent_id, owner.user_id, turn_id(job.key), now)).rowcount == 1

    @staticmethod
    def _extend_lease(conn, job: Job, worker_id: str, now: float) -> None:
        """A batch is saved one exchange at a time and can outlast one lease. Each exchange renews what this
        worker still holds for the person; a lease that already ran out is never revived."""
        conn.execute("UPDATE rb_jobs SET lease_until=? WHERE tenant_id=? AND agent_id=? AND user_id=? "
                     "AND state='leased' AND lease_owner=? AND lease_until>=?",
                     (now + LEASE_SECONDS, job.owner.tenant_id, job.owner.agent_id, job.owner.user_id, worker_id, now))

    def finish_write(self, job: Job, worker_id: str) -> None:
        """One exchange of a batch is stored: record it before the next one starts, so a crash later in the
        batch cannot make it look unfinished."""
        owner = job.owner
        with self._tx(owner.tenant_id) as conn:
            self.set_turns(owner.tenant_id, owner.agent_id, owner.user_id, [turn_id(job.key)], "learned")
            self._extend_lease(conn, job, worker_id, self.clock())

    def writing_since(self, jobs: list[Job]) -> dict[str, float]:
        """{turn id: when its save began} for the turns of these jobs whose save never reported back."""
        owner = jobs[0].owner                    # a batch is always one person's
        rows = self._q("SELECT message_id, updated_at FROM rb_turns WHERE tenant_id=? AND agent_id=? AND user_id=? "
                       f"AND state='writing' AND message_id IN ({','.join('?' * len(jobs))})",
                       (owner.tenant_id, owner.agent_id, owner.user_id, *(turn_id(j.key) for j in jobs)),
                       owner.tenant_id).fetchall()
        return {r["message_id"]: float(r["updated_at"]) for r in rows}

    def is_being_saved(self, owner: Owner) -> bool:
        """Some worker, on this server or another, holds this person's work right now."""
        return self._q("SELECT 1 FROM rb_jobs WHERE tenant_id=? AND agent_id=? AND user_id=? AND state='leased' "
                       "AND lease_until>=? LIMIT 1", (owner.tenant_id, owner.agent_id, owner.user_id, self.clock()),
                       owner.tenant_id).fetchone() is not None

    def clear_blocked_write(self, job: Job, worker_id: str, previous_state: str | None) -> None:
        """Restore the pre-write state only when the engine confirms the attempt was blocked before dispatch."""
        owner, now = job.owner, self.clock()
        args = (owner.tenant_id, owner.agent_id, owner.user_id, turn_id(job.key))
        match = "tenant_id=? AND agent_id=? AND user_id=? AND message_id=? AND state='writing'"
        with self._tx(owner.tenant_id) as conn:
            if not self._lock_writing_lease(conn, job, worker_id, now):
                return
            if previous_state == "deferred":
                conn.execute(f"UPDATE rb_turns SET state='deferred', updated_at=? WHERE {match}", (now, *args))
            else:
                conn.execute(f"DELETE FROM rb_turns WHERE {match}", args)

    def set_turns(self, tenant_id: str, agent_id: str, user_id: str, message_ids: list[str], state: str) -> None:
        """Record a completed/refused/uncertain outcome for a new, deferred or writing turn."""
        if state not in TURN_STATES:
            raise ValueError(f"unknown turn state {state!r}")
        now = self.clock()
        with self._tx(tenant_id) as conn:
            for mid in message_ids:
                if not mid:
                    continue
                conn.execute(
                    "INSERT INTO rb_turns VALUES (?,?,?,?,?,?) ON CONFLICT (tenant_id, agent_id, message_id) DO "
                    "UPDATE SET state=excluded.state, updated_at=excluded.updated_at "
                    "WHERE rb_turns.user_id=excluded.user_id AND ("
                    "(rb_turns.state='deferred' AND excluded.state!='deferred') OR "
                    "(rb_turns.state='writing' AND excluded.state IN ('learned', 'not_allowed', 'uncertain')))",
                    (tenant_id, agent_id, user_id, mid, state, now))

    def turn_states(self, tenant_id: str, agent_id: str, message_ids: list[str]) -> dict[str, str]:
        ids = [m for m in message_ids if m]
        out: dict[str, str] = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            rows = self._q(
                f"SELECT message_id, state FROM rb_turns WHERE tenant_id=? AND agent_id=? AND message_id IN "
                f"({','.join('?' * len(part))})", (tenant_id, agent_id, *part), tenant_id).fetchall()
            out.update({r["message_id"]: r["state"] for r in rows})
        return out

    def latest_learned(self, tenant_id: str, agent_id: str, user_id: str | None = None) -> dict[str, float]:
        query, args = _latest_learned_query(tenant_id, agent_id, user_id)
        return {r["user_id"]: float(r["latest"]) for r in self._q(query, args, tenant_id).fetchall()}

    def deferred_turns(self, tenant_id: str, agent_id: str, user_id: str) -> set[str]:
        rows = self._q("SELECT message_id FROM rb_turns WHERE tenant_id=? AND agent_id=? AND "
                       "user_id=? AND state='deferred'", (tenant_id, agent_id, user_id), tenant_id).fetchall()
        return {r["message_id"] for r in rows}

    def park(self, jobs: list[Job], worker_id: str, code: str) -> bool:
        return self._end(jobs, worker_id, "state='parked', code=?", (code,))

    def wait_for_store(self, jobs: list[Job], worker_id: str, code: str, wait: float = 60.0) -> bool:
        """Work that was claimed but never sent: a check it depends on could not be read (the chat database is
        down), or an earlier exchange of its batch stopped. It waits and is tried again; this does not count as
        one of its attempts, so it is never parked for something that happened to other work."""
        return self._end(jobs, worker_id, "state='pending', code=?, not_before=?, attempts=CASE WHEN attempts > 2 THEN attempts-1 ELSE 1 END",
                         (code, self.clock() + wait))

    def retry_later(self, jobs: list[Job], worker_id: str, code: str) -> bool:
        if max(j.attempts for j in jobs) >= MAX_ATTEMPTS:
            return self.park(jobs, worker_id, f"gave_up:{code}")
        wait = BASE_BACKOFF_SECONDS * (2 ** (max(j.attempts for j in jobs) - 1))
        return self._end(jobs, worker_id, "state='pending', code=?, not_before=?", (code, self.clock() + wait))

    def erase(self, tenant_id: str, agent_id: str | None = None, user_id: str | None = None) -> int:
        """Forgetting: every row for that person goes, in any state. Waiting and parked work would write the
        memory back; finished and in-flight rows still hold the chat text. A batch a worker is running right
        now loses its lease (its finish is refused) and what it saves is purged by the forget marker."""
        clauses, args = ["tenant_id=?"], [tenant_id]
        if agent_id:
            clauses.append("agent_id=?"), args.append(agent_id)
        if user_id:
            clauses.append("user_id=?"), args.append(user_id)
        with self._tx(tenant_id) as conn:
            conn.execute(f"DELETE FROM rb_turns WHERE {' AND '.join(clauses)}", args)
            return conn.execute(f"DELETE FROM rb_jobs WHERE {' AND '.join(clauses)}", args).rowcount

    def expire_older_than(self, cutoff_ts: float, tenant_id: str | None = None) -> int:
        """Finished and parked rows hold exchange text; keep them no longer than chat retention.
        One client's rows, or everyone's."""
        with self._tx(tenant_id) as conn:
            if tenant_id is None:
                return conn.execute("DELETE FROM rb_jobs WHERE state IN ('done','parked') AND updated_at < ?",
                                    (cutoff_ts,)).rowcount
            return conn.execute("DELETE FROM rb_jobs WHERE state IN ('done','parked') AND updated_at < ? "
                                "AND tenant_id = ?", (cutoff_ts, tenant_id)).rowcount

    def register_owner(self, owner: Owner, engine: str) -> None:
        """Someone whose memories a migration copies in: erase, retention and rollback must know them even
        if they never chat again. Never seen (last_seen 0) until a chat turn is queued."""
        with self._tx(owner.tenant_id) as conn:
            conn.execute("INSERT INTO rb_owners VALUES (?,?,?,?,0) "
                         "ON CONFLICT (tenant_id, agent_id, user_id, engine) DO NOTHING",
                         (owner.tenant_id, owner.agent_id, owner.user_id, engine))

    def forget_owners(self, tenant_id: str, agent_id: str | None) -> int:
        with self._tx(tenant_id) as conn:
            if agent_id is None:
                return conn.execute("DELETE FROM rb_owners WHERE tenant_id=?", (tenant_id,)).rowcount
            return conn.execute("DELETE FROM rb_owners WHERE tenant_id=? AND agent_id=?",
                                (tenant_id, agent_id)).rowcount

    def owners(self) -> list[tuple[Owner, str]]:
        rows = self._q("SELECT * FROM rb_owners ORDER BY tenant_id, agent_id, user_id").fetchall()
        return [(Owner(r["tenant_id"], r["agent_id"], r["user_id"]), r["engine"]) for r in rows]

    def latest_timezone(self, owner: Owner) -> str | None:
        """The time zone of this person's newest queued chat turn (kept up to the queue's retention), or None."""
        row = self._q("SELECT payload FROM rb_jobs WHERE tenant_id=? AND agent_id=? AND user_id=? "
                      "ORDER BY seq DESC LIMIT 1",
                      (owner.tenant_id, owner.agent_id, owner.user_id), owner.tenant_id).fetchone()
        return json.loads(row["payload"]).get("tz") if row else None

    def owners_seen(self) -> list[tuple[Owner, str, float]]:
        """owners() with when each last had a chat turn queued (the weekly tidy-up runs only after new chat).
        People a migration copied in who have not chatted since are left out: tidying them would cost money."""
        rows = self._q("SELECT * FROM rb_owners WHERE last_seen > 0 ORDER BY last_seen").fetchall()
        return [(Owner(r["tenant_id"], r["agent_id"], r["user_id"]), r["engine"], r["last_seen"]) for r in rows]

    def unsaved_for_agent(self, tenant_id: str, agent_id: str, engine: str) -> dict[str, dict[str, Any]]:
        """Per person: chat turns queued for `engine` that it has not saved yet (waiting, running or parked).

        {user_id: {"leased": n_running, "waiting": n_other, "earliest_observed_at": iso}}. A rollback uses
        it to know which turns Card V1 must still learn from the chat history. A lease that has run out
        belongs to a save that died: it counts as waiting, not running."""
        now = self.clock()
        rows = self._q(
            "SELECT user_id, state, lease_until, payload FROM rb_jobs WHERE tenant_id=? AND agent_id=? AND engine=? "
            "AND state IN ('pending', 'leased', 'parked')", (tenant_id, agent_id, engine), tenant_id).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            entry = out.setdefault(r["user_id"], {"leased": 0, "waiting": 0, "earliest_observed_at": None})
            running = r["state"] == "leased" and r["lease_until"] is not None and r["lease_until"] >= now
            entry["leased" if running else "waiting"] += 1
            at = (json.loads(r["payload"]) or {}).get("observed_at")
            if at and (entry["earliest_observed_at"] is None or str(at) < entry["earliest_observed_at"]):
                entry["earliest_observed_at"] = str(at)
        return out

    def close_for_engine_switch(self, tenant_id: str, agent_id: str, engine: str, code: str) -> int:
        """Waiting and parked turns for `engine` are closed (never run later on an engine the agent left).
        Running ones are left to finish; the caller waits for them. One whose lease ran out (its save died)
        is closed too."""
        now = self.clock()
        with self._tx(tenant_id) as conn:
            return conn.execute("UPDATE rb_jobs SET state='done', code=?, lease_owner=NULL, lease_until=NULL, "
                                "updated_at=? WHERE tenant_id=? AND agent_id=? AND engine=? AND (state IN "
                                "('pending', 'parked') OR (state='leased' AND lease_until < ?))",
                                (code, now, tenant_id, agent_id, engine, now)).rowcount

    def queued_by_chat(self, key: str) -> bool:
        """Live chat already queued this turn (and no rollback handed it back to Card V1 since)."""
        row = self._q("SELECT state, code FROM rb_jobs WHERE key=?", (key,)).fetchone()
        if row is None:
            return False
        code = str(row["code"] or "")
        return row["state"] != "done" or not (
            code.startswith("moved_to_card_v1") or code == REVIEWED_ROLLBACK_JOB_CODE
        )

    def release_leases(self, tenant_id: str, agent_id: str, engine: str) -> int:
        """Recover local restart leases. Shared Postgres jobs keep their lease until it expires."""
        if self._pg:
            return 0
        with self._tx(tenant_id) as conn:
            return conn.execute("UPDATE rb_jobs SET state='pending', lease_owner=NULL, lease_until=NULL, updated_at=? "
                                "WHERE tenant_id=? AND agent_id=? AND engine=? AND state='leased'",
                                (self.clock(), tenant_id, agent_id, engine)).rowcount

    def people(self, tenant_id: str, agent_id: str, engine: str) -> set[str]:
        """Everyone whose memory `engine` may hold for this agent."""
        rows = self._q("SELECT user_id FROM rb_owners WHERE tenant_id=? AND agent_id=? AND engine=?",
                       (tenant_id, agent_id, engine), tenant_id).fetchall()
        return {r["user_id"] for r in rows}

    def counts(self, tenant_id: str) -> dict[str, int]:
        rows = self._q("SELECT state, COUNT(*) n FROM rb_jobs WHERE tenant_id=? GROUP BY state",
                       (tenant_id,), tenant_id).fetchall()
        return {r["state"]: r["n"] for r in rows}

    def parked(self, tenant_id: str) -> list[dict[str, Any]]:
        rows = self._q("SELECT seq, agent_id, code, attempts FROM rb_jobs "
                       "WHERE tenant_id=? AND state='parked' ORDER BY seq", (tenant_id,), tenant_id).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        if self._pg:
            return                               # the pool is shared by every Release B store
        with self._lock:
            self._conn.close()


# --- reading the turn record without a running queue (Release B switched off, or start-up not finished) -------------

def _latest_learned_query(tenant_id: str, agent_id: str, user_id: str | None) -> tuple[str, tuple]:
    sql = ("SELECT user_id, MAX(updated_at) AS latest FROM rb_turns "
           "WHERE tenant_id=? AND agent_id=? AND state='learned'")
    args = (tenant_id, agent_id)
    if user_id is not None:
        sql += " AND user_id=?"
        args += (user_id,)
    return sql + " GROUP BY user_id", args


def latest_learned_from(target: "str | Path | PgTarget", tenant_id: str, agent_id: str,
                        user_id: str | None = None) -> dict[str, float]:
    """Read the last durable save timestamp for each person, without starting a queue."""
    query, args = _latest_learned_query(tenant_id, agent_id, user_id)
    if isinstance(target, PgTarget):
        with release_b_pg.open_db(target).tx(tenant_id) as tx:
            return {r["user_id"]: float(r["latest"]) for r in tx.execute(query, args).fetchall()}
    path = Path(target)
    if not path.exists():
        return {}
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rb_turns'").fetchone():
            return {}
        return {uid: float(at) for uid, at in conn.execute(query, args)}
    finally:
        conn.close()


def has_turn_records_in(target: "str | Path | PgTarget") -> bool:
    """Whether this place holds Release B turn records at all. A Postgres target is shared storage: always yes.
    A file path: yes when the file exists. Cheap, and it never creates anything."""
    if isinstance(target, PgTarget):
        return True
    return Path(target).exists()


def turn_states_from(target: "str | Path | PgTarget", tenant_id: str, agent_id: str,
                     message_ids: list[str]) -> dict[str, str]:
    """{message_id: state} from rb_turns, read straight from a Postgres target or a read-only SQLite file. Reads
    only: a missing file, or a file with no rb_turns table, answers {} and nothing is created."""
    ids = [m for m in message_ids if m]
    found: dict[str, str] = {}
    if not ids:
        return found
    if isinstance(target, PgTarget):
        db = release_b_pg.open_db(target)
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            with db.tx(tenant_id) as tx:
                found.update({r["message_id"]: r["state"] for r in tx.execute(
                    f"SELECT message_id, state FROM rb_turns WHERE tenant_id=? AND agent_id=? AND message_id IN "
                    f"({','.join('?' * len(part))})", (tenant_id, agent_id, *part)).fetchall()})
        return found
    path = Path(target)
    if not path.exists():
        return found
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rb_turns'").fetchone():
            return found
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            found.update(dict(conn.execute(
                f"SELECT message_id, state FROM rb_turns WHERE tenant_id=? AND agent_id=? AND message_id IN "
                f"({','.join('?' * len(part))})", (tenant_id, agent_id, *part)).fetchall()))
    finally:
        conn.close()
    return found
