"""Staff Attendance inside Anril. What everybody may see and do is decided here, from services/staff_attendance.sign_in and
staff_attendance/access.py; the work itself is in app/staff_attendance/. The pages staff open from WhatsApp, without a
login, are in attendance_public.py.

/api/v1/operator/clients/{id}/staff-attendance     the Anril team switches it on or off (system admins only)
/api/v1/staff-attendance/me                        who I am there, and what I may do
/api/v1/staff-attendance/page/{name}               what one screen shows
/api/v1/staff-attendance/do/{name}                 one change
/api/v1/staff-attendance/file/{name}, /selfie/{id}, /import/..., /drive/..."""
import json
import logging

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from app.db.supabase import get_supabase
from app.dependencies.system_admin import get_system_admin
from app.dependencies.tenant import get_tenant_and_role
from app.routes.auto_messages import _client_ip
from app.services import staff_attendance
from app.services.audit_log import record_audit_event
from app.staff_attendance import admin, clock, db, drive, excel, roster, staffimport, templates, views, welcome
from app.staff_attendance.access import ROLE_NAME, Ctx

logger = logging.getLogger(__name__)
operator_router = APIRouter()
router = APIRouter()

NO_STORE = {"Cache-Control": "no-store"}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_FILE = 5 * 1024 * 1024
MAX_DAYS = 62  # a file with a row per person per day


# ---------- the Anril team's switch ----------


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


def _made_before(tenant_id: str) -> bool:
    """Off now, but its staff and history are still there (so the owner's WhatsApp is not asked again)."""
    return staff_attendance.ready() and db.company_by_tenant(tenant_id) is not None


@operator_router.get("/clients/{tenant_id}/staff-attendance")
def get_switch(tenant_id: str, _admin: dict = Depends(get_system_admin)):
    _tenant(tenant_id)
    config = staff_attendance.get_config(tenant_id)
    return {**_shown(config), "ready": staff_attendance.ready(), "made_before": _made_before(tenant_id),
            "numbers": staff_attendance.numbers(tenant_id)}


