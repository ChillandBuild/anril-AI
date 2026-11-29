"""P119 "Only I can see cost price and profit" (Settings > Target & profit).

One switch per business, kept in app_settings under SETTING_KEY as {"owner_only": bool}. It is OFF
for every business until the owner saves it ON, and while it is off nothing anywhere changes.

When it is ON, everyone but the owner loses what the business PAID: cost prices, stock value at
cost, supplier bills and dues, expenses, profit, and stock count loss / gain. The pages that hold
them (Purchases, Stock in, Expenses) keep working for staff, and so do their writes (a staff member
can still type a supplier bill or receive stock); only the amounts are taken out of the answers.

How an amount is taken out (one rule everywhere): the key is LEFT OUT (never set to 0 or null), and
the answer says "costs_hidden": true (Reports say "profit_hidden": true, their existing flag).
A file that is nothing but amounts (an Excel, a CSV register, a PDF, a bill photo) answers
403 "Only the owner can see this." (require_cost_view).

The switch is read on every request (costs_locked), never kept on the per-user cached ctx from
get_tenant_and_role: turning it on hides costs on the very next request.
"""
from __future__ import annotations

import json
import logging

from fastapi import Depends, HTTPException, status

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_permission
from app.services.automation_store import read_setting, write_setting

logger = logging.getLogger(__name__)

SETTING_KEY = "cost_privacy"
LOCKED_DETAIL = "Only the owner can see this."
HIDDEN_FLAG = "costs_hidden"


def parse_owner_only(raw) -> bool:
    """The stored text -> the switch. Not JSON, not an object, or not exactly true: off."""
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return False
    return isinstance(value, dict) and value.get("owner_only") is True


def owner_only_on(db, tenant_id: str) -> bool:
    """True only when the owner saved the switch ON. Never saved, unreadable or not exactly true: off."""
    if not tenant_id:
        return False
    return read_setting(db, tenant_id, SETTING_KEY).get("owner_only") is True


def costs_locked(ctx: dict, db=None) -> bool:
    """True when this person must not see cost prices or profit: the switch is ON and they are not
    the owner. Asked fresh on every call; `ctx` is the cached object and is never written to."""
    if ctx.get("role") == "owner":
        return False
    try:
        return owner_only_on(db or get_supabase(), ctx.get("tenant_id"))
    except Exception as e:  # no database client at all: the switch reads as off, like an unreadable row
        logger.warning("cost privacy: could not read the switch for %s: %s", ctx.get("tenant_id"), e)
        return False


def set_owner_only(db, tenant_id: str, on: bool) -> dict:
    return write_setting(db, tenant_id, SETTING_KEY, {"owner_only": bool(on)})


def require_cost_view(permission: str):
    """require_permission(permission), and 403 "Only the owner can see this." while the switch locks
    this person out of costs. For files that are nothing but amounts."""
    base = require_permission(permission)

    def _dependency(ctx: dict = Depends(base)) -> dict:
        if costs_locked(ctx):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=LOCKED_DETAIL)
        return ctx
    return _dependency


def _is_amount(key) -> bool:
    return isinstance(key, str) and (key == "paise" or key.endswith("_paise"))


def strip_amounts(obj):
    """A copy of obj with every rupee amount (keys named paise or ending _paise) left out, at any depth."""
    if isinstance(obj, dict):
        return {k: strip_amounts(v) for k, v in obj.items() if not _is_amount(k)}
    if isinstance(obj, list):
        return [strip_amounts(v) for v in obj]
    return obj


def redact(body: dict, drop: tuple = ()) -> dict:
    """The answer for a locked person: no amounts, the keys in `drop` left out, and costs_hidden: true."""
    out = strip_amounts({k: v for k, v in body.items() if k not in drop})
    out[HIDDEN_FLAG] = True
    return out


def redact_for(ctx: dict, body, drop: tuple = ()):
    """body unchanged unless costs_locked(ctx); then redact(body). A non-dict body is returned as is."""
    if isinstance(body, dict) and costs_locked(ctx):
        return redact(body, drop)
    return body
