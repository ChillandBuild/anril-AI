"""Standalone JSONL LLM recorder/replayer for the unified evaluation framework.

Zero dependency on untracked files (`save_check.py`), so clean checkouts collect and run cleanly.
Preserves exact cache-key compatibility with `save_check.Recorder` when `fallback=None`.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import pathlib
import time as _time
from typing import Any, Awaitable, Callable

import httpx

RETRY_STATUS: frozenset[int] = frozenset({429, 500, 502, 503, 504})


class Recorder:
    """Wraps an async LLM callable with deterministic JSONL replay and safe retry handling."""

    def __init__(
        self,
        call: Callable[..., Awaitable[str]],
        path: pathlib.Path,
        rpm: float = 12.0,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        tries: int = 6,
        *,
        offline_only: bool = False,
    ):
        self.call = call
        self.path = path
        self.gap = (60.0 / rpm) if rpm > 0 else 0.0
        self.sleep = sleep
        self.tries = tries
        self.offline_only = offline_only
        self.saved: dict[str, str] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                self.saved[row["k"]] = row["out"]
        self.hits = 0
        self.live = 0
        self.failed = 0
        self.retries = 0
        self.last_error = ""
        self.out_for_today = False
        self._lock = asyncio.Lock()
        self._next_at = 0.0

    @staticmethod
    def key(
        messages: Any,
        max_tokens: int,
        purpose: str,
        temperature: float,
        model: str | None,
        fallback: bool | None = None,
    ) -> str:
        """SHA-256 key over request inputs. Omits `fallback` when `None` for back-compat."""
        payload = [messages, max_tokens, purpose, temperature, model]
        if fallback is not None:
            payload.append({"fallback": fallback})
        blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def has_cached(
        self,
        messages: Any,
        max_tokens: int,
        purpose: str,
        temperature: float,
        model: str | None,
        fallback: bool | None = None,
    ) -> bool:
        return self.key(messages, max_tokens, purpose, temperature, model, fallback=fallback) in self.saved

    def count_cached_entries(self) -> int:
        return len(self.saved)

    async def __call__(
        self,
        messages: Any,
        max_tokens: int = 300,
        tenant_id: str | None = None,
        *,
        purpose: str = "ai_reply",
        temperature: float = 0.4,
        model: str | None = None,
        fallback: bool | None = None,
    ) -> str:
        k = self.key(messages, max_tokens, purpose, temperature, model, fallback=fallback)
        if k in self.saved:
            self.hits += 1
            return self.saved[k]
        if self.offline_only:
            self.failed += 1
            raise RuntimeError(f"Offline cache miss for key {k[:12]} (purpose={purpose}, model={model})")
        if self.out_for_today:
            self.failed += 1
            raise RuntimeError("daily quota used up")
        for attempt in range(self.tries):
            if self.gap > 0:
                async with self._lock:
                    wait = self._next_at - _time.monotonic()
                    if wait > 0:
                        await self.sleep(wait)
                    self._next_at = _time.monotonic() + self.gap
            try:
                out = await self.call(
                    messages,
                    max_tokens=max_tokens,
                    tenant_id=tenant_id,
                    purpose=purpose,
                    temperature=temperature,
                    model=model,
                    fallback=fallback,
                )
            except (httpx.HTTPStatusError, httpx.TransportError) as exc:
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                body = exc.response.text if isinstance(exc, httpx.HTTPStatusError) else ""
                self.last_error = f"{status or type(exc).__name__}: {(body or str(exc))[:300]}"
                if status == 429 and "perday" in body.casefold().replace(" ", "").replace("_", ""):
                    self.out_for_today = True
                    self.failed += 1
                    raise
                if (status in RETRY_STATUS or status is None) and attempt < self.tries - 1:
                    self.retries += 1
                    await self.sleep(min(120, 15 * 2 ** attempt))
                    continue
                self.failed += 1
                raise
            self.live += 1
            if out:
                self.saved[k] = out
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"k": k, "out": out}, ensure_ascii=False) + "\n")
            return out
