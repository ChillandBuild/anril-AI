"""Settings for Aira Companion characters (dashboard login, companions.manage).

A tenant can run several characters, e.g. Astrotamil's "Jothidar AI" and "Vastu Guru".
Every query is scoped to the caller's tenant_id; another tenant's id answers 404.
No route here lists or reads end users' chats (that belongs to companion-dashboard).
Remembered facts (Level 2 memory) are readable here only for characters in privacy mode A.
"""
import asyncio
import logging
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import JSONResponse
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.companion import (engine, install, keys, memory, memory_card, memory_refresh, memory_search,
                           playground, playground_people, rule_tagger, store)
from app.companion import config_catalog as catalog
from app.companion.kb import search as kb_search, store as kb_store
from app.companion.models import (AppData, AppTool, CompanionCreate, CompanionUpdate, MemoryScopeIn, ReplyLanguage,
                                  ToolResult)
from app.companion.reply_format import ReplyFormat
from app.companion.tools import MAX_TOOLS, ToolsInvalid
from app.db.supabase import get_supabase
from app.dependencies.tenant import require_permission
from app.routes.auto_messages import _SlidingWindow
from app.services import ai_reply
from app.services.audit_log import record_audit_event

logger = logging.getLogger(__name__)
router = APIRouter()
require_companions_manage = require_permission("companions.manage")

_NOT_FOUND = "Character not found"


async def _check_tag(tenant_id: str, tag_id: str | None) -> None:
    if tag_id and not await store.tag_belongs_to_tenant(tenant_id, tag_id):
        raise HTTPException(status_code=422, detail="That books tag isn't one of your tags")


async def _check_collection(tenant_id: str, collection_id: str | None) -> None:
    if collection_id and not await kb_store.collection_belongs_to_tenant(tenant_id, collection_id):
        raise HTTPException(status_code=422, detail="That collection isn't one of your collections")


@router.get("")
async def list_companions(archived: bool = False, ctx: dict = Depends(require_companions_manage)):
    """Active characters. ?archived=true → the Archived tab."""
    return {"companions": await store.list_companions(ctx["tenant_id"], archived=archived)}


def _release_b_config_store():
    """The Release B store, or None where it isn't set up (production without its database path)."""
    from app.routes.release_b_config import get_config_store

    try:
        return get_config_store()
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return None


def _allowed_writers(policy) -> list[dict]:
    """The memory writers this business may pick: allowed by its policy, able to write, not blocked."""
    found = [catalog.find_model(m) for m in (policy.allowed_writer_models if policy else ())]
    return [{"model_id": e.model_id, "display_name": e.display_name}
            for e in found if e is not None and e.can_write and e.verification_status != "blocked"
            and e.lifecycle_status != "disabled"]


def _checked_picks(policy, payload: CompanionCreate) -> dict:
    """The new agent's settings from the three picks, or a 422 before anything is saved."""
    writers = _allowed_writers(policy)

    def refuse(code: str, message: str):
        raise HTTPException(status_code=422, detail={"code": code, "message": message, "allowed_writers": writers})

    engine_id, writer, reply = payload.memory_engine_id, payload.memory_writer_model_id, payload.reply_model_id
    if not engine_id:
        refuse("memory_engine_required", "Choose a memory engine for this character.")
    if not writer:
        refuse("memory_writer_required", "Choose a memory writer for this character.")
    if not reply:
        refuse("reply_model_required", "Choose a reply model for this character.")
    if policy is None:
        raise HTTPException(status_code=422,
                            detail="No models are turned on for your business yet. Ask Anril to turn them on.")
    if engine_id not in policy.allowed_engines:
        refuse("memory_engine_required", "That memory engine isn't available for your business. Choose another one.")
    if writer not in [w["model_id"] for w in writers]:
        refuse("memory_writer_not_allowed",
               "That memory writer isn't available for your business. Choose another one.")
    entry = catalog.find_model(reply)
    if (reply not in policy.allowed_reply_models or entry is None or not entry.can_reply
            or entry.verification_status == "blocked" or entry.lifecycle_status == "disabled"):
        refuse("reply_model_required", "That reply model isn't available for your business. Choose another one.")
    return {"engine": engine_id, "writer_model_id": writer, "reply_model_id": reply}


async def _undo_new_character(cfg_store, tenant_id: str, agent_id: str) -> None:
    """Its settings row and then the character itself. One failing never stops the other."""
    try:
        cfg_store.delete_agent_config(tenant_id, agent_id)
    except Exception:
        logger.warning("companion %s: settings rollback failed tenant=%s", agent_id, tenant_id)
    try:
        await store.delete_companion(tenant_id, agent_id)
    except Exception:
        logger.warning("companion %s: rollback delete failed tenant=%s", agent_id, tenant_id)


