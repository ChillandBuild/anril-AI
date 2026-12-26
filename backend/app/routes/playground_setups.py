"""Playground model experimentation: one setup, or A against B, without changing the live character.

Every refusal is {"detail": {"code", "message"}} in plain words. The login and business come from the signed-in
context only, never from the request body.
"""

from __future__ import annotations

import logging
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.companion import engine, playground_setups as setups, store
from app.companion.reply_format import ReplyFormat
from app.routes.release_b_config import (
    MemoryCategoriesIn,
    MemoryDecayIn,
    MemoryExtractionIn,
    RetrievalConfigIn,
    require_companions_manage,
)

logger = logging.getLogger(__name__)
router = APIRouter()
BASE = "/{companion_id}/playground-setups"


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(default="", max_length=64)
    writer_model_id: str = Field(default="", max_length=200)
    reply_model_id: str = Field(default="", max_length=200)
    reply_fallback_chain: list[str] = Field(default_factory=list, max_length=5)
    memory_extraction: MemoryExtractionIn | None = None
    memory_categories: MemoryCategoriesIn | None = None
    retrieval_config: RetrievalConfigIn | None = None
    memory_decay: MemoryDecayIn | None = None


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(default="", max_length=2000)
    max_results: int = Field(default=8, ge=1, le=50)
    min_relevance: float = Field(default=0.0, ge=0.0, le=1.0)
    hybrid_enabled: bool = False
    hybrid_semantic_weight: float = Field(default=0.7, ge=0.0, le=1.0)
    rerank_enabled: bool = False
    cross_language_enabled: bool = False
    latest_valid_only: bool = False
    decay_enabled: bool = False
    categories: list[str] = Field(default_factory=list, max_length=20)


class CreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["single", "compare"]
    setups: dict[Literal["s", "a", "b"], Choice]


class ChangeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    setup: Choice


class ChatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=8000)
    turn: int = Field(ge=0)
    reply_format: ReplyFormat | None = None
    reply_language: str | None = Field(default=None, max_length=8)


def _refuse(exc: setups.SetupError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


async def _character(ctx: dict, companion_id: UUID) -> dict:
    row = await store.get_companion(ctx["tenant_id"], str(companion_id))
    if not row or row.get("status") == "archived" or row.get("archived_at"):
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Character not found."})
    return row


async def _run(make):
    try:
        return await make()
    except setups.SetupError as exc:
        raise _refuse(exc) from None
    except engine.CompanionError as exc:
        logger.warning("test setup: refused (%s)", type(exc).__name__)
        raise HTTPException(status_code=409, detail={
            "code": "not_applicable", "message": "This character can't be tested right now."}) from None


@router.get(BASE)
async def get_state(companion_id: UUID, ctx: dict = Depends(require_companions_manage)):
    companion = await _character(ctx, companion_id)
    return await _run(lambda: setups.state(ctx, companion))


@router.post(BASE)
async def create(companion_id: UUID, body: CreateBody, ctx: dict = Depends(require_companions_manage)):
    companion = await _character(ctx, companion_id)

    async def make():
        choices = {side: choice.model_dump() for side, choice in body.setups.items()}
        session = await setups.create(ctx, str(companion["id"]), body.mode, choices)
        return {"session": await setups.session_view(ctx, str(companion["id"]), session),
                "estimate": await setups.estimate(ctx, companion, session)}
    return await _run(make)


@router.delete(BASE + "/{session}")
async def erase(companion_id: UUID, session: str, ctx: dict = Depends(require_companions_manage)):
    companion = await _character(ctx, companion_id)

    async def make():
        await setups.erase(ctx, str(companion["id"]), session)
        return {"erased": True}
    return await _run(make)


@router.patch(BASE + "/{session}")
async def change(companion_id: UUID, session: str, body: ChangeBody,
                 ctx: dict = Depends(require_companions_manage)):
    companion = await _character(ctx, companion_id)

    async def make():
        choice, cid = body.setup.model_dump(), str(companion["id"])
        before = await setups.session_view(ctx, cid, session)
        new_session, memories = await setups.change(ctx, cid, session, choice)
        writer_changed = (memories == "kept"
                          and before["sides"][0]["setup"]["writer_model_id"] != choice["writer_model_id"])
        return {"session": await setups.session_view(ctx, cid, new_session), "memories": memories,
                "estimate": await setups.estimate(ctx, companion, new_session, writer_changed=writer_changed)}
    return await _run(make)


@router.post(BASE + "/{session}/reset")
async def reset(companion_id: UUID, session: str, ctx: dict = Depends(require_companions_manage)):
    companion = await _character(ctx, companion_id)

    async def make():
        new_session = await setups.reset(ctx, str(companion["id"]), session)
        return {"session": await setups.session_view(ctx, str(companion["id"]), new_session)}
    return await _run(make)


@router.post(BASE + "/{session}/new-chat")
async def new_chat(companion_id: UUID, session: str, ctx: dict = Depends(require_companions_manage)):
    companion = await _character(ctx, companion_id)

    async def make():
        await setups.new_chat(ctx, str(companion["id"]), session)
        return {"session": await setups.session_view(ctx, str(companion["id"]), session)}
    return await _run(make)


@router.post(BASE + "/{session}/estimate")
async def estimate(companion_id: UUID, session: str, ctx: dict = Depends(require_companions_manage)):
    companion = await _character(ctx, companion_id)
    return await _run(lambda: setups.estimate(ctx, companion, session))


@router.post(BASE + "/{session}/sides/{side}/chat")
async def chat(companion_id: UUID, session: str, side: str, body: ChatBody,
               ctx: dict = Depends(require_companions_manage)):
    companion = await _character(ctx, companion_id)
    return await _run(lambda: setups.chat(ctx, companion, session, side, body.message, body.turn,
                                          reply_format=body.reply_format, reply_language=body.reply_language))


@router.post(BASE + "/{session}/sides/{side}/search-memories")
async def search_memories(
    companion_id: UUID,
    session: str,
    side: Literal["s", "a", "b"],
    body: SearchBody,
    ctx: dict = Depends(require_companions_manage),
):
    companion = await _character(ctx, companion_id)
    return await _run(
        lambda: setups.search_setup_memories(
            ctx,
            str(companion["id"]),
            session,
            side,
            query=body.query,
            max_results=body.max_results,
            min_relevance=body.min_relevance,
            hybrid_enabled=body.hybrid_enabled,
            hybrid_semantic_weight=body.hybrid_semantic_weight,
            rerank_enabled=body.rerank_enabled,
            cross_language_enabled=body.cross_language_enabled,
            latest_valid_only=body.latest_valid_only,
            decay_enabled=body.decay_enabled,
            categories=body.categories or None,
        )
    )


@router.get(BASE + "/{session}/sides/{side}/activity")
async def activity(companion_id: UUID, session: str, side: str, ctx: dict = Depends(require_companions_manage)):
    companion = await _character(ctx, companion_id)
    return await _run(lambda: setups.activity(ctx, str(companion["id"]), session, side))
