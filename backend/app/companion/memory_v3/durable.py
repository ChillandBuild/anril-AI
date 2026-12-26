"""Single-host SQLite inbox and memory store for opt-in, low-volume pilots.

The vector and its validated record commit together. Mem0's Qdrant backend
ranks an ephemeral view of the selected scope, never a shared plaintext index.
All providers are injected. An abandoned lease parks rather than rebilling.
"""

from __future__ import annotations

import json
import math
import sqlite3
import struct
import time
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .contracts import Scope


class PermanentWriteError(RuntimeError):
    """Unknown billing, permanent provider or validation failure."""


class RetryableWriteError(RuntimeError):
    """A confirmed safe-to-retry failure before any uncertain charges."""


def _key(*items):
    return sha256(json.dumps(items, separators=(",", ":")).encode()).hexdigest()


def _owner(s: Scope):
    return _key(s.tenant_id, s.user_id)


def _scope(s: Scope):
    return _key(_owner(s), s.namespace, s.profile_id, s.agent_id)


def _timestamp(turn):
    try:
        stamp = datetime.fromisoformat(turn["ts"])
        return stamp.timestamp() if stamp.tzinfo else 0
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return 0


class DurableStore:
    def __init__(self, path, embed, *, clock=time.time, lease_seconds=300):
        directory = Path(path)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / "memory.sqlite3"
        self.path.touch(mode=0o600, exist_ok=True)
        self.embed = embed
        self.clock = clock
        self.lease_seconds = lease_seconds
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS inbox(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT, sid TEXT, token TEXT UNIQUE,
                    scope TEXT, turns TEXT, state TEXT, attempts INTEGER DEFAULT 0,
                    available REAL DEFAULT 0, lease TEXT);
                CREATE INDEX IF NOT EXISTS queue_order ON inbox(sid,state,seq);
                CREATE TABLE IF NOT EXISTS facts(
                    id TEXT PRIMARY KEY, owner TEXT, sid TEXT, scope TEXT, data TEXT, vector BLOB);
                CREATE INDEX IF NOT EXISTS by_scope ON facts(sid);
                CREATE INDEX IF NOT EXISTS by_owner ON facts(owner);
                CREATE TABLE IF NOT EXISTS barriers(key TEXT PRIMARY KEY, cutoff REAL);
            """)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def close(self):
        """No persistent clients or connections."""

    def cutoff(self, scope: Scope) -> float:
        with self._db() as db:
            return self._cutoff(db, scope) or 0

    @staticmethod
    def _cutoff(db, s):
        return db.execute(
            "SELECT max(cutoff) FROM barriers WHERE key IN (?,?,?,'retired')",
            (_owner(s), _scope(s), _key("agent", s.tenant_id, s.agent_id)),
        ).fetchone()[0]

    def enqueue(self, scope: Scope, turns: list[dict]) -> bool:
        if not turns or turns[-1].get("role") != "user" or not turns[-1].get("id"):
            raise ValueError("expected a final identified user message")
        sid = _scope(scope)
        token = _key(sid, scope.conversation_id or "", turns[-1]["id"])
        with self._db() as db:
            cutoff = self._cutoff(db, scope)
            if cutoff is not None:
                if _timestamp(turns[-1]) <= cutoff:
                    return False
                turns = [t for t in turns if _timestamp(t) > cutoff]
            return bool(
                db.execute(
                    """
                INSERT INTO inbox(owner,sid,token,scope,turns,state) VALUES (?,?,?,?,?,'queued')
                ON CONFLICT(token) DO NOTHING
                """,
                    (
                        _owner(scope),
                        sid,
                        token,
                        json.dumps(asdict(scope)),
                        json.dumps(turns),
                    ),
                ).rowcount
            )

    def pending(self, scope, limit=5):
        with self._db() as db:
            rows = db.execute(
                """SELECT turns FROM inbox WHERE sid=? AND state IN ('queued','leased')
                                 ORDER BY seq DESC LIMIT ?""",
                (_scope(scope), max(0, limit)),
            )
            return [json.loads(r["turns"])[-1] for r in rows][::-1]

    @staticmethod
    def _active(db, sid):
        return db.execute(
            """SELECT id,data,vector FROM facts WHERE sid=?
                          AND json_extract(data,'$.status') != 'superseded' ORDER BY rowid""",
            (sid,),
        ).fetchall()

    def _claim(self):
        now = self.clock()
        with self._db() as db:
            db.execute(
                """UPDATE inbox SET state='parked',lease=NULL
                          WHERE state='leased' AND available<=?""",
                (now,),
            )
            row = db.execute(
                """
                SELECT * FROM inbox j WHERE state='queued' AND available<=?
                  AND NOT EXISTS(SELECT 1 FROM inbox earlier WHERE earlier.sid=j.sid
                    AND earlier.seq<j.seq AND earlier.state IN ('queued','leased'))
                ORDER BY seq LIMIT 1""",
                (now,),
            ).fetchone()
            if row is None:
                return None
            lease = uuid4().hex
            db.execute(
                """UPDATE inbox SET state='leased',attempts=attempts+1,lease=?,available=?
                          WHERE seq=?""",
                (lease, now + self.lease_seconds, row["seq"]),
            )
            existing = [
                json.loads(r["data"]) for r in self._active(db, row["sid"])[-30:]
            ]
            return row, lease, existing

    def _vector(self, text, kind):
        vector = self.embed(text, kind)
        if (
            len(vector) != 768
            or any(type(v) not in (float, int) or not math.isfinite(v) for v in vector)
            or not any(vector)
        ):
            raise PermanentWriteError("Invalid embedding")
        return vector

    def process_one(self, writer) -> bool:
        claimed = self._claim()
        if not claimed:
            return False
        row, lease, existing = claimed
        known = {r["id"] for r in existing}
        writing = True
        try:
            records = writer(
                Scope(**json.loads(row["scope"])), json.loads(row["turns"]), existing
            )
            writing = False
            updates, inserts = {}, []
            enriched = {}
            seen = set()
            for record in records:
                if record["status"] not in ("confirmed", "uncertain", "conflicting"):
                    raise PermanentWriteError("Invalid fact status")
                (source,) = record["source_message_ids"]
                if source in seen:
                    raise PermanentWriteError("Multiple claims for one source")
                seen.add(source)
                if source != json.loads(row["turns"])[-1]["id"]:
                    # Delayed evidence may enrich the original but cannot revive or duplicate it.
                    prior = next(
                        (r for r in existing if r["source_message_ids"] == [source]),
                        None,
                    )
                    if (
                        prior
                        and prior["status"] == "confirmed"
                        and prior["fact"] == record["fact"]
                        and record["status"] == "confirmed"
                        and record.get("reason")
                        and not prior.get("reason")
                        and not record.get("supersedes")
                        and not record.get("conflicts_with")
                    ):
                        enriched[prior["id"]] = dict(
                            prior,
                            reason=record["reason"],
                            reason_status="confirmed",
                            reason_evidence_ids=record["reason_evidence_ids"],
                            owner_visible=prior.get("owner_visible", False)
                            and record.get("owner_visible", False),
                        )
                    continue
                for field, state in (
                    ("supersedes", "superseded"),
                    ("conflicts_with", "conflicting"),
                ):
                    for target in record.get(field, []):
                        if (
                            target not in known
                            or updates.setdefault(target, state) != state
                        ):
                            raise PermanentWriteError("Invalid correction target")
                item = dict(record, id=str(uuid4()))
                with self._db() as db:
                    if not db.execute(
                        "SELECT 1 FROM inbox WHERE lease=?", (lease,)
                    ).fetchone():
                        return True
                vec = struct.pack("<768f", *self._vector(item["fact"], "document"))
                inserts.append(
                    (
                        item["id"],
                        row["owner"],
                        row["sid"],
                        row["scope"],
                        json.dumps(item),
                        vec,
                    )
                )
            with self._db() as db:
                if not db.execute(
                    """UPDATE inbox SET state='done',turns=NULL,scope=NULL,lease=NULL
                                     WHERE seq=? AND lease=? AND available>?""",
                    (row["seq"], lease, self.clock()),
                ).rowcount:
                    return True
                for rid, entry in enriched.items():
                    db.execute(
                        "UPDATE facts SET data=? WHERE sid=? AND id=?",
                        (json.dumps(entry), row["sid"], rid),
                    )
                for rid, status in updates.items():
                    db.execute(
                        "UPDATE facts SET data=json_set(data,'$.status',?) WHERE sid=? AND id=?",
                        (status, row["sid"], rid),
                    )
                db.executemany("INSERT INTO facts VALUES (?,?,?,?,?,?)", inserts)
            return True
        except Exception as exc:
            retry = (
                writing
                and isinstance(
                    exc, (ConnectionRefusedError, RetryableWriteError, ValueError)
                )
                and row["attempts"] < 2
            )
            with self._db() as db:
                db.execute(
                    """UPDATE inbox SET state=?,lease=NULL,available=? WHERE seq=? AND lease=?""",
                    (
                        "queued" if retry else "parked",
                        self.clock() + 2 ** row["attempts"],
                        row["seq"],
                        lease,
                    ),
                )
            raise

    def search(self, scope: Scope, query: str, limit=10):
        sid = _scope(scope)
        with self._db() as db:
            if (
                limit < 1
                or not db.execute("SELECT 1 FROM facts WHERE sid=?", (sid,)).fetchone()
            ):
                return []
        vector = self._vector(query, "query")
        with self._db() as db:
            rows = self._active(db, sid)
        if not rows:
            return []
        from .mem0_oss_adapter import _require_mem0

        _, mm, *_ = _require_mem0()
        from mem0.vector_stores.qdrant import Qdrant
        from qdrant_client import QdrantClient

        class DenseIndex(Qdrant):
            def _get_bm25_encoder(self):
                # Never allow an optional sparse encoder to fetch models.
                return None

        class QueryVector:
            def embed(self, text, memory_action=None):
                if memory_action != "search" or text != query.strip():
                    raise ValueError("Unexpected embedding request")
                return vector

        class SearchView(mm.Memory):
            # Mem0 2.2.1's default constructor creates a history DB and
            # provider clients. Supply only the resources used by search.
            def __init__(self, store):
                self.vector_store = store
                self.embedding_model = QueryVector()
                self.api_version = "v1.1"
                self.reranker = None

            def _compute_entity_boosts(self, query_entities, filters):
                # No entity index or additional paid embeddings in the pilot.
                return {}

        client = QdrantClient(":memory:")
        try:
            index = DenseIndex(
                collection_name="facts", embedding_model_dims=768, client=client
            )
            index.insert(
                [list(struct.unpack("<768f", r["vector"])) for r in rows],
                ids=[r["id"] for r in rows],
                payloads=[{"user_id": sid, "data": r["id"]} for r in rows],
            )
            hits = SearchView(index).search(
                query, top_k=limit, filters={"user_id": sid}, threshold=0.0
            )["results"]
        finally:
            client.close()
        # Resolve again after ranking to discard concurrent erases and corrections.
        with self._db() as db:
            active = {r["id"]: json.loads(r["data"]) for r in self._active(db, sid)}
            return [active[h["id"]] for h in hits if h["id"] in active]

    def export(self, scope):
        with self._db() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT data FROM facts WHERE sid=? ORDER BY rowid",
                    (_scope(scope),),
                )
            ]

    def export_user(self, tenant_id, user_id):
        with self._db() as db:
            return [
                {**json.loads(row["data"]), **json.loads(row["scope"])}
                for row in db.execute(
                    "SELECT data,scope FROM facts WHERE owner=? ORDER BY rowid",
                    (_key(tenant_id, user_id),),
                )
            ]

    def retire(self):
        """Permanently fence the dedicated tenant store, including in-flight work."""
        with self._db() as db:
            db.execute("DELETE FROM facts")
            db.execute("DELETE FROM inbox")
            db.execute("DELETE FROM barriers")
            db.execute("INSERT INTO barriers VALUES ('retired', ?)", (float("inf"),))

    def forget_agent(self, tenant_id, agent_id):
        self._erase(
            "agent", _key("agent", tenant_id, agent_id), None, (tenant_id, agent_id)
        )

    def forget_user(self, tenant_id, user_id):
        self._erase("owner", _key(tenant_id, user_id), None)

    def forget(self, scope, ids=None):
        self._erase("sid", _scope(scope), ids)

    def _erase(self, field, key, ids, agent=None):
        if field == "agent":
            predicate = "json_extract(scope,'$.tenant_id')=? AND json_extract(scope,'$.agent_id')=?"
            params = agent
        elif field in ("owner", "sid"):
            predicate = f"{field}=?"
            params = (key,)
        else:
            raise ValueError("Invalid erasure filter")
        with self._db() as db:
            if ids is None:
                db.execute(f"DELETE FROM facts WHERE {predicate}", params)
            else:
                remove = set([ids] if isinstance(ids, str) else ids)
                records = [
                    json.loads(r[0])
                    for r in db.execute("SELECT data FROM facts WHERE sid=?", (key,))
                ]

                def sources(record):
                    return set(
                        record.get("source_message_ids", [])
                        + record.get("reason_evidence_ids", [])
                    )

                # Corrections can contain the old quote, including through a chain of corrections.
                while remove:
                    deleted_sources = {
                        mid
                        for rec in records
                        if rec["id"] in remove
                        for mid in sources(rec)
                    }
                    linked = {
                        rec["id"]
                        for rec in records
                        if sources(rec) & deleted_sources
                        or remove.intersection(rec.get("supersedes", []))
                        or remove.intersection(rec.get("conflicts_with", []))
                    }
                    if linked <= remove:
                        break
                    remove.update(linked)
                targets = [(key, rid) for rid in remove]
                before = db.total_changes
                db.executemany("DELETE FROM facts WHERE sid=? AND id=?", targets)
                if targets and db.total_changes == before:
                    return
            # A queued prompt may contain deleted content. Keep only opaque dedup keys.
            db.execute(
                f"""UPDATE inbox SET state='erased',turns=NULL,scope=NULL,lease=NULL
                        WHERE {predicate}""",
                params,
            )
            db.execute(
                """INSERT INTO barriers VALUES (?,?) ON CONFLICT(key)
                       DO UPDATE SET cutoff=max(cutoff,excluded.cutoff)""",
                (key, self.clock()),
            )
