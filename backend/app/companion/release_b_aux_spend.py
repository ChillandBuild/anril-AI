"""Release B: every auxiliary call of a turn is booked in the spending ledger (Option C, approved 23 Dec).

The knowledge search's rewrite, judge and query embedding, the chip seed and the chips' meaning-check
embedding keep their own routes (the tenant's own Gemini key, as before: provider routing is frozen). What
changes for a Release B agent: before each call, its worst case is reserved in the same ledger as the reply
and the memory writer; after it, the tokens Google reported are booked at the price in force.

Example, a turn "What is your refund policy?": the rewrite on gemini-3.5-flash-lite reserves
(1,200 input bytes + 300 output tokens) at $0.30/$2.50 per 1M, Google reports 410 in / 96 out, and
$0.000363 is booked; the query embedding reserves at the embedding price and books Google's token count.

Fail closed, as the gateway does for replies:
  * no verified price, no budget, a halt or a held charge -> the call is refused before it is sent, the turn
    remembers it (refused()) and the engine refuses the reply rather than answer without its knowledge;
  * the call raised after it was sent (provider timeout, 5xx, network) -> the charge is held for an admin,
    except a plain 429, which Google does not bill and is released;
  * our own code cancelled it (a search timeout, a rewrite nobody waits for) -> the whole reservation is
    booked: it may have been billed, and a normal turn must not leave a held charge;
  * the call returned but reported no token counts -> held, never booked as zero.
Outside a Release B turn (every legacy agent, WhatsApp, the Operator Console) nothing here runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Awaitable, Callable, TypeVar

import httpx

from app.services import token_meter

from . import config_catalog as catalog

logger = logging.getLogger(__name__)
T = TypeVar("T")

OPERATION_KIND = "auxiliary"
_ROUTE = "direct_google"          # the tenant's own key on Google's API, the legacy route
_FUNDING = "customer_byok"


class AuxSpendRefused(RuntimeError):
    """The ledger refused an auxiliary call before it was sent (code says why)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class _Turn:
    ledger: Any
    tenant_id: str
    agent_id: str
    request_id: str
    refused: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)         # calls that failed after sending: charge held
    booked: list[str] = field(default_factory=list)       # reservation ids, settled or held


_TURN: contextvars.ContextVar[_Turn | None] = contextvars.ContextVar("release_b_aux_turn", default=None)


@contextlib.contextmanager
def turn(ledger: Any, tenant_id: str, agent_id: str):
    """Book every auxiliary call made inside (and in tasks started inside) in `ledger`."""
    t = _Turn(ledger, tenant_id, agent_id, f"aux-{uuid.uuid4().hex[:16]}")
    token = _TURN.set(t)
    try:
        yield t
    finally:
        _TURN.reset(token)


def refused() -> tuple[str, ...]:
    """Why this turn's auxiliary calls could not be paid for: refused before sending, or held after."""
    t = _TURN.get()
    return tuple(t.refused) + tuple(f"held:{h}" for h in t.held) if t is not None else ()


def _active(tenant_id: str | None) -> _Turn | None:
    t = _TURN.get()
    return t if t is not None and tenant_id == t.tenant_id else None


def _reserve(t: _Turn, *, role: str, model_id: str, estimated_pico: int) -> str:
    from .gateway.ledger import LedgerError
    try:
        res = t.ledger.reserve(idempotency_key=f"{t.request_id}:{uuid.uuid4().hex}", tenant_id=t.tenant_id,
                               agent_id=t.agent_id, request_id=t.request_id, role=role, provider="google",
                               route_id=_ROUTE, model_id=model_id, funding_source=_FUNDING,
                               estimated_pico=int(estimated_pico), operation_kind=OPERATION_KIND)
    except LedgerError as exc:
        t.refused.append(type(exc).__name__)
        raise AuxSpendRefused(type(exc).__name__) from exc
    t.booked.append(res.reservation_id)
    return res.reservation_id


def _bound(t: _Turn, *, model_id: str, role: str, input_text: str, max_output_tokens: int) -> int:
    from .release_b_engines.contract import ProviderCallBlocked
    from .release_b_engines.provider_calls import reservation_bound_pico
    try:
        return reservation_bound_pico(model_id, role=role, input_text=input_text, max_output_tokens=max_output_tokens)
    except ProviderCallBlocked as exc:
        t.refused.append(f"{exc.code}:{model_id}")
        raise AuxSpendRefused(exc.code) from exc


