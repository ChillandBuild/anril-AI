# backend/app/services/payment_razorpay.py
import hashlib
import hmac
import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config_dynamic import get_setting
from app.services import razorpay_oauth

logger = logging.getLogger(__name__)

_RAZORPAY_BASE = "https://api.razorpay.com/v1"

# A link with no expire_by never dies on Razorpay's side -- only the 48h
# intake_sessions staleness sweep (intake.py:_STALE_SESSION_HOURS) ever touched
# the session, and it left the link itself payable forever. 24h matches
# WhatsApp's own free-form messaging window (Hard Invariant 3): a link that
# outlives the window is one the lead can no longer be nudged about with plain
# text anyway, so there's no reason to keep it alive past that point. The 48h
# session sweep stays as the backstop for a missed/unsubscribed expiry webhook.
_LINK_EXPIRE_SECONDS = 24 * 60 * 60


class RazorpayNotSetUp(RuntimeError):
    """The shop has no Razorpay keys (and no Connect with Razorpay)."""


class RazorpayKeysRejected(RuntimeError):
    """Razorpay answered 401: the shop's saved keys or connection no longer work."""


def _get_key_id(tenant_id: str | None = None) -> str:
    v = get_setting("razorpay_key_id", tenant_id=tenant_id)
    if not v:
        raise RazorpayNotSetUp("razorpay_key_id not configured in app settings")
    return v


def _get_key_secret(tenant_id: str | None = None) -> str:
    v = get_setting("razorpay_key_secret", tenant_id=tenant_id)
    if not v:
        raise RazorpayNotSetUp("razorpay_key_secret not configured in app settings")
    return v


def online_ready(tenant_id: str) -> bool:
    """Can this business take online payments: connected through Connect with Razorpay, or both keys pasted.
    Reads settings only (no Razorpay call), so checkout can ask it on every page."""
    from app.services.razorpay_oauth import KEY_ACCOUNT
    if get_setting(KEY_ACCOUNT, tenant_id=tenant_id):
        return True
    return bool(get_setting("razorpay_key_id", tenant_id=tenant_id) and get_setting("razorpay_key_secret", tenant_id=tenant_id))


async def _auth_kwargs(tenant_id: str | None, *, force_refresh: bool = False) -> dict[str, Any]:
    """httpx auth for this tenant: the OAuth Bearer token when connected through Connect with
    Razorpay (it wins over pasted keys), otherwise Basic auth with the pasted key id/secret."""
    token = await razorpay_oauth.get_access_token(tenant_id, force_refresh=force_refresh)
    if token:
        return {"headers": {"Authorization": f"Bearer {token}"}}
    return {"auth": (_get_key_id(tenant_id), _get_key_secret(tenant_id))}


async def _post(tenant_id: str | None, path: str, *, json: dict | None = None,
                headers: dict[str, str] | None = None) -> httpx.Response:
    """POST to the Razorpay API as this tenant. A 401 on an OAuth token (revoked early, or
    expired between our check and the call) gets one forced refresh and one retry; a 401 on
    pasted keys is final. The retry is safe: Razorpay created nothing on a 401."""
    auth = await _auth_kwargs(tenant_id)
    for attempt in range(2):
        async with httpx.AsyncClient(auth=auth.get("auth"), timeout=15.0) as client:
            resp = await client.post(
                f"{_RAZORPAY_BASE}{path}", json=json, headers={**(headers or {}), **auth.get("headers", {})},
            )
        if resp.status_code != 401 or "auth" in auth or attempt:
            return resp
        auth = await _auth_kwargs(tenant_id, force_refresh=True)
    return resp


async def fetch_refund_status(payment_id: str, refund_id: str, tenant_id: str) -> str | None:
    """Razorpay's status for one refund ("pending", "processed" or "failed"), or None when it
    couldn't be read. A GET changes nothing, so a 401 on an OAuth token gets one refresh-and-retry."""
    auth = await _auth_kwargs(tenant_id)
    for attempt in range(2):
        async with httpx.AsyncClient(auth=auth.get("auth"), timeout=15.0) as client:
            resp = await client.get(f"{_RAZORPAY_BASE}/payments/{payment_id}/refunds/{refund_id}",
                                    headers=auth.get("headers", {}))
        if resp.status_code != 401 or "auth" in auth or attempt:
            break
        auth = await _auth_kwargs(tenant_id, force_refresh=True)
    if not resp.is_success:
        logger.warning(f"Razorpay refund {refund_id} status not read: {resp.status_code}")
        return None
    return resp.json().get("status")


