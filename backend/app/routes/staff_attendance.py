"""Staff Attendance (services/staff_attendance.py).

/api/v1/staff-attendance/link                      the client's owner opens it
/api/v1/operator/clients/{id}/staff-attendance     the Anril team switches it on or off (system admins only)"""
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict

from app.db.supabase import get_supabase
from app.dependencies.system_admin import get_system_admin
from app.dependencies.tenant import get_tenant_and_role
from app.services import staff_attendance
from app.services.audit_log import record_audit_event

logger = logging.getLogger(__name__)
router = APIRouter()
operator_router = APIRouter()


@router.post("/link")
def open_link(response: Response, background_tasks: BackgroundTasks, ctx: dict = Depends(get_tenant_and_role)):
    """A one-time sign-in link, always for the caller's own business (nothing is read from the request)."""
    if not staff_attendance.can_open(ctx):
        raise HTTPException(status_code=403, detail="Only the owner of the business can open Staff Attendance.")
    config = staff_attendance.get_config(ctx["tenant_id"])
    if not config["enabled"]:
        raise HTTPException(status_code=404, detail="Staff Attendance is not switched on for this business.")
    background_tasks.add_task(staff_attendance.sync_token, ctx["tenant_id"])
    response.headers["Cache-Control"] = "no-store"
    return {"url": staff_attendance.sign_in_link(config["owner_username"], ctx["tenant_id"])}


class StaffAttendancePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    phone_number_id: str | None = None
    owner_whatsapp: str | None = None  # used once, when the company is made; later the owner changes it in Attendance


def _tenant(tenant_id: str) -> dict:
    row = get_supabase().table("tenants").select("id, name, status").eq("id", tenant_id).maybe_single().execute()
    if not row or not row.data:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return row.data


def _shown(config: dict) -> dict:
    return {"enabled": config["enabled"], "phone_number_id": config["phone_number_id"]}


@operator_router.get("/clients/{tenant_id}/staff-attendance")
def get_switch(tenant_id: str, _admin: dict = Depends(get_system_admin)):
    _tenant(tenant_id)
    config = staff_attendance.get_config(tenant_id)
    return {**_shown(config), "ready": staff_attendance.ready(), "made_before": bool(config["owner_username"]),
            "numbers": staff_attendance.numbers(tenant_id)}


@operator_router.patch("/clients/{tenant_id}/staff-attendance")
def update_switch(tenant_id: str, payload: StaffAttendancePayload, _admin: dict = Depends(get_system_admin)):
    tenant = _tenant(tenant_id)
    old = _shown(staff_attendance.get_config(tenant_id))
    if payload.enabled and tenant.get("status") == "suspended":
        raise HTTPException(status_code=400, detail="This client is suspended. Activate them first.")
    try:
        if payload.enabled:
            new = staff_attendance.switch_on(
                tenant_id, tenant.get("name") or "Business", payload.phone_number_id, payload.owner_whatsapp)
        else:
            new = staff_attendance.switch_off(tenant_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except staff_attendance.AttendanceError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except Exception:
        logger.exception("operator staff-attendance: save failed for tenant %s", tenant_id)
        raise HTTPException(status_code=502, detail="Could not save the Staff Attendance switch. Please try again.")
    record_audit_event(
        get_supabase(),
        tenant_id=tenant_id,
        actor_user_id=_admin.get("user_id"),
        actor_role="system_admin",
        action="operator.staff_attendance_updated",
        target_type="tenant",
        target_id=tenant_id,
        metadata={"old": old, "new": _shown(new)},
    )
    return _shown(new)
