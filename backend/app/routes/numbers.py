import logging
from dataclasses import asdict
from datetime import datetime, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from app.db.supabase import get_supabase
from app.dependencies.tenant import get_tenant_id, require_permission
from app.services.meta_cloud import get_number_health
from app.services.number_health import health, is_meta_connected, portfolio_limit
from app.services.outbound_router import Hourly, Usage, load_hourly, load_usage
from app.services.number_sync import PORTFOLIO_NAME, sync_one_number, sync_tenant_numbers
from app.services.numbers_pool import get_unlocked_number_ids, numbers_pool_limit
from app.services import number_jobs
from app.services.staff_attendance import is_attendance_number
from app.config_dynamic import invalidate_cache

logger = logging.getLogger(__name__)
require_numbers_read = require_permission("numbers.view")
require_numbers_manage = require_permission("numbers.manage")

router = APIRouter(dependencies=[Depends(require_numbers_read)])


class CreatePhoneNumber(BaseModel):
    provider: str = "meta_cloud"
    number: str
    display_name: str
    meta_phone_number_id: str | None = None


class SenderPick(BaseModel):
    job: str  # number_jobs.SENDER_JOBS: alerts | otp | reach
    number_id: str | None = None  # None = Automatic


class UpdatePhoneNumber(BaseModel):
    # No display_name: Meta owns it (`verified_name`), and both sync paths
    # overwrite the row, so a rename here would silently revert. Changing the
    # name customers see is a Meta review flow -- see subsystem-notes.md.
    role: str | None = None
    status: str | None = None
    paused_outbound: bool | None = None
    warm_up_day: int | None = None


_numbers_pool_limit = numbers_pool_limit

# Must match phone_numbers_status_check in supabase/migrations/009_phone_numbers_incidents.sql
_VALID_PHONE_NUMBER_STATUSES = frozenset({"active", "warming", "restricted", "archived"})
# Roles a person can pick. "archived" is set by the system only.
_PICKABLE_ROLES = frozenset({"primary", "standby"})


@router.get("/")
async def list_phone_numbers(tenant_id: str = Depends(get_tenant_id)):
    db = get_supabase()
    result = (
        db.table("phone_numbers")
        .select("*")
        .eq("tenant_id", tenant_id)
        .order("role")
        .order("quality_rating")
        .execute()
    )
    return _pool_response(db, tenant_id, result.data or [])


def _usage_or_empty(db, tenant_id: str) -> Usage:
    try:
        return load_usage(db, tenant_id)
    except Exception as e:
        logger.warning(f"messaging limit usage unavailable for tenant {tenant_id}: {e}")
        return Usage()


def _usage_and_hourly(db, tenant_id: str) -> tuple[Usage, Hourly]:
    """One query for the page: the hourly split, whose slots add up to the 24h counts. If it can't
    be read, the plain counts still show and the chart is empty -- the page never breaks over it."""
    try:
        hourly = load_hourly(db, tenant_id)
        return hourly.usage(), hourly
    except Exception as e:
        logger.warning(f"messaging limit hourly unavailable for tenant {tenant_id}: {e}")
        return _usage_or_empty(db, tenant_id), Hourly()


DEFAULT_SENDER = "meta_phone_number_id"


def _settings(db, tenant_id: str, keys: tuple[str, ...]) -> dict[str, str]:
    """The page's few app_settings values in one query; missing (or unreadable) keys are absent."""
    try:
        got = (db.table("app_settings").select("key,value").eq("tenant_id", tenant_id)
               .in_("key", list(keys)).execute().data or [])
    except Exception:
        return {}
    return {r["key"]: r.get("value") for r in got}


def _health(row: dict, now: datetime, usage: Usage) -> dict:
    # sent_24h: Meta's measure -- people sent to outside their 24h window, last 24 hours.
    return {**health(row, now), "sent_24h": usage.per_number.get(row["id"], 0)}


