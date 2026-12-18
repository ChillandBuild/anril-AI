"""Templates > Set up templates: Anril's own templates in one place (services/template_setup.py)."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_permission
from app.services import template_setup

router = APIRouter()


class SetupItem(BaseModel):
    key: str = Field(max_length=64)
    body: str | None = Field(None, max_length=1100)
    header: dict | None = None    # {type, text?, source?, sample_handle?}
    footer: str | None = Field(None, max_length=80)


class SetupSubmit(BaseModel):
    items: list[SetupItem] = Field(min_length=1, max_length=40)


@router.get("")
def setup_overview(ctx: dict = Depends(require_permission("templates.view"))):
    return template_setup.overview(get_supabase(), ctx["tenant_id"])


@router.post("/submit")
async def setup_submit(payload: SetupSubmit, ctx: dict = Depends(require_permission("templates.manage"))):
    return await template_setup.submit(get_supabase(), ctx["tenant_id"], [i.model_dump() for i in payload.items])
