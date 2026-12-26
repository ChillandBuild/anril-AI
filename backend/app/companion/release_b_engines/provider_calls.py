"""Every paid memory call (writer, embedding) of a real engine goes through here, then the gateway.

The gateway reserves money in the spending ledger before sending and settles it from the provider's own
usage, so a Mem0 internal call can never skip the budget. Reservations are worst-case bounds
from the model's price and token limits, not flat guesses: when a price is unknown, the call is refused.
"""

from __future__ import annotations

import json
import math
from decimal import Decimal

from .. import config_catalog as catalog
from ..agent_config import AgentConfigStore
from ..gateway.budget_sync import ensure_budget
from ..gateway.interface import (DuplicateDispatchError, GatewayError, GatewayRequest, HardStopError,
                                 UncertainBillingError, UnifiedGateway)
from ..gateway.ledger import BudgetNotConfiguredError, LedgerError, usd_to_pico_ceil
from .contract import EmbedKind, Owner, ProviderCallBlocked, ProviderCallUncertain, WriterReply

EMBED_PRICE_ENV = catalog.EMBED_PRICE_ENV
_TASK = {"document": "RETRIEVAL_DOCUMENT", "query": "RETRIEVAL_QUERY"}


def _input_token_bound(text: str) -> int:
    """No tokenizer counts more tokens than UTF-8 bytes, so this bound is safe for Tamil too."""
    return max(1, len(text.encode("utf-8")))


def _messages_bytes(messages: list[dict]) -> str:
    # Include role names, tool calls and arguments even when content is empty.
    return json.dumps(messages, ensure_ascii=False) + " " * (8 * len(messages))


def reservation_bound_pico(model_id: str, *, role: str, input_text: str, max_output_tokens: int) -> int:
    """Worst-case cost of one call, in picodollars. Raises ProviderCallBlocked when price is unknown."""
    tokens_in = _input_token_bound(input_text)
    if role == "embedding":
        per_1m = catalog.embedding_usd_per_1m()      # the same price the settlement books at
        if per_1m is None:
            raise ProviderCallBlocked("pricing_unavailable", "Missing or insufficient embedding price")
        # No cap at the model's input limit: that limit is not verified for this route, so every byte counts.
        return usd_to_pico_ceil(per_1m * tokens_in / Decimal(1_000_000))
    try:
        entry = catalog.get_model(model_id)
    except Exception as exc:
        raise ProviderCallBlocked("unknown_model", f"{model_id!r} is not in the catalogue") from exc
    if not entry.ref_price_verified:
        raise ProviderCallBlocked("pricing_unavailable", f"No verified price for {model_id!r}")
    bound = catalog.price_bound(entry)          # the higher of today's and any announced price
    if bound is None or not all(rate and math.isfinite(rate) and rate > 0 for rate in bound):
        raise ProviderCallBlocked("pricing_unavailable", f"No price for {model_id!r}")
    if max_output_tokens <= 0:
        raise ProviderCallBlocked("no_output_bound", "A paid call needs a maximum output size")
    usd = (Decimal(str(bound[0])) * tokens_in + Decimal(str(bound[1])) * max_output_tokens) / Decimal(1_000_000)
    return usd_to_pico_ceil(usd)


def _usage_int(usage: dict, *keys: str) -> int | None:
    for key in keys:
        value = usage.get(key)
        if type(value) is int:
            return value
    return None