def _pool_response(db, tenant_id: str, rows: list[dict]) -> dict:
    now = datetime.now(timezone.utc)
    unlocked_ids = get_unlocked_number_ids(db, tenant_id)
    usage, hourly = _usage_and_hourly(db, tenant_id)
    settings = _settings(db, tenant_id, (DEFAULT_SENDER, PORTFOLIO_NAME))
    data = [
        {
            **row,
            "locked": row.get("status") != "archived" and row["id"] not in unlocked_ids,
            "health": _health(row, now, usage),
            # Why it can't be picked in "Which number does what" (None = it can)
            "reach_block": number_jobs.reach_block_reason(row, now, unlocked_ids, usage.per_number.get(row["id"], 0)),
            "send_block": number_jobs.send_block_reason(row),
        }
        for row in rows
    ]
    active_rows = [r for r in rows if r.get("status") != "archived"]
    return {
        "jobs": {**_jobs(active_rows, settings.get(DEFAULT_SENDER)), "picks": _picks(tenant_id)},
        "data": data,
        "numbers_pool": {
            "limit": numbers_pool_limit(db, tenant_id),
            "used": len(active_rows),
            # Meta's one limit for the whole business, and how much of it the last 24h used.
            "meta_limit": portfolio_limit(active_rows),
            "meta_sent_24h": usage.total,
            "hourly": asdict(hourly),
            "portfolio_name": settings.get(PORTFOLIO_NAME),
        },
    }


def _jobs(rows: list[dict], default_meta: str | None) -> dict:
    """Which number does what today, as the senders actually work (read only):
    replies go from the number the customer wrote to; Reach uses Main first, then Standby numbers
    with room, unless a number is picked for it; OTP and alerts use their picked number, else the
    default sender; bills and order updates always use the default sender."""
    default_row = next((r for r in rows if default_meta and r.get("meta_phone_number_id") == default_meta), None)
    main = next((r for r in rows if r.get("role") == "primary"), None)
    return {
        "default_sender_id": default_row["id"] if default_row else None,
        "main_id": main["id"] if main else None,
        "reach_ids": [r["id"] for r in rows if r.get("role") in ("primary", "standby") and not r.get("paused_outbound")],
    }


def _picks(tenant_id: str) -> dict:
    """The number picked for each pinnable job (phone_numbers.id), or None for Automatic."""
    out = {}
    for job in number_jobs.SENDER_JOBS:
        try:
            out[job] = number_jobs.picked_number_id(tenant_id, job)
        except Exception:
            out[job] = None
    return out


@router.put("/senders")
async def set_sender(
    payload: SenderPick,
    tenant_id: str = Depends(get_tenant_id),
    _ctx: dict = Depends(require_numbers_manage),
):
    """Pick the number for staff alerts, OTP codes or Reach campaigns (None = Automatic)."""
    if payload.job not in number_jobs.SENDER_JOBS:
        raise HTTPException(status_code=400, detail="Only alerts, OTP codes and Reach campaigns can use a picked number.")
    db = get_supabase()
    key = number_jobs.setting_key(payload.job)
    if payload.number_id is None:
        db.table("app_settings").delete().eq("tenant_id", tenant_id).eq("key", key).execute()
    else:
        rows = (db.table("phone_numbers").select("*").eq("tenant_id", tenant_id)
                .eq("id", payload.number_id).neq("status", "archived").limit(1).execute().data or [])
        if not rows:
            raise HTTPException(status_code=404, detail="That number isn't one of yours.")
        row = rows[0]
        if payload.job == "reach":
            usage = _usage_or_empty(db, tenant_id)
            why = number_jobs.reach_block_reason(
                row, datetime.now(timezone.utc), get_unlocked_number_ids(db, tenant_id), usage.per_number.get(row["id"], 0))
        else:
            why = number_jobs.send_block_reason(row)
        if why:
            raise HTTPException(status_code=400, detail=f"This number can't be picked right now: {why}.")
        db.table("app_settings").upsert(
            {"tenant_id": tenant_id, "key": key, "value": row["id"], "is_secret": False, "updated_at": "now()"},
            on_conflict="tenant_id,key",
        ).execute()
    invalidate_cache(key)
    return {"job": payload.job, "number_id": payload.number_id}


