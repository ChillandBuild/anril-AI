"""The Developer console (/developer). The check sits on the router, so a route added here later
cannot be left open. Who is a developer: dependencies/developer.py."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from app.db.supabase import get_supabase
from app.dependencies.developer import get_developer
from app.services import backend_health, bug_reports, developer_logs, scheduler_console

router = APIRouter(dependencies=[Depends(get_developer)])


@router.get("/me")
def developer_me(user: dict = Depends(get_developer)):
    """Who is signed in. The console asks this before it shows anything."""
    return {"is_developer": True, "user_id": user["user_id"]}


@router.get("/schedulers")
async def schedulers():
    return await scheduler_console.health()


@router.post("/schedulers/{job_id}/toggle")
async def toggle_scheduler(job_id: str, user: dict = Depends(get_developer)):
    return await scheduler_console.toggle(job_id, user["user_id"])


@router.post("/schedulers/{job_id}/run")
async def run_scheduler(job_id: str, user: dict = Depends(get_developer)):
    return await scheduler_console.run(job_id, user["user_id"])


@router.get("/server-health")
def server_health():
    return scheduler_console.server_health()


@router.get("/health")
def health():
    """Backend health: Render and GitHub read live with the two read-only keys, kept for a minute."""
    return backend_health.overview()


@router.get("/logs")
def logs(days: int = Query(7, ge=1, le=30)):
    return developer_logs.recent(get_supabase(), days)


@router.get("/bugs")
def bugs(view: Literal["open", "fixed", "dismissed"] = "open", page: int = Query(1, ge=1, le=10_000)):
    return bug_reports.page(get_supabase(), view, page)


class BugChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["new", "needs_human", "merged", "dismissed"]  # the other two are the agents' own


@router.patch("/bugs/{bug_id}")
def change_bug(bug_id: UUID, body: BugChange, user: dict = Depends(get_developer)):
    try:
        bug_reports.set_status(get_supabase(), str(bug_id), body.status, user["user_id"])
    except bug_reports.NotFound:
        raise HTTPException(status_code=404, detail="Bug not found")
    except bug_reports.CameBack:
        raise HTTPException(status_code=409, detail="This problem came back and already has a newer line in the list.")
    return {"id": str(bug_id), "status": body.status}


@router.get("/memory-lab/events")
def memory_lab_events(
    user: dict = Depends(get_developer),
    tenant_id: str = Query(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$"),
    after: int = Query(0, ge=0, le=9223372036854775807),
    limit: int = Query(100, ge=1, le=200),
):
    from fastapi.responses import JSONResponse
    from app.companion import memory_lab
    headers = {"Cache-Control": "private, no-store"}
    if not memory_lab.configured(tenant_id) or not memory_lab.can_read(tenant_id, user.get("user_id")):
        raise HTTPException(404, "Memory Lab unavailable", headers=headers)
    try:
        return JSONResponse(memory_lab.read_page(tenant_id, after, limit), headers=headers)
    except Exception:
        raise HTTPException(503, "Memory Lab unavailable", headers=headers) from None


_MLAB_V2_HEADERS = {"Cache-Control": "private, no-store"}
_TENANT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"


class MemoryLabV2ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=128, pattern=_TENANT_ID_PATTERN)
    blind_id: str = Field(min_length=1, max_length=128, pattern=r"^bld_[a-f0-9]{24}$")
    record_version: int = Field(ge=1)
    record_digest: str = Field(min_length=64, max_length=64, pattern=r"^[a-f0-9]{64}$")
    final_answer_verdict: Literal["pass", "fail", "inconclusive", "not_evaluated"]
    stage_verdicts: dict[str, Literal["pass", "fail", "not_recorded", "not_evaluated", "inconclusive"]] | None = None
    reason_code: str | None = None
    is_late: bool = False
    reviewer_id: str | None = None
    action: Literal["submit", "revoke"] = "submit"


def _require_mlab_v2_store(tenant_id: str, user: dict):
    from app.companion import memory_lab
    if not memory_lab.can_read(tenant_id, user.get("user_id")):
        raise HTTPException(404, "Memory Lab v2 unavailable", headers=_MLAB_V2_HEADERS)
    store = memory_lab.get_release_b_store()
    if store is None:
        raise HTTPException(503, "Memory Lab v2 store unavailable", headers=_MLAB_V2_HEADERS)
    return store


@router.get("/memory-lab/v2/diagnostics")
def memory_lab_v2_diagnostics(
    user: dict = Depends(get_developer),
    tenant_id: str = Query(min_length=1, max_length=128, pattern=_TENANT_ID_PATTERN),
    source: Literal["playground", "connected_api", "saved_eval", "demo", "staging_replay"] | None = Query(default=None),
    engine: Literal["mem0_oss", "ninai", "card", "card_v2"] | None = Query(default=None),
    limit: int = Query(100, ge=1, le=200),
):
    from fastapi.responses import JSONResponse
    from app.companion import memory_lab_v2 as v2
    store = _require_mlab_v2_store(tenant_id, user)
    try:
        items = store.list_diagnostics(tenant_id=tenant_id, source=source, engine=engine, limit=limit)
    except v2.MemoryLabV2Error as exc:
        raise HTTPException(422, str(exc), headers=_MLAB_V2_HEADERS) from None
    except Exception:
        raise HTTPException(503, "Memory Lab v2 unavailable", headers=_MLAB_V2_HEADERS) from None
    return JSONResponse(
        {
            "contract_version": v2.VERSION,
            "tenant_id": tenant_id,
            "source_filter": source,
            "engine_filter": engine,
            "count": len(items),
            "items": items,
        },
        headers=_MLAB_V2_HEADERS,
    )


@router.get("/memory-lab/v2/summary")
def memory_lab_v2_summary(
    user: dict = Depends(get_developer),
    tenant_id: str = Query(min_length=1, max_length=128, pattern=_TENANT_ID_PATTERN),
    source: Literal["playground", "connected_api", "saved_eval", "demo", "staging_replay"] | None = Query(default=None),
):
    from fastapi.responses import JSONResponse
    from app.companion import memory_lab_v2 as v2
    store = _require_mlab_v2_store(tenant_id, user)
    try:
        summary = store.summarize(tenant_id=tenant_id, source=source)
    except v2.MemoryLabV2Error as exc:
        raise HTTPException(422, str(exc), headers=_MLAB_V2_HEADERS) from None
    except Exception:
        raise HTTPException(503, "Memory Lab v2 unavailable", headers=_MLAB_V2_HEADERS) from None
    return JSONResponse(summary, headers=_MLAB_V2_HEADERS)


@router.get("/memory-lab/v2/blind-items")
def memory_lab_v2_blind_items(
    user: dict = Depends(get_developer),
    tenant_id: str = Query(min_length=1, max_length=128, pattern=_TENANT_ID_PATTERN),
    batch_id: str | None = Query(default=None, min_length=1, max_length=128, pattern=_TENANT_ID_PATTERN),
):
    from fastapi.responses import JSONResponse
    from app.companion import memory_lab_v2 as v2
    store = _require_mlab_v2_store(tenant_id, user)
    reviewer_id = str(user.get("user_id") or "")
    try:
        items = store.list_blind_items(tenant_id=tenant_id, reviewer_id=reviewer_id, batch_id=batch_id)
    except (v2.ReviewPermissionError, v2.ReviewOwnershipError):
        raise HTTPException(403, "Reviewer is not authorised for this batch", headers=_MLAB_V2_HEADERS) from None
    except v2.ReviewNotFoundError:
        raise HTTPException(404, "Blind batch not found", headers=_MLAB_V2_HEADERS) from None
    except v2.MemoryLabV2Error as exc:
        raise HTTPException(422, str(exc), headers=_MLAB_V2_HEADERS) from None
    except Exception:
        raise HTTPException(503, "Memory Lab v2 unavailable", headers=_MLAB_V2_HEADERS) from None
    return JSONResponse(
        {
            "contract_version": v2.VERSION,
            "tenant_id": tenant_id,
            "batch_id": batch_id,
            "count": len(items),
            "items": items,
        },
        headers=_MLAB_V2_HEADERS,
    )


@router.post("/memory-lab/v2/reviews")
def memory_lab_v2_submit_review(
    body: MemoryLabV2ReviewRequest,
    user: dict = Depends(get_developer),
):
    from fastapi.responses import JSONResponse
    from app.companion import memory_lab_v2 as v2
    store = _require_mlab_v2_store(body.tenant_id, user)
    reviewer_id = str(user.get("user_id") or "")
    if body.reviewer_id is not None and body.reviewer_id != reviewer_id:
        raise HTTPException(403, "Reviewer identity mismatch", headers=_MLAB_V2_HEADERS)
    try:
        if body.action == "revoke":
            result = store.revoke_review(
                body.tenant_id,
                body.blind_id,
                reviewer_id=reviewer_id,
                target_reviewer_id=body.reviewer_id,
                reason_code=body.reason_code or "blind_review_revoked",
            )
        else:
            result = store.submit_review(
                body.tenant_id,
                body.blind_id,
                reviewer_id=reviewer_id,
                record_version=body.record_version,
                record_digest=body.record_digest,
                final_answer_verdict=body.final_answer_verdict,
                stage_verdicts=body.stage_verdicts,
                reason_code=body.reason_code,
                is_late=body.is_late,
            )
    except (v2.ReviewPermissionError, v2.ReviewOwnershipError) as exc:
        raise HTTPException(403, str(exc), headers=_MLAB_V2_HEADERS) from None
    except v2.ReviewNotFoundError as exc:
        raise HTTPException(404, str(exc), headers=_MLAB_V2_HEADERS) from None
    except v2.ReviewVersionError as exc:
        raise HTTPException(409, str(exc), headers=_MLAB_V2_HEADERS) from None
    except v2.MemoryLabV2Error as exc:
        raise HTTPException(422, str(exc), headers=_MLAB_V2_HEADERS) from None
    except Exception:
        raise HTTPException(503, "Memory Lab v2 unavailable", headers=_MLAB_V2_HEADERS) from None
    return JSONResponse(result, status_code=200, headers=_MLAB_V2_HEADERS)


@router.delete("/memory-lab/v2/traces/{trace_id}")
def memory_lab_v2_delete_trace(
    trace_id: str = Path(min_length=1, max_length=128, pattern=_TENANT_ID_PATTERN),
    user: dict = Depends(get_developer),
    tenant_id: str = Query(min_length=1, max_length=128, pattern=_TENANT_ID_PATTERN),
):
    from fastapi.responses import JSONResponse
    from app.companion import memory_lab_v2 as v2
    store = _require_mlab_v2_store(tenant_id, user)
    try:
        deleted = store.delete_trace(tenant_id=tenant_id, trace_id=trace_id)
    except v2.MemoryLabV2Error as exc:
        raise HTTPException(422, str(exc), headers=_MLAB_V2_HEADERS) from None
    except Exception:
        raise HTTPException(503, "Memory Lab v2 unavailable", headers=_MLAB_V2_HEADERS) from None
    return JSONResponse(
        {
            "tenant_id": tenant_id,
            "trace_id": trace_id,
            "deleted": deleted,
        },
        headers=_MLAB_V2_HEADERS,
    )