@router.post("", status_code=201)
async def create_companion(payload: CompanionCreate, ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    await _check_tag(tenant_id, str(payload.knowledge_tag_id) if payload.knowledge_tag_id else None)
    await _check_collection(
        tenant_id, str(payload.knowledge_collection_id) if payload.knowledge_collection_id else None)
    from app.companion.agent_config import (
        Actor,
        ConfigError,
        ConflictError,
        PermissionDeniedError,
        should_initialize_release_b_for_new_agent,
    )
    from app.companion import release_b_bootstrap

    cfg_store = _release_b_config_store()
    policy = cfg_store.get_policy_internal(tenant_id) if cfg_store is not None else None
    picks = None
    if should_initialize_release_b_for_new_agent(policy):
        if not policy.settings_enabled:
            raise HTTPException(status_code=409, detail={
                "code": "new_character_settings_unavailable",
                "message": "AI & Memory Settings must be available before creating this character.",
            })
        svc = release_b_bootstrap.services()
        if svc is None or tenant_id not in svc.pilot:
            raise HTTPException(status_code=503, detail={
                "code": "runtime_unavailable",
                "message": "Live AI & Memory must be available before creating this character.",
            })
        picks = _checked_picks(policy, payload)
    elif any((payload.memory_engine_id, payload.reply_model_id, payload.memory_writer_model_id)):
        raise HTTPException(status_code=409, detail={
            "code": "new_character_settings_unavailable",
            "message": "New AI & Memory settings are unavailable for this client. Reload before creating a character.",
        })
    settings = payload.settings()
    try:
        row = await store.create_companion(tenant_id, settings)
    except store.DuplicateCompanionName:
        raise HTTPException(status_code=409, detail=await _duplicate_name_detail(tenant_id, payload.name))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    if picks is not None:
        role_raw = str(ctx.get("role") or "tenant_owner")
        role = (
            "system_admin"
            if role_raw == "system_admin"
            else ("tenant_owner" if role_raw in ("owner", "admin", "tenant_owner") else "tenant_member")
        )
        actor = Actor(user_id=str(ctx.get("user_id") or "system"), role=role, tenant_id=tenant_id)
        try:
            rb_cfg = cfg_store.create_agent_config(
                tenant_id,
                str(row["id"]),
                actor,
                overrides=picks,
                language=payload.language,
                expected_policy_version=policy.policy_version,
            )
            eff = cfg_store.resolve_effective(tenant_id, str(row["id"]), actor=actor, legacy_companion=row)
            row = {**row, "release_b_config": rb_cfg.to_dict(), "release_b_effective": eff.to_dict()}
        except Exception as exc:
            # Never leave a half-created agent: it would silently run on Card V1.
            await _undo_new_character(cfg_store, tenant_id, str(row["id"]))
            if isinstance(exc, ConflictError):
                raise HTTPException(status_code=409, detail=str(exc)) from None
            if isinstance(exc, (ConfigError, PermissionDeniedError, ValueError)):
                raise HTTPException(
                    status_code=422,
                    detail=f"Couldn't set up this character, so nothing was created: {exc}",
                ) from None
            logger.warning("companion settings save failed tenant=%s error=%s", tenant_id, type(exc).__name__)
            raise HTTPException(
                status_code=503,
                detail="Couldn't save this character's settings, so nothing was created. Try again.",
            ) from None
    if payload.rules and payload.topic_rules:   # a paid call: only for characters that use rules by topic
        rule_tagger.schedule_tagging(tenant_id, row["id"], payload.rules)
    return row


async def _duplicate_name_detail(tenant_id: str, name: str) -> str:
    """An archived character still holds its name, so say where the clash is."""
    archived = await store.list_companions(tenant_id, archived=True)
    if any(c.get("name", "").strip().lower() == name.strip().lower() for c in archived):
        return "An archived character has that name. Restore it or delete it permanently."
    return "You already have a character with that name"


def _tenant_model(tenant_id: str) -> tuple[str | None, bool]:
    """(model name, ready). Ready means the model and its provider's API key are both set."""
    try:
        return ai_reply._resolve_provider(tenant_id)[1], True
    except RuntimeError:
        pass
    try:
        return ai_reply._provider_and_native_model(ai_reply._resolve_reply_model(tenant_id))[1], False
    except RuntimeError:
        return None, False


@router.get("/overview")
async def overview(ctx: dict = Depends(require_companions_manage)):
    """The Agents Overview page: setup checklist inputs and the four stat tiles."""
    tenant_id = ctx["tenant_id"]
    counts = await store.overview_counts(tenant_id)
    model, ready = await asyncio.to_thread(_tenant_model, tenant_id)
    return {**counts, "model": model, "model_ready": ready}


def _tenant_model_id(tenant_id: str) -> str | None:
    try:
        return ai_reply._resolve_reply_model(tenant_id)
    except RuntimeError:
        return None


@router.get("/models")
async def list_models(ctx: dict = Depends(require_companions_manage)):
    """The Playground model picker: models whose API key this business has, plus the live one."""
    tenant_id = ctx["tenant_id"]
    models = await asyncio.to_thread(ai_reply.available_reply_models, tenant_id)
    return {"models": models, "default": await asyncio.to_thread(_tenant_model_id, tenant_id),
            "playground_defaults": playground.live_defaults()}


@router.get("/usage")
async def agent_usage(ctx: dict = Depends(require_companions_manage)):
    """Agents -> Usage: this cycle's agent replies against the plan, plus replies per day per character.
    {"period_start", "period_end", "used", "included", "over", "plan": {"included", "monthly_price"} | None,
     "daily": [{"date", "count", "by_companion"}], "companions": {"<id>": "Jothidar AI"}, "capped"}"""
    from app.services import agent_billing
    tenant_id = ctx["tenant_id"]
    summary = await asyncio.to_thread(agent_billing.usage, get_supabase(), tenant_id)
    chart = await store.replies_by_day(tenant_id, summary["period_start"])
    names = {c["id"]: c["name"] for c in await store.list_companions(tenant_id)}
    for day in chart["daily"]:   # another business's or a deleted id: folded into "unknown", never echoed
        folded: dict[str, int] = {}
        for cid, n in day["by_companion"].items():
            key = cid if cid in names else "unknown"
            folded[key] = folded.get(key, 0) + n
        day["by_companion"] = folded
    return {**summary, **chart, "companions": names}


TRACE_FEEDBACK_CATEGORIES = Literal[
    "Missing memory", "Incorrect memory", "Unexpected failure", "Trace looks right"
]


class TraceFeedbackIn(BaseModel):
    category: TRACE_FEEDBACK_CATEGORIES


@router.get("/requests")
async def list_requests(kind: Literal[store.REQUEST_KINDS] | None = None,  # type: ignore[valid-type]
                        status: Literal["ok", "error"] | None = None,
                        days: int = Query(7, ge=1, le=30),
                        offset: int = Query(0, ge=0),
                        limit: int = Query(100, ge=1, le=100),
                        companion_id: UUID | None = Query(None),
                        ctx: dict = Depends(require_companions_manage)):
    """The Requests page: calls to the public API (no message text), newest first, with daily counts."""
    tenant_id = ctx["tenant_id"]
    log = await store.request_log(
        tenant_id,
        kind=kind,
        status=status,
        days=days,
        offset=offset,
        limit=limit,
        companion_id=str(companion_id) if companion_id else None,
    )
    names = {c["id"]: c["name"] for c in await store.list_companions(tenant_id)}
    for r in log["requests"]:
        r["companion_name"] = names.get(r.get("companion_id"))
        if r.get("companion_id") not in names:
            r["companion_id"] = None   # another business's or a deleted id: don't echo it back
    return log


@router.get("/requests/feedback")
async def list_request_feedback(ids: str = Query(""), ctx: dict = Depends(require_companions_manage)):
    """Persisted trace feedback for Connected API requests (tenant-scoped)."""
    tenant_id = ctx["tenant_id"]
    parsed: list[int] = []
    for part in ids.split(","):
        part = part.strip()
        if part.isascii() and part.isdigit():
            parsed.append(int(part))
    return await store.get_request_feedback(tenant_id, parsed)


@router.get("/requests/{request_id}")
async def get_request_detail(request_id: int, ctx: dict = Depends(require_companions_manage)):
    """Inspect one Connected API request (tenant-scoped, sanitized, zero private text)."""
    tenant_id = ctx["tenant_id"]
    row = await store.get_request_by_id(tenant_id, request_id)
    if not row:
        raise HTTPException(status_code=404, detail="Request not found")
    names = {c["id"]: c["name"] for c in await store.list_companions(tenant_id)}
    row["companion_name"] = names.get(row.get("companion_id"))
    if row.get("companion_id") not in names:
        row["companion_id"] = None
    fb = await store.get_request_feedback(tenant_id, [request_id])
    row["feedback"] = fb["feedback"].get(str(request_id))
    row["feedback_storage_pending"] = fb["storage_pending"]
    return row


@router.put("/requests/{request_id}/feedback")
async def put_request_feedback(
    request_id: int,
    payload: TraceFeedbackIn,
    ctx: dict = Depends(require_companions_manage),
):
    """Persist diagnostic trace feedback for one Connected API request (tenant-scoped)."""
    tenant_id = ctx["tenant_id"]
    row = await store.get_request_by_id(tenant_id, request_id)
    if not row:
        raise HTTPException(status_code=404, detail="Request not found")
    actor_id = str(ctx.get("user_id") or "") or None
    return await store.save_request_feedback(tenant_id, request_id, payload.category, actor_id)


@router.get("/analytics")
async def get_agent_analytics(
    days: int = Query(30, ge=1, le=90),
    from_date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    to_date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    companion_id: UUID | None = Query(None),
    ctx: dict = Depends(require_companions_manage),
):
    """Full-window Connected API reliability, latency, failure breakdown, and token analytics.

    Raw AI provider costs are intentionally excluded from client routes (operator-only).
    """
    from datetime import date as _date
    for raw_date in (from_date, to_date):
        if raw_date is not None:
            try:
                _date.fromisoformat(raw_date)
            except ValueError:
                raise HTTPException(status_code=422, detail=f"Invalid date: {raw_date}") from None
    tenant_id = ctx["tenant_id"]
    log = await store.request_log(
        tenant_id,
        days=days,
        limit=1,
        companion_id=str(companion_id) if companion_id else None,
        from_date=from_date,
        to_date=to_date,
    )
    names = {c["id"]: c["name"] for c in await store.list_companions(tenant_id)}
    summary = log.get("diagnostics_summary") or {}
    by_agent_map: dict[str | None, dict] = {}
    unassigned_req = unassigned_err = unassigned_meas = 0
    for cid, stats in (summary.get("by_companion") or {}).items():
        if cid in names:
            by_agent_map[cid] = {"companion_id": cid, "name": names[cid], **stats}
        else:
            unassigned_req += stats["requests"]
            unassigned_err += stats["errors"]
            unassigned_meas += stats["measured"]
    by_agent = list(by_agent_map.values())
    if unassigned_req:
        by_agent.append({
            "companion_id": None,
            "name": "Unassigned",
            "requests": unassigned_req,
            "errors": unassigned_err,
            "success_rate": round((unassigned_req - unassigned_err) / unassigned_req, 4),
            "measured": unassigned_meas,
            "median_ms": None,
            "p95_ms": None,
        })
    by_agent.sort(key=lambda r: r["requests"], reverse=True)
    return {
        "source": "connected_api",
        "window": {"days": days, "from_date": from_date, "to_date": to_date},
        "total": log["total"],
        "errors": log["errors"],
        "success_rate": round((log["total"] - log["errors"]) / log["total"], 4) if log["total"] else None,
        "median_ms": log["median_ms"],
        "p95_ms": log.get("p95_ms"),
        "capped": log["capped"],
        "daily": log["daily"],
        "measured_requests": summary.get("measured_requests", 0),
        "stage_latency": summary.get("stage_latency", {}),
        "failure_codes": summary.get("failure_codes", {}),
        "failed_stages": summary.get("failed_stages", {}),
        "tokens": summary.get("tokens", {}),
        "by_agent": by_agent,
        "provider_costs_included": False,
        "pricing_note": "Raw AI provider costs are managed in the operator console.",
    }


# Declared before /{companion_id} so "memory-settings" is never read as a character id.
@router.get("/memory-settings")
async def get_memory_settings(ctx: dict = Depends(require_companions_manage)):
    return {"memory_scope": await store.get_memory_scope(ctx["tenant_id"])}


@router.put("/memory-settings")
async def put_memory_settings(payload: MemoryScopeIn, ctx: dict = Depends(require_companions_manage)):
    """'character': each character remembers only what it was told. 'business': all characters
    share what the person told any of them (the widget must say so)."""
    return {"memory_scope": await store.set_memory_scope(ctx["tenant_id"], payload.memory_scope)}


# --- people (Memories page). DELETE /people/... is declared before /{companion_id} routes. -------

ExternalUserIdPath = Path(min_length=1, max_length=200)


@router.delete("/people/{external_user_id}", status_code=204)
async def forget_person(external_user_id: str = ExternalUserIdPath,
                        ctx: dict = Depends(require_companions_manage)):
    """"Delete this person": their chats with every character and every remembered fact,
    business-wide (engine.forget_person). Audited by our person id, never the external id."""
    tenant_id = ctx["tenant_id"]
    people = await store.find_person_rows(tenant_id, external_user_id)   # with their profiles (keys.person_key)
    if not people or not await engine.forget_person(tenant_id, external_user_id):
        raise HTTPException(status_code=404, detail="Person not found")
    for person in people:
        _audit_forget(ctx, person["id"])


def _audit_forget(ctx: dict, end_user_id: str, *, test: bool = False) -> None:
    try:
        record_audit_event(
            get_supabase(), tenant_id=ctx["tenant_id"], actor_user_id=ctx.get("user_id"), actor_role=ctx.get("role"),
            action="tenant.companion_person_forgotten", target_type="companion_end_user",
            target_id=end_user_id, metadata={"test_person": True} if test else {},
        )
    except Exception as exc:
        logger.warning("companion forget audit failed (%s)", type(exc).__name__)


# --- Playground test customers. Declared before /{companion_id} too. -----------------------------
# Scoped to the caller's own login: another login's test customers and real customers are 404 here.

class TestPersonIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=40)


