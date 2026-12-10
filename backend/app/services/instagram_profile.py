"""The name an Instagram customer shows under in Chats (P2-28, Prem 5 Dec 2026).

Meta gives the customer's @username once they have messaged the business (User Profile API,
same page token the DMs use). Until it comes back, or when Meta refuses (missing permission,
the person blocked the page), the lead is "Instagram customer ·0858": the last 4 digits of
their Instagram id, so two unnamed customers still look different.
"""
import logging
import re

import httpx

from app.config_dynamic import get_setting
from app.db.supabase import get_supabase
from app.services.meta_graph import GRAPH_BASE as GRAPH_URL

logger = logging.getLogger(__name__)

# Old leads were named "Instagram User 178414"; new ones "Instagram customer ·0858".
_PLACEHOLDER_RE = re.compile(r"^Instagram (User \w+|customer ·\w+)$")


def fallback_name(ig_user_id: str) -> str:
    return f"Instagram customer ·{ig_user_id[-4:]}"


def is_placeholder(name: str | None) -> bool:
    return not name or bool(_PLACEHOLDER_RE.match(name.strip()))


def needs_lookup(name: str | None) -> bool:
    """Nameless, or still the old "Instagram User 178414": look once. A lead already named
    "Instagram customer ·0858" was looked up and Meta said no, so no lookup per message."""
    return not name or name.strip().startswith("Instagram User ")


async def fetch_username(ig_user_id: str, tenant_id: str) -> str | None:
    """"@username" from Meta, or None when there is no token or Meta does not give it."""
    token = get_setting("instagram_access_token", tenant_id=tenant_id)
    if not token:
        return None
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{GRAPH_URL}/{ig_user_id}",
                                    params={"fields": "username", "access_token": token})
        if resp.status_code != 200:
            logger.info("Instagram profile lookup refused for tenant %s: %s %s",
                        tenant_id, resp.status_code, resp.text[:200])
            return None
        username = (resp.json().get("username") or "").strip().lstrip("@")
        return f"@{username}" if username else None
    except Exception as e:
        logger.info("Instagram profile lookup failed for tenant %s: %s", tenant_id, e)
        return None


async def fill_name(lead_id: str, ig_user_id: str, tenant_id: str) -> None:
    """Name the lead by their @username, or the fallback; never over a name the team typed."""
    name = await fetch_username(ig_user_id, tenant_id) or fallback_name(ig_user_id)
    db = get_supabase()
    row = (db.table("leads").select("name").eq("id", lead_id).eq("tenant_id", tenant_id)
           .limit(1).execute()).data
    current = row[0].get("name") if row else None
    if not row or not is_placeholder(current) or current == name:
        return
    query = db.table("leads").update({"name": name}).eq("id", lead_id).eq("tenant_id", tenant_id)
    # Only if nobody typed a name while Meta was answering.
    query = query.eq("name", current) if current else query.is_("name", "null")
    query.execute()
