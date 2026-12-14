"""GET /api/v1/operator/attention: everything waiting on an admin (read-only, system admins only).
Logic: app/services/operator_attention.py."""
from fastapi import APIRouter, Depends

from app.dependencies.system_admin import get_system_admin
from app.services import operator_attention

router = APIRouter()


@router.get("/attention")
async def attention(_admin: dict = Depends(get_system_admin)):
    return await operator_attention.gather()
