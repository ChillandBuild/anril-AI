"""What is waiting on the client: stored conflicts, failed files and rejected templates.

waiting_summary() is the ONE helper both GET /brain (waiting block) and GET /brain/count
use, so the sidebar badge and the hub total cannot disagree. It reads the stored
consistency report only (load_report + visible): never gather(), never current_report,
never a model call."""
import logging

from app.services import consistency

logger = logging.getLogger(__name__)

FAILED_FILES_LIMIT = 50
REJECTED_TEMPLATES_LIMIT = 50


def consistency_issue_count(tenant_id: str) -> int:
    """Visible (not dismissed) issues in the stored report. Missing, empty or malformed
    report means 0."""
    report = consistency.load_report(tenant_id)
    try:
        issues = consistency.visible(report).get("issues")
    except (KeyError, TypeError, AttributeError):
        logger.warning("brain: malformed consistency report for tenant %s; counting 0", tenant_id)
        return 0
    return len(issues) if isinstance(issues, list) else 0


def failed_files(db, tenant_id: str) -> list[dict]:
    """Documents whose upload failed (status 'failed': no text could be read from the file)."""
    rows = (
        db.table("knowledge_documents")
        .select("id,name")
        .eq("tenant_id", tenant_id)
        .eq("status", "failed")
        .order("created_at", desc=True)
        .limit(FAILED_FILES_LIMIT)
        .execute()
    ).data or []
    return [{"id": r["id"], "name": r.get("name") or ""} for r in rows]


def rejected_templates(db, tenant_id: str) -> list[dict]:
    """WhatsApp templates Meta rejected (message_templates.status is stored upper-case)."""
    rows = (
        db.table("message_templates")
        .select("id,name,rejection_reason")
        .eq("tenant_id", tenant_id)
        .eq("status", "REJECTED")
        .order("submitted_at", desc=True)
        .limit(REJECTED_TEMPLATES_LIMIT)
        .execute()
    ).data or []
    return [{"id": r["id"], "name": r.get("name") or "", "reason": r.get("rejection_reason")} for r in rows]


def waiting_summary(db, tenant_id: str) -> dict:
    """The waiting block of GET /brain. count = every item the client has to act on."""
    conflicts = consistency_issue_count(tenant_id)
    files = failed_files(db, tenant_id)
    templates = rejected_templates(db, tenant_id)
    return {
        "count": conflicts + len(files) + len(templates),
        "consistency_count": conflicts,
        "failed_files": files,
        "rejected_templates": templates,
    }