async def _usable_test_person(ctx: dict, external_user_id: str) -> None:
    try:
        await playground_people.require_usable(ctx["tenant_id"], ctx["user_id"], external_user_id)
    except playground_people.PersonError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


@router.get("/test-people")
async def list_test_people(ctx: dict = Depends(require_companions_manage)):
    """The Playground's "Testing as" list: "You" first, then this login's test customers."""
    people = await playground_people.list_people(ctx["tenant_id"], ctx["user_id"])
    return {"people": people, "max": playground_people.MAX_TEST_PEOPLE}


@router.post("/test-people", status_code=201)
async def create_test_person(payload: TestPersonIn, ctx: dict = Depends(require_companions_manage)):
    try:
        return await playground_people.create(ctx["tenant_id"], ctx["user_id"], payload.name)
    except playground_people.PersonError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


@router.delete("/test-people/{external_user_id}", status_code=204)
async def delete_test_person(external_user_id: str = ExternalUserIdPath, ctx: dict = Depends(require_companions_manage)):
    """Deletes a test customer: its chats with every character and every memory, like "Delete this person"."""
    try:
        person = await playground_people.delete(ctx["tenant_id"], ctx["user_id"], external_user_id)
    except playground_people.PersonError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)
    if person:
        _audit_forget(ctx, person["id"], test=True)


class TestAppDataIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_data: AppData = None   # blank or null clears it
    profile_name: str | None = Field(None, max_length=100)   # whose profile it is, e.g. "Karthik"; blank clears


@router.get("/test-people/{external_user_id}/app-data")
async def get_test_app_data(external_user_id: str = ExternalUserIdPath, ctx: dict = Depends(require_companions_manage)):
    """The Playground's "This person's app data" box: the sample saved for this test person."""
    try:
        text, profile_name = await playground_people.app_data(ctx["tenant_id"], ctx["user_id"], external_user_id)
    except playground_people.PersonError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)
    return {"app_data": text, "profile_name": profile_name}


@router.put("/test-people/{external_user_id}/app-data")
async def put_test_app_data(payload: TestAppDataIn, external_user_id: str = ExternalUserIdPath,
                            ctx: dict = Depends(require_companions_manage)):
    """Saves a test person's sample app data (e.g. Meena's chart); every Playground message as Meena
    then sends it, the way a client's server sends app_data on /chat."""
    try:
        text, profile_name = await playground_people.set_app_data(
            ctx["tenant_id"], ctx["user_id"], external_user_id, payload.app_data, payload.profile_name)
    except playground_people.PersonError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)
    return {"app_data": text, "profile_name": profile_name}


