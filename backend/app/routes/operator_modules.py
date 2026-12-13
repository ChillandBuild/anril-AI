"""GET /api/v1/operator/clients/{tenant_id}/modules: status of every client dashboard module
(read-only, system admins only). Logic and the module list: app/services/operator_modules.py."""
from fastapi import APIRouter, Depends, HTTPException

from app.db.supabase import get_supabase
from app.dependencies.system_admin import get_system_admin
from app.services import operator_modules

router = APIRouter()


@router.get("/clients/{tenant_id}/modules")
def client_modules(tenant_id: str, _admin: dict = Depends(get_system_admin)):
    db = get_supabase()
    tenant = db.table("tenants").select("id, enabled_features").eq("id", tenant_id).maybe_single().execute()
    if not tenant or not tenant.data:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return {"modules": operator_modules.statuses(db, tenant_id, tenant.data.get("enabled_features"))}