@router.post("/")
async def create_phone_number(
    payload: CreatePhoneNumber,
    tenant_id: str = Depends(get_tenant_id),
    _ctx: dict = Depends(require_numbers_manage),
):
    if payload.provider != "meta_cloud":
        raise HTTPException(status_code=400, detail="Only meta_cloud provider is supported")
    db = get_supabase()

    number_limit = _numbers_pool_limit(db, tenant_id)
    current = db.table("phone_numbers").select("id", count="exact").eq("tenant_id", tenant_id).execute().count or 0
    if current >= number_limit:
        raise HTTPException(
            status_code=400,
            detail=f"Phone number limit reached ({current}/{number_limit}). Request more numbers from Subscriptions.",
        )

    insert_data = {
        "provider": payload.provider,
        "number": payload.number.strip(),
        "display_name": payload.display_name.strip(),
        "role": "standby",
        "status": "warming",
        "warm_up_day": 0,
        "paused_outbound": False,
        "tenant_id": tenant_id,
    }
    if payload.meta_phone_number_id is not None:
        insert_data["meta_phone_number_id"] = payload.meta_phone_number_id
    result = db.table("phone_numbers").insert(insert_data).execute()
    return result.data[0]


@router.post("/sync-from-meta")
async def sync_all_numbers_from_meta(
    tenant_id: str = Depends(get_tenant_id),
    _ctx: dict = Depends(require_numbers_manage),
):
    """Pull every number registered on the tenant's Meta WABA into
    phone_numbers -- regardless of numbers_pool quota. Numbers beyond quota
    land locked (role=standby, never auto-primary), not rejected."""
    db = get_supabase()
    try:
        synced, failed = await sync_tenant_numbers(db, tenant_id, source="manual_sync")
    except ValueError:
        raise HTTPException(status_code=400, detail="Connect Meta WhatsApp (meta_waba_id) in Settings first")

    rows = (
        db.table("phone_numbers")
        .select("*")
        .eq("tenant_id", tenant_id)
        .order("role")
        .order("quality_rating")
        .execute()
        .data
        or []
    )
    return {**_pool_response(db, tenant_id, rows), "synced": synced, "failed": failed}


def _refuse_attendance_number(db, tenant_id: str, number_id: UUID) -> None:
    rows = db.table("phone_numbers").select("meta_phone_number_id").eq("id", str(number_id)).eq("tenant_id", tenant_id).limit(1).execute().data
    if rows and is_attendance_number(tenant_id, rows[0].get("meta_phone_number_id")):
        raise HTTPException(status_code=400, detail="Staff Attendance uses this number, so it stays paused here. Ask Anril to move attendance to another number first.")


@router.patch("/{number_id}")
async def update_phone_number(
    number_id: UUID,
    payload: UpdatePhoneNumber,
    tenant_id: str = Depends(get_tenant_id),
    _ctx: dict = Depends(require_numbers_manage),
):
    if payload.role is not None and payload.role not in _PICKABLE_ROLES:
        raise HTTPException(status_code=400, detail="A number can be Main or Standby.")
    if payload.status is not None and payload.status not in _VALID_PHONE_NUMBER_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid status '{payload.status}'. Must be one of: {', '.join(sorted(_VALID_PHONE_NUMBER_STATUSES))}.",
        )

    db = get_supabase()
    if payload.role == "standby":
        current = (db.table("phone_numbers").select("role").eq("id", str(number_id)).eq("tenant_id", tenant_id)
                   .limit(1).execute().data or [])
        if current and current[0].get("role") == "primary":
            raise HTTPException(status_code=400, detail="This is your Main number. Make another number Main first.")
    updates = {}
    if payload.role is not None:
        updates["role"] = payload.role
    if payload.status is not None:
        updates["status"] = payload.status
    if payload.paused_outbound is not None:
        updates["paused_outbound"] = payload.paused_outbound
    if payload.warm_up_day is not None:
        updates["warm_up_day"] = payload.warm_up_day
    if not updates:
        raise HTTPException(status_code=400, detail="Nothing to update")

    # Setting role="primary" is always allowed -- it's the unlock mechanism
    # itself (the primary slot is always guaranteed). Any other attempt to
    # activate a currently-locked number (flip to active, or resume outbound)
    # is blocked until the client either sets it primary or upgrades.
    attempting_activation = payload.status == "active" or payload.paused_outbound is False
    if payload.role == "primary" or payload.paused_outbound is False:
        _refuse_attendance_number(db, tenant_id, number_id)
    if attempting_activation and payload.role != "primary":
        unlocked_ids = get_unlocked_number_ids(db, tenant_id)
        if str(number_id) not in unlocked_ids:
            raise HTTPException(
                status_code=400,
                detail="This number is locked by your numbers pool quota. Set it as primary or upgrade in Subscriptions to activate it.",
            )

    if payload.role == "primary":
        target = db.table("phone_numbers").select("meta_status,meta_phone_number_id").eq("id", str(number_id)).eq("tenant_id", tenant_id).limit(1).execute().data
        if target and not is_meta_connected(target[0]):
            raise HTTPException(
                status_code=400,
                detail="Meta hasn't verified this number yet. Finish verification in WhatsApp Manager, then Sync.",
            )
        # Ensure exclusive primary logic: demote all other primary numbers to standby
        db.table("phone_numbers").update({"role": "standby"}).eq("tenant_id", tenant_id).eq("role", "primary").execute()
        
    result = db.table("phone_numbers").update(updates).eq("id", str(number_id)).eq("tenant_id", tenant_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="Phone number not found")
    if payload.role == "primary" and target:
        # Make main by hand moves the default sender too, the same as an automatic takeover does.
        from app.services.failover import set_default_sender
        set_default_sender(db, tenant_id, target[0].get("meta_phone_number_id"))
    return result.data[0]


