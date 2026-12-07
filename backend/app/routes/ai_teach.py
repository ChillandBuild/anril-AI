"""Anril Setup > Teach & offers: answers to doubts, the words a shop uses, and the offers on now.
View = owner, brain.view or knowledge.view (knowledge.manage implies it). Edit = owner or knowledge.manage."""
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_any_permission, require_permission
from app.services import ai_teach
from app.services.business_lines import active_line_id_or_400

logger = logging.getLogger(__name__)
router = APIRouter()
require_view = require_any_permission("brain.view", "knowledge.view")
require_edit = require_permission("knowledge.manage")


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, ai_teach.TableMissing):
        return HTTPException(status_code=503, detail=ai_teach.NOT_READY)
    return HTTPException(status_code=getattr(exc, "status", 422), detail=str(exc))


ANSWERS_MOVED = "Answers moved to Knowledge › Situations."


def _answers_moved() -> HTTPException:
    return HTTPException(status_code=410, detail=ANSWERS_MOVED)


def _is_answer(item_id: str, tenant_id: str) -> bool:
    """True when this id is one of the business's Situations cards (kind answer)."""
    try:
        rows = (get_supabase().table("ai_teach_items").select("kind").eq("id", item_id)
                .eq("tenant_id", tenant_id).limit(1).execute().data or [])
    except Exception:       # a malformed id or a missing table: let the normal path answer
        return False
    return bool(rows) and rows[0].get("kind") == "answer"


def _write(fn):
    try:
        return fn()
    except (ai_teach.TeachError, ai_teach.TableMissing) as exc:
        raise _fail(exc) from None


class ItemIn(BaseModel):
    kind: str = "answer"
    prompt: str = ""
    reply: str = ""
    source: Optional[str] = None     # the Brain "Couldn't answer" form sends 'couldnt_answer'; anything else = manual
    business_line_id: Optional[str] = None   # None = Shared (all businesses)


class ItemPatch(BaseModel):
    prompt: Optional[str] = None
    reply: Optional[str] = None
    business_line_id: Optional[str] = None   # sent = move it (null = Shared); not sent = unchanged


class OfferIn(BaseModel):
    title: str = ""
    details: Optional[str] = None
    starts_on: Optional[str] = None
    ends_on: Optional[str] = None
    business_line_id: Optional[str] = None   # None = Shared (all businesses)


class OfferPatch(BaseModel):
    title: Optional[str] = None
    details: Optional[str] = None
    starts_on: Optional[str] = None
    ends_on: Optional[str] = None
    business_line_id: Optional[str] = None   # sent = move it (null = Shared); not sent = unchanged


def _line_field(body: BaseModel, tenant_id: str, table: str | None = None, **match) -> Optional[dict]:
    """{"business_line_id": validated id or None} when the caller sent the label, else None, so a
    save that never mentions it does not touch the column (migration 369 may not be applied yet).
    table + match point at the row being saved: its archived label is kept on an unchanged save."""
    if "business_line_id" not in body.model_fields_set:
        return None
    db = get_supabase()

    def stored() -> Optional[str]:
        q = db.table(table).select("business_line_id").eq("tenant_id", tenant_id)
        for col, val in match.items():
            q = q.eq(col, val)
        rows = q.limit(1).execute().data or []
        return rows[0].get("business_line_id") if rows else None

    return {"business_line_id": active_line_id_or_400(db, tenant_id, body.business_line_id,
                                                      stored=stored if table else None)}


@router.get("/items")
def list_items(kind: Optional[str] = None, ctx: dict = Depends(require_view)):
    if kind not in (None, *ai_teach.KINDS):
        raise HTTPException(status_code=422, detail="Kind must be answer, word or liked.")
    return ai_teach.list_items(get_supabase(), ctx["tenant_id"], kind)


@router.post("/items")
def add_item(body: ItemIn, ctx: dict = Depends(require_edit)):
    if body.kind == "answer":
        raise _answers_moved()
    line = _line_field(body, ctx["tenant_id"], "ai_teach_items", kind=body.kind,
                       match_key=ai_teach.match_key(body.prompt or ""))
    return _write(lambda: ai_teach.save_item(
        get_supabase(), ctx["tenant_id"], body.kind, body.prompt, body.reply,
        source="couldnt_answer" if body.source == "couldnt_answer" else "manual", user_id=ctx.get("user_id"),
        line=line))


