"""Settings › Anril in WhatsApp: the owner connects, checks and disconnects their own phone (app/owner_wa).
Called with a normal dashboard login. A phone can only be connected by the person who is signed in here."""
import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_owner
from app.owner_wa import cards, inbound, links, send
from app.services.audit_log import record_audit_event

logger = logging.getLogger(__name__)
router = APIRouter()

RECENT = 10


def _on(ctx: dict = Depends(require_owner)) -> dict:
    if not links.feature_on(get_supabase(), ctx["tenant_id"]):
        raise HTTPException(status_code=404, detail="Anril in WhatsApp is not switched on for your business.")
    return ctx


def _number(db) -> str | None:
    """The number owners write to, digits only."""
    rows = (db.table("phone_numbers").select("*").eq("meta_phone_number_id", links.assistant_number_id())
            .limit(1).execute().data or [])
    return links.digits(rows[0].get("number")) or None if rows else None


def _phone(link: dict | None) -> dict | None:
    return {"id": link["id"], "ends": link["wa_id"][-4:], "since": link.get("confirmed_at"),
            "last_used": link.get("last_inbound_at")} if link else None


@router.get("/status")
def status(ctx: dict = Depends(require_owner)):
    db = get_supabase()
    if not links.feature_on(db, ctx["tenant_id"]):
        return {"on": False}
    mine = links.mine(db, ctx["tenant_id"], ctx["user_id"])
    recent = []
    if mine["active"]:
        recent = (db.table(cards.CARDS).select("id, status, result, created_at").eq("tenant_id", ctx["tenant_id"])
                  .eq("user_id", ctx["user_id"]).in_("status", ["done", "undone", "failed"])
                  .order("created_at", desc=True).limit(RECENT).execute().data or [])
    return {"on": True, "mode": links.mode(db, ctx["tenant_id"]), "number": _number(db), "connected": _phone(mine["active"]), "waiting": _phone(mine["pending"]),
            "recent": recent}


@router.post("/start")
def start(ctx: dict = Depends(_on)):
    db = get_supabase()
    number = _number(db)
    if not number:
        logger.error("owner_wa: OWNER_ASSISTANT_PHONE_NUMBER_ID is not a number connected in Anril")
        raise HTTPException(status_code=503, detail="Anril's WhatsApp number isn't ready yet. Please contact support.")
    text = f"Connect Anril {links.new_code(db, ctx['tenant_id'], ctx['user_id'])}"
    return {"text": text, "number": number, "link": f"https://wa.me/{number}?text={quote(text)}", "minutes": links.CODE_MINUTES}


class ConfirmBody(BaseModel):
    id: str = Field(min_length=36, max_length=36)


@router.post("/confirm")
async def confirm(body: ConfirmBody, ctx: dict = Depends(_on)):
    db = get_supabase()
    link = links.confirm(db, ctx["tenant_id"], ctx["user_id"], body.id)
    if not link:
        raise HTTPException(status_code=409, detail="That phone isn't waiting any more. Please start again.")
    record_audit_event(db, tenant_id=ctx["tenant_id"], actor_user_id=ctx["user_id"], actor_role=ctx["role"],
                       action="owner_wa.connected", target_type="owner_whatsapp", target_id=link["id"],
                       metadata={"ends": link["wa_id"][-4:]})
    await send.say(db, link["wa_id"], inbound.welcome(inbound.business_name(db, ctx["tenant_id"]), links.mode(db, ctx["tenant_id"])), link_id=link["id"])
    return {"connected": _phone(link)}


@router.post("/disconnect")
def disconnect(ctx: dict = Depends(require_owner)):
    """Works even after the feature was switched off: an owner can always cut off a phone."""
    db = get_supabase()
    count = links.revoke_mine(db, ctx["tenant_id"], ctx["user_id"])
    if count:
        record_audit_event(db, tenant_id=ctx["tenant_id"], actor_user_id=ctx["user_id"], actor_role=ctx["role"],
                           action="owner_wa.disconnected", target_type="owner_whatsapp")
    return {"disconnected": count}


@router.post("/reject")
def reject(ctx: dict = Depends(require_owner)):
    """"No, not mine": only the waiting phone goes. One that is already connected stays."""
    links.reject(get_supabase(), ctx["tenant_id"], ctx["user_id"])
    return {"rejected": True}