@router.post("/{number_id}/sync-meta")
async def sync_number_from_meta(
    number_id: UUID,
    tenant_id: str = Depends(get_tenant_id),
    _ctx: dict = Depends(require_numbers_manage),
):
    db = get_supabase()
    row_result = (
        db.table("phone_numbers")
        .select("*")
        .eq("id", str(number_id))
        .eq("tenant_id", tenant_id)
        .execute()
    )
    if not row_result.data:
        raise HTTPException(status_code=404, detail="Phone number not found")
    row = row_result.data[0]

    meta_pid = row.get("meta_phone_number_id")
    if not meta_pid:
        raise HTTPException(status_code=400, detail="No Meta phone number ID set for this number")

    merged = await sync_one_number(db, row, source="manual_sync")
    return {**merged, "health": _health(merged, datetime.now(timezone.utc), _usage_or_empty(db, tenant_id))}


@router.get("/{number_id}/meta-health")
async def get_number_meta_health(
    number_id: UUID,
    tenant_id: str = Depends(get_tenant_id),
):
    """Meta's live explanation for a number's quality (reasons, sending state,
    notes). Read-only -- nothing is written."""
    db = get_supabase()
    row_result = (
        db.table("phone_numbers")
        .select("meta_phone_number_id")
        .eq("id", str(number_id))
        .eq("tenant_id", tenant_id)
        .execute()
    )
    if not row_result.data:
        raise HTTPException(status_code=404, detail="Phone number not found")
    meta_pid = row_result.data[0].get("meta_phone_number_id")
    if not meta_pid:
        raise HTTPException(status_code=400, detail="No Meta phone number ID set for this number")
    return await get_number_health(phone_number_id=meta_pid, tenant_id=tenant_id)


@router.delete("/{number_id}")
async def delete_phone_number(
    number_id: UUID,
    tenant_id: str = Depends(get_tenant_id),
    _ctx: dict = Depends(require_numbers_manage),
):
    """Hard delete a phone number. FK on incidents.phone_number_id is ON
    DELETE SET NULL so historical incidents stay intact, just lose the ref."""
    db = get_supabase()
    _refuse_attendance_number(db, tenant_id, number_id)  # without its row, Anril can't tell whose messages they are
    active_result = (
        db.table("phone_numbers")
        .select("id")
        .eq("tenant_id", tenant_id)
        .eq("status", "active")
        .execute()
    )
    active_ids = [row["id"] for row in (active_result.data or [])]
    if len(active_ids) == 1 and active_ids[0] == str(number_id):
        raise HTTPException(status_code=400, detail="Cannot delete last active number")
    result = (
        db.table("phone_numbers")
        .delete()
        .eq("id", str(number_id))
        .eq("tenant_id", tenant_id)
        .execute()
    )
    if not result.data:
        raise HTTPException(status_code=404, detail="Phone number not found")
    return {"deleted": True}
