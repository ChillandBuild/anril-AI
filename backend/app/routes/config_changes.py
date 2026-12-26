"""Routes for reviewing and applying a character's AI models, its settings history, and restore.

The rules live in app.companion.config_changes; response shapes are frontend/lib/configChangesApi.ts.
Refusals answer with detail = {code, message}.
"""

from __future__ import annotations

import asyncio
from typing import Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.companion import config_changes, release_b_runtime
from app.companion import store as companion_store
from app.companion.agent_config import PermissionDeniedError
from app.db.supabase import get_supabase
from app.routes import release_b_config
from app.routes.rbac import _auth_user
from app.routes.release_b_config import (
    MemoryCategoriesIn,
    MemoryDecayIn,
    MemoryExtractionIn,
    RetrievalConfigIn,
    require_companions_manage,
)

router = APIRouter()


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str | None = Field(None, max_length=40)
    writer_model_id: str | None = Field(None, max_length=120)
    reply_model_id: str | None = Field(None, max_length=120)
    reply_fallback_chain: list[str] | None = Field(None, max_length=5)
    weekly_tidy_enabled: bool | None = None
    memory_extraction: MemoryExtractionIn | None = None
    memory_categories: MemoryCategoriesIn | None = None
    retrieval_config: RetrievalConfigIn | None = None
    memory_decay: MemoryDecayIn | None = None
    retention_memory_days: int | None = Field(None, gt=0)
    retention_chat_days: int | None = Field(None, gt=0)
    memory_expiration_date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposed: Proposal


class ApplyIn(ReviewIn):
    base_version: int = Field(ge=0)
    origin: Literal["playground", "settings"]


class RestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version: int = Field(ge=0)


def _business_name(tenant_id: str) -> str | None:
    try:
        rows = get_supabase().table("tenants").select("name").eq("id", tenant_id).limit(1).execute().data
    except Exception:
        return None
    return (rows[0].get("name") or None) if rows else None


def _user_names(user_ids: set[str]) -> dict[str, str]:
    """Name (else email) of the people in a history. Anyone not found is shown by role."""
    try:
        db = get_supabase()
    except Exception:
        return {}
    found = {uid: _auth_user(db, uid) for uid in user_ids}
    return {uid: u.get("full_name") or u.get("email") for uid, u in found.items()
            if u.get("full_name") or u.get("email")}


async def _character(tenant_id: str, companion_id: str) -> dict:
    row = await companion_store.get_companion(tenant_id, companion_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Character not found"})
    return row


def _spend_block(tenant_id: str, row: dict) -> Callable[[], tuple[str, ...]]:
    """Why this client can't run new-memory work right now: service stopped, not approved, or spending."""
    def check() -> tuple[str, ...]:
        try:
            release_b_runtime.get_active_effective(tenant_id, row)
        except release_b_runtime.ReleaseBUnavailableError:
            return ("memory_system_unavailable",)
        runtime = release_b_runtime.get_runtime()
        return runtime.spending_block(tenant_id) if runtime else ()
    return check


def _store():
    """The settings store, or a plain "unavailable" (its own 503 is worded for operators)."""
    try:
        return release_b_config.get_config_store()
    except Exception:
        raise HTTPException(status_code=503, detail={
            "code": "unavailable", "message": "These settings aren't available right now. Try again later."}) from None


async def _run(work: Callable, *args, **kwargs):
    """Run a store call off the event loop and word its refusals for the screen."""
    try:
        return await asyncio.to_thread(work, *args, **kwargs)
    except config_changes.ChangeRefused as exc:
        raise HTTPException(status_code=409, detail=exc.detail()) from None
    except config_changes.EntryNotFound as exc:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": str(exc)}) from None
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail={
            "code": "not_allowed", "message": "You can view these settings, but you can't change them."}) from None
    except HTTPException:
        raise
    except Exception as exc:
        error = release_b_config._handle_store_error(exc)
        raise HTTPException(status_code=error.status_code, detail={
            "code": "failed", "message": "Anril couldn't do that just now. Nothing was changed."}) from None


@router.post("/{companion_id}/config-changes/review")
async def review_change(companion_id: str, body: ReviewIn, ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    row = await _character(tenant_id, companion_id)
    return await _run(config_changes.review, _store(),
                      release_b_config._tenant_actor(ctx), tenant_id, row,
                      body.proposed.model_dump(exclude_none=True),
                      business_name=await asyncio.to_thread(_business_name, tenant_id),
                      spend_block=_spend_block(tenant_id, row))


@router.post("/{companion_id}/config-changes/apply")
async def apply_change(companion_id: str, body: ApplyIn, ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    row = await _character(tenant_id, companion_id)
    return await _run(config_changes.apply, _store(),
                      release_b_config._tenant_actor(ctx), tenant_id, row,
                      body.proposed.model_dump(exclude_none=True), base_version=body.base_version,
                      origin=body.origin, spend_block=_spend_block(tenant_id, row))


@router.get("/{companion_id}/config-history")
async def config_history(companion_id: str, limit: int = Query(50, ge=1, le=200),
                         include_details: bool = Query(False),
                         ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    row = await _character(tenant_id, companion_id)
    out = await _run(config_changes.history, _store(),
                     release_b_config._tenant_actor(ctx), tenant_id, row, limit=limit,
                     include_details=include_details)
    names = await asyncio.to_thread(_user_names, {e["by"]["id"] for e in out["entries"] if e["by"]["id"]})
    for entry in out["entries"]:
        entry["by"]["name"] = names.get(entry["by"]["id"]) or entry["by"]["name"]
    return out


@router.post("/{companion_id}/config-history/{entry_id}/review")
async def review_restore(companion_id: str, entry_id: str, ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    row = await _character(tenant_id, companion_id)
    return await _run(config_changes.review_entry, _store(),
                      release_b_config._tenant_actor(ctx), tenant_id, row, entry_id,
                      business_name=await asyncio.to_thread(_business_name, tenant_id),
                      spend_block=_spend_block(tenant_id, row))


@router.post("/{companion_id}/config-history/{entry_id}/restore")
async def restore_version(companion_id: str, entry_id: str, body: RestoreIn,
                          ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    row = await _character(tenant_id, companion_id)
    return await _run(config_changes.restore, _store(),
                      release_b_config._tenant_actor(ctx), tenant_id, row, entry_id,
                      base_version=body.base_version, spend_block=_spend_block(tenant_id, row))
