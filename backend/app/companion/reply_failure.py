"""Why a companion reply failed, as a short code for the business's server, and the owner's alert when
replies keep failing.

Real case (23-24 Dec 2026): Google refused every Gemini call for one business for 25 hours. Each /chat came
back 200 with tag "failed", the business's developer could not tell why, and nothing alerted anyone.

    the AI call fails ──> record(exc) ──> the reply carries reason "ai_credits_used_up" (server door only)
    3 failed replies in a row for one character ──> the owner's bell (+ their WhatsApp) and the operator bell
    a reply that works ──> that character's count starts again from 0

The count lives in this process: a restart starts it at 0, so the alert then comes 3 failures later.
Tool continuations count only when the server has resolved the character. A cancelled
pilot turn neither increments nor clears a streak.
"""
import logging
import threading
from contextvars import ContextVar

import httpx

logger = logging.getLogger(__name__)

REASONS = ("ai_credits_used_up", "ai_billing_problem", "ai_key_refused", "ai_rate_limited",
           "ai_model_unavailable", "ai_provider_error", "ai_empty_reply")
ALERT_TYPE = "agent_replies_failing"
ALERT_AFTER = 3

# What the owner reads in the alert, after "<character> could not answer its last 3 customers".
WHY = {
    "ai_credits_used_up": "AI credits are exhausted. Ask the Anril admin to check provider billing (for Gemini, ai.studio/projects).",
    "ai_billing_problem": "Ask the Anril admin to check billing for this AI provider.",
    "ai_key_refused": "The AI provider refused the key. Ask the Anril admin to check it.",
    "ai_rate_limited": "The AI provider is limiting requests. Ask the Anril admin to check the quota.",
    "ai_model_unavailable": "The selected AI model is unavailable. Ask the Anril admin to check access.",
    "ai_provider_error": "The AI service had an error on its side, or could not be reached.",
    "ai_empty_reply": "The AI came back with an empty answer.",
}

_reason: ContextVar[str | None] = ContextVar("companion_reply_failure", default=None)
_streaks: dict[tuple[str, str], int] = {}
_lock = threading.Lock()


def classify(exc: BaseException) -> str:
    """One code per thing the business can act on. Same reading as ai_reply.describe_llm_error."""
    from .gateway.adapters import ProviderHttpError, RateLimitedError
    from .gateway.interface import UncertainBillingError

    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        try:
            body = exc.response.text.lower()
        except Exception:
            body = ""
    else:
        # A held reservation can wrap one typed provider error. Ignore arbitrary
        # exception messages and leave the billing decision with the gateway.
        cause = exc.__cause__ if isinstance(exc, UncertainBillingError) else exc
        if not isinstance(cause, (RateLimitedError, ProviderHttpError)):
            return "ai_provider_error"
        code = cause.http_status
        body = ""
    if code == 402 or "prepayment" in body or "credits are depleted" in body:
        return "ai_credits_used_up"
    if "billing" in body:
        return "ai_billing_problem"
    if code == 429:
        return "ai_rate_limited"
    if code in (401, 403) or "api key not valid" in body:
        return "ai_key_refused"
    if code == 404:
        return "ai_model_unavailable"
    return "ai_provider_error"


def record(exc: BaseException) -> str:
    """The reply's AI call failed: keep its code for this reply, and log what the provider answered."""
    reason = classify(exc)
    status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
    logger.warning("companion reply: AI provider answered %s -> %s", status, reason)
    if _reason.get() is None:
        _reason.set(reason)
    return reason


def take() -> str:
    """The code for a reply that failed, and forget it: an empty answer when no call raised."""
    reason = _reason.get() or "ai_empty_reply"
    _reason.set(None)
    return reason


def reset_streaks() -> None:
    with _lock:
        _streaks.clear()


def observe(tenant_id: str, companion_id: str, reason: str | None, *, db=None) -> bool:
    """One finished reply of this character: None = it worked. Tells the owner when this is the
    ALERT_AFTER-th failure in a row, and only then. Returns whether it told. Never raises."""
    key = (tenant_id, companion_id)
    with _lock:
        if reason is None:
            _streaks.pop(key, None)
            return False
        _streaks[key] = count = _streaks.get(key, 0) + 1
    if count != ALERT_AFTER:
        return False
    try:
        _alert(db, tenant_id, companion_id, reason)
        return True
    except Exception as exc:
        logger.warning("companion reply: failure alert not sent for %s (%s)", companion_id, type(exc).__name__)
        return False


def _alert(db, tenant_id: str, companion_id: str, reason: str) -> None:
    from app.companion import store
    from app.services.notify import _owner_user_id, notify_user
    from app.services.sms_setup import alert as operator_alert

    db = db or store.get_supabase()
    rows = (db.table("companions").select("name").eq("tenant_id", tenant_id).eq("id", companion_id)
            .limit(1).execute()).data or []
    name = (rows[0].get("name") if rows else None) or "Your AI agent"
    message = (f"{name} could not answer its last {ALERT_AFTER} customers, so they got the sorry line. "
               f"{WHY.get(reason, WHY['ai_provider_error'])}")
    owner = _owner_user_id(db, tenant_id)
    if owner:
        notify_user(tenant_id, owner, ALERT_TYPE, f"{name} can't answer customers", message,
                    db=db, push_url="/dashboard/agents", ignore_quiet=True)
    operator_alert(db, tenant_id, ALERT_TYPE, f"{message} [reason:{reason}]", dedup_key=companion_id)
    logger.warning("companion %s: %d failed replies in a row (%s), owner told: %s",
                   companion_id, ALERT_AFTER, reason, bool(owner))
