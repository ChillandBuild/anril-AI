"""Numeric, request-scoped measurements for the Connected API request log."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from math import isfinite
from threading import Lock
from time import monotonic

_STAGES = (
    "agent_lookup", "slot_wait", "setup", "embedding", "memory_retrieval", "knowledge_retrieval",
    "prompt_build", "reply_generation", "reply_finalize", "save_exchange", "memory_write", "extraction",
)
_FAILURES = frozenset({
    "companion_not_found", "companion_not_live", "companion_not_configured", "turn_expired",
    "tools_invalid", "busy", "invalid_user_id", "invalid_profile_id", "visitor_message_long",
    "visitor_limit", "invalid_key", "invalid_signature", "empty_message", "rate_limited",
    "reply_not_found", "site_assistant_off", "reply_unavailable", "internal_error",
})
_OUTCOMES = ("done", "tool_call", "error", "ok")
_WRITE_STATES = ("buffered", "dispatched", "skipped", "blocked", "failed")
_COUNTERS = ("calls", "calls_with_usage", "input_tokens", "output_tokens", "embedding_tokens")
_CURRENT: ContextVar["Diagnostics | None"] = ContextVar("companion_request_diagnostics", default=None)


def _natural(value) -> bool:
    return type(value) is int and value >= 0


@dataclass
class Diagnostics:
    stages: dict[str, float] = field(default_factory=dict)
    failed: set[str] = field(default_factory=set)
    memory: dict = field(default_factory=dict)
    usage: dict[str, int] = field(default_factory=dict)
    failure_code: str | None = None
    companion_id: str | None = None
    active: bool = True
    lock: Lock = field(default_factory=Lock)

    def snapshot(self, outcome: str, failure_code: str | None) -> dict:
        with self.lock:
            self.active = False
            failure = failure_code or self.failure_code
            return sanitize({
                "version": 1,
                "outcome": "error" if failure else outcome,
                "failure_code": failure,
                "stages_ms": {name: round(ms) for name, ms in self.stages.items()},
                "failed_stages": [name for name in _STAGES if name in self.failed],
                "memory": self.memory,
                "usage": self.usage,
            })


@contextmanager
def capture(enabled: bool):
    current = Diagnostics() if enabled else None
    token = _CURRENT.set(current)
    try:
        yield current
    finally:
        if current:
            with current.lock:
                current.active = False
        _CURRENT.reset(token)


@contextmanager
def stage(name: str):
    current = _CURRENT.get()
    if current is None:
        yield
        return
    started = monotonic()
    try:
        yield
    except Exception:
        failed(name)
        raise
    finally:
        elapsed = (monotonic() - started) * 1000
        if isfinite(elapsed):
            with current.lock:
                if current.active:
                    current.stages[name] = current.stages.get(name, 0) + elapsed


def async_stage(name: str):
    def decorate(fn):
        @wraps(fn)
        async def measured(*args, **kwargs):
            with stage(name):
                return await fn(*args, **kwargs)
        return measured
    return decorate


def failed(name: str, code: str | None = None) -> None:
    if current := _CURRENT.get():
        with current.lock:
            if current.active:
                current.failed.add(name)
                if code in _FAILURES:
                    current.failure_code = code


def bind_companion(companion_id: str) -> None:
    if current := _CURRENT.get():
        current.companion_id = companion_id


def retrieved(count: int | None = None, *, prepared: int | None = None) -> None:
    if current := _CURRENT.get():
        with current.lock:
            if current.active:
                if count is not None:
                    current.memory["retrieved_count"] = count
                if prepared is not None:
                    current.memory["prepared_count"] = prepared


def supplied(in_prompt: bool, *, intact: bool) -> None:
    if current := _CURRENT.get():
        with current.lock:
            if current.active:
                current.memory["supplied"] = in_prompt
                if not in_prompt:
                    current.memory["supplied_count"] = 0
                elif intact and "prepared_count" in current.memory:
                    current.memory["supplied_count"] = current.memory["prepared_count"]


def memory_write(status: str) -> None:
    if current := _CURRENT.get():
        with current.lock:
            if current.active and status in _WRITE_STATES:
                current.memory["write_status"] = status


def record_usage(kind: str, input_tokens: int | None, output_tokens: int | None = None) -> None:
    if current := _CURRENT.get():
        with current.lock:
            if not current.active:
                return
            counts = current.usage
            values = (("embedding_tokens", input_tokens),) if kind == "embedding" else (
                ("input_tokens", input_tokens), ("output_tokens", output_tokens),
            )
            counts["calls"] = counts.get("calls", 0) + 1
            if any(_natural(value) for _, value in values):
                counts["calls_with_usage"] = counts.get("calls_with_usage", 0) + 1
                for name, value in values:
                    if _natural(value):
                        counts[name] = counts.get(name, 0) + value
            else:
                counts.setdefault("calls_with_usage", 0)


def sanitize(raw) -> dict | None:
    if type(raw) is not dict or raw.get("version") != 1 or raw.get("outcome") not in _OUTCOMES:
        return None
    stages = raw.get("stages_ms")
    out = {
        "version": 1,
        "outcome": raw["outcome"],
        "stages_ms": {name: stages[name] for name in _STAGES if _natural(stages.get(name))}
        if type(stages) is dict else {},
    }
    code = raw.get("failure_code")
    if type(code) is str and code in _FAILURES:
        out["failure_code"] = code
    failed_stages = raw.get("failed_stages")
    if type(failed_stages) is list:
        out["failed_stages"] = [name for name in _STAGES if name in failed_stages]
    memory = raw.get("memory")
    if type(memory) is dict:
        safe = {name: memory[name] for name in ("retrieved_count", "supplied_count")
                if _natural(memory.get(name))}
        if type(memory.get("supplied")) is bool:
            safe["supplied"] = memory["supplied"]
        if memory.get("write_status") in _WRITE_STATES:
            safe["write_status"] = memory["write_status"]
        if safe:
            out["memory"] = safe
    usage = raw.get("usage")
    if type(usage) is dict and _natural(usage.get("calls")) and _natural(usage.get("calls_with_usage")):
        out["usage"] = {name: usage[name] for name in _COUNTERS if _natural(usage.get(name))}
    return out
