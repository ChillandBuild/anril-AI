"""Mem0's storage in Postgres (schema release_b), so the server keeps no memory data on its own disk.

Stock Mem0 2.2.1 keeps two things in local files: vectors (here: Qdrant) and its change history (``history.db``,
SQLite). Release B swaps both for the tables of DRAFT_release_b_postgres_60_mem0.sql:

  ReleaseBPGVector   Mem0's own PGVector class, pointed at the pre-made, tenant-protected tables. It never creates
                     a table (the runtime role cannot), refuses to drop one, never closes the shared pool, and adds
                     the anril_tenant_id every row needs for row-level security.
  PgHistoryManager   Mem0's ``SQLiteManager`` interface (history + last-messages window) on Postgres, plus the
                     scrub/erase helpers Mem0NativeEngine uses for the privacy rules.
  tenant_context     the tenant of the call in progress. Every query below runs in a transaction scoped to that
                     tenant, so row-level security shows and accepts that tenant's rows only. With no tenant the
                     query is refused; it never falls back to seeing every tenant.
  tenant_bound_memory  Mem0 searches its name index on worker threads, which do not inherit the caller's tenant.
                     This hands those threads a store that already carries it.
"""

from __future__ import annotations

import contextlib
import copy
import os
import tempfile
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Iterator, Sequence

# Importing the SDK alone initializes a config file. Keep that disposable
# metadata out of the user's home, including when PGVector is imported first.
_sdk_config = tempfile.TemporaryDirectory(prefix="anril-mem0-config-")
os.environ["MEM0_TELEMETRY"] = "false"
os.environ["MEM0_DIR"] = _sdk_config.name

from mem0.vector_stores.pgvector import PGVector, _build_filter_conditions
from psycopg import sql

from app.companion import release_b_pg
from app.companion.release_b_pg import ReleaseBPg

MEMORY_TABLE = "mem0_vectors"
ENTITY_TABLE = "mem0_vectors_entities"
SCRUB_CHUNK = 500

_EDIT_TX: ContextVar[tuple | None] = ContextVar("mem0_pg_edit_tx", default=None)


@contextlib.contextmanager
def correction_transaction(db, tenant):
    """Keep Mem0's vector update and history append in the same transaction."""
    with db.tx(tenant=tenant) as tx:
        token = _EDIT_TX.set((db, tenant, tx))
        try:
            yield tx
        finally:
            _EDIT_TX.reset(token)


def _edit_transaction(db, tenant):
    active = _EDIT_TX.get()
    if active is None:
        return None
    if active[0] is not db or active[1] != tenant:
        raise PermissionError("Mismatched memory correction scope")
    return active[2]


_TENANT: ContextVar[str | None] = ContextVar("mem0_pg_tenant", default=None)
_HELD_MESSAGES: ContextVar[list | None] = ContextVar("mem0_pg_held_messages", default=None)


@contextlib.contextmanager
def tenant_context(tenant_id: str) -> Iterator[None]:
    """Everything Mem0 stores or reads inside this block belongs to ``tenant_id``."""
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise PermissionError("Mem0 storage needs a tenant")
    token = _TENANT.set(tenant_id)
    try:
        yield
    finally:
        _TENANT.reset(token)


def current_tenant() -> str | None:
    return _TENANT.get()


def exists_in_any_scope(store: "ReleaseBPGVector", memory_id: str) -> bool:
    """Does a memory with this id exist for any tenant? Reads in system scope and returns only yes or no."""
    try:
        uuid.UUID(str(memory_id))
    except ValueError:
        return False
    # The only all-tenant read of memories. It goes straight to the database handle, whose default is system scope,
    # so no store or context can be left able to see other tenants.
    return store._db.execute(f"SELECT 1 FROM {store.collection_name} WHERE id = ?::uuid",
                             (str(memory_id),)).fetchone() is not None


def tenant_bound_memory(memory_class: type) -> type:
    """Mem0's ``Memory`` whose name index is handed out already tied to the caller's tenant.

    Mem0 2.2.1 reads ``self.entity_store`` on the calling thread and then searches it on a ThreadPoolExecutor
    (_compute_entity_boosts). A ContextVar does not follow it there; a store that carries the tenant does."""

    class TenantBoundMemory(memory_class):
        @property
        def entity_store(self):
            store, tenant = memory_class.entity_store.fget(self), current_tenant()
            return store.for_tenant(tenant) if tenant else store

    return TenantBoundMemory