@router.post("/test-people/{external_user_id}/start-over")
async def start_over_test_person(external_user_id: str = ExternalUserIdPath,
                                 ctx: dict = Depends(require_companions_manage)):
    """Same test customer (id and name), no chats and no memories: the next chat is a first visit."""
    try:
        return await playground_people.start_over(ctx["tenant_id"], ctx["user_id"], external_user_id)
    except playground_people.PersonError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


# --- chat API secret keys (Install tab). Declared before /{companion_id} too. --------------------

KEY_CHANGES_PER_MINUTE = 5
_NO_STORE = {"Cache-Control": "no-store"}
# Per tenant, in-process. Create and revoke share one budget.
_key_limiter = _SlidingWindow(KEY_CHANGES_PER_MINUTE, 60)


def _audit_key(ctx: dict, action: str, key_id: str, metadata: dict) -> None:
    # Never the key or its hash: the full key exists only in the create response.
    try:
        record_audit_event(
            get_supabase(), tenant_id=ctx["tenant_id"], actor_user_id=ctx.get("user_id"),
            actor_role=ctx.get("role"), action=action, target_type="companion_api_key",
            target_id=key_id, metadata=metadata,
        )
    except Exception as exc:
        logger.warning("companion key audit failed (%s)", type(exc).__name__)


def _key_rate_check(tenant_id: str) -> None:
    if not _key_limiter.allow(tenant_id):
        raise HTTPException(status_code=429, detail="Too many key changes. Try again in a minute.",
                            headers={"Retry-After": "60"})


@router.get("/keys")
async def list_keys(ctx: dict = Depends(require_companions_manage)):
    return JSONResponse(content={"keys": await store.list_api_keys(ctx["tenant_id"]),
                                 "max_active": keys.MAX_ACTIVE_KEYS}, headers=_NO_STORE)


@router.post("/keys", status_code=201)
async def create_key(ctx: dict = Depends(require_companions_manage)):
    """The full key is in this response only. At most 2 active keys, so the owner can rotate."""
    tenant_id = ctx["tenant_id"]
    _key_rate_check(tenant_id)
    if await store.count_active_api_keys(tenant_id) >= keys.MAX_ACTIVE_KEYS:
        raise HTTPException(status_code=409, detail="You already have 2 active keys. Revoke one first.")
    raw, prefix, key_hash = keys.generate_key()
    row = await store.create_api_key(tenant_id, prefix, key_hash, ctx.get("user_id"))
    _audit_key(ctx, "tenant.companion_key_created", row["id"], {"prefix": prefix})
    logger.info("companion key created tenant=%s key=%s", tenant_id, row["id"])
    return JSONResponse(status_code=201, content={**row, "key": raw}, headers=_NO_STORE)


@router.delete("/keys/{key_id}", status_code=204)
async def revoke_key(key_id: UUID, ctx: dict = Depends(require_companions_manage)):
    """Takes effect on the next request: the API and every widget signed with it stop working."""
    tenant_id = ctx["tenant_id"]
    _key_rate_check(tenant_id)
    if not await store.revoke_api_key(tenant_id, str(key_id)):
        raise HTTPException(status_code=404, detail="Key not found")
    _audit_key(ctx, "tenant.companion_key_revoked", str(key_id), {})
    logger.info("companion key revoked tenant=%s key=%s", tenant_id, key_id)


@router.get("/{companion_id}")
async def get_companion(companion_id: UUID, ctx: dict = Depends(require_companions_manage)):
    row = await store.get_companion(ctx["tenant_id"], str(companion_id))
    if not row:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return row


@router.patch("/{companion_id}")
async def update_companion(companion_id: UUID, payload: CompanionUpdate,
                           ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    current = await store.get_companion(tenant_id, str(companion_id))
    if not current:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    changes = payload.changes()
    if current.get("archived_at") and "status" in changes:
        raise HTTPException(status_code=409, detail="This character is archived. Restore it first.")
    engine_switched = changes.get("memory_engine", current.get("memory_engine", "card")) != \
        current.get("memory_engine", "card")
    if engine_switched:
        cfg_store = _release_b_config_store()
        if cfg_store is not None and cfg_store.get_agent_config_internal(tenant_id, str(companion_id)) is not None:
            raise HTTPException(
                status_code=409,
                detail="Switching memory engines requires the verified per-agent migration flow.",
            )
    await _check_tag(tenant_id, changes.get("knowledge_tag_id"))
    await _check_collection(tenant_id, changes.get("knowledge_collection_id"))
    try:
        row = await store.update_companion(tenant_id, str(companion_id), changes)
    except store.DuplicateCompanionName:
        raise HTTPException(status_code=409, detail=await _duplicate_name_detail(tenant_id, changes.get("name", "")))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    if not row:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    if engine_switched:
        # The new engine relearns from each person's latest messages; the old engine's facts stay
        # until forget-me or a manual delete.
        await store.reset_watermarks(tenant_id, str(companion_id))
    # A paid call: only for characters that use rules by topic, when the rules change or the switch is turned on.
    if row.get("topic_rules") and ("rules" in changes or changes.get("topic_rules")):
        rule_tagger.schedule_tagging(tenant_id, str(companion_id), row.get("rules") or [])
    return row


def _audit_character(ctx: dict, action: str, row: dict) -> None:
    try:
        record_audit_event(
            get_supabase(), tenant_id=ctx["tenant_id"], actor_user_id=ctx.get("user_id"),
            actor_role=ctx.get("role"), action=action, target_type="companion",
            target_id=row["id"], metadata={"name": row.get("name"), "status": row.get("status")},
        )
    except Exception as exc:
        logger.warning("companion %s audit failed (%s)", action, type(exc).__name__)


@router.post("/{companion_id}/archive")
async def archive_companion(companion_id: UUID, ctx: dict = Depends(require_companions_manage)):
    """Hide from the list and stop answering (paused). Its chats and memory are kept."""
    tenant_id = ctx["tenant_id"]
    before = await store.get_companion(tenant_id, str(companion_id))
    row = await store.archive_companion(tenant_id, str(companion_id))
    if not row:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    if before and not before.get("archived_at"):
        _audit_character(ctx, "tenant.companion_archived", before)
    return row


@router.post("/{companion_id}/restore")
async def restore_companion(companion_id: UUID, ctx: dict = Depends(require_companions_manage)):
    """Back to the list as Draft."""
    tenant_id = ctx["tenant_id"]
    before = await store.get_companion(tenant_id, str(companion_id))
    row = await store.restore_companion(tenant_id, str(companion_id))
    if not row:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    if before and before.get("archived_at"):
        _audit_character(ctx, "tenant.companion_restored", row)
    return row


@router.delete("/{companion_id}", status_code=204)
async def delete_companion(companion_id: UUID, ctx: dict = Depends(require_companions_manage)):
    """Delete permanently, with its chats and memory. Cannot be undone."""
    tenant_id = ctx["tenant_id"]
    row = await store.get_companion(tenant_id, str(companion_id))
    if not row:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    await _erase_release_b_agent(tenant_id, str(companion_id))   # before the row goes: a failure keeps both
    if not await store.delete_companion(tenant_id, str(companion_id)):
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    _audit_character(ctx, "tenant.companion_deleted", row)


async def _erase_release_b_agent(tenant_id: str, agent_id: str) -> None:
    """A Release B character's memories, queued text and settings go with it. Release B down: refuse, so
    deleting never leaves its memories behind with nothing left to reach them."""
    import asyncio
    from app.companion import release_b_bootstrap
    from app.routes.release_b_config import config_store_if_any
    from app.companion import playground_setups
    store_ = config_store_if_any()
    if store_ is not None:   # Playground test setups go first: they can outlive the live settings
        try:
            await playground_setups.erase_all_for_character(tenant_id, agent_id)
        except playground_setups.SetupError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message)
    if store_ is None or store_.get_agent_config_internal(tenant_id, agent_id) is None:
        return
    svc = release_b_bootstrap.services()
    if svc is None:
        raise HTTPException(status_code=503, detail="This character's memory can't be deleted right now. "
                                                    "Try again in a few minutes.")
    await asyncio.to_thread(svc.service.erase_agent, tenant_id, agent_id)


