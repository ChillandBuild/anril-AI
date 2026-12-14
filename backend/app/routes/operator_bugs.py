"""The two report buttons in the Admin console. What they file is read in the Developer console
(routes/developer.py). System admins only: the check sits on the router."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StringConstraints

from app.db.supabase import get_supabase
from app.dependencies.system_admin import get_system_admin
from app.services import bug_reports

router = APIRouter(dependencies=[Depends(get_system_admin)])

Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=bug_reports.NOTE_MAX)]


class ProblemReport(BaseModel):
    note: Note
    section: Annotated[str, StringConstraints(pattern=r"^[a-z-]{1,40}$")]


class WrongReplyReport(BaseModel):
    note: Note
    message_id: UUID


@router.post("/clients/{tenant_id}/bug-reports", status_code=201)
def report_problem(tenant_id: UUID, body: ProblemReport, admin: dict = Depends(get_system_admin)):
    try:
        return {"id": bug_reports.report_problem(get_supabase(), str(tenant_id), body.note, body.section, admin)}
    except bug_reports.NotFound:
        raise HTTPException(status_code=404, detail="Client not found")


@router.post("/clients/{tenant_id}/leads/{lead_id}/wrong-reply", status_code=201)
def report_wrong_reply(tenant_id: UUID, lead_id: UUID, body: WrongReplyReport, admin: dict = Depends(get_system_admin)):
    try:
        return {"id": bug_reports.report_wrong_reply(
            get_supabase(), str(tenant_id), str(lead_id), str(body.message_id), body.note, admin)}
    except bug_reports.NotFound:
        raise HTTPException(status_code=404, detail="That reply was not found")
