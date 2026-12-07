"""Knowledge > Situations: cards of WHEN (the customer's situation) -> DO (what Anril does).
View = brain.view or knowledge.view. Writes = knowledge.manage. Every query is filtered by the
caller's tenant_id from the auth context. Every write saves a version, schedules the WHEN line's
embedding and a consistency check, and clears the Teach prompt cache (the service does that)."""
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_any_permission, require_permission
from app.routes.ai_teach import _line_field
from app.services import ai_teach, consistency, knowledge_versions
from app.services import situations as sit

router = APIRouter()
require_view = require_any_permission("brain.view", "knowledge.view")
require_edit = require_permission("knowledge.manage")

_TEXT_MAX = 20_000        # far above the real limits, so our own "WHEN is N characters" message is the one shown


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, ai_teach.TableMissing):
        return HTTPException(status_code=503, detail=ai_teach.NOT_READY)
    return HTTPException(status_code=getattr(exc, "status", 422), detail=str(exc))


def _write(fn):
    try:
        return fn()
    except (ai_teach.TeachError, ai_teach.TableMissing) as exc:
        raise _fail(exc) from None


def _after_write(background_tasks: BackgroundTasks, tenant_id: str, item: dict | None = None) -> None:
    """The WHEN line is embedded and the knowledge is checked for contradictions, after the reply is sent."""
    if item is not None:
        background_tasks.add_task(sit.embed_item, tenant_id, item["id"], item["prompt"])
    background_tasks.add_task(consistency.run_check_safely, tenant_id)


class CardIn(BaseModel):
    when: str = Field("", max_length=_TEXT_MAX)
    do: str = Field("", max_length=_TEXT_MAX)
    business_line_id: Optional[str] = None   # None = Shared (all businesses)


class CardPatch(BaseModel):
    when: Optional[str] = Field(None, max_length=_TEXT_MAX)
    do: Optional[str] = Field(None, max_length=_TEXT_MAX)
    business_line_id: Optional[str] = None   # sent = move it (null = Shared); not sent = unchanged


class TextIn(BaseModel):
    text: str = Field("", max_length=200_000)


class BulkIn(TextIn):
    business_line_id: Optional[str] = None


def _version_view(v: dict) -> dict:
    when, do = sit.split_version_content(v.get("content"))
    return {"id": v["id"], "item_id": v.get("teach_item_id"), "when": when, "do": do,
            "content": v.get("content"), "reason": v.get("reason"), "created_by": v.get("created_by"),
            "created_at": v.get("created_at")}


@router.get("/")
def list_cards(ctx: dict = Depends(require_view)):
    return _write(lambda: sit.list_cards(get_supabase(), ctx["tenant_id"]))


@router.post("/")
def create_card(body: CardIn, background_tasks: BackgroundTasks, ctx: dict = Depends(require_edit)):
    tenant_id, db = ctx["tenant_id"], get_supabase()
    line = _line_field(body, tenant_id, "ai_teach_items", kind="answer",
                       match_key=ai_teach.match_key(body.when or ""))
    item = _write(lambda: sit.create_card(db, tenant_id, body.when, body.do, user_id=ctx.get("user_id"), line=line))
    _after_write(background_tasks, tenant_id, item)
    return sit.card_view(db, tenant_id, item)


@router.post("/parse")
def parse_cards(body: TextIn, ctx: dict = Depends(require_edit)):
    """Reads pasted WHEN:/DO: blocks and shows what would be saved. Saves nothing."""
    result = sit.parse_paste(body.text)
    return {"cards": result.cards, "problems": result.problems}


@router.post("/bulk")
def bulk_create(body: BulkIn, background_tasks: BackgroundTasks, ctx: dict = Depends(require_edit)):
    """Saves the good blocks of a paste one by one; a block that cannot be saved comes back as a problem."""
    tenant_id, db = ctx["tenant_id"], get_supabase()
    line = _line_field(body, tenant_id)
    result = sit.parse_paste(body.text)
    problems = list(result.problems)
    saved = 0
    for card in result.cards:
        try:
            item = sit.create_card(db, tenant_id, card["when"], card["do"], user_id=ctx.get("user_id"), line=line)
        except ai_teach.TableMissing:
            raise _fail(ai_teach.TableMissing()) from None
        except ai_teach.TeachError as exc:
            problems.append({"block": None, "text": f"WHEN: {card['when']}\nDO: {card['do']}"[:300], "error": str(exc)})
            continue
        saved += 1
        background_tasks.add_task(sit.embed_item, tenant_id, item["id"], item["prompt"])
    if saved:
        background_tasks.add_task(consistency.run_check_safely, tenant_id)
    return {"saved": saved, "problems": problems}


@router.get("/versions")
def list_versions(item_id: Optional[str] = Query(None, max_length=64), ctx: dict = Depends(require_view)):
    """A card's history (or, without item_id, the latest changes to any card), newest first."""
    try:
        rows = knowledge_versions.list_situation_versions(get_supabase(), ctx["tenant_id"], item_id)
    except Exception as exc:
        if ai_teach._is_missing(exc):
            return []
        raise
    return [_version_view(v) for v in rows]


@router.post("/versions/{version_id}/restore")
def restore_version(version_id: str, background_tasks: BackgroundTasks, ctx: dict = Depends(require_edit)):
    tenant_id, db = ctx["tenant_id"], get_supabase()
    item = _write(lambda: sit.restore_card(db, tenant_id, version_id, user_id=ctx.get("user_id")))
    _after_write(background_tasks, tenant_id, item)
    return sit.card_view(db, tenant_id, item)


@router.patch("/{item_id}")
def edit_card(item_id: str, body: CardPatch, background_tasks: BackgroundTasks, ctx: dict = Depends(require_edit)):
    tenant_id, db = ctx["tenant_id"], get_supabase()
    line = _line_field(body, tenant_id, "ai_teach_items", id=item_id)
    item = _write(lambda: sit.edit_card(db, tenant_id, item_id, body.when, body.do,
                                        user_id=ctx.get("user_id"), line=line))
    _after_write(background_tasks, tenant_id, item)
    return sit.card_view(db, tenant_id, item)


@router.delete("/{item_id}")
def delete_card(item_id: str, background_tasks: BackgroundTasks, ctx: dict = Depends(require_edit)):
    tenant_id = ctx["tenant_id"]
    _write(lambda: sit.remove_card(get_supabase(), tenant_id, item_id, user_id=ctx.get("user_id")))
    _after_write(background_tasks, tenant_id)
    return {"deleted": True}