def verify_store_meta(db: ReleaseBPg, *, model: str, dims: int) -> None:
    """The embedding contract lives in the database. A different model or size would mix vectors: refuse."""
    row = db.execute("SELECT embedding_model, embedding_dims FROM mem0_store_meta WHERE collection = 'memories'").fetchone()
    if row is None or (row["embedding_model"], row["embedding_dims"]) != (model, dims):
        raise ValueError(f"Storage metadata mismatch: the database holds {tuple(row) if row else None}, "
                         f"this server needs {(model, dims)}.")


_OWN_TENANT = "tenant_id = current_setting('app.tenant_id')"      # set by _get_cursor on every call


class ReleaseBPGVector(PGVector):
    """Mem0's PGVector on a pre-made table inside the Release B schema. See the module note."""

    _tenant: str | None = None      # set only on the per-call copy made by for_tenant()

    def __init__(self, *, collection_name: str, embedding_model_dims: int, db: ReleaseBPg, **_unused: Any) -> None:
        if collection_name not in (MEMORY_TABLE, ENTITY_TABLE):
            raise ValueError(f"Unknown Release B vector table {collection_name!r}")
        self.collection_name = collection_name
        self.embedding_model_dims = embedding_model_dims
        self.use_diskann, self.use_hnsw = False, False
        self.connection_pool = db._pool            # the one shared pool; this class never closes it
        self._db = db
        self._collection_ensured = False

    def for_tenant(self, tenant: str) -> "ReleaseBPGVector":
        """This store tied to one tenant, on whichever thread it is used. Shares the pool; costs no query."""
        self._ensure_collection()
        bound = copy.copy(self)
        bound._tenant = tenant
        return bound

    def _call_tenant(self) -> str | None:
        inherited = current_tenant()
        if self._tenant and inherited and inherited != self._tenant:
            raise PermissionError("This store is tied to another tenant")
        return self._tenant or inherited

    # -- no DDL, no pool shutdown --
    def _ensure_collection(self) -> None:
        if self._collection_ensured:
            return
        found = self._db.execute("SELECT to_regclass(?) AS t", (f"{self._db.target.schema}.{self.collection_name}",)).fetchone()
        if found["t"] is None:
            raise RuntimeError(f"Release B vector table {self.collection_name!r} is missing: apply "
                               "DRAFT_release_b_postgres_60_mem0.sql")
        self._collection_ensured = True

    def create_col(self) -> None:
        raise RuntimeError("Release B vector tables are created by the migration, never at run time")

    def delete_col(self) -> None:
        raise RuntimeError("Release B vector tables are never dropped at run time")

    def reset(self) -> None:
        raise RuntimeError("Release B vector tables are never reset at run time")

    def list_cols(self) -> list[str]:
        return [row[0] for row in self._db.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = ?", (self._db.target.schema,)).fetchall()]

    def __del__(self) -> None:      # the parent would close the shared pool
        return None

    @contextlib.contextmanager
    def _get_cursor(self, commit: bool = False):
        """One transaction per call (commit on success, rollback on error), scoped to the call's tenant."""
        tenant = self._call_tenant()
        if not tenant:
            raise PermissionError("Refusing to read or change memories with no tenant in scope")
        tx = _edit_transaction(self._db, tenant)
        if tx is not None:
            with tx._c.cursor() as cur:
                yield cur
            return
        with self.connection_pool.connection() as conn:
            with conn.transaction():
                conn.execute("SELECT set_config('app.scope', 'tenant', true), set_config('app.tenant_id', %s, true)",
                             (tenant,))
                with conn.cursor() as cur:
                    yield cur

    def _tenant_payload(self, payload: dict | None) -> dict | None:
        """Every row names its tenant (the table's tenant_id is generated from it). Mem0's own entity rows do not,
        so the call's tenant is added; a row that names another tenant is refused."""
        if payload is None:
            return None
        tenant = self._call_tenant()
        named = payload.get("anril_tenant_id")
        if tenant and named and named != tenant:
            raise PermissionError("Refusing to store a row for another tenant")
        if not (named or tenant):
            raise PermissionError("Refusing to store a row with no tenant")
        return {**payload, "anril_tenant_id": named or tenant}

    def insert(self, vectors, payloads=None, ids=None) -> None:
        super().insert(vectors, [self._tenant_payload(p) for p in payloads or ()], ids)

    def update(self, vector_id, vector=None, payload=None) -> None:
        super().update(vector_id, vector, self._tenant_payload(payload))

    # -- every read names its tenant, so Postgres uses the (tenant, person, agent) index and ranks that client's rows
    #    only. Row-level security already hides the rest; Mem0's own SQL is unchanged. --
    def _own_rows(self) -> "ReleaseBPGVector":
        scoped = copy.copy(self)
        table = self._col()
        scoped._col = lambda: sql.SQL(f"(SELECT id, vector, payload FROM {{}} WHERE {_OWN_TENANT}) AS own").format(table)
        return scoped

    def search(self, *args, **kwargs):
        return PGVector.search(self._own_rows(), *args, **kwargs)

    def keyword_search(self, *args, **kwargs):
        return PGVector.keyword_search(self._own_rows(), *args, **kwargs)

    def list(self, *args, **kwargs):
        return PGVector.list(self._own_rows(), *args, **kwargs)

    # -- the page-by-page reads and filter deletes Mem0NativeEngine needs (Qdrant's scroll/delete/count) --
    def scroll(self, spec: dict[str, str], limit: int, after: str | None = None) -> tuple[list[SimpleNamespace], str | None]:
        """Up to ``limit`` rows whose payload equals every ``spec`` entry, by id after ``after``. Next page key or None."""
        self._ensure_collection()
        conds, params = _build_filter_conditions(spec)
        if after:
            conds.append("id > %s::uuid")
            params.append(after)
        where = sql.SQL("WHERE " + " AND ".join([_OWN_TENANT, *conds]))
        with self._get_cursor() as cur:
            cur.execute(sql.SQL("SELECT id, payload FROM {} {} ORDER BY id LIMIT %s").format(self._col(), where),
                        (*params, limit))
            rows = cur.fetchall()
        points = [SimpleNamespace(id=str(r[0]), payload=r[1]) for r in rows]
        return points, (points[-1].id if len(points) == limit else None)

    def delete_matching(self, spec: dict[str, str]) -> int:
        self._ensure_collection()
        conds, params = _build_filter_conditions(spec)
        if not conds:
            raise ValueError("Refusing to delete without a filter")
        with self._get_cursor() as cur:
            cur.execute(sql.SQL("DELETE FROM {} WHERE " + " AND ".join([_OWN_TENANT, *conds])).format(self._col()), params)
            return cur.rowcount

    def count_matching(self, spec: dict[str, str]) -> int:
        self._ensure_collection()
        conds, params = _build_filter_conditions(spec)
        where = sql.SQL("WHERE " + " AND ".join([_OWN_TENANT, *conds]))
        with self._get_cursor() as cur:
            cur.execute(sql.SQL("SELECT count(*) FROM {} {}").format(self._col(), where), params)
            return int(cur.fetchone()[0])


class PgHistoryManager:
    """Mem0's ``SQLiteManager`` (history + last-messages window) on Postgres, one tenant per call.

    Same methods and return shapes as Mem0 2.2.1's manager, so ``Memory`` cannot tell the difference. Writes with
    no tenant in scope are refused. The extra ``scrub_*`` / session methods are what Mem0NativeEngine uses to erase
    plaintext and prove nothing is left."""

    connection = None   # Mem0NativeEngine.close() looks for a SQLite connection to close

    def __init__(self, db: ReleaseBPg) -> None:
        self._db = db

    def _tx(self):
        tenant = current_tenant()
        if not tenant:
            raise PermissionError("Mem0 history may only be used inside a tenant scope")
        tx = _edit_transaction(self._db, tenant)
        if tx is not None:
            return contextlib.nullcontext(tx), tenant
        return self._db.tx(tenant=tenant), tenant

    # -- Mem0's own interface --
    def add_history(self, memory_id, old_memory, new_memory, event, *, created_at=None, updated_at=None,
                    is_deleted=0, actor_id=None, role=None) -> None:
        self.batch_add_history([{"memory_id": memory_id, "old_memory": old_memory, "new_memory": new_memory,
                                 "event": event, "created_at": created_at, "updated_at": updated_at,
                                 "is_deleted": is_deleted, "actor_id": actor_id, "role": role}])

    def batch_add_history(self, records: Sequence[dict[str, Any]]) -> None:
        if not records:
            return
        ctx, tenant = self._tx()
        with ctx as tx:
            tx.executemany(
                "INSERT INTO mem0_history (id, tenant_id, memory_id, old_memory, new_memory, event, created_at, "
                "updated_at, is_deleted, actor_id, role) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [(str(uuid.uuid4()), tenant, r.get("memory_id"), r.get("old_memory"), r.get("new_memory"),
                  r.get("event"), r.get("created_at"), r.get("updated_at"), r.get("is_deleted", 0),
                  r.get("actor_id"), r.get("role")) for r in records])

    def get_history(self, memory_id: str) -> list[dict[str, Any]]:
        ctx, tenant = self._tx()
        with ctx as tx:
            rows = tx.execute(
                "SELECT id, memory_id, old_memory, new_memory, event, created_at, updated_at, is_deleted, actor_id, "
                "role FROM mem0_history WHERE tenant_id = ? AND memory_id = ? "
                "ORDER BY created_at ASC NULLS FIRST, updated_at ASC NULLS FIRST, seq", (tenant, memory_id)).fetchall()
        return [{"id": r[0], "memory_id": r[1], "old_memory": r[2], "new_memory": r[3], "event": r[4],
                 "created_at": r[5], "updated_at": r[6], "is_deleted": bool(r[7]), "actor_id": r[8], "role": r[9]}
                for r in rows]

    @contextlib.contextmanager
    def hold_messages(self, held: list) -> Iterator[None]:
        """Collect what Mem0 would save here into ``held``. Mem0 saves an exchange's raw text even when it
        remembered nothing or failed; the caller saves it only once a memory is really stored, so a failed
        exchange leaves no text behind and costs the person none of their earlier window."""
        token = _HELD_MESSAGES.set(held)
        try:
            yield
        finally:
            _HELD_MESSAGES.reset(token)

    def save_messages(self, messages: list[dict[str, Any]], session_scope: str) -> None:
        if not messages:
            return
        held = _HELD_MESSAGES.get()
        if held is not None:
            held.append((messages, session_scope))
            return
        ctx, tenant = self._tx()
        now = datetime.now(timezone.utc).isoformat()
        with ctx as tx:
            tx.executemany(
                "INSERT INTO mem0_messages (id, tenant_id, session_scope, role, content, name, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                [(str(uuid.uuid4()), tenant, session_scope, m.get("role"), m.get("content"), m.get("name"), now)
                 for m in messages])
            # keep only the latest 10 per session, as Mem0 does
            tx.execute("DELETE FROM mem0_messages WHERE tenant_id = ? AND session_scope = ? AND id NOT IN ("
                       "SELECT id FROM mem0_messages WHERE tenant_id = ? AND session_scope = ? "
                       "ORDER BY seq DESC LIMIT 10)", (tenant, session_scope, tenant, session_scope))

    def get_last_messages(self, session_scope: str, limit: int = 10) -> list[dict[str, Any]]:
        ctx, tenant = self._tx()
        with ctx as tx:
            rows = tx.execute(
                "SELECT role, content, name, created_at FROM (SELECT role, content, name, created_at, seq "
                "FROM mem0_messages WHERE tenant_id = ? AND session_scope = ? ORDER BY seq DESC LIMIT ?) latest "
                "ORDER BY seq ASC", (tenant, session_scope, limit)).fetchall()
        return [{"role": r[0], "content": r[1], "name": r[2], "created_at": r[3]} for r in rows]

    def reset(self) -> None:
        raise RuntimeError("Release B's Mem0 history is never dropped at run time")

    def close(self) -> None:
        return None

    # -- privacy erase helpers (each verifies the rows are really gone) --
    def scrub_history(self, memory_ids: Sequence[str]) -> int:
        ids = [str(i) for i in memory_ids if i]
        if not ids:
            return 0
        ctx, tenant = self._tx()
        deleted = 0
        with ctx as tx:
            for start in range(0, len(ids), SCRUB_CHUNK):
                chunk = ids[start:start + SCRUB_CHUNK]
                deleted += tx.execute("DELETE FROM mem0_history WHERE tenant_id = ? AND memory_id = ANY(?)",
                                      (tenant, chunk)).rowcount
                left = tx.execute("SELECT COUNT(*) FROM mem0_history WHERE tenant_id = ? AND memory_id = ANY(?)",
                                  (tenant, chunk)).fetchone()[0]
                if left:
                    raise RuntimeError(f"Privacy invariant violated: {left} history rows remained after scrub.")
        return deleted

    def scrub_session_messages(self, session_scope: str) -> int:
        if not session_scope:
            return 0
        ctx, tenant = self._tx()
        with ctx as tx:
            deleted = tx.execute("DELETE FROM mem0_messages WHERE tenant_id = ? AND session_scope = ?",
                                 (tenant, session_scope)).rowcount
            left = tx.execute("SELECT COUNT(*) FROM mem0_messages WHERE tenant_id = ? AND session_scope = ?",
                              (tenant, session_scope)).fetchone()[0]
            if left:
                raise RuntimeError(f"Privacy invariant violated: {left} message rows remained after scrub.")
        return deleted

    def scrub_user_messages(self, user_key: str) -> int:
        if not user_key:
            return 0
        ctx, tenant = self._tx()
        with ctx as tx:
            return tx.execute("DELETE FROM mem0_messages WHERE tenant_id = ? AND position(? in session_scope) > 0",
                              (tenant, user_key)).rowcount

    def scrub_matching_content(self, session_scope: str, text: str) -> int:
        if not session_scope or not text:
            return 0
        ctx, tenant = self._tx()
        with ctx as tx:
            return tx.execute("DELETE FROM mem0_messages WHERE tenant_id = ? AND session_scope = ? AND content = ?",
                              (tenant, session_scope, text)).rowcount

    def register_session(self, user_scope_prefix: str, session_scope: str, tenant_key: str, agent_key: str) -> None:
        ctx, tenant = self._tx()
        with ctx as tx:
            tx.execute("INSERT OR IGNORE INTO mem0_user_sessions (tenant_id, user_scope_prefix, session_scope) "
                       "VALUES (?,?,?)", (tenant, user_scope_prefix, session_scope))
            tx.execute("INSERT OR IGNORE INTO mem0_session_owners (session_scope, tenant_id, tenant_key, agent_key) "
                       "VALUES (?,?,?,?)", (session_scope, tenant, tenant_key, agent_key))

    def scrub_orphaned_user_sessions(self, user_scope_prefix: str) -> int:
        ctx, tenant = self._tx()
        with ctx as tx:
            sessions = [r[0] for r in tx.execute(
                "SELECT session_scope FROM mem0_user_sessions WHERE tenant_id = ? AND user_scope_prefix = ?",
                (tenant, user_scope_prefix)).fetchall()]
            deleted = tx.execute("DELETE FROM mem0_messages WHERE tenant_id = ? AND session_scope = ANY(?)",
                                 (tenant, sessions)).rowcount if sessions else 0
            tx.execute("DELETE FROM mem0_user_sessions WHERE tenant_id = ? AND user_scope_prefix = ?",
                       (tenant, user_scope_prefix))
            if sessions:
                tx.execute("DELETE FROM mem0_session_owners WHERE tenant_id = ? AND session_scope = ANY(?) "
                           "AND NOT EXISTS (SELECT 1 FROM mem0_user_sessions u WHERE u.tenant_id = ? "
                           "AND u.session_scope = mem0_session_owners.session_scope)", (tenant, sessions, tenant))
        return deleted

    def owned_sessions(self, column: str, owner_key: str) -> set[str]:
        """Sessions registered for a tenant (column 'tenant_key') or one of its agents ('agent_key')."""
        if column not in ("tenant_key", "agent_key"):
            raise ValueError("unknown owner column")
        ctx, tenant = self._tx()
        with ctx as tx:
            return {r[0] for r in tx.execute(
                f"SELECT session_scope FROM mem0_session_owners WHERE tenant_id = ? AND {column} = ?",
                (tenant, owner_key)).fetchall()}

    def expire_messages(self, agent_key: str, cutoff) -> int:
        """Delete one agent's saved chat messages older than ``cutoff`` (an aware datetime)."""
        ctx, tenant = self._tx()
        with ctx as tx:
            return tx.execute(
                "DELETE FROM mem0_messages WHERE tenant_id = ? AND created_at::timestamptz < ? AND session_scope IN ("
                "SELECT session_scope FROM mem0_session_owners WHERE tenant_id = ? AND agent_key = ?)",
                (tenant, cutoff, tenant, agent_key)).rowcount

    def erase_sessions(self, sessions: Sequence[str]) -> None:
        """Forget the registrations of these sessions (their messages are scrubbed separately)."""
        if not sessions:
            return
        ctx, tenant = self._tx()
        with ctx as tx:
            tx.execute("DELETE FROM mem0_user_sessions WHERE tenant_id = ? AND session_scope = ANY(?)", (tenant, list(sessions)))
            tx.execute("DELETE FROM mem0_session_owners WHERE tenant_id = ? AND session_scope = ANY(?)", (tenant, list(sessions)))
