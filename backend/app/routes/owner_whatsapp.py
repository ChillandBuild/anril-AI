"""Settings › Anril in WhatsApp: a person connects, checks and disconnects their own phone (app/owner_wa).
Called with a normal dashboard login, by the owner or anyone whose role has "Use Anril in WhatsApp". A phone can
only be connected by the person who is signed in here, and it writes to the business's own primary number."""
import logging
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field

from app.db.supabase import get_supabase
from app.dependencies.tenant import get_tenant_and_role, require_permission
from app.owner_wa import cards, inbound, links, send, templates
from app.services.audit_log import record_audit_event

logger = logging.getLogger(__name__)
router = APIRouter()

RECENT = 10


_allowed = require_permission(links.PERMISSION)
NO_NUMBER = "Connect your business's WhatsApp number first, in Numbers. Your team writes to that number."


def _on(ctx: dict = Depends(_allowed)) -> dict:
    db = get_supabase()
    if not links.switched_on(db, ctx["tenant_id"]):
        raise HTTPException(status_code=404, detail="Anril in WhatsApp is not switched on for your business.")
    if not links.primary_number(db, ctx["tenant_id"]):
        raise HTTPException(status_code=409, detail=NO_NUMBER)
    return ctx


def _number(db, tenant_id: str) -> str | None:
    """The business's own primary number, digits only: where the team writes."""
    number = links.primary_number(db, tenant_id)
    return number["number"] or None if number else None


def _phone(link: dict | None) -> dict | None:
    return {"id": link["id"], "ends": link["wa_id"][-4:], "since": link.get("confirmed_at"),
            "last_used": link.get("last_inbound_at")} if link else None


@router.get("/status")
def status(ctx: dict = Depends(_allowed)):
    db = get_supabase()
    if not links.switched_on(db, ctx["tenant_id"]):
        return {"on": False}
    mine = links.mine(db, ctx["tenant_id"], ctx["user_id"])
    recent = []
    if mine["active"]:
        recent = (db.table(cards.CARDS).select("id, status, result, created_at").eq("tenant_id", ctx["tenant_id"])
                  .eq("user_id", ctx["user_id"]).in_("status", ["done", "undone", "failed"])
                  .order("created_at", desc=True).limit(RECENT).execute().data or [])
    return {"on": True, "mode": links.mode(db, ctx["tenant_id"]), "number": _number(db, ctx["tenant_id"]),
            "connected": _phone(mine["active"]), "waiting": _phone(mine["pending"]), "recent": recent}


@router.post("/start")
def start(ctx: dict = Depends(_on)):
    db = get_supabase()
    number = _number(db, ctx["tenant_id"])
    if not number:
        raise HTTPException(status_code=409, detail=NO_NUMBER)
    text = f"Connect Anril {links.new_code(db, ctx['tenant_id'], ctx['user_id'])}"
    return {"text": text, "number": number, "link": f"https://wa.me/{number}?text={quote(text)}", "minutes": links.CODE_MINUTES}


class ConfirmBody(BaseModel):
    id: str = Field(min_length=36, max_length=36)


@router.post("/confirm")
async def confirm(body: ConfirmBody, background_tasks: BackgroundTasks, ctx: dict = Depends(_on)):
    db = get_supabase()
    link = links.confirm(db, ctx["tenant_id"], ctx["user_id"], body.id)
    if not link:
        raise HTTPException(status_code=409, detail="That phone isn't waiting any more. Please start again.")
    record_audit_event(db, tenant_id=ctx["tenant_id"], actor_user_id=ctx["user_id"], actor_role=ctx["role"],
                       action="owner_wa.connected", target_type="owner_whatsapp", target_id=link["id"],
                       metadata={"ends": link["wa_id"][-4:]})
    await send.say(db, link["wa_id"], inbound.welcome(inbound.business_name(db, ctx["tenant_id"]), links.mode(db, ctx["tenant_id"])),
                   tenant_id=ctx["tenant_id"], link_id=link["id"])
    # The "Show me" alerts go from this business's own account, so they are sent for approval there (once).
    background_tasks.add_task(templates.submit_for, db, ctx["tenant_id"])
    return {"connected": _phone(link)}


@router.post("/disconnect")
def disconnect(ctx: dict = Depends(get_tenant_and_role)):
    """Works even after the feature or the permission was taken away: anyone can always cut off their own phone."""
    db = get_supabase()
    count = links.revoke_mine(db, ctx["tenant_id"], ctx["user_id"])
    if count:
        record_audit_event(db, tenant_id=ctx["tenant_id"], actor_user_id=ctx["user_id"], actor_role=ctx["role"],
                           action="owner_wa.disconnected", target_type="owner_whatsapp")
    return {"disconnected": count}


@router.post("/reject")
def reject(ctx: dict = Depends(get_tenant_and_role)):
    """"No, not mine": only the waiting phone goes. One that is already connected stays."""
    links.reject(get_supabase(), ctx["tenant_id"], ctx["user_id"])
    return {"rejected": True}