def _actual_pico(role: str, model_id: str, usage: list[tuple]) -> int | None:
    """Cost of what the provider reported, or None when any count is missing or no price is known."""
    if not usage:
        return None
    total = Decimal(0)
    for kind, _model, a, b in usage:
        if type(a) is not int or type(b) is not int or a < 0 or b < 0:
            return None
        if role == "embedding":
            rate = catalog.embedding_usd_per_1m()
            if rate is None:
                return None
            total += rate * a
        else:
            entry = catalog.find_model(model_id)
            price = catalog.price_at(entry) if entry is not None else None
            if price is None:
                return None
            total += Decimal(str(price[0])) * a + Decimal(str(price[1])) * b
    from .gateway.ledger import usd_to_pico_ceil
    return usd_to_pico_ceil(total / Decimal(1_000_000))


async def _booked(t: _Turn, rid: str, role: str, model_id: str, estimated_pico: int,
                  call: Callable[[], Awaitable[T]]) -> T:
    tap: list[tuple] = []
    token = token_meter.USAGE_TAP.set(tap)
    try:
        out = await call()
    except asyncio.CancelledError:
        # Our own code stopped it (a search timeout, a rewrite nobody waits for): it may have been billed, so
        # the whole reservation is booked. Never less than the truth, and no held charge for a normal turn.
        t.ledger.settle(rid, actual_pico=int(estimated_pico), http_status=200, embedded_error=False)
        raise
    except BaseException as exc:          # the provider answered an error, timed out, or the network failed
        status = (exc.response.status_code if isinstance(exc, httpx.HTTPStatusError)
                  else getattr(exc, "status_code", None))
        if status == 429:                 # rate limited: Google does not bill it
            t.ledger.release_unbilled_429(rid, http_status=429, has_charge=False, embedded_error=False)
        else:
            code = f"aux_http_{status}" if isinstance(status, int) else (
                "aux_" + (re.sub(r"[^a-z0-9_]", "", type(exc).__name__.lower())[:40] or "error"))
            t.ledger.mark_unresolved(rid, error_code=code, http_status=status if isinstance(status, int) else None)
            t.held.append(code)
        raise
    finally:
        token_meter.USAGE_TAP.reset(token)
    actual = _actual_pico(role, model_id, tap)
    if actual is None:
        t.ledger.mark_unresolved(rid, error_code="aux_missing_usage", http_status=200)
        t.held.append("aux_missing_usage")
        logger.warning("release_b: %s auxiliary call on %s reported no usage; charge held", t.tenant_id, model_id)
    else:
        t.ledger.settle(rid, actual_pico=actual, http_status=200, embedded_error=False)
    return out


async def llm(tenant_id: str | None, native_model: str, messages: list[dict], max_tokens: int,
              call: Callable[[], Awaitable[T]]) -> T:
    """One legacy Gemini chat call (one attempt; a fallback retry comes through here again)."""
    t = _active(tenant_id)
    if t is None:
        return await call()
    model_id = native_model if "/" in native_model else f"google/{native_model}"
    est = _bound(t, model_id=model_id, role="reply", max_output_tokens=int(max_tokens),
                 input_text=json.dumps(messages, ensure_ascii=False))
    rid = _reserve(t, role="reply", model_id=model_id, estimated_pico=est)
    return await _booked(t, rid, "reply", model_id, est, call)


async def embedding(tenant_id: str | None, model_id: str, texts: list[str], attempts: int,
                    call: Callable[[], Awaitable[T]]) -> T:
    """One legacy embedding request (with up to `attempts` HTTP tries, all covered by the reservation)."""
    t = _active(tenant_id)
    if t is None:
        return await call()
    if model_id != catalog.FIXED_EMBEDDING_MODEL:
        t.refused.append(f"pricing_unavailable:{model_id}")
        raise AuxSpendRefused("pricing_unavailable")
    one = _bound(t, model_id=model_id, role="embedding", input_text="\n".join(texts), max_output_tokens=0)
    est = one * max(1, int(attempts))
    rid = _reserve(t, role="embedding", model_id=model_id, estimated_pico=est)
    return await _booked(t, rid, "embedding", model_id, est, call)
