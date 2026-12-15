"""The Developer console (/developer). The check sits on the router, so a route added here later
cannot be left open. Who is a developer: dependencies/developer.py."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict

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
