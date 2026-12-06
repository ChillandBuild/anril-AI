"""Fleet view of Anril Brain for the operator clients list: how much is waiting on each client.

Computed in a fixed number of bulk queries (one per source, paged), not one round of
queries per tenant. It applies the same rules as services/brain/waiting.waiting_summary
(dismissed conflicts hidden), and a parity test keeps the two from drifting."""
import json
import logging
from collections import defaultdict

from app.services import consistency
from app.services.brain.paging import fetch_bounded

logger = logging.getLogger(__name__)


def _conflict_counts(db) -> dict[str, int]:
    """Visible (not dismissed) issues in each tenant's stored report. A missing, empty or
    malformed report counts 0, exactly as the per-tenant count does."""
    rows = fetch_bounded(
        lambda: db.table("app_settings").select("tenant_id,value").eq("key", consistency.REPORT_KEY).order("tenant_id"),
        "fleet consistency reports",
    )
    counts: dict[str, int] = {}
    for row in rows:
        try:
            report = json.loads(row.get("value") or "{}")
            issues = consistency.visible(report).get("issues")
        except (ValueError, TypeError, KeyError, AttributeError):
            logger.warning("fleet brain: malformed consistency report for tenant %s; counting 0", row.get("tenant_id"))
            continue
        if isinstance(issues, list) and issues:
            counts[row["tenant_id"]] = len(issues)
    return counts


def _failed_file_counts(db) -> dict[str, int]:
    rows = fetch_bounded(
        lambda: db.table("knowledge_documents").select("id,tenant_id")
        .eq("status", "failed").order("id"),
        "fleet failed files",
    )
    return _tally(rows)


def _rejected_template_counts(db) -> dict[str, int]:
    rows = fetch_bounded(
        lambda: db.table("message_templates").select("id,tenant_id").eq("status", "REJECTED").order("id"),
        "fleet rejected templates",
    )
    return _tally(rows)


def _tally(rows: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        counts[row["tenant_id"]] += 1
    return counts


def fleet_waiting(db) -> dict:
    """{data: [{tenant_id, waiting_count}], alerts: []}. Only tenants with something waiting
    appear; the list page treats a missing tenant as zero. `alerts` stays an empty list until
    Task 11 stops the operator page reading it."""
    conflicts = _conflict_counts(db)
    failed = _failed_file_counts(db)
    templates = _rejected_template_counts(db)
    rows = [
        {
            "tenant_id": tenant_id,
            "waiting_count": conflicts.get(tenant_id, 0) + failed.get(tenant_id, 0) + templates.get(tenant_id, 0),
        }
        for tenant_id in sorted({*conflicts, *failed, *templates})
    ]
    return {"data": rows, "alerts": []}