_SEARCH_MAX = 20


class PlaygroundSettings(BaseModel):
    """The Playground's search / memory settings. Left out, every one is what live chat uses."""
    model_config = ConfigDict(extra="forbid")
    sources: Literal["all", "memories", "knowledge"] = "all"
    results: int | None = Field(None, ge=1, le=_SEARCH_MAX)
    memory_floor: float | None = Field(None, ge=0.0, le=1.0)
    judge_min: int | None = Field(None, ge=0, le=3)
    rerank: bool = True
    rewrite: bool = True
    memory_card: bool = True
    mode: Literal["auto", "agentic"] = "auto"

    def overrides(self) -> playground.Overrides:
        return playground.Overrides(**self.model_dump())


class TestChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    tools: list[AppTool] = Field(default_factory=list)
    model: str | None = Field(None, max_length=100)   # Playground picker; must be one the tenant has a key for
    use_memory: bool = True                           # False = the "Compare without memory" reply
    settings: PlaygroundSettings | None = None        # Playground settings panel; None = live behaviour
    test_person: str | None = Field(None, min_length=1, max_length=200)  # a test customer's id; None = "You"
    retry: bool = False   # "Try again": the newest question + answer are replaced by this new answer
    # App view: the reply comes back as the client's app gets it (bubbles, chips, a button, a tag), with the same
    # reply_format an app sends on /chat, e.g. {"buttons": [{"id": "astrologer", "when": "...", "handoff": true}],
    # "questions_left": 3}. None = plain text, as before.
    reply_format: ReplyFormat | None = None
    reply_language: ReplyLanguage = None   # as an app sends it on /chat, e.g. "Tanglish"; None = the character's


class ContinueIn(BaseModel):
    turn_id: UUID
    results: list[ToolResult] = Field(default_factory=list, max_length=MAX_TOOLS)


_OTHER_MODEL = ("To try another model for this character, use Try other models in the Playground. "
                "Your live agent is unchanged.")


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (engine.CompanionNotFound, engine.TurnExpired)):
        detail = _NOT_FOUND if isinstance(exc, engine.CompanionNotFound) else \
            "This tool turn has expired or was already used. Send the message again."
        return HTTPException(status_code=404, detail=detail)
    if isinstance(exc, ToolsInvalid):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, engine.CompanionPaused):
        return HTTPException(status_code=409, detail="This character is paused. Set it to draft or live to chat.")
    if isinstance(exc, engine.ReleaseBNotAvailable):   # the business has no model or key to set here
        detail = _OTHER_MODEL if str(exc) == "playground_override_not_supported" else _RB_OFF
        return HTTPException(status_code=400, detail=detail)
    if isinstance(exc, engine.CompanionMisconfigured):
        return HTTPException(status_code=400, detail="Set your AI model and its API key in Settings first")
    return HTTPException(status_code=503, detail="The companion is busy right now. Try again in a few seconds.")


_EXPECTED = (engine.CompanionError, ToolsInvalid)


@router.post("/test-chat/continue")
async def test_chat_continue(payload: ContinueIn, ctx: dict = Depends(require_companions_manage)):
    """The owner types the tool result by hand (playing the app) and the reply finishes."""
    try:
        result = await engine.continue_reply(str(payload.turn_id), ctx["tenant_id"], payload.results)
    except _EXPECTED as exc:
        raise _http_error(exc)
    return result.model_dump()


@router.post("/{companion_id}/test-chat")
async def test_chat(companion_id: UUID, payload: TestChatIn, ctx: dict = Depends(require_companions_manage)):
    """The owner chats with a character from the dashboard, as "You" ("owner-test:<user_id>") or one of
    their test customers (playground_people). Either way it is a test person,
    so it never mixes with a real end user's history."""
    tenant_id = ctx["tenant_id"]
    message = payload.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="Type a message first")
    person_id = payload.test_person or playground_people.you_id(ctx["user_id"])
    await _usable_test_person(ctx, person_id)
    if payload.model:
        allowed = {m["id"] for m in await asyncio.to_thread(ai_reply.available_reply_models, tenant_id)}
        if payload.model not in allowed:
            raise HTTPException(status_code=422, detail="That model isn't set up for your business")
    ov = (payload.settings or PlaygroundSettings()).overrides()
    before = await store.find_end_user(tenant_id, person_id)
    if payload.retry and payload.use_memory and before:
        await store.drop_last_turn(tenant_id, str(companion_id), before["id"], memory_card.mask_secrets(message))
    try:
        with playground.use(ov):
            result = await engine.reply(
                str(companion_id), tenant_id, person_id, message,
                tools=payload.tools if payload.use_memory else [], model=payload.model, use_memory=payload.use_memory,
                app_data=(before or {}).get("test_app_data") or None,
                display_name=(before or {}).get("display_name"), profile_name=(before or {}).get("profile_name"),
                reply_format=payload.reply_format, reply_language=payload.reply_language)
    except _EXPECTED as exc:
        raise _http_error(exc)
    companion = await store.get_companion(tenant_id, str(companion_id)) or {}
    model = ov.answered_by or payload.model or engine.character_model(companion)
    entry = catalog.find_model(model)
    person = await store.find_end_user(tenant_id, person_id)
    status = await _memory_line(tenant_id, {**companion, "tenant_id": tenant_id}, person)
    from app.companion import playground_setups
    supplied_out = None
    if ov.supplied_memories is not None:
        supplied_out = playground_setups.match_used_memories(ov.supplied_memories, result.text or "")
    return {**result.model_dump(), "model": ai_reply.REPLY_MODELS.get(model) or (entry.display_name if entry else model),
            "trace": ov.trace,
            "working": ov.working,
            "memory": status, "problem": ov.problem,
            "used": {"memory_hits": ov.memory_hits or 0, "card_lines": ov.card_lines or 0,
                     # the new memory system hands over saved memories, not past chats
                     **({"kind": "memories"} if ov.supplied_memories is not None else {})},
            **({"supplied_memories": supplied_out} if supplied_out is not None else {})}



@router.get("/{companion_id}/install")
async def get_install(companion_id: UUID, ctx: dict = Depends(require_companions_manage)):
    """The Install tab: copy-paste widget and server code for this character, plus key status."""
    tenant_id = ctx["tenant_id"]
    row = await store.get_companion(tenant_id, str(companion_id))
    if not row:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    info = install.install_info(row)
    info["has_active_key"] = await store.count_active_api_keys(tenant_id) > 0
    return info


ExternalUserId = Path(min_length=1, max_length=200)
_PRIVATE = "This character is in privacy mode B: the business can't read what it remembers"


