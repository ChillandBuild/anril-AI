"""The Developer console (/developer). The check sits on the router, so a route added here later
cannot be left open. Who is a developer: dependencies/developer.py."""
from fastapi import APIRouter, Depends, Query

from app.db.supabase import get_supabase
from app.dependencies.developer import get_developer
from app.services import developer_logs, scheduler_console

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


@router.get("/logs")
def logs(days: int = Query(7, ge=1, le=30)):
    return developer_logs.recent(get_supabase(), days)
