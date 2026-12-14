"""Background jobs and server health for the Developer console's Schedulers page (moved out of
routes/operator.py on 2026-12-14). The Admin console keeps only the "job failing" alert, built from build_jobs."""
import asyncio
import contextlib
import logging
import platform
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from app.db.supabase import get_supabase
from app.queue import status as queue_status
from app.services.developer_logs import hide_people

logger = logging.getLogger(__name__)


@contextlib.contextmanager
def queue_connected():
    """The queue app is opened by the lifespan only when the scheduler is on and DATABASE_URL is
    set; anywhere else (or if Postgres is down) the console answers 503, not a crash."""
    import procrastinate.exceptions
    import psycopg
    import psycopg_pool

    try:
        yield
    except (procrastinate.exceptions.AppNotOpen, psycopg.OperationalError, psycopg_pool.PoolTimeout) as e:
        logger.warning("Task queue not connected: %s", e)
        raise HTTPException(status_code=503, detail="Task queue not connected")


def _queue_app():
    from app.queue import tasks  # noqa: F401  (registers the periodic tasks)
    from app.queue.app import queue_app
    return queue_app


def _known(job_id: str):
    """The queue app, once the job is known to exist."""
    queue_app = _queue_app()
    if job_id not in queue_status.registered_tasks(queue_app):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return queue_app


async def build_jobs(db, now) -> list[dict]:
    """Each queue task's next run, pause state, last run and 24h error count.

    Shared by the Schedulers page and the Admin console's alerts. Run state comes from the queue tables in one
    query; failures (last_error, errors_24h) come from scheduler_runs, which the queue's safety middleware writes."""
    day_ago = (now - timedelta(hours=24)).isoformat()

    def failures(job_id):
        last = (
            db.table("scheduler_runs").select("status, ran_at, lateness_ms, error")
            .eq("job_id", job_id).order("ran_at", desc=True).limit(1).execute()
        )
        errs = (
            db.table("scheduler_runs").select("id", count="exact")
            .eq("job_id", job_id).eq("status", "error").gte("ran_at", day_ago).execute()
        )
        return (last.data or [None])[0], errs.count or 0

    async def runs_failures(job_id):
        return await asyncio.to_thread(failures, job_id)  # sync Supabase: never on the event loop

    from app.main import _scheduler_started_at

    with queue_connected():
        return await queue_status.build_jobs(_queue_app(), now, runs_failures, _scheduler_started_at)


async def health() -> dict:
    """Every job, plus the latest 20 failed or missed runs. Platform-wide, not per client. Error texts are whatever
    the job raised, so people are hidden in them here."""
    db = get_supabase()
    now = datetime.now(timezone.utc)
    jobs = await build_jobs(db, now)
    recent_failures = await asyncio.to_thread(
        lambda: db.table("scheduler_runs")
        .select("job_id, status, ran_at, error")
        .in_("status", ["error", "missed"])
        .order("ran_at", desc=True)
        .limit(20)
        .execute()
    )
    jobs = [{**j, "last_error": hide_people(j["last_error"])} for j in jobs]
    failures = [{**f, "error": hide_people(f["error"])} for f in recent_failures.data or []]
    return {"jobs": jobs, "recent_failures": failures, "server_time": now.isoformat()}


async def toggle(job_id: str, user_id: str | None) -> dict:
    """Pause a running job or resume a paused one."""
    queue_app = _known(job_id)
    with queue_connected():
        out = await queue_status.toggle(queue_app, job_id, datetime.now(timezone.utc))
    # Jobs are platform-wide (no tenant_id), so record_audit_event is skipped here and in run():
    # these warnings are the audit trail.
    logger.warning("Scheduler job %s job_id=%s user_id=%s", "paused" if out["paused"] else "resumed", job_id, user_id)
    return out


async def run(job_id: str, user_id: str | None) -> dict:
    """Queue one run now, without touching the regular schedule. A paused job is refused rather than
    silently resumed."""
    queue_app = _known(job_id)
    now = datetime.now(timezone.utc)
    with queue_connected():
        if await queue_status.is_paused(queue_app, job_id):
            raise HTTPException(status_code=409, detail="Job is paused — resume it before running")
        pt = await queue_status.run_now(queue_app, job_id, now)
    logger.warning("Manual scheduler run triggered job_id=%s user_id=%s", job_id, user_id)
    return {"id": job_id, "triggered": True, "next_run": queue_status.next_run(pt.cron, now).isoformat()}


def server_health() -> dict:
    """This server: uptime, memory, CPU, Python version."""
    import psutil

    from app.main import _startup_time

    now = datetime.now(timezone.utc)
    uptime_seconds = (now - _startup_time).total_seconds()
    process = psutil.Process()
    return {
        "status": "healthy",
        "uptime_seconds": int(uptime_seconds),
        "uptime_human": _format_uptime(uptime_seconds),
        "memory_mb": round(process.memory_info().rss / (1024 * 1024), 1),
        "cpu_percent": process.cpu_percent(interval=0.1),
        "python_version": platform.python_version(),
        "server_time": now.isoformat(),
        "started_at": _startup_time.isoformat(),
    }


def _format_uptime(seconds: float) -> str:
    d = int(seconds // 86400)
    h = int((seconds % 86400) // 3600)
    m = int((seconds % 3600) // 60)
    if d > 0:
        return f"{d}d {h}h {m}m"
    if h > 0:
        return f"{h}h {m}m"
    return f"{m}m"