async def _get_json(tenant_id: str, path: str) -> dict | None:
    """GET one Razorpay record as this tenant, or None when it couldn't be read. Never raises.
    A GET changes nothing, so a 401 on an OAuth token gets one refresh-and-retry."""
    if not tenant_id:
        # Never blank: a missing tenant would resolve to the default tenant's keys.
        return None
    try:
        auth = await _auth_kwargs(tenant_id)
        for attempt in range(2):
            async with httpx.AsyncClient(auth=auth.get("auth"), timeout=15.0) as client:
                resp = await client.get(f"{_RAZORPAY_BASE}{path}", headers=auth.get("headers", {}))
            if resp.status_code != 401 or "auth" in auth or attempt:
                break
            auth = await _auth_kwargs(tenant_id, force_refresh=True)
    except Exception as e:
        logger.warning(f"Razorpay GET {path.split('?')[0].split('/')[1]} failed: {type(e).__name__}: {e}")
        return None
    if not resp.is_success:
        logger.warning(f"Razorpay GET {path.split('?')[0].split('/')[1]} refused: {resp.status_code}")
        return None
    return resp.json()


async def fetch_payment_link(plink_id: str, tenant_id: str) -> dict | None:
    return await _get_json(tenant_id, f"/payment_links/{plink_id}")


async def fetch_payment(payment_id: str, tenant_id: str) -> dict | None:
    return await _get_json(tenant_id, f"/payments/{payment_id}")


async def fetch_order(order_id: str, tenant_id: str) -> dict | None:
    return await _get_json(tenant_id, f"/orders/{order_id}")


async def list_orders(tenant_id: str, *, receipt: str | None = None, since: int | None = None) -> list[dict] | None:
    """This tenant's orders with this receipt, or made since this Unix time (newest first, at most
    500), or None when Razorpay couldn't be read."""
    from urllib.parse import urlencode
    out: list[dict] = []
    for skip in range(0, 500, 100):
        query = {"count": 100, "skip": skip, **({"receipt": receipt} if receipt else {}),
                 **({"from": since} if since else {})}
        data = await _get_json(tenant_id, f"/orders?{urlencode(query)}")
        if data is None:
            return None
        items = data.get("items") or []
        out += items
        if len(items) < 100:
            break
    return out


async def fetch_order_payments(order_id: str, tenant_id: str) -> list[dict] | None:
    data = await _get_json(tenant_id, f"/orders/{order_id}/payments")
    return None if data is None else data.get("items") or []


async def create_order(tenant_id: str, amount_paise: int, receipt: str, notes: dict[str, str]) -> dict:
    """A Razorpay order for Anril's own pay page to open Checkout on (services/pay_page.py).
    notes.deal_id is what the order.paid webhook and the page's confirm step check."""
    if not tenant_id:
        raise RazorpayNotSetUp("No business for this order")
    resp = await _post(tenant_id, "/orders", json={
        "amount": int(amount_paise), "currency": "INR", "receipt": receipt[:40], "notes": notes,
    })
    if not resp.is_success:
        error = RazorpayKeysRejected if resp.status_code == 401 else RuntimeError
        raise error(f"Razorpay order creation failed: {resp.status_code} {resp.text}")
    return resp.json()


async def capture_payment(payment_id: str, amount_paise: int, tenant_id: str) -> bool:
    """Capture a payment the customer has authorized (an account without auto-capture).
    True when Razorpay confirms it is captured. Never raises."""
    if not tenant_id:
        return False
    try:
        resp = await _post(tenant_id, f"/payments/{payment_id}/capture",
                           json={"amount": int(amount_paise), "currency": "INR"})
    except Exception as e:
        logger.warning(f"Razorpay capture of {payment_id} failed: {type(e).__name__}: {e}")
        return False
    if not resp.is_success:
        logger.warning(f"Razorpay capture of {payment_id} refused: {resp.status_code}")
        return False
    return resp.json().get("status") == "captured"


def checkout_key(tenant_id: str) -> str | None:
    """The key Razorpay Checkout opens with in the customer's browser: the OAuth public token
    when connected through Connect with Razorpay (it stands in for key_id), else the pasted
    key id. Both are meant to be public; the secrets never leave the server."""
    if get_setting(razorpay_oauth.KEY_ACCOUNT, tenant_id=tenant_id):
        return get_setting(razorpay_oauth.KEY_PUBLIC, tenant_id=tenant_id) or None
    return get_setting("razorpay_key_id", tenant_id=tenant_id) or None


def _get_webhook_secret(tenant_id: str | None = None) -> str:
    v = get_setting("razorpay_webhook_secret", tenant_id=tenant_id)
    if not v:
        raise RuntimeError("razorpay_webhook_secret not configured in app settings")
    return v


