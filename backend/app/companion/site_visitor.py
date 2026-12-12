"""The AI assistant on Anril's own public website (the chat bubble on www.anrilaitech.com).

A client's widget needs a user id signed by the client's server. Our site's visitors have no login, so we
sign a random id for each one here: the stored key hash IS the signing key (keys.py), so no secret key has
to be copied to the website's host. The pass opens one agent only, the one in SITE_ASSISTANT_COMPANION_ID
(empty = the bubble is off), and lasts a day.

Anyone can ask for a pass, and every reply is a paid AI call, so visitors have their own caps on top of the
widget's per-minute limits, and only their message reaches the agent: no tools, app data or reply format of
their own. The caps are in-process, like the widget's: a restart starts the counts again. A reply that fails
still counts, because the AI call may already have been paid for.
"""
import os
import time
import uuid

from app.companion import keys, store
from app.routes.auto_messages import _SlidingWindow

# Reserved: a pass with this prefix is refused for every agent but ours, so it must never be a client's own id.
VISITOR_PREFIX = "anril-site-visitor:"
PASS_SECONDS = 24 * 3600
PASSES_PER_IP_HOUR = 30        # mobile networks put many people behind one address
REPLIES_PER_VISITOR_HOUR = 30
REPLIES_PER_IP_DAY = 120       # so one person with many passes can't use up everyone's day
REPLIES_PER_DAY = 500          # everyone together
MAX_MESSAGE_CHARS = 1000
WHATSAPP = "https://wa.me/919047370380"   # the number on the site (frontend/components/site/content.ts PHONE)

mint_limiter = _SlidingWindow(PASSES_PER_IP_HOUR, 3600)
visitor_limiter = _SlidingWindow(REPLIES_PER_VISITOR_HOUR, 3600)
ip_limiter = _SlidingWindow(REPLIES_PER_IP_DAY, 24 * 3600)
day_limiter = _SlidingWindow(REPLIES_PER_DAY, 24 * 3600)


def agent_id() -> str | None:
    """The agent behind the website's bubble, or None when it is off (unset, or not an id)."""
    try:
        return str(uuid.UUID((os.environ.get("SITE_ASSISTANT_COMPANION_ID") or "").strip()))
    except ValueError:
        return None


def new_visitor_id() -> str:
    return VISITOR_PREFIX + uuid.uuid4().hex


def is_visitor(user_id: str) -> bool:
    return user_id.startswith(VISITOR_PREFIX)


def may_open(user_id: str, companion_id: str) -> bool:
    """A client's own users: always (their signature decides). A site visitor: our one agent only."""
    return not is_visitor(user_id) or companion_id == agent_id()


def message_only(body):
    """The chat request with everything but the visitor's message and pass dropped."""
    return body.model_copy(update={"profile_id": None, "profile_name": None, "display_name": None, "tools": [],
                                   "app_data": None, "reply_format": None, "reply_language": None})


def cap_reached(user_id: str, ip: str) -> tuple[str, int] | None:
    """Counts one reply. Over a cap: what to tell the visitor, and when to retry (seconds). The narrow caps go
    first, so one person over theirs uses up nothing of the day everyone shares."""
    if not visitor_limiter.allow(user_id):
        return f"You have asked a lot in the last hour. Try again later, or message us on WhatsApp: {WHATSAPP}", 3600
    if not ip_limiter.allow(ip) or not day_limiter.allow("site"):
        return f"The assistant can't answer more today. Please message us on WhatsApp: {WHATSAPP}", 24 * 3600
    return None


async def new_pass() -> dict | None:
    """What the widget needs to open the chat as a new visitor; None when the assistant is off or not live."""
    companion_id = agent_id()
    tenant_id = await store.companion_tenant(companion_id) if companion_id else None
    companion = await store.get_companion(tenant_id, companion_id) if tenant_id else None
    if not companion or companion.get("status") != "live" or companion.get("archived_at"):
        return None
    hashes = await store.active_key_hashes(tenant_id)
    if not hashes:
        return None
    user_id, exp = new_visitor_id(), int(time.time()) + PASS_SECONDS
    return {"companion_id": companion_id, "user_id": user_id, "exp": exp,
            "signature": keys.sign_user(hashes[0][1], user_id, exp)}
