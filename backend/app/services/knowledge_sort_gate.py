"""The sort gate: a knowledge file whose sort fails the same way twice in a row stops calling the
AI, and the operator bell is told.

Why: on 3 Dec 2026 kelirsm pressed "Sort again" 24 times on a file that could never sort (its
labelling answer was cut off at the token cap). Each press spent their own AI money and nobody at
Anril knew until the next morning.

A file is remembered by client + SHA-256 of its extracted text, not by its knowledge_documents
row: "delete and upload again" makes a new row, and that is what a stuck client does.
The gate reopens by itself: a new deploy (the bug may be fixed) or COOL_OFF after the last failure
(the cause may have been an outage). Nothing here may break a sort, so every function that touches
the database swallows its own errors -- with the table missing (migration 367 not applied) sorting
runs ungated, as it did before.
"""
import hashlib
import logging
import os
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

TABLE = "knowledge_sort_failures"
INCIDENT_TYPE = "knowledge_sort_blocked"
GATE_AFTER = 2  # the same failure this many times in a row closes the gate
COOL_OFF = timedelta(hours=1)
ALERT_EVERY = timedelta(hours=24)  # one bell alert per file per day
BLOCKED_MESSAGE = "Anril couldn't sort this file after 2 tries. Our team has been told and is looking into it."

_CAUSES = {
    "answer_cut_off": "the AI's answer was cut off",
    "answer_unreadable": "the AI's answer could not be read",
}


def code_version() -> str:
    """Render sets RENDER_GIT_COMMIT on every deploy; 'dev' on a laptop."""
    return (os.environ.get("RENDER_GIT_COMMIT") or "dev")[:12]


def source_hash(text: str | None) -> str | None:
    """The file's identity for the gate. None for empty text, which is never gated."""
    if not text or not text.strip():
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def cause_text(kind: str) -> str:
    if kind in _CAUSES:
        return _CAUSES[kind]
    return f"an internal error ({kind.partition(':')[2] or kind})"


def _parse(ts) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def is_closed(gate: dict | None, *, now: datetime | None = None, version: str | None = None) -> bool:
    """Closed: failed GATE_AFTER times in a row on the code that is running now, the last time
    less than COOL_OFF ago."""
    if not gate or (gate.get("fail_count") or 0) < GATE_AFTER:
        return False
    if gate.get("code_version") != (version or code_version()):
        return False
    last = _parse(gate.get("last_failed_at"))
    return last is not None and (now or datetime.now(timezone.utc)) - last < COOL_OFF


def load(db, tenant_id: str, key: str | None) -> dict | None:
    if not key:
        return None
    try:
        rows = db.table(TABLE).select("*").eq("tenant_id", tenant_id).eq("source_hash", key).limit(1).execute().data
        return rows[0] if rows else None
    except Exception as exc:
        logger.warning("knowledge sort gate: could not be read (%s)", type(exc).__name__)
        return None


def record_failure(db, tenant_id: str, key: str, *, kind: str, document_name: str, gate: dict | None) -> int:
    """Count one more failure and return the new count (0 if it could not be saved). The count
    carries on only from the same kind on the same code; anything else starts again at 1."""
    version = code_version()
    same = bool(gate) and gate.get("fail_kind") == kind and gate.get("code_version") == version
    count = (gate.get("fail_count") or 0) + 1 if same else 1
    try:
        db.table(TABLE).upsert({
            "tenant_id": tenant_id, "source_hash": key, "fail_kind": kind, "code_version": version,
            "fail_count": count, "document_name": document_name,
            "last_failed_at": datetime.now(timezone.utc).isoformat(),
        }, on_conflict="tenant_id,source_hash").execute()
        return count
    except Exception as exc:
        logger.warning("knowledge sort gate: failure could not be saved (%s)", type(exc).__name__)
        return 0


def clear(db, tenant_id: str, key: str | None) -> None:
    if not key:
        return
    try:
        db.table(TABLE).delete().eq("tenant_id", tenant_id).eq("source_hash", key).execute()
    except Exception as exc:
        logger.warning("knowledge sort gate: could not be cleared (%s)", type(exc).__name__)


def alert_operator(db, tenant_id: str, key: str, *, document_name: str, kind: str, count: int) -> None:
    """One 'knowledge_sort_blocked' incident per file per day; the operator bell reads incidents."""
    now = datetime.now(timezone.utc)
    try:
        recent = (
            db.table("incidents").select("detail")
            .eq("tenant_id", tenant_id).eq("type", INCIDENT_TYPE)
            .gte("created_at", (now - ALERT_EVERY).isoformat()).execute().data
        ) or []
        if any((row.get("detail") or {}).get("source_hash") == key for row in recent):
            return
        message = (
            f'"{document_name}" failed to sort {count} times in a row: {cause_text(kind)}. '
            "Sort again is paused for 1 hour or until the next deploy."
        )
        db.table("incidents").insert({
            "tenant_id": tenant_id, "type": INCIDENT_TYPE, "created_at": now.isoformat(),
            "detail": {"message": message, "document_name": document_name, "fail_kind": kind,
                       "fail_count": count, "source_hash": key},
        }).execute()
    except Exception as exc:
        logger.warning("knowledge sort gate: alert could not be saved (%s)", type(exc).__name__)


def blocked_document_ids(db, tenant_id: str) -> set[str]:
    """Ids of this client's failed documents whose text is behind a closed gate."""
    try:
        failed = (
            db.table("knowledge_documents").select("id,source_hash")
            .eq("tenant_id", tenant_id).eq("sort_state", "failed").execute().data
        ) or []
        keys = {d["source_hash"] for d in failed if d.get("source_hash")}
        if not keys:
            return set()
        gates = db.table(TABLE).select("*").eq("tenant_id", tenant_id).in_("source_hash", list(keys)).execute().data or []
        closed = {gt["source_hash"] for gt in gates if is_closed(gt)}
        return {d["id"] for d in failed if d.get("source_hash") in closed}
    except Exception as exc:
        logger.warning("knowledge sort gate: blocked files could not be listed (%s)", type(exc).__name__)
        return set()
