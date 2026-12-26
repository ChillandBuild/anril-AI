"""One local staging run. All engines and processes must share one SQLite file."""
import json
import math
import time
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field, replace
from decimal import Decimal, ROUND_CEILING
from pathlib import Path

import httpx

from app.companion.memory_v3.live_providers import WRITER_MODEL, REPLY_MODEL, EMBED_MODEL
from app.companion.memory_v3.provider_http import embedding_text

CAP = 15_000_000  # USD 0.015 leaves FX headroom under the combined INR 2 approval
LIMITS = {"writer": 4, "reply": 4, "embed": 12}


@dataclass(frozen=True)
class Route:
    """One model at one place. Rates are nano USD per token; bound_in also covers writing to a cache."""
    model: str
    slug: str
    provider: str
    limit: int
    rate_in: int
    rate_out: int
    bound_in: int
    extra: dict = field(default_factory=dict)
    also: tuple = ()   # other names the same model answers with


WRITER = Route(WRITER_MODEL, "openai/flex", "OpenAI", 1000, 50, 250, 63,
               {"service_tier": "flex", "reasoning": {"effort": "minimal", "exclude": True},
                "response_format": {"type": "json_object"}}, ("openai/gpt-6-luna-20260922",))
REPLY = Route(REPLY_MODEL, "wafer/us", "Wafer", 400, 36, 350, 45,
              {"reasoning": {"enabled": False}}, ("deepseek/deepseek-v4.1-flash-20261214",))


def _charge(usage, embedding):
    prompt = usage["prompt_tokens"]
    completion = usage.get("completion_tokens", 0 if embedding else None)
    if type(prompt) is not int or prompt <= 0 or type(completion) is not int or completion < 0:
        raise ValueError("Missing usage")
    # Embedding responses can omit the BYOK flag. Never accept a BYOK charge.
    if usage.get("is_byok", False if embedding else None) is not False:
        raise ValueError("Unsupported billing mode")
    cost = usage["cost"]
    if type(cost) not in (float, int) or not math.isfinite(cost) or cost <= 0:
        raise ValueError("Unknown charge")
    amount = int((Decimal(str(cost)) * 10**9).to_integral_value(rounding=ROUND_CEILING))
    return amount, prompt, completion


class NoBill(KeyError):
    """The provider answered, but without a bill. why: what it said instead, for the ledger only."""

    def __init__(self, why):
        super().__init__("usage")
        self.why = why