_RB_OFF = "This character uses the new memory system, which isn't available right now. Try again later."


def _release_b_memory(tenant_id: str, companion: dict):
    """The Release B memory of this character, None for a legacy one; 503 when Release B can't serve it."""
    from app.companion import release_b_memory_ops, release_b_runtime
    try:
        return release_b_memory_ops.for_agent(tenant_id, {**companion, "tenant_id": tenant_id})
    except release_b_runtime.ReleaseBUnavailableError:
        raise HTTPException(status_code=503, detail=_RB_OFF) from None


_NO_DIARY = "The diary isn't available for this character's memory system"


def _require_diary(tenant_id: str, companion: dict) -> None:
    """Release B keeps no diary or recap: 409 (503 while it can't be reached), never the legacy rows."""
    if _release_b_memory(tenant_id, companion) is not None:
        raise HTTPException(status_code=409, detail=_NO_DIARY)


async def _readable_character(tenant_id: str, companion_id: UUID) -> dict:
    row = await store.get_companion(tenant_id, str(companion_id))
    if not row:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    if row.get("privacy_mode") == "B":
        raise HTTPException(status_code=403, detail=_PRIVATE)
    return row


@router.get("/{companion_id}/quality")
async def reply_quality(companion_id: UUID, days: int = Query(7, ge=1, le=30),
                        ctx: dict = Depends(require_companions_manage)):
    """How this character's live replies are doing: replies traced, thumbs up/down, and for each of the
    newest 50 thumbs-down what went into that reply (numbers only, no message text).
    Example: Jothidar AI, 7 days -> 240 replies, 31 up, 9 down; 6 of the 9 had "hits": 0."""
    tenant_id = ctx["tenant_id"]
    if not await store.get_companion(tenant_id, str(companion_id)):
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return await store.reply_quality(tenant_id, str(companion_id), days)


@router.get("/{companion_id}/people")
async def list_people(companion_id: UUID, q: str = Query("", max_length=100),
                      limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0, le=100_000),
                      ctx: dict = Depends(require_companions_manage)):
    """People this character talked to, newest first. fact_count is None in privacy mode B
    (the business can't see that character's memory), or with fact_count_unavailable when a Release B
    character's memory can't be reached."""
    tenant_id = ctx["tenant_id"]
    row = await store.get_companion(tenant_id, str(companion_id))
    if not row:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    people, total = await store.list_people(tenant_id, str(companion_id), q, limit, offset)
    private = row.get("privacy_mode") == "B"
    # A Release B character's counts come from its Release B memories, never the legacy fact table.
    rb_counts, rb_down = None, False
    if not private:
        try:
            rb = _release_b_memory(tenant_id, row)
        except HTTPException:     # the people list still shows; the count says it is unavailable
            rb, rb_down = None, True
        if rb is not None:
            rb_counts = await asyncio.to_thread(
                lambda: {p["end_user_id"]: len(_release_b_visible(rb, p["end_user_id"])) for p in people})

    def count(p):
        if private or rb_down:
            return None
        return p["fact_count"] if rb_counts is None else rb_counts[p["end_user_id"]]
    return {
        "people": [
            {"external_user_id": p["external_user_id"], "display_name": p["display_name"],
             "profile_name": p.get("profile_name"),
             "fact_count": count(p), "message_count": p["message_count"],
             "last_seen_at": p["last_seen_at"], "is_test": p.get("is_test", False),
             **({"fact_count_unavailable": True} if rb_down else {})}
            for p in people
        ],
        "total": total,
        "privacy_mode": row.get("privacy_mode", "A"),
    }


async def _test_pair(companion_id: UUID, external_user_id: str, ctx: dict) -> tuple[dict, dict | None]:
    """(character, person or None) for a Playground memory call; the person must be the caller's own."""
    tenant_id = ctx["tenant_id"]
    await _usable_test_person(ctx, external_user_id)
    companion = await store.get_companion(tenant_id, str(companion_id))
    if not companion:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return {**companion, "tenant_id": tenant_id}, await store.find_end_user(tenant_id, external_user_id)


@router.get("/{companion_id}/test-people/{external_user_id}/memory")
async def test_person_memory_status(companion_id: UUID, external_user_id: str = ExternalUserId,
                                    ctx: dict = Depends(require_companions_manage)):
    """The Playground memory line: {level, unread, saves_at}."""
    companion, person = await _test_pair(companion_id, external_user_id, ctx)
    return await _memory_line(ctx["tenant_id"], companion, person)


async def _memory_line(tenant_id: str, companion: dict, person: dict | None) -> dict:
    """What is waiting to be saved, read from whichever memory system this character uses."""
    if (rb := _release_b_memory(tenant_id, companion)) is not None:
        pending = rb.svc.jobs.pending_count(rb.owner(person["id"])) if person else 0
        return {"level": 2, "unread": pending, "saves_at": None, "engine": rb.engine_id}
    return await memory_refresh.status(companion, person and person["id"])


@router.get("/{companion_id}/test-people/{external_user_id}/chat")
async def test_person_chat(companion_id: UUID, external_user_id: str = ExternalUserId,
                           ctx: dict = Depends(require_companions_manage)):
    """The saved Playground chat of this test person with this character (newest 50, oldest first),
    so the screen comes back when the owner returns. Empty before the first message."""
    companion, person = await _test_pair(companion_id, external_user_id, ctx)
    if not person:
        return {"messages": []}
    rows = await store.chat_history(ctx["tenant_id"], companion["id"], person["id"],
                                    after=person.get("chat_read_after"))
    return {"messages": [{"role": r["role"], "text": r["content"], "mood": r.get("mood"),
                          "basis": r.get("basis"),
                          "sources": [{k: x.get(k) for k in ("document", "page_from", "page_to")}
                                      for x in r.get("sources") or []],
                          "at": r["created_at"]} for r in rows if r["role"] in ("user", "assistant")]}


_SAVE_OUTCOME = {"ok": "saved", "busy": "busy", "waiting": "waiting"}


@router.post("/{companion_id}/test-people/{external_user_id}/save-memory")
async def save_test_person_memory(companion_id: UUID, external_user_id: str = ExternalUserId,
                                  ctx: dict = Depends(require_companions_manage)):
    """"Save now": runs the memory step the Nth message would start, at once (one AI call).
    facts = what the character now remembers about this person (None in privacy mode B)."""
    companion, person = await _test_pair(companion_id, external_user_id, ctx)
    if (rb := _release_b_memory(ctx["tenant_id"], companion)) is not None:
        if not person:
            return {"outcome": "nothing_new", "facts": 0}
        status = await rb.save_now(person["id"])
        if status == "blocked":
            raise HTTPException(status_code=503, detail="Memory saving is temporarily blocked. Try again later or contact your administrator.")
        if status in ("failed", "uncertain"):
            raise HTTPException(status_code=502, detail="The memory step couldn't finish. Try again in a few minutes.")
        facts = None if companion.get("privacy_mode") == "B" else len(await rb.list(person["id"]))
        return {"outcome": "saved" if status == "stored" else "nothing_new", "facts": facts}
    if (companion.get("memory_level") or 1) != 2:
        raise HTTPException(status_code=409, detail="This character keeps only recent chat, so there is nothing to save.")
    if not person:
        return {"outcome": "nothing_new", "facts": 0}
    outcome = await memory_refresh.save_now(companion, person["id"])
    if outcome == "failed":
        raise HTTPException(status_code=502, detail="The AI couldn't read the chat just now. Try again in a few minutes.")
    if companion.get("privacy_mode") == "B":
        facts = None
    else:
        facts = len(await store.list_facts(ctx["tenant_id"], person["id"], str(companion_id), include_closed=False))
    return {"outcome": _SAVE_OUTCOME.get(outcome, "nothing_new"), "facts": facts}


class SearchIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    in_: Literal["knowledge", "memories", "all"] = Field(alias="in")
    q: str = Field(min_length=1, max_length=500)
    limit: int = Field(5, ge=1, le=_SEARCH_MAX)
    external_user_id: str | None = Field(None, min_length=1, max_length=200)
    settings: PlaygroundSettings | None = None


def _memory_row(hit: dict) -> dict:
    return {"kind": hit["kind"], "day": str(hit.get("day") or "")[:10] or None,
            "text": memory_search._hit_text(hit), "meaning": round(hit["vector"], 3) or None,
            "words": round(hit["trigram"], 3) or None, "kept": hit["kept"]}


_PEOPLE_SCAN = 200   # an everyone-search reads this many of the character's newest people, no more


def _release_b_visible(rb, person_id: str) -> list[dict]:
    """This person's Release B memories the owner may see. Sync (SQLite and the engine): run in a thread.
    Never one they asked to forget or that already expired via upkeep (consistent with search/replies)."""
    from datetime import datetime, timezone
    from app.companion.release_b_engines.service import _when
    owner = rb.owner(person_id)
    records = rb.svc.engines[rb.engine_id].list_records(owner)
    upkeep = getattr(rb.svc, "upkeep", None)
    if upkeep is not None:
        expired = upkeep.expired_ids(owner, datetime.now(timezone.utc))
        if expired:
            records = [r for r in records if r.record_id not in expired]
    return rb.svc.forgetting.filter_items(
        rb.tenant_id, person_id, [{"id": r.record_id, "text": r.text, "timestamp": _when(r.created_at),
                                   "learned": str(r.created_at or "")} for r in records], source="cache")


def _release_b_word_hits(rb, words: list[str], people: list[dict]) -> list[tuple]:
    """(words matched, learned at, text, person) over what the owner may see of these people. Sync."""
    hits = []
    for p in people:
        for item in _release_b_visible(rb, p["end_user_id"]):
            score = sum(1 for w in words if w in item["text"].lower())
            if score:
                hits.append((score, item["learned"], item["text"], p))
    return hits


async def _release_b_word_search(rb, q: str, limit: int, person: dict | None) -> list[dict]:
    """Word match over Release B memories, most words first, then newest. No meaning search, so no paid
    query embedding. person None = the newest _PEOPLE_SCAN (200) people this character talked to."""
    words = store.search_words(q)
    if not words:
        return []
    if person:
        people = [{**person, "end_user_id": person["id"]}]
    else:
        people, total = await store.list_people(rb.tenant_id, rb.agent_id, "", _PEOPLE_SCAN, 0)
        if total > len(people):
            logger.warning("companion %s: memory search read %d of %d people", rb.agent_id, len(people), total)
    hits = await asyncio.to_thread(_release_b_word_hits, rb, words, people)
    hits.sort(key=lambda hit: hit[:2], reverse=True)
    return [{"kind": "fact", "day": learned[:10] or None, "text": text, "meaning": None, "words": score,
             "kept": True, "status": "active", "external_user_id": p["external_user_id"],
             "display_name": p.get("display_name")} for score, learned, text, p in hits[:limit]]


@router.post("/{companion_id}/search")
async def search(companion_id: UUID, payload: SearchIn, ctx: dict = Depends(require_companions_manage)):
    """The Playground "Search" tab: what a character would find, with the settings panel applied.

    knowledge: every passage the judge looked at (document, pages, meaning score, judge 0-3 or None
    with the judge off, kept). memories: with a person, the meaning + word search live chat uses,
    including pieces below the strictness floor (kept False); without one, word-matched facts
    across everyone (memory_mode "words"). Privacy mode B hides memories. The query is never logged.
    A Release B character is word-matched over its Release B memories only (memory_mode "words"), with or
    without a person; 503 when Release B can't serve it."""
    tenant_id = ctx["tenant_id"]
    q = payload.q.strip()
    if not q:
        raise HTTPException(status_code=422, detail="Type something to search for")
    row = await store.get_companion(tenant_id, str(companion_id))
    if not row:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    rb = None     # resolved before the knowledge search, so a 503 never follows a paid call
    if payload.in_ in ("memories", "all") and row.get("privacy_mode") != "B":
        rb = _release_b_memory(tenant_id, row)
    # results stays None unless the owner changed it, so default settings keep live's 3 / 4 passages.
    ov = (payload.settings or PlaygroundSettings()).overrides()
    out: dict = {"in": payload.in_, "knowledge": [], "memories": [], "rewritten": None, "needs_docs": True,
                 "no_collection": False, "knowledge_error": False, "memory_mode": None, "memories_hidden": None}

    if payload.in_ in ("knowledge", "all"):
        found = None
        collection_id = row.get("knowledge_collection_id")
        if not collection_id:      # this character reads no collection: nothing to find
            out["no_collection"] = True
        else:
            with playground.use(ov):
                try:
                    found = await kb_search.search(tenant_id, collection_id, q, [], companion_id=str(companion_id))
                except Exception as exc:
                    logger.warning("companion %s: knowledge search failed (%s)", companion_id, type(exc).__name__)
                    found = None
            if (found is None or found.failed) and payload.in_ == "knowledge":
                raise HTTPException(status_code=502, detail="Knowledge search isn't available right now. Try again.")
            if found is None or found.failed:      # "all": the memories still show
                out["knowledge_error"] = True
                found = None
        if found is not None:
            out["needs_docs"] = found.needs_docs
            out["rewritten"] = ov.rewritten
            # Normally kb-search recorded every passage it judged; if it recorded none (a shortcut-only
            # result, or a stubbed search) the passages it returned are shown as kept.
            candidates = ov.kb_candidates or [
                {"document": p.document_title, "page_from": p.page_from, "page_to": p.page_to,
                 "heading_path": p.heading_path, "text": p.text, "tier": p.tier, "step": "main",
                 "score": p.score, "meaning": None, "kept": True} for p in found.passages[:payload.limit]]
            out["knowledge"] = sorted(({k: v for k, v in c.items() if k != "id"} for c in candidates),
                                      key=lambda c: (not c["kept"], -(c["score"] or 0), -(c["meaning"] or 0)))

    if payload.in_ in ("memories", "all"):
        if row.get("privacy_mode") == "B":
            if payload.in_ == "memories":
                raise HTTPException(status_code=403, detail=_PRIVATE)
            out["memories_hidden"] = "private"
            return out
        person = None
        if payload.external_user_id:
            person = await store.find_end_user(tenant_id, payload.external_user_id)
            if not person or person.get("forgotten_at"):
                raise HTTPException(status_code=404, detail="No one with that user id has talked to your characters")
        if rb is not None:
            out["memories"] = await _release_b_word_search(rb, q, payload.limit, person)
            out["memory_mode"] = "words"
        elif person:
            with playground.use(ov):
                await memory_search.search(tenant_id, str(companion_id), person["id"], q, with_recent=False)
            # With memory scope "business" the search also reads other characters' pieces (as chat does).
            # What a privacy-mode-B character learned is never shown to the owner.
            private = {str(c["id"]) for c in await store.list_companions(tenant_id) if c.get("privacy_mode") == "B"}
            hits = [h for h in ov.memory_candidates if str(h.get("companion_id")) not in private]
            kept = [_memory_row(h) for h in hits if h["kept"]][:payload.limit]
            out["memories"] = kept + [_memory_row(h) for h in hits if not h["kept"]]
            out["memory_mode"] = "meaning"
        else:
            facts = await store.search_facts(tenant_id, str(companion_id), q, payload.limit)
            out["memories"] = [{**f, "kind": "fact", "day": str(f.get("learned_at") or "")[:10] or None,
                                "meaning": None, "words": None, "kept": True} for f in facts]
            out["memory_mode"] = "words"
    return out


