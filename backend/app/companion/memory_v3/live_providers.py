"""Pinned, synchronous providers for the opt-in Anril memory pipeline.

The SQLite file must live on the same persistent host for all client workers.
Charges use a conservative INR 100/USD accounting rate and UTC billing days.
A missing response leaves a full reservation. No background retries or failover.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any

import httpx

WRITER_MODEL = "openai/gpt-6-luna"
REPLY_MODEL = "deepseek/deepseek-v4.1-flash-1214"
EMBED_MODEL = "gemini-embedding-2"
EMBED_DIM = 768
_UNITS = 10_000_000  # integer units per rupee
_FX = 100
_ROUTER = "https://openrouter.ai/api/v1/chat/completions"
_GOOGLE = f"https://generativelanguage.googleapis.com/v1beta/models/{EMBED_MODEL}:batchEmbedContents"


class ProviderError(RuntimeError):
    """Provider unavailable or returned unusable output."""


class BudgetExceeded(ProviderError):
    """Insufficient allowance for the next request."""


class BillingUnknown(ProviderError):
    """Manual reconciliation required before further use."""


def _number(value: Any) -> Decimal:
    if type(value) not in (int, float, Decimal):
        raise ValueError("Invalid amount")
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("Invalid amount")
    return amount


def _tokens(value: Any, *, allow_zero: bool = False) -> int:
    if type(value) is not int or value < int(not allow_zero):
        raise ValueError("Invalid token count")
    return value


def _chat_charge(usage: dict) -> int:
    prompt = _tokens(usage["prompt_tokens"])
    _tokens(usage["completion_tokens"], allow_zero=True)
    details = usage.get("prompt_tokens_details", {})
    if (
        sum(
            _tokens(details.get(k, 0), allow_zero=True)
            for k in ("cached_tokens", "cache_write_tokens")
        )
        > prompt
    ):
        raise ValueError("Invalid cache counts")
    cost = _number(usage["cost"])
    if usage["is_byok"] is True:
        upstream = _number(usage["cost_details"]["upstream_inference_cost"])
        if not upstream:
            raise ValueError("Missing upstream price")
        cost += upstream
    elif usage["is_byok"] is not False:
        raise ValueError("Missing billing mode")
    if not cost:
        raise ValueError("Missing charge")
    return int((cost * _FX * _UNITS).to_integral_value(rounding=ROUND_CEILING))


def _tool_specs(tools: list[dict]) -> list[dict]:
    from app.companion import tools as app_tools
    from app.companion.models import AppTool

    try:
        if not isinstance(tools, list) or not 1 <= len(tools) <= app_tools.MAX_TOOLS:
            raise ValueError
        specs = [AppTool(**t["function"]) for t in tools]
        app_tools.validate_tools(specs)
        result = app_tools.to_llm_tools(specs)
        if result != tools:
            raise ValueError
        json.dumps(result, allow_nan=False)
        return result
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("Invalid tool definitions") from None


def _tool_calls(calls: list[dict], allowed: set[str] | None = None) -> list[dict]:
    from app.companion.tools import MAX_TOOLS

    if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_TOOLS:
        raise ValueError("Invalid tool call count")
    ids = set()
    clean = []
    for call in calls:
        if (
            not isinstance(call, dict)
            or call.get("type") != "function"
            or not isinstance(call.get("function"), dict)
        ):
            raise ValueError("Invalid tool call")
        cid = call.get("id")
        fn = call["function"]
        name = fn.get("name")
        arguments = fn.get("arguments")
        if (
            not isinstance(cid, str)
            or not re.fullmatch(r"[!-~]{1,100}", cid)
            or cid in ids
            or not isinstance(name, str)
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", name)
            or (allowed is not None and name not in allowed)
            or not isinstance(arguments, str)
        ):
            raise ValueError("Invalid tool identity or arguments")
        try:
            args = json.loads(arguments)
            if not isinstance(args, dict):
                raise TypeError
            json.dumps(args, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            raise ValueError("Invalid tool arguments") from None
        ids.add(cid)
        clean.append(
            {
                "id": cid,
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
        )
    return clean


def _messages(messages: list[dict], writer: bool) -> list[dict]:
    if not isinstance(messages, list) or not messages:
        raise ValueError("Expected messages")
    clean = []
    pending = set()
    for m in messages:
        if not isinstance(m, dict):
            raise TypeError("Expected message")
        role = m.get("role")
        text = m.get("content")
        if pending:
            cid = m.get("tool_call_id")
            if (
                role != "tool"
                or not isinstance(cid, str)
                or cid not in pending
                or not isinstance(text, str)
            ):
                raise ValueError("Mismatched tool result")
            pending.remove(cid)
            clean.append({"role": role, "content": text, "tool_call_id": cid})
        elif "tool_calls" in m:
            if (
                writer
                or role != "assistant"
                or (text is not None and not isinstance(text, str))
            ):
                raise ValueError("Unexpected tool request")
            calls = _tool_calls(m["tool_calls"])
            pending = {c["id"] for c in calls}
            clean.append({"role": role, "content": text, "tool_calls": calls})
        elif role in ("system", "assistant", "user") and isinstance(text, str):
            clean.append({"role": role, "content": text})
        else:
            raise ValueError("Invalid message")
    if pending:
        raise ValueError("Missing tool result")
    return clean

# A call still marked as sent after five minutes was cut off; before that it may simply be running.
_UNCLEAR = """(state IN ('unknown','overrun') OR
    (state='pending' AND created_at < datetime('now','-5 minutes')))"""



class LiveProviders:
    def __init__(
        self,
        path: str | Path,
        tenant_id: str,
        daily_cap_inr: float,
        openrouter_key: str,
        gemini_key: str,
        *,
        transport: httpx.BaseTransport | None = None,
        writer_tokens: int = 400,
        writer_json: bool = False,
        embed_via: str = "google",
    ):
        if not all(
            isinstance(v, str) and v.strip()
            for v in (tenant_id, openrouter_key, gemini_key)
        ):
            raise ValueError("Tenant and provider credentials are required")
        if embed_via not in ("google", "openrouter") or not 0 < writer_tokens <= 4000:
            raise ValueError("Invalid provider settings")
        self._writer_tokens, self._writer_json = writer_tokens, writer_json
        self._embed_via = embed_via
        self.tenant_id = tenant_id
        self._cap = int(
            (_number(daily_cap_inr) * _UNITS).to_integral_value(rounding=ROUND_FLOOR)
        )
        if not 0 < self._cap < 2**63:
            raise ValueError("Invalid daily cap")
        self._router_key = openrouter_key.strip()
        self._google_key = gemini_key.strip()
        self._transport = transport
        self._path = Path(path).resolve()
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS provider_calls (
                id INTEGER PRIMARY KEY, tenant TEXT NOT NULL, day TEXT NOT NULL,
                model TEXT NOT NULL, reserved INTEGER NOT NULL, units INTEGER NOT NULL,
                state TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS provider_day ON provider_calls(tenant, day)"
            )

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self._path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _spent(self, db: sqlite3.Connection, day: str) -> int:
        return db.execute(
            "SELECT COALESCE(SUM(units),0) FROM provider_calls WHERE tenant=? AND day=?",
            (self.tenant_id, day),
        ).fetchone()[0]

    def spent_inr(self) -> float:
        """Today's accounted charges including in-flight and uncertain requests."""
        with self._transaction() as db:
            return self._spent(db, datetime.now(UTC).date().isoformat()) / _UNITS

    def has_room(self, inr: float = 1) -> bool:
        """False while a charge is unresolved or today's allowance is nearly used."""
        with self._transaction() as db:
            day = datetime.now(UTC).date().isoformat()
            return not self._unresolved(db) and self._spent(db, day) + inr * _UNITS <= self._cap

    def hold(self, call_id: int) -> None:
        """After a person has checked it: count this unclear charge in full and carry on."""
        with self._transaction() as db:
            if db.execute(
                """UPDATE provider_calls SET state='held'
                WHERE id=? AND tenant=? AND """ + _UNCLEAR,
                (call_id, self.tenant_id),
            ).rowcount != 1:
                raise ValueError("No unclear charge with that id")

    def unclear(self) -> list[dict]:
        """The charges a person has to look at before this client's calls go on."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT id, day, model, units, state FROM provider_calls WHERE tenant=? AND " + _UNCLEAR
                + " ORDER BY id", (self.tenant_id,)).fetchall()
        return [{"id": i, "day": day, "model": model, "inr": units / _UNITS, "state": state}
                for i, day, model, units, state in rows]

    def _unresolved(self, db: sqlite3.Connection) -> bool:
        return bool(db.execute(
            "SELECT 1 FROM provider_calls WHERE tenant=? AND " + _UNCLEAR + " LIMIT 1",
            (self.tenant_id,),
        ).fetchone())

    def _reserve(self, model: str, units: int) -> int:
        with self._transaction() as db:
            day = datetime.now(UTC).date().isoformat()
            if self._unresolved(db):
                raise BillingUnknown("Unresolved provider charge")
            if units + self._spent(db, day) > self._cap:
                raise BudgetExceeded("Daily provider allowance insufficient")
            return db.execute(
                """INSERT INTO provider_calls (tenant,day,model,reserved,units,state)
                VALUES (?,?,?,?,?,'pending')""",
                (self.tenant_id, day, model, units, units),
            ).lastrowid

    def _call(
        self,
        model: str,
        reserve: int,
        url: str,
        headers: dict,
        body: dict,
        parse: Callable[[dict], tuple[int, Any]],
    ) -> Any:
        row = self._reserve(model, reserve)
        charge, result, state = reserve, None, "unknown"
        try:
            with httpx.Client(
                transport=self._transport, timeout=90, trust_env=False
            ) as client:
                response = client.post(url, headers=headers, json=body)
                response.raise_for_status()
                actual, value = parse(response.json())
                charge, result = actual, value
                state = "ok" if charge <= reserve else "overrun"
        except Exception:  # noqa: BLE001 - untrusted transports can raise arbitrary errors
            # A request may have reached the endpoint. Never expose vendor payloads or keys.
            state = "unknown"
        with self._transaction() as db:
            updated = db.execute(
                """UPDATE provider_calls SET units=?,state=?
                WHERE id=? AND tenant=? AND state='pending'""",
                (charge, state, row, self.tenant_id),
            )
            if updated.rowcount != 1:
                raise BillingUnknown("Unable to settle provider request")
        if state != "ok":
            raise BillingUnknown("Provider billing requires review")
        if result is None:
            raise ProviderError("Provider did not finish a usable response")
        return result

    def _chat(
        self, messages: list[dict], *, writer: bool, tools: list[dict] | None = None
    ) -> tuple[str, list[dict]]:
        clean = _messages(messages, writer)
        model, route, provider, limit, rate_in, rate_out = (
            (WRITER_MODEL, "openai/flex", "OpenAI", self._writer_tokens, 0.05, 0.25)
            if writer
            else (REPLY_MODEL, "wafer/us", "Wafer", 1024, 0.036, 0.35)
        )
        body = {
            "model": model,
            "messages": clean,
            "max_tokens": limit,
            "usage": {"include": True},
            "provider": {
                "only": [route],
                "allow_fallbacks": False,
                "data_collection": "deny",
                "max_price": {"prompt": rate_in, "completion": rate_out, "request": 0},
            },
        }
        if writer:
            body.update(
                service_tier="flex", reasoning={"effort": "minimal", "exclude": True}
            )
            if self._writer_json:
                body["response_format"] = {"type": "json_object"}
        if tools:
            body["tools"] = tools
        # Bound by UTF-8 bytes plus framing, include cache writes and margin for BYOK fees.
        size = (
            len(json.dumps(clean, ensure_ascii=False).encode()) + 512 + 32 * len(clean)
        )
        if tools:
            size += (
                len(json.dumps(tools, ensure_ascii=False).encode())
                + 512
                + 128 * len(tools)
            )
        if size > 100_000:
            raise ValueError("Prompt exceeds billing envelope")
        reserve = (
            (size * (63 if writer else 45) + limit * (250 if writer else 350))
            * 11
            // 10
        )

        def parse(data: dict) -> tuple[int, tuple[str, list[dict]] | None]:
            allowed = {model, "openai/gpt-6-luna-20260922"} if writer else {model}
            if data["model"] not in allowed or data["provider"] != provider:
                raise ValueError("Route changed")
            units = _chat_charge(data["usage"])
            (choice,) = data["choices"]
            text = choice["message"].get("content")
            raw_calls = choice["message"].get("tool_calls")
            if (
                tools
                and choice.get("finish_reason") == "tool_calls"
                and (text is None or isinstance(text, str))
            ):
                try:
                    calls = _tool_calls(
                        raw_calls, {t["function"]["name"] for t in tools}
                    )
                except ValueError:
                    return units, None
                return units, (text or "", calls)
            if (
                raw_calls
                or choice.get("finish_reason") != "stop"
                or not isinstance(text, str)
                or not text.strip()
            ):
                return units, None
            return units, (text, [])

        return self._call(
            model,
            reserve,
            _ROUTER,
            {"Authorization": "Bearer " + self._router_key},
            body,
            parse,
        )

    def write(self, messages: list[dict]) -> str:
        return self._chat(messages, writer=True)[0]

    def reply(self, messages: list[dict]) -> str:
        return self._chat(messages, writer=False)[0]

    def reply_with_tools(
        self, messages: list[dict], tools: list[dict]
    ) -> tuple[str, list[dict]]:
        """Request a tool round. Execution and result handling stay with the client."""
        return self._chat(messages, writer=False, tools=_tool_specs(tools))

    def embed(self, text: str, kind: str) -> list[float]:
        if (
            kind not in ("document", "query")
            or not isinstance(text, str)
            or not text.strip()
        ):
            raise ValueError("Expected a document or query")
        prefixed = (
            "task: search result | query: "
            if kind == "query"
            else "title: none | text: "
        ) + text
        if self._embed_via == "openrouter":
            return self._embed_openrouter(prefixed)
        body = {
            "requests": [
                {
                    "model": f"models/{EMBED_MODEL}",
                    "content": {"parts": [{"text": prefixed}]},
                    "outputDimensionality": EMBED_DIM,
                }
            ]
        }

        def parse(data: dict) -> tuple[int, list[float]]:
            values = data["embeddings"][0]["values"]
            if len(values) != EMBED_DIM or any(
                type(x) not in (int, float) or not math.isfinite(x) for x in values
            ):
                raise ValueError("Invalid embedding")
            return _tokens(data["usageMetadata"]["promptTokenCount"]) * 200, values

        return self._call(
            EMBED_MODEL,
            (len(prefixed.encode()) + 64) * 200,
            _GOOGLE,
            {"x-goog-api-key": self._google_key},
            body,
            parse,
        )

    def _embed_openrouter(self, prefixed: str) -> list[float]:
        model = "google/" + EMBED_MODEL
        body = {
            "model": model,
            "input": prefixed,
            "dimensions": EMBED_DIM,
            "encoding_format": "float",
            "usage": {"include": True},
            "provider": {
                "allow_fallbacks": False,
                "data_collection": "deny",
                "max_price": {"prompt": 0.20, "request": 0},
            },
        }

        def parse(data: dict) -> tuple[int, list[float] | None]:
            # Embedding answers leave out the billing mode and the completion count.
            units = _chat_charge({"is_byok": False, "completion_tokens": 0, **data["usage"]})
            # OpenRouter sometimes leaves the name out for embeddings; any other name is refused.
            if data.get("model") not in (None, model):
                raise ValueError("Route changed")
            (row,) = data["data"]
            values = row["embedding"]
            if len(values) != EMBED_DIM or any(
                type(x) not in (int, float) or not math.isfinite(x) for x in values
            ):
                return units, None
            length = math.hypot(*values)
            return units, [v / length for v in values] if length else None

        return self._call(
            model,
            (len(prefixed.encode()) + 256) * 220,
            "https://openrouter.ai/api/v1/embeddings",
            {"Authorization": "Bearer " + self._router_key},
            body,
            parse,
        )