class Meter:
    def __init__(self, path: Path, key: str, *, comparison=False, cap=None, limits=None, reply_tokens=400):
        """cap (nano USD), limits and reply_tokens: for an experiment with its own approval and its own file."""
        self.limits = limits or ({"writer":14,"reply":28,"embed":84} if comparison else LIMITS)
        self.cap = cap
        self.routes = {"writer": WRITER, "reply": replace(REPLY, limit=reply_tokens)}
        if not key.strip():
            raise ValueError("Missing OpenRouter key")
        self.path = Path(path).resolve()
        self._key = key
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS calls(
                id INTEGER PRIMARY KEY, role TEXT NOT NULL, model TEXT NOT NULL,
                reserved_nusd INTEGER NOT NULL, cost_nusd INTEGER, status TEXT NOT NULL,
                provider_id TEXT, prompt_tokens INTEGER, completion_tokens INTEGER)""")

    def _verify_embedding(self, generation, cost, prompt):
        if not generation:
            raise RuntimeError("No embedding receipt ID")
        # Receipts are eventually consistent. Only retry the free metadata GET.
        res = None
        for delay in (0, 1, 2, 4, 8, 16, 30):
            time.sleep(delay)
            try:
                res = httpx.get("https://openrouter.ai/api/v1/generation", params={"id":generation},
                                headers={"Authorization": "Bearer " + self._key}, timeout=20,
                                follow_redirects=False, trust_env=False)
            except httpx.TransportError:   # the lookup is free, and the paid call is not sent again
                continue
            if res.status_code not in (404, 429) and res.status_code < 500:
                break
        if res is None:
            raise RuntimeError("No embedding receipt")
        res.raise_for_status()
        data = res.json()["data"]
        if (data.get("id") != generation or data.get("model") != "google/" + EMBED_MODEL
                or data.get("is_byok") is not False or data.get("native_tokens_prompt") != prompt
                or Decimal(str(data["total_cost"])) * 10**9 != cost):
            raise RuntimeError("Embedding receipt mismatch")

    def reconcile_embedding(self, row_id):
        """Clear a billing hold only against a matching provider receipt. Keep the charge."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT provider_id,cost_nusd,prompt_tokens FROM calls
                WHERE id=? AND role='embed' AND status='failed' AND cost_nusd > 0
                AND cost_nusd <= reserved_nusd AND model=?""", (row_id, "google/" + EMBED_MODEL)).fetchone()
            if not row:
                raise RuntimeError("No eligible hold")
            self._verify_embedding(*row)
            db.execute("UPDATE calls SET status='settled' WHERE id=?", (row_id,))

    def hold_unknown(self, row_id, ceiling):
        """Only after explicit approval for this failed call. Never report a hold as paid."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("""UPDATE calls SET status='held' WHERE id=? AND status='failed'
                AND cost_nusd IS NULL AND reserved_nusd BETWEEN 1 AND ?""", (row_id, ceiling))
            if changed.rowcount != 1:
                raise RuntimeError("Unmatched approval")

    def _reserve(self, role, model, amount):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT role,status,CASE WHEN status='held' THEN reserved_nusd ELSE cost_nusd END FROM calls").fetchall()
            if any(status not in ("settled","held") or not cost or cost < 0 for _, status, cost in rows):
                raise RuntimeError("Staging halted, review ledger")
            retries = sum(state == "held" and r == "writer" for r,state,_ in rows) if role in ("writer","reply") else 0
            if (len(rows) >= sum(self.limits.values()) or sum(r == role for r, _, _ in rows) >= self.limits[role]+retries
                    or sum(row[2] for row in rows) + amount > (CAP if self.cap is None else self.cap)):
                raise RuntimeError("Staging allowance exhausted")
            return db.execute("""INSERT INTO calls(role,model,reserved_nusd,status)
                VALUES(?,?,?,'pending')""", (role, model, amount)).lastrowid

    def _send(self, role, body):
        path = "embeddings" if role == "embed" else "chat/completions"
        response = httpx.post("https://openrouter.ai/api/v1/" + path, json=body,
                              headers={"Authorization": "Bearer " + self._key},
                              timeout=150, follow_redirects=False, trust_env=False)
        if response.status_code != 200:
            print("OpenRouter HTTP status",response.status_code,role,flush=True)
            raise RuntimeError(f"OpenRouter status {response.status_code}")
        return response.json()

    @staticmethod
    def _is_object(text):
        return isinstance(json.loads(text), dict)

    def _call(self, role, body, bound, parse):
        embedding = role == "embed"
        model = body["model"]
        reservation = self._reserve(role, model, bound)
        cost = prompt = completion = generation = None
        status = "failed"
        try:
            data = self._send(role, body)
            if isinstance(data.get("id"), str):
                generation = data["id"]
            if not data.get("usage"):
                choice = (data.get("choices") or [{}])[0]
                errors = [{k: e.get(k) for k in ("code", "message", "metadata")}
                          for e in (data.get("error"), choice.get("error")) if isinstance(e, dict)]
                why = {"provider": data.get("provider"), "errors": errors, "finish": choice.get("finish_reason"),
                       "native_finish": choice.get("native_finish_reason"),
                       "had_text": bool((choice.get("message") or {}).get("content"))}
                print("Answer without a bill", role, "provider", why["provider"], "error codes",
                      [e["code"] for e in errors], "finish", why["finish"], why["native_finish"], flush=True)
                raise NoBill(why)
            cost, prompt, completion = _charge(data["usage"], embedding)
            if cost > bound or data.get("error"):
                raise RuntimeError("Provider error or reservation exceeded")
            allowed = {model} | (set() if embedding else set(self.routes[role].also))
            if data.get("model") not in allowed:
                if not embedding:
                    raise RuntimeError("Wrong model")
                self._verify_embedding(generation, cost, prompt)
            result = parse(data)
            status = "settled"
            return result
        finally:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("""UPDATE calls SET status=?, cost_nusd=?, provider_id=?,
                    prompt_tokens=?, completion_tokens=? WHERE id=? AND status='pending'""",
                           (status, cost, generation, prompt, completion, reservation))

    def chat(self, messages, role, *, temperature=None):
        if role not in ("writer", "reply") or not isinstance(messages, list) or not messages:
            raise ValueError("Invalid chat request")
        writer, route = role == "writer", self.routes[role]
        body = {
            "model": route.model, "messages": messages, "max_tokens": route.limit, "usage": {"include": True},
            "provider": {"only": [route.slug], "allow_fallbacks": False, "data_collection": "deny",
                         "max_price": {"prompt": route.rate_in / 1000, "completion": route.rate_out / 1000, "request": 0}},
            **route.extra,
        }
        if temperature is not None:
            body["temperature"] = temperature
        size = len(json.dumps(messages, ensure_ascii=False).encode()) + 512 + 32 * len(messages)
        # Allow margin for cache writes, token framing and fees.
        bound = (size * route.bound_in + route.limit * route.rate_out) * 11 // 10

        def parse(data):
            choice, = data["choices"]
            if data.get("provider") != route.provider or choice.get("finish_reason") != "stop":
                raise ValueError("Unexpected routing or incomplete response")
            text = choice["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Missing response")
            if writer and not self._is_object(text):
                raise ValueError("Expected JSON object")
            return text, data["usage"]

        return self._call(role, body, bound, parse)

    def embed(self, text, task_type):
        content = embedding_text(text, task_type)
        body = {"model": "google/" + EMBED_MODEL, "input": content, "dimensions": 768,
                "encoding_format": "float", "usage": {"include": True},
                "provider": {"allow_fallbacks": False, "data_collection": "deny",
                             "max_price": {"prompt": 0.20, "request": 0}}}

        def parse(data):
            row, = data["data"]
            vector = row["embedding"]
            if len(vector) != 768 or any(type(x) not in (float, int) for x in vector):
                raise ValueError("Invalid vector")
            length = math.hypot(*vector)
            if not math.isfinite(length) or not length:
                raise ValueError("Invalid norm")
            return [v / length for v in vector]

        return self._call("embed", body, (len(content.encode()) + 256) * 220, parse)