@router.get("/{companion_id}/people/{external_user_id}/memory")
async def list_person_memory(companion_id: UUID, external_user_id: str = ExternalUserId,
                             ctx: dict = Depends(require_companions_manage)):
    """What the character remembers about one person (privacy mode A only)."""
    tenant_id = ctx["tenant_id"]
    row = await _readable_character(tenant_id, companion_id)
    if (rb := _release_b_memory(tenant_id, row)) is not None:
        person = await store.find_end_user(tenant_id, external_user_id)
        items = []
        if person and not person.get("forgotten_at"):
            items = await asyncio.to_thread(_release_b_visible, rb, person["id"])
        return {"facts": [{"id": i["id"], "section": "life", "text": i["text"], "valid_from": i["learned"] or None,
                           "valid_to": None, "status": "active", "learned_by": row.get("name") or ""}
                          for i in items],
                "memory_scope": "character", "engine": rb.engine_id}
    facts = await memory.list_memory(tenant_id, str(companion_id), external_user_id)
    return {"facts": [f.model_dump() for f in facts], "memory_scope": await store.get_memory_scope(tenant_id)}


class FactCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_text: str = Field(min_length=1, max_length=16000)
    text: str = Field(min_length=1, max_length=2000)


async def _visible_native_fact(tenant_id: str, companion_id: UUID, external_id: str, fact_id: UUID):
    row = await _readable_character(tenant_id, companion_id)
    rb = _release_b_memory(tenant_id, row)
    if rb is None or rb.engine_id != "mem0_oss":
        raise HTTPException(status_code=409, detail="This character does not use native memory.")
    person = await store.find_end_user(tenant_id, external_id)
    if person and not person.get("forgotten_at"):
        facts = await asyncio.to_thread(_release_b_visible, rb, person["id"])
        if any(item["id"] == str(fact_id) for item in facts):
            return rb, person["id"]
    raise HTTPException(status_code=404, detail="Fact not found")


@router.get("/{companion_id}/people/{external_user_id}/memory/{fact_id}/history")
async def person_fact_history(
    companion_id: UUID,
    fact_id: UUID,
    external_user_id: str = ExternalUserId,
    include_details: bool = Query(False),
    ctx: dict = Depends(require_companions_manage),
):
    rb, pid = await _visible_native_fact(ctx["tenant_id"], companion_id, external_user_id, fact_id)
    engine = rb.svc.engines[rb.engine_id]
    if include_details:
        try:
            changes = await asyncio.to_thread(engine.fact_history, rb.owner(pid), str(fact_id), include_details=True)
        except TypeError:
            changes = await asyncio.to_thread(engine.fact_history, rb.owner(pid), str(fact_id))
    else:
        changes = await asyncio.to_thread(engine.fact_history, rb.owner(pid), str(fact_id))
    return {"changes": changes}


@router.patch("/{companion_id}/people/{external_user_id}/memory/{fact_id}")
async def correct_person_fact(companion_id: UUID, fact_id: UUID, payload: FactCorrection,
                              external_user_id: str = ExternalUserId, ctx: dict = Depends(require_companions_manage)):
    from app.companion.memory_privacy import scrub_for_memory_writer
    from app.companion.release_b_engines.contract import ProviderCallBlocked
    rb, pid = await _visible_native_fact(ctx["tenant_id"], companion_id, external_user_id, fact_id)
    text = payload.text.strip()
    if not text or scrub_for_memory_writer(text).changed:
        raise HTTPException(status_code=422, detail="Enter a fact without private information.")
    try:
        saved = await asyncio.to_thread(rb.correct, pid, str(fact_id), payload.expected_text, text)
    except (ValueError, ProviderCallBlocked):
        raise HTTPException(status_code=409, detail="Correction unavailable. Refresh memories and check settings.") from None
    except Exception:
        raise HTTPException(status_code=503, detail="Could not confirm the change. Refresh before retrying.") from None
    return {"text": saved}


@router.delete("/{companion_id}/people/{external_user_id}/memory/{fact_id}", status_code=204)
async def delete_person_fact(companion_id: UUID, fact_id: UUID, external_user_id: str = ExternalUserId,
                             ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    row = await _readable_character(tenant_id, companion_id)
    if (rb := _release_b_memory(tenant_id, row)) is not None:
        person = await store.find_end_user(tenant_id, external_user_id)
        if not person or not await rb.forget(person["id"], str(fact_id)):
            raise HTTPException(status_code=404, detail="Fact not found")
        logger.info("companion %s: owner deleted one remembered fact (Release B)", companion_id)
        return
    if not await memory.forget_fact(tenant_id, str(companion_id), external_user_id, str(fact_id)):
        raise HTTPException(status_code=404, detail="Fact not found")
    logger.info("companion %s: owner deleted one remembered fact", companion_id)


@router.get("/{companion_id}/people/{external_user_id}/diary")
async def list_person_diary(companion_id: UUID, external_user_id: str = ExternalUserId,
                            ctx: dict = Depends(require_companions_manage)):
    """The Diary tab (privacy mode A only): "earlier today" plus one line per past day."""
    tenant_id = ctx["tenant_id"]
    _require_diary(tenant_id, await _readable_character(tenant_id, companion_id))
    return await memory.list_diary(tenant_id, str(companion_id), external_user_id)


@router.delete("/{companion_id}/people/{external_user_id}/diary/{day}", status_code=204)
async def delete_person_diary_day(companion_id: UUID, day: date, external_user_id: str = ExternalUserId,
                                  ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    _require_diary(tenant_id, await _readable_character(tenant_id, companion_id))
    if not await memory.forget_diary_day(tenant_id, str(companion_id), external_user_id, day.isoformat()):
        raise HTTPException(status_code=404, detail="Diary line not found")
    logger.info("companion %s: owner deleted one diary line", companion_id)


@router.delete("/{companion_id}/people/{external_user_id}/recap", status_code=204)
async def delete_person_recap(companion_id: UUID, external_user_id: str = ExternalUserId,
                              ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    _require_diary(tenant_id, await _readable_character(tenant_id, companion_id))
    if not await memory.forget_recap(tenant_id, str(companion_id), external_user_id):
        raise HTTPException(status_code=404, detail="Nothing from today to delete")
    logger.info("companion %s: owner deleted the earlier-today note", companion_id)