@operator_router.patch("/clients/{tenant_id}/staff-attendance")
def update_switch(tenant_id: str, payload: StaffAttendancePayload, background_tasks: BackgroundTasks,
                  _admin: dict = Depends(get_system_admin)):
    tenant = _tenant(tenant_id)
    old = _shown(staff_attendance.get_config(tenant_id))
    if payload.enabled and tenant.get("status") == "suspended":
        raise HTTPException(status_code=400, detail="This client is suspended. Activate them first.")
    try:
        if payload.enabled:
            new = staff_attendance.switch_on(
                tenant_id, tenant.get("name") or "Business", payload.phone_number_id, payload.owner_whatsapp)
            background_tasks.add_task(templates.ensure, new["company_id"])  # Meta can be slow
        else:
            new = staff_attendance.switch_off(tenant_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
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


# ---------- the client's own page ----------

def _sign_in(login: dict, office: int | None, needs: str) -> Ctx:
    ctx = staff_attendance.sign_in(login, office)
    if ctx is None or not ctx.can(needs):
        raise HTTPException(status_code=403, detail="You do not have access to this page.")
    if needs == "salary" and not ctx.pay_ok():
        raise HTTPException(status_code=403, detail="Salary is switched off (Features).")
    return ctx


@router.get("/me")
def me(office: int | None = Query(None), login: dict = Depends(get_tenant_and_role)):
    with db.scope():
        ctx = _sign_in(login, office, "view")
        offices = [{"id": b["id"], "name": b["name"]} for b in db.branches(ctx.company["id"]) if ctx.branch_id in (None, b["id"])]
        return {"name": ctx.user["name"], "role": ctx.user["role"], "role_name": ROLE_NAME[ctx.user["role"]], "company": ctx.company["name"],
                "can": sorted(ctx.rights()), "office": ctx.view, "offices": offices, "today": clock.today(),
                "number": ctx.company["wa_number"]}


# screen -> (who may see it, what it shows)
PAGES = {
    "today": ("view", views.today), "staff": ("view", views.staff), "roster": ("view", views.roster), "calendar": ("view", views.calendar),
    "reports": ("view", views.reports), "person": ("view", views.person), "leave": ("leave", views.leave), "salary": ("salary", views.salary),
    "features": ("features", views.features), "offices": ("offices", views.offices), "log": ("log", views.log),
    "users": ("users", views.users), "settings": ("settings", views.settings),
}


@router.get("/page/{name}")
def page(name: str, request: Request, response: Response, office: int | None = Query(None), login: dict = Depends(get_tenant_and_role)):
    """The query is the screen's own filters (from, to, team, month ...). Screens read with the caller's own rights."""
    if name not in PAGES:
        raise HTTPException(status_code=404, detail="Not found")
    needs, show = PAGES[name]
    q = {k: v for k, v in request.query_params.items() if len(v) <= 200}
    with db.scope():
        ctx = _sign_in(login, office, needs)
        if name == "users":
            q["team"] = staff_attendance.team(login["tenant_id"])
        if name == "offices":
            q["ip"] = _client_ip(request)
        shown = show(ctx, q)
    if shown is None:
        raise HTTPException(status_code=404, detail="Not found")
    response.headers.update(NO_STORE)
    return shown


# change -> (who may make it, what does it). Each checks for itself that the row is this client's (and this office's).
ACTIONS = {
    "review": ("review", admin.review),
    "staff-add": ("staff_add", admin.add_staff), "staff-welcome": ("staff_add", admin.resend_welcome),
    "staff-active": ("staff_add", admin.staff_active), "staff-team": ("staff_add", admin.set_team),
    "shift-save": ("staff_edit", admin.save_shift), "shift-default": ("staff_edit", admin.set_default_shift),
    "shift-remove": ("staff_edit", admin.remove_shift),
    "roster-save": ("roster", roster.save), "roster-copy": ("roster", roster.copy_last_week),
    "leave-add": ("leave", admin.add_leave), "leave-decide": ("leave", admin.decide_leave), "leave-cancel": ("leave", admin.cancel_leave),
    "request-decide": ("leave", admin.decide_request), "approve-all": ("leave", admin.approve_all),
    "leave-type": ("leave_types", admin.save_leave_type), "holiday-add": ("holidays", admin.add_holiday),
    "holiday-delete": ("holidays", admin.delete_holiday),
    "office-add": ("offices", admin.add_branch), "office-delete": ("offices", admin.delete_branch),
    "office-radius": ("offices", admin.set_branch_radius), "office-wifi": ("offices", admin.set_branch_ips),
    "office-wifi-forget": ("offices", admin.forget_office_net), "circle-add": ("offices", admin.add_circle),
    "circle-delete": ("offices", admin.delete_circle), "office-qr": ("offices", admin.set_branch_qr),
    "office-screen": ("offices", admin.new_screen_link),
    "user-add": ("users", admin.add_user), "user-update": ("users", admin.update_user), "user-active": ("users", admin.user_active),
    "user-staff": ("users", admin.link_user_staff),
    "feature": ("features", lambda ctx, f: admin.set_feature(ctx, f.get("key", ""), f.get("on") == "1")),
    "settings": ("settings", admin.save_settings), "drive-disconnect": ("settings", admin.disconnect_drive),
    "salary-month": ("salary", admin.salary_month), "salary-send": ("salary", excel.send_salary),
}


def _answer(result: str | dict | None) -> dict:
    """An action answers None, a text (what is wrong), or a dict (with "error" when something is wrong)."""
    error = result.get("error") if isinstance(result, dict) else result
    if error:
        raise HTTPException(status_code=400, detail=error)
    return {"ok": True, **(result or {})}


def _form(body: dict) -> dict:
    """The actions read text fields, as from a form: true = "1", empty = ""."""
    out = {}
    for key, v in body.items():
        if isinstance(v, (dict, list)):
            raise HTTPException(status_code=400, detail="Something went wrong. Reload the page and try again.")
        out[key] = "" if v is None else str(int(v)) if isinstance(v, bool) else str(v)
    return out


@router.post("/do/{name}")
def do(name: str, body: dict = Body(default_factory=dict), office: int | None = Query(None), login: dict = Depends(get_tenant_and_role)):
    if name not in ACTIONS:
        raise HTTPException(status_code=404, detail="Not found")
    needs, act = ACTIONS[name]
    f = _form(body)
    with db.scope():
        ctx = _sign_in(login, office, needs)
        if name == "user-add" and f.get("anril_user_id") and f["anril_user_id"] not in {m["user_id"] for m in staff_attendance.team(login["tenant_id"])}:
            raise HTTPException(status_code=400, detail="That person is not in your Anril team.")
        # the same button pressed twice: one after the other, so the second sees what the first saved
        with db.serial(f"panel:{ctx.company['id']}:{name}"):
            answer = _answer(act(ctx, f))
    if ctx.welcomes:
        answer["welcome"] = ctx.welcomes[0]
    return answer


# ---------- files ----------

def _xlsx(data: bytes | None, name: str) -> Response:
    if data is None:
        raise HTTPException(status_code=403, detail="You do not have access to this file.")
    return Response(data, media_type=XLSX, headers={
        **NO_STORE, "Content-Disposition": f'attachment; filename="{name}"', "Access-Control-Expose-Headers": "Content-Disposition"})


@router.get("/file/excel")
def excel_file(type: str = "monthly", month: str = "", team: str = "", office: int | None = Query(None),
               from_day: str = Query("", alias="from"), to_day: str = Query("", alias="to"), login: dict = Depends(get_tenant_and_role)):
    kind = type if type in ("salary", *excel.EXCEL_TYPES) else "monthly"
    with db.scope():
        ctx = _sign_in(login, office, "salary" if kind == "salary" else "log" if kind == "log" else "excel")
        if kind == "salary":
            if not clock.is_month(month) or not "2000" <= month < "2100":
                raise HTTPException(status_code=400, detail="Pick the month first.")
            return _xlsx(excel.excel(ctx, "salary", f"{month}-01", None, team.strip()), f"salary-{month}.xlsx")
        to_day = to_day or from_day
        if not all(clock.is_day(d) and "2000" <= d < "2100" for d in (from_day, to_day)) or to_day < from_day:
            raise HTTPException(status_code=400, detail="Pick the dates first.")
        if kind in ("monthly", "daily") and to_day > clock.add_days(from_day, MAX_DAYS - 1):
            raise HTTPException(status_code=400, detail=f"This file covers up to {MAX_DAYS} days at a time. Pick a shorter range (for example one month).")
        name = "change-log" if kind == "log" else f"attendance-{kind}"
        return _xlsx(excel.excel(ctx, kind, from_day, to_day, team.strip()), f"{name}-{from_day}-to-{to_day}.xlsx")


@router.get("/file/staff-template")
def staff_template(login: dict = Depends(get_tenant_and_role)):
    with db.scope():
        return _xlsx(staffimport.template(_sign_in(login, None, "staff_add").company), "staff-import-template.xlsx")


@router.get("/file/roster-template")
def roster_template(week: str = "", office: int | None = Query(None), login: dict = Depends(get_tenant_and_role)):
    monday = roster.monday(week)
    with db.scope():
        return _xlsx(roster.template(_sign_in(login, office, "roster"), monday), f"roster-{monday}.xlsx")


@router.get("/selfie/{mark_id}")
def selfie(mark_id: int, login: dict = Depends(get_tenant_and_role)):
    with db.scope():
        photo = admin.selfie_bytes(_sign_in(login, None, "view"), mark_id)
    if not photo:
        raise HTTPException(status_code=404, detail="Not found")
    return Response(photo, media_type="image/jpeg", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


def _uploaded(file: UploadFile) -> bytes:
    data = file.file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise HTTPException(status_code=413, detail="The file is too big (more than 5 MB).")
    if not data:
        raise HTTPException(status_code=400, detail="Please pick the Excel (.xlsx) or .csv file first.")
    return data


@router.post("/import/staff")
def import_staff(file: UploadFile = File(...), login: dict = Depends(get_tenant_and_role)):
    """Reads the file and shows what would happen; nothing is saved yet. The rows come back with /confirm."""
    with db.scope():
        ctx = _sign_in(login, None, "staff_add")
        read = staffimport.read_file(_uploaded(file), file.filename or "")
        if read.get("error"):
            raise HTTPException(status_code=400, detail=read["error"])
        return {**_answer(staffimport.check(ctx, read["rows"])), "rows": read["rows"], "file": (file.filename or "Excel")[:80]}


class ImportRows(BaseModel):
    rows: list[list]
    file: str = "Excel"


def _not_too_big(content_length: int | None = Header(None)) -> None:
    """Before the body is read (the check below sees it only once it is parsed)."""
    if content_length is not None and content_length > 2 * MAX_FILE:
        raise HTTPException(status_code=413, detail="The file is too big (more than 5 MB).")


@router.post("/import/staff/confirm", dependencies=[Depends(_not_too_big)])
def import_staff_confirm(payload: ImportRows, background: BackgroundTasks, login: dict = Depends(get_tenant_and_role)):
    if len(json.dumps(payload.rows)) > MAX_FILE:
        raise HTTPException(status_code=413, detail="The file is too big (more than 5 MB).")
    with db.scope():
        ctx = _sign_in(login, None, "staff_add")
        ctx.later = []
        with db.serial(f"panel:{ctx.company['id']}:import"):
            people = _answer(staffimport.check(ctx, payload.rows))["people"]  # checked again: the rows came from the browser
            done = staffimport.save(ctx, people, payload.file[:80] or "Excel")
    background.add_task(welcome.send_all, ctx.company, ctx.later, ctx.by)
    return {"ok": True, "added": done["added"], "skipped": len(people) - done["added"]}


@router.post("/import/roster")
def import_roster(file: UploadFile = File(...), week: str = Query(""), office: int | None = Query(None), login: dict = Depends(get_tenant_and_role)):
    with db.scope():
        ctx = _sign_in(login, office, "roster")
        with db.serial(f"panel:{ctx.company['id']}:roster-save"):
            return _answer(roster.import_file(ctx, _uploaded(file), file.filename or "", roster.monday(week)))


# ---------- the client's own Google Drive for the selfies ----------

@router.post("/drive/connect")
def drive_connect(login: dict = Depends(get_tenant_and_role)):
    ctx = _sign_in(login, None, "settings")
    if not drive.configured():
        raise HTTPException(status_code=400, detail="Google Drive is not set up on this server yet.")
    return {"url": drive.auth_url(ctx.company["id"], login["user_id"])}


class DriveAnswer(BaseModel):
    code: str
    state: str


@router.post("/drive/finish")
def drive_finish(payload: DriveAnswer, login: dict = Depends(get_tenant_and_role)):
    ctx = _sign_in(login, None, "settings")
    try:
        email = drive.finish_connect(ctx.company["id"], login["user_id"], payload.code, payload.state)
    except drive.DriveError as e:
        raise HTTPException(status_code=400, detail=str(e))
    admin.drive_connected(ctx, email)
    return {"ok": True, "email": email}