class GatewayProviderCalls:
    """ProviderCalls for one owner, backed by the real UnifiedGateway and spending ledger."""

    def __init__(self, gateway: UnifiedGateway, config_store: AgentConfigStore, owner: Owner, *,
                 engine: str, ledger=None, worker_id: str | None = None, on_call=None) -> None:
        self.gateway, self.config_store, self.owner, self.ledger = gateway, config_store, owner, ledger
        self.engine, self.worker_id, self.on_call = engine, worker_id, on_call
        self.calls: list[dict] = []   # metadata only, for Memory Lab: role, model, cost, outcome

    def _settings(self):
        policy = self.config_store.get_policy_internal(self.owner.tenant_id)
        agent = self.config_store.get_agent_config_internal(self.owner.tenant_id, self.owner.agent_id)
        if policy is None or agent is None:
            raise ProviderCallBlocked("configuration_required", "No saved policy or agent settings")
        if agent.engine != self.engine:
            raise ProviderCallBlocked("engine_mismatch", "The agent's engine changed; this job is stale")
        if self.ledger is not None:
            ensure_budget(self.ledger, policy)   # the limit the admin saved is the limit that applies
        return policy, agent

    def _dispatch(self, req: GatewayRequest):
        policy, agent = self._settings()   # read fresh per call: a limit saved a second ago applies now
        record = {"role": req.role, "model": req.model_id, "key": req.idempotency_key,
                  "estimated_pico": req.estimated_pico}
        try:
            response = self.gateway.dispatch(req, policy=policy, agent=agent)
        except (HardStopError, BudgetNotConfiguredError) as exc:
            record["outcome"] = "blocked"
            self._note(record)
            raise ProviderCallBlocked(getattr(exc, "reason_code", None) or "budget_not_configured", str(exc)) from exc
        except DuplicateDispatchError as exc:
            # The same key was already reserved: it may have been paid. Never send it again.
            record["outcome"] = "uncertain"
            self._note(record)
            raise ProviderCallUncertain("duplicate_dispatch", str(exc)) from exc
        except UncertainBillingError as exc:
            record["outcome"] = "uncertain"
            self._note(record)
            raise ProviderCallUncertain(getattr(exc, "error_code", None) or "uncertain_billing", str(exc)) from exc
        except (GatewayError, LedgerError) as exc:
            record["outcome"] = "blocked"
            self._note(record)
            raise ProviderCallBlocked(type(exc).__name__, str(exc)) from exc
        result = response.result
        record.update(outcome="ok", actual_model=result.model_id, route=result.route_id,
                      funding=response.funding_source, cost_pico=result.usage.total_cost_pico,
                      reservation=response.reservation_id)
        self._note(record)
        return response

    def _note(self, record: dict) -> None:
        self.calls.append(record)
        if self.on_call is not None:
            try:
                self.on_call(self.owner, record)
            except Exception:
                pass

    def write(self, messages, *, model_id, idempotency_key, max_output_tokens, json_mode=True,
              writer_role="single") -> WriterReply:
        payload: dict = {"messages": messages, "max_tokens": int(max_output_tokens)}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        req = GatewayRequest(
            tenant_id=self.owner.tenant_id, agent_id=self.owner.agent_id, role="writer", payload=payload,
            model_id=model_id, worker_id=self.worker_id, expected_engine=self.engine,
            idempotency_key=f"rbw:{idempotency_key}", operation_id=f"rbw:{idempotency_key}",
            estimated_pico=reservation_bound_pico(model_id, role="writer", input_text=_messages_bytes(messages),
                                                  max_output_tokens=int(max_output_tokens)),
        )
        result = self._dispatch(req).result
        text = result.text if isinstance(result.text, str) else result.output
        if not isinstance(text, str):
            raise ProviderCallUncertain("writer_output_not_text", "The writer answered without text")
        usage = result.usage.sanitized_usage or {}
        return WriterReply(text=text, model_id=result.model_id,
                           input_tokens=_usage_int(usage, "prompt_tokens", "input_tokens"),
                           output_tokens=_usage_int(usage, "completion_tokens", "output_tokens"),
                           truncated=result.finish_reason == "length")

    def embed(self, text: str, *, kind: EmbedKind, idempotency_key: str) -> list[float]:
        req = GatewayRequest(
            tenant_id=self.owner.tenant_id, agent_id=self.owner.agent_id, role="embedding",
            payload={"input": text, "taskType": _TASK[kind]}, model_id=catalog.FIXED_EMBEDDING_MODEL,
            worker_id=self.worker_id, expected_engine=self.engine,
            idempotency_key=f"rbe:{idempotency_key}", operation_id=f"rbe:{idempotency_key}",
            estimated_pico=reservation_bound_pico(catalog.FIXED_EMBEDDING_MODEL, role="embedding",
                                                  input_text=text, max_output_tokens=0),
        )
        vector = self._dispatch(req).result.output
        if isinstance(vector, dict):
            vector = vector.get("vector") or vector.get("embedding")
        if (not isinstance(vector, list) or len(vector) != catalog.FIXED_EMBEDDING_DIMS
                or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vector)):
            raise ProviderCallUncertain("bad_embedding", "The embedding did not have the fixed 768 numbers")
        return [float(v) for v in vector]
