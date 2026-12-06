"""Plain document operations on a tenant's knowledge files: edit the facts, delete the row,
find which business a file belongs to, index its chunks. No AI call, no sorting."""
import logging

from app.db.supabase import get_supabase
from app.services import knowledge_versions as versions
from app.services.business_lines import column_missing
from app.services.description_diff import normalize_text

logger = logging.getLogger(__name__)


# ─── Errors (routes map .status to the HTTP status; str(e) is the plain-language detail) ──

class KnowledgeError(Exception):
    status = 400
    message = "Something went wrong."

    def __init__(self, message: str | None = None):
        super().__init__(message or self.message)


class NotFoundError(KnowledgeError):
    status = 404
    message = "Not found."


class EmptyDescriptionError(KnowledgeError):
    status = 422
    message = (
        "This would leave your Description empty, so Anril still wouldn't know who it is. "
        "Write a short Description first, or upload a file that describes your business."
    )


class OwnerRequiredError(KnowledgeError):
    status = 403
    message = "Only an account owner can change the Description."


def get_doc(db, tenant_id: str, document_id: str, columns: str = "*") -> dict | None:
    res = (
        db.table("knowledge_documents")
        .select(columns)
        .eq("id", str(document_id))
        .eq("tenant_id", tenant_id)
        .limit(1)
        .execute()
    )
    return (res.data or [None])[0]


def doc_line_id(db, tenant_id: str, document_id: str) -> str | None:
    """The business the document belongs to (None = Shared). Read separately so a database
    without migration 369 (no such column) just answers Shared instead of failing the index.
    Any other error is re-raised: guessing "Shared" on a timeout would expose a business's file."""
    try:
        rows = (db.table("knowledge_documents").select("business_line_id")
                .eq("id", str(document_id)).eq("tenant_id", tenant_id).limit(1).execute().data or [])
    except Exception as e:
        if not column_missing(e):
            raise
        return None
    return (rows[0] or {}).get("business_line_id") if rows else None


async def index_facts(tenant_id: str, document_id: str, facts: str, campaign_tag_id: str | None) -> None:
    """Chunk and embed a document's facts. Best-effort: on failure the full-text
    fallback still serves full_text, exactly as process_document always behaved."""
    from app.services.knowledge_service import _index_chunks

    if not (facts or "").strip():
        return
    db = get_supabase()
    try:
        await _index_chunks(document_id, tenant_id, facts, db, campaign_tag_id=campaign_tag_id,
                            business_line_id=doc_line_id(db, tenant_id, document_id))
    except Exception as e:
        logger.error(f"knowledge_docs: embedding failed for {document_id}: {e}. Full-text fallback active.")


def delete_document_row(db, tenant_id: str, document_id: str) -> None:
    """Delete a document and its stored original. Chunks, reviews and facts versions go
    with it via ON DELETE CASCADE."""
    from app.services.knowledge_service import DOCS_BUCKET

    row = get_doc(db, tenant_id, document_id, "id,storage_path")
    if not row:
        raise NotFoundError("Document not found.")
    if row.get("storage_path"):
        try:
            db.storage.from_(DOCS_BUCKET).remove([row["storage_path"]])
        except Exception as e:
            logger.warning(f"Knowledge document storage delete failed for {row['storage_path']}: {e}")
    db.table("knowledge_documents").delete().eq("id", str(document_id)).eq("tenant_id", tenant_id).execute()


def relabel_document(db, tenant_id: str, document_id: str, new_line_id: str | None) -> dict:
    """Moves a file and every chunk of it to another business (None = Shared). A file no longer
    writes rules into the Description or a business's About, so there is nothing else to move."""
    if not get_doc(db, tenant_id, document_id, "id"):
        raise NotFoundError("Document not found.")
    db.table("knowledge_documents").update({"business_line_id": new_line_id}) \
        .eq("id", str(document_id)).eq("tenant_id", tenant_id).execute()
    db.table("knowledge_chunks").update({"business_line_id": new_line_id}) \
        .eq("document_id", str(document_id)).eq("tenant_id", tenant_id).execute()
    return {"id": str(document_id), "business_line_id": new_line_id}


def write_facts(db, tenant_id: str, document_id: str, text: str, reason: str, user_id: str | None) -> None:
    db.table("knowledge_documents").update({"full_text": text}).eq("id", str(document_id)).eq("tenant_id", tenant_id).execute()
    versions.save_facts_version(db, tenant_id, str(document_id), text, reason, user_id)
    # Stale chunks must stop serving; the caller re-indexes in the background.
    db.table("knowledge_chunks").delete().eq("document_id", str(document_id)).eq("tenant_id", tenant_id).execute()


def update_facts(db, tenant_id: str, document_id: str, text: str, user_id: str | None) -> dict:
    """Client edits or deletes facts in the lookup preview. A later re-upload of the
    same file brings deleted facts back -- nothing remembers the deletion."""
    doc = get_doc(db, tenant_id, document_id, "id,campaign_tag_id")
    if not doc:
        raise NotFoundError("Document not found.")
    text = (text or "").strip()
    write_facts(db, tenant_id, document_id, text, "edit", user_id)
    return {"facts": text, "campaign_tag_id": doc.get("campaign_tag_id")}


def restore_version(db, tenant_id: str, version_id: str, *, user_id: str | None, is_owner: bool) -> dict:
    """Save an older version as a new 'restore' version -- history is never rewritten,
    so a restore can itself be undone."""
    v = versions.get_version(db, tenant_id, version_id)
    if not v:
        raise NotFoundError("That version no longer exists.")
    content = v.get("content") or ""

    if v.get("kind") == "description":
        if not content.strip():
            raise EmptyDescriptionError("That version is empty. Restoring it would leave Anril without a Description.")
        latest = versions.current_description_version(db, tenant_id)
        base_text = latest.get("content") or ""
        if normalize_text(content) == normalize_text(base_text):
            return {"kind": "description", "description_changed": False, "final_description": base_text, "base_was_empty": False}
        if not is_owner:
            raise OwnerRequiredError()
        versions.save_description(db, tenant_id, content, "restore", user_id)
        return {"kind": "description", "description_changed": True, "final_description": content, "base_was_empty": not base_text.strip()}

    doc = get_doc(db, tenant_id, v.get("document_id"), "id,campaign_tag_id")
    if not doc:
        raise NotFoundError("That file no longer exists.")
    write_facts(db, tenant_id, doc["id"], content, "restore", user_id)
    return {"kind": "facts", "document_id": doc["id"], "facts": content, "campaign_tag_id": doc.get("campaign_tag_id")}