@router.patch("/items/{item_id}")
def edit_item(item_id: str, body: ItemPatch, ctx: dict = Depends(require_edit)):
    if _is_answer(item_id, ctx["tenant_id"]):
        raise _answers_moved()
    line = _line_field(body, ctx["tenant_id"], "ai_teach_items", id=item_id)
    return _write(lambda: ai_teach.update_item(get_supabase(), ctx["tenant_id"], item_id, body.prompt, body.reply,
                                               line=line))


@router.delete("/items/{item_id}")
def remove_item(item_id: str, ctx: dict = Depends(require_edit)):
    if _is_answer(item_id, ctx["tenant_id"]):
        raise _answers_moved()
    _write(lambda: ai_teach.delete_item(get_supabase(), ctx["tenant_id"], item_id))
    return {"deleted": True}


@router.get("/offers")
def list_offers(ctx: dict = Depends(require_view)):
    return ai_teach.list_offers(get_supabase(), ctx["tenant_id"])


@router.post("/offers")
def add_offer(body: OfferIn, ctx: dict = Depends(require_edit)):
    line = _line_field(body, ctx["tenant_id"])
    return _write(lambda: ai_teach.create_offer(
        get_supabase(), ctx["tenant_id"], body.title, body.details, body.starts_on, body.ends_on,
        user_id=ctx.get("user_id"), line=line))


@router.patch("/offers/{offer_id}")
def edit_offer(offer_id: str, body: OfferPatch, ctx: dict = Depends(require_edit)):
    changes = body.model_dump(exclude_unset=True)
    line = _line_field(body, ctx["tenant_id"], "ai_offers", id=offer_id)
    if line is not None:
        changes["business_line_id"] = line["business_line_id"]
    return _write(lambda: ai_teach.update_offer(get_supabase(), ctx["tenant_id"], offer_id, changes))


@router.post("/offers/{offer_id}/end")
def end_offer(offer_id: str, ctx: dict = Depends(require_edit)):
    return _write(lambda: ai_teach.end_offer(get_supabase(), ctx["tenant_id"], offer_id))


@router.delete("/offers/{offer_id}")
def remove_offer(offer_id: str, ctx: dict = Depends(require_edit)):
    _write(lambda: ai_teach.delete_offer(get_supabase(), ctx["tenant_id"], offer_id))
    return {"deleted": True}


class MediaRuleIn(BaseModel):
    rule: str = ""


@router.get("/media-rule")
def get_media_rule(ctx: dict = Depends(require_view)):
    """What the AI does when a customer sends a photo or a voice note. Empty = no rule set."""
    return {"rule": ai_teach.read_media_rule(get_supabase(), ctx["tenant_id"]), "max_chars": ai_teach.MAX_MEDIA_RULE}


@router.put("/media-rule")
def put_media_rule(body: MediaRuleIn, ctx: dict = Depends(require_edit)):
    return {"rule": _write(lambda: ai_teach.save_media_rule(get_supabase(), ctx["tenant_id"], body.rule)),
            "max_chars": ai_teach.MAX_MEDIA_RULE}


# ---------------------------------------------------------------- replies you like (👍 on an AI reply in Chats)

class LikeIn(BaseModel):
    message_id: str


@router.post("/liked")
def like_reply(body: LikeIn, ctx: dict = Depends(require_edit)):
    """Saves an Anril AI reply (and the customer's message before it) as a reply you like."""
    caller = (ctx.get("caller_id") or "") if ctx.get("role") == "caller" else None
    return _write(lambda: ai_teach.like_message(get_supabase(), ctx["tenant_id"], body.message_id, ctx.get("user_id"),
                                                caller_id=caller))


@router.delete("/liked/{message_id}")
def unlike_reply(message_id: str, ctx: dict = Depends(require_edit)):
    _write(lambda: ai_teach.unlike_message(get_supabase(), ctx["tenant_id"], message_id))
    return {"deleted": True}


@router.get("/liked/marks")
def liked_marks(message_ids: str = Query("", max_length=9000), ctx: dict = Depends(require_edit)):
    """Which AI replies on screen are already liked: {liked: [message_id, ...]}."""
    ids = [m.strip() for m in message_ids.split(",") if m.strip()]
    return {"liked": ai_teach.liked_message_ids(get_supabase(), ctx["tenant_id"], ids)}