async def create_payment_link(
    idempotency_key: str,
    notes: dict[str, str],
    amount_paise: int,
    customer_name: str,
    customer_phone: str,
    description: str,
    tenant_id: str | None = None,
    callback_url: str | None = None,
) -> dict[str, Any]:
    """
    Create a Razorpay Payment Link and return the short URL.

    callback_url: where Razorpay sends the browser after paying (the WhatsApp shop's
    order page). Display only: the payment_link.paid webhook stays the one thing that
    marks the order paid, so a faked redirect changes nothing.

    `notes` and `idempotency_key` are caller-supplied rather than a fixed
    booking_id/booking_ref shape -- the webhook resolves what got paid purely
    from `notes` (see razorpay_webhook in routes/intake.py), so a second kind
    of payment (a quote, not an intake booking) needs its own notes key
    (`deal_id`, not `booking_id`) to avoid the webhook conflating the two.
    idempotency_key must stay unique per payable thing, e.g.
    f"booking:{session_id}:payment_link" or f"deal:{deal_id}:payment_link".

    Returns dict with keys:
      - payment_link_url: str
      - razorpay_payment_link_id: str
      - payment_link_expires_at: str (ISO-8601 UTC; when Razorpay stops accepting payment)
    """
    expire_by = int(time.time()) + _LINK_EXPIRE_SECONDS

    payload = {
        "amount": amount_paise,
        "currency": "INR",
        "description": description,
        "customer": {
            "name": customer_name,
            "contact": customer_phone,
        },
        "notify": {"sms": False, "email": False},
        "reminder_enable": False,
        "notes": notes,
        # No callback_url by default: a link sent in WhatsApp has no page to return to,
        # and the receipt is sent from the payment_link.paid webhook handler. The shop
        # passes one so the customer lands back on their order page.
        "expire_by": expire_by,
    }
    if callback_url:
        payload["callback_url"] = callback_url
        payload["callback_method"] = "get"

    resp = await _post(
        tenant_id, "/payment_links", json=payload,
        headers={"X-Razorpay-Idempotency-Key": idempotency_key},
    )

    if not resp.is_success:
        error = RazorpayKeysRejected if resp.status_code == 401 else RuntimeError
        raise error(
            f"Razorpay payment link creation failed: {resp.status_code} {resp.text}"
        )

    data = resp.json()
    return {
        "payment_link_url": data["short_url"],
        "razorpay_payment_link_id": data["id"],
        # Razorpay replays the ORIGINAL response for a reused idempotency key, so trust the
        # expiry it reports over the one we just computed.
        "payment_link_expires_at": datetime.fromtimestamp(
            data.get("expire_by") or expire_by, tz=timezone.utc
        ).isoformat(),
    }


async def cancel_payment_link(plink_id: str, tenant_id: str) -> bool:
    """Best-effort cancel of a Razorpay Payment Link so a replaced link can't be paid.

    Never raises: True only when Razorpay confirmed the cancel. Razorpay refuses to cancel a
    link that is already paid (or expired/cancelled); that comes back False too, and the
    paid webhook is what decides the outcome -- callers must treat False as "carry on",
    never as a reason to undo the replacement link."""
    if not plink_id:
        return False
    if not tenant_id:
        # Required, and never blank: a missing tenant would resolve to the default tenant's keys.
        logger.warning(f"Razorpay cancel of {plink_id} skipped: no tenant_id")
        return False
    try:
        resp = await _post(tenant_id, f"/payment_links/{plink_id}/cancel")
    except Exception as e:
        logger.warning(f"Razorpay cancel of {plink_id} failed: {type(e).__name__}: {e}")
        return False
    if not resp.is_success:
        logger.warning(f"Razorpay cancel of {plink_id} refused: {resp.status_code} (likely already paid or closed)")
        return False
    return True


class RefundError(RuntimeError):
    """Razorpay said no (or couldn't be reached); the message is safe to show staff."""


async def create_refund(payment_id: str, amount_paise: int, tenant_id: str, *, idempotency_key: str,
                        notes: dict | None = None) -> dict:
    """Refund part or all of one captured Razorpay payment. Returns {"id", "status"} where
    status is Razorpay's ("processed" or "pending"). The idempotency key makes a retried click
    return the same refund instead of a second one."""
    if not tenant_id:
        raise RefundError("No business for this refund")
    try:
        resp = await _post(
            tenant_id, f"/payments/{payment_id}/refund",
            json={"amount": int(amount_paise), "speed": "normal", "notes": notes or {}},
            headers={"X-Refund-Idempotency": idempotency_key[:40]},
        )
    except Exception as e:
        logger.warning(f"Razorpay refund of {payment_id} failed: {type(e).__name__}: {e}")
        raise RefundError("Couldn't reach Razorpay. Try again in a minute.")
    if not resp.is_success:
        try:
            reason = (resp.json().get("error") or {}).get("description") or ""
        except ValueError:
            reason = ""
        logger.warning(f"Razorpay refund of {payment_id} refused: {resp.status_code} {reason}")
        raise RefundError(f"Razorpay refused the refund{f': {reason}' if reason else ''}")
    data = resp.json()
    return {"id": data.get("id"), "status": data.get("status") or "pending"}


def verify_webhook_signature(raw_body: bytes, received_signature: str, tenant_id: str | None = None) -> bool:
    """Verify Razorpay webhook payload using HMAC-SHA256.

    tenant_id must be the tenant that owns this payment, not omitted -- every
    tenant configures its own razorpay_webhook_secret, and omitting tenant_id
    checks against the bootstrapping default tenant's secret instead, which
    silently rejects every real tenant's webhook."""
    try:
        secret = _get_webhook_secret(tenant_id)
        expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, received_signature)
    except Exception as e:
        logger.error(f"Signature verification error: {e}")
        return False
