"""Genuine Mem0 OSS Native engine wrapper around real `mem0ai` 2.2.1.

Strictly offline in this build (Rs 0, `MEM0_TELEMETRY=false`, zero network calls).
Does NOT modify or depend on `mem0_oss_adapter.py`, Anril classification, or
Anril's custom `unified-writer-2` schema.

What this module preserves natively from Mem0 OSS 2.2.1:
- Native `infer=True` extraction prompt (`ADDITIVE_EXTRACTION_PROMPT`) & JSON contract.
- Native hash deduplication, entity handling, Qdrant indexing, retrieval/scoring,
  `explain=True` score breakdowns, `expiration_date` + `show_expired`, and `history()`.

What this thin wrapper enforces for safety, privacy, and Anril multi-tenancy:
1. Forces `MEM0_TELEMETRY=false` BEFORE importing `mem0` and forces module flags `False`.
2. Forbids silent default OpenAI LLM/embedder instantiation and never reads `OPENAI_API_KEY`.
3. Encodes full Anril `Scope` (`namespace`, `tenant_id`, `user_id`, `profile_id`, `agent_id`)
   into Mem0's `(user_id, agent_id)` via SHA-256 AND verifies `metadata.anril_scope_prefix`
   (+ every individual scope field) on every read, update, delete, and history lookup.
4. Fixes Mem0 2.2.1 SQLite `history.db` privacy traps:
   - `delete()` and `delete_scope()` scrub plaintext `old_memory`/`new_memory` rows from
     `history` (and verify 0 leaked rows remain).
   - Empty, malformed, or failed `infer=True` calls scrub raw message text rows that Mem0
     unconditionally writes to SQLite `messages` (`main.py` lines 990/1044/1073/1207).
   - `delete_scope()` scrubs SQLite `messages` rows for every deleted session scope.
5. Distinguishes malformed/non-JSON/bad-shape LLM output (`native_status="malformed_llm_output"`)
   instead of letting Mem0 swallow parse errors and silently return `[]`.
6. Fixes embedding contract to Gemini Embedding 2 (`gemini-embedding-2`, 768 dims) with
   document/query preparation, tenant-scoped cache keys, and strict vector validation.
7. Wraps all 8 writer candidates from `shared/registry.py` through an injected offline
   `transport` callable preserving Mem0's own JSON response contract.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import math
import os
import pathlib
import re
import sqlite3
import tempfile
import threading
import uuid
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from datetime import datetime, timezone
from app.companion import memory_lab as lab
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

# MUST precede any mem0 import so PostHog telemetry is never initialized.
os.environ["MEM0_TELEMETRY"] = "false"

from app.companion.memory_v3.contracts import (
    ProviderUnavailableError,
    Scope,
    ScopeError,
    utcnow,
)
from app.companion.memory_v3.shared.registry import (
    EMBEDDING_DIMS,
    EMBEDDING_MODEL,
    ModelSpec,
    Registry,
)
from app.companion.memory_v3.shared.spend_guard import (
    SpendGuard,
    ceil_usd,
    compute_writer_actual_usd,
    estimate_embedding_tokens,
    estimate_embedding_usd,
    estimate_writer_usd,
)
from app.companion.memory_v3.shared.spend_ledger import SpendLedger
from . import memory_rules
from .mem0_storage import DedicatedQdrantConfig, dedicated_vector_store


def release_b_pg_open(target):
    from app.companion import release_b_pg
    return release_b_pg.open_db(target)


class _WriterRateLimitError(RuntimeError):
    """Raised when an injected writer transport returns HTTP 429."""


def _safe_usage_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return int(value)


def _build_provider_payload(spec: ModelSpec, messages: list[dict[str, str]]) -> dict[str, Any]:
    """Build OpenRouter or Google Gemini payload preserving Mem0's own prompt & JSON contract."""
    wants_json = spec.structured_output != "none"
    if spec.provider == "google":
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        user_contents = [
            {"role": "model" if m.get("role") == "assistant" else "user", "parts": [{"text": m["content"]}]}
            for m in messages
            if m.get("role") != "system"
        ]
        gen_cfg: dict[str, Any] = {"responseMimeType": "application/json"} if wants_json else {}
        if spec.max_output_tokens is not None and spec.max_output_tokens > 0:
            gen_cfg["maxOutputTokens"] = spec.max_output_tokens
        payload: dict[str, Any] = {
            "model": spec.model_id,
            "contents": user_contents,
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        if gen_cfg:
            payload["generationConfig"] = gen_cfg
        return payload

    payload = {
        "model": spec.model_id,
        "messages": messages,
        "provider": {"allow_fallbacks": False, "data_collection": "deny"},
    }
    if wants_json:
        payload["response_format"] = {"type": "json_object"}
    if spec.max_output_tokens is not None and spec.max_output_tokens > 0:
        payload["max_tokens"] = spec.max_output_tokens
    if spec.service_tier:
        payload["service_tier"] = spec.service_tier
    if spec.reasoning.get("verified") and spec.reasoning.get("effort"):
        payload["reasoning"] = {"effort": spec.reasoning["effort"]}
    return payload


def _parse_provider_response(spec: ModelSpec, status: int, body: Any) -> tuple[str, dict[str, Any]]:
    """Parse OpenRouter or Google Gemini HTTP response into `(text, usage_dict)`."""
    if status == 429:
        raise _WriterRateLimitError("rate_limited")
    if status != 200:
        raise RuntimeError(f"provider_status_{status}")
    if not isinstance(body, dict):
        raise RuntimeError("provider_body_not_an_object")
    if "error" in body:
        raise RuntimeError("provider_error_in_200_response")

    if spec.provider == "google":
        cands = body.get("candidates")
        if not isinstance(cands, list) or not cands or not isinstance(cands[0], dict):
            raise RuntimeError("provider_response_has_no_candidates")
        choice = cands[0]
        parts = (choice.get("content") or {}).get("parts") if isinstance(choice.get("content"), dict) else None
        parts = parts if isinstance(parts, list) else []
        text = "".join(
            p["text"]
            for p in parts
            if isinstance(p, dict) and not p.get("thought") and isinstance(p.get("text"), str)
        )
        usage_raw = body.get("usageMetadata") if isinstance(body.get("usageMetadata"), dict) else {}
        out_tok = _safe_usage_count(usage_raw.get("candidatesTokenCount"))
        if out_tok is not None and "thoughtsTokenCount" in usage_raw:
            thoughts = _safe_usage_count(usage_raw["thoughtsTokenCount"])
            out_tok = None if thoughts is None else out_tok + thoughts
        return text, {
            "model": body.get("modelVersion") or spec.model_id,
            "input_tokens": _safe_usage_count(usage_raw.get("promptTokenCount")),
            "output_tokens": out_tok,
            "cached_tokens": _safe_usage_count(usage_raw.get("cachedContentTokenCount")),
            "truncated": choice.get("finishReason") != "STOP",
        }

    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise RuntimeError("provider_response_has_no_choices")
    choice = choices[0]
    msg = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    content = msg.get("content")
    text = content if isinstance(content, str) else ""
    usage_raw = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    details = usage_raw.get("prompt_tokens_details") if isinstance(usage_raw.get("prompt_tokens_details"), dict) else {}
    return text, {
        "model": body.get("model") or spec.model_id,
        "input_tokens": _safe_usage_count(usage_raw.get("prompt_tokens")),
        "output_tokens": _safe_usage_count(usage_raw.get("completion_tokens")),
        "cached_tokens": _safe_usage_count(details.get("cached_tokens")),
        "truncated": choice.get("finish_reason") != "stop",
    }

# ---------------------------------------------------------------------------
# Topology notes & constants
# ---------------------------------------------------------------------------

STORAGE_TOPOLOGY_NOTES: dict[str, Any] = {
    "storage_mode": "local_embedded_qdrant_plus_sqlite",
    "layout": {
        "vector_store": "<storage_dir>/qdrant (QdrantClient path mode, on_disk=True)",
        "history_db": "<storage_dir>/history.db (SQLiteManager: history + messages tables)",
        "lock_file": "<storage_dir>/.anril_mem0_native.lock (POSIX flock LOCK_EX|LOCK_NB)",
        "meta_file": "<storage_dir>/.anril_mem0_native.meta.json (collection/model/dims guard)",
    },
    "single_process_limit": (
        "Embedded Qdrant local path storage supports exactly ONE writer/reader process "
        "at a time per storage_dir. Concurrent processes on the same directory are blocked "
        "by the flock guard and Qdrant's own portalocker lock."
    ),
    "multi_worker_concurrency": (
        "NOT safe for multi-worker web servers (e.g., gunicorn/uvicorn --workers > 1) "
        "or horizontally scaled replicas sharing a local directory."
    ),
    "ephemeral_disk_risk": (
        "Do NOT place local storage_dir on ephemeral container disks (e.g., Render free/standard "
        "instances): restarts/redeploys wipe Qdrant vectors and SQLite history.db."
    ),
    "recommended_production_storage": (
        "Use a dedicated Qdrant server (host/port or managed cluster) or Postgres+pgvector "
        "for vector storage, paired with a shared ACID database for history/audit records "
        "and strict tenant/user RLS."
    ),
}

MEM0_PRIVACY_TRAPS_FIXED: dict[str, str] = {
    "history_plaintext_on_delete": (
        "mem0ai 2.2.1 Memory.delete() and delete_all() keep old_memory/new_memory plaintext "
        "inside SQLite `history`. Wrapper deletes matching rows and verifies COUNT(*) == 0."
    ),
    "raw_messages_on_empty_or_failed_infer": (
        "mem0ai 2.2.1 _add_to_vector_store() unconditionally calls db.save_messages() even "
        "when infer=True extracts zero memories or fails JSON parsing (main.py:990,1044,1073). "
        "Wrapper scrubs those SQLite `messages` rows immediately and verifies COUNT(*) == 0."
    ),
    "silent_malformed_llm_output": (
        "mem0ai 2.2.1 swallows JSON/schema errors inside _add_to_vector_store() (main.py:984-986) "
        "and returns []. Wrapper classifies LLM output directly and returns "
        "native_status='malformed_llm_output'."
    ),
    "default_home_history_db": (
        "mem0ai defaults history_db_path to ~/.mem0/history.db. Wrapper always pins "
        "history_db_path to <storage_dir>/history.db."
    ),
}

_RESERVED_SCOPE_META_KEYS: frozenset[str] = frozenset(
    {
        "anril_scope_prefix",
        "anril_user_scope_prefix",
        "anril_namespace",
        "anril_tenant_id",
        "anril_user_id",
        "anril_profile_id",
        "anril_agent_id",
        "user_id",
        "agent_id",
        "run_id",
        "expiration_date",
        "created_at",
        "updated_at",
        "memory",
        "data",
        "hash",
        "source_evidence",
        "privacy_permissions",
    }
)

_LOCK_FILENAME = ".anril_mem0_native.lock"
_META_FILENAME = ".anril_mem0_native.meta.json"

_MEM0_IMPORT_LOCK = threading.Lock()
_FACTORY_PATCH_LOCK = threading.Lock()
_LIST_PAGE_SIZE = 256

TransportCallable = Callable[[str, dict[str, Any], float], tuple[int, Any]]
EmbedCallable = Callable[[str, str], Sequence[float]]
LLMCallable = Callable[[list[dict[str, str]]], str]


# ---------------------------------------------------------------------------
# SpendGuard resolution & strict billing-field inspection
# ---------------------------------------------------------------------------


def _resolve_spend_hooks(
    spend_guard: SpendGuard | None,
    spend_ledger: SpendLedger | SpendGuard | Any | None,
) -> tuple[SpendGuard | None, Any | None]:
    """Return `(guard, legacy_hook)` from either `spend_guard` or `spend_ledger`.

    - Prefer `spend_guard` (wrapping the single real `SpendLedger`).
    - Passing a raw `SpendLedger` via `spend_ledger=` auto-wraps it in `SpendGuard`
      (fails closed with no `RunApproval`).
    - Passing a legacy duck-typed test hook with `reserve`/`settle` is isolated
      in `legacy_hook` strictly for backward compatibility with existing unit tests.
    """
    if spend_guard is not None and spend_ledger is not None:
        raise ValueError("Provide either spend_guard or spend_ledger, not both.")
    if spend_guard is not None:
        if not isinstance(spend_guard, SpendGuard):
            raise TypeError(f"spend_guard must be a SpendGuard instance, got {type(spend_guard).__name__}")
        return spend_guard, None
    if spend_ledger is None:
        return None, None
    if isinstance(spend_ledger, SpendGuard):
        return spend_ledger, None
    if isinstance(spend_ledger, SpendLedger):
        return SpendGuard(spend_ledger), None
    if callable(getattr(spend_ledger, "reserve", None)) and callable(getattr(spend_ledger, "settle", None)):
        return None, spend_ledger
    raise TypeError(
        f"spend_ledger must be a SpendLedger or SpendGuard instance, got {type(spend_ledger).__name__}"
    )


def _strict_non_neg_int(val: Any) -> tuple[int | None, str | None]:
    if val is None:
        return None, "missing_usage"
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None, "invalid_usage_value"
    if isinstance(val, float) and (not math.isfinite(val) or not val.is_integer()):
        return None, "invalid_usage_value"
    iv = int(val)
    if iv < 0:
        return None, "invalid_usage_value"
    return iv, None


def _strict_optional_cost(raw_usage: dict[str, Any]) -> tuple[float | None, str | None]:
    for key in ("actual_usd", "cost_usd", "cost"):
        if key in raw_usage and raw_usage[key] is not None:
            try:
                return ceil_usd(raw_usage[key]), None
            except Exception:
                return None, "invalid_usage_value"
    return None, None


def _check_429_charge(body: Any) -> tuple[bool, float | None]:
    """Return `(has_charge_or_invalid, reported_usd)` for an HTTP 429 body."""
    if not isinstance(body, dict):
        return False, None
    for usage_key in ("usage", "usageMetadata"):
        raw = body.get(usage_key)
        if isinstance(raw, dict):
            cost, err = _strict_optional_cost(raw)
            if err is not None:
                return True, None
            if cost is not None and cost > 0:
                return True, cost
    return False, None


def _extract_strict_writer_usage(
    spec: ModelSpec,
    body: dict[str, Any],
) -> tuple[dict[str, Any] | None, float | None, str | None]:
    """Validate provider-reported usage strictly for SpendLedger settlement.

    Returns `(clean_usage_dict, actual_usd, error_code)`.
    Never emits string values or plaintext in `clean_usage_dict`.
    """
    if spec.provider == "google":
        usage_raw = body.get("usageMetadata")
        prompt_key, comp_key, cached_key = "promptTokenCount", "candidatesTokenCount", "cachedContentTokenCount"
    else:
        usage_raw = body.get("usage")
        prompt_key, comp_key, cached_key = "prompt_tokens", "completion_tokens", None

    if not isinstance(usage_raw, dict) or not usage_raw:
        return None, None, "missing_usage"
    if "error" in usage_raw and usage_raw["error"] is not None:
        return None, None, "http_200_embedded_error"

    inp, err = _strict_non_neg_int(usage_raw.get(prompt_key))
    if err is not None or inp is None:
        return None, None, err or "missing_usage"
    out, err = _strict_non_neg_int(usage_raw.get(comp_key))
    if err is not None or out is None:
        return None, None, err or "missing_usage"

    if spec.provider == "google" and "thoughtsTokenCount" in usage_raw and usage_raw["thoughtsTokenCount"] is not None:
        thoughts, t_err = _strict_non_neg_int(usage_raw["thoughtsTokenCount"])
        if t_err is not None or thoughts is None:
            return None, None, "invalid_usage_value"
        out += thoughts

    clean: dict[str, Any] = {"input_tokens": inp, "output_tokens": out}

    if spec.provider == "google":
        raw_cached = usage_raw.get(cached_key) if cached_key else None
    else:
        details = usage_raw.get("prompt_tokens_details")
        if details is not None and not isinstance(details, dict):
            return None, None, "malformed_usage"
        raw_cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if raw_cached is not None:
        cached, c_err = _strict_non_neg_int(raw_cached)
        if c_err is not None:
            return None, None, "invalid_usage_value"
        clean["cached_tokens"] = cached

    reported_cost, cost_err = _strict_optional_cost(usage_raw)
    if cost_err is not None:
        return None, None, cost_err
    if reported_cost is not None:
        clean["cost_usd"] = reported_cost
        return clean, reported_cost, None

    computed = compute_writer_actual_usd(spec, inp, out)
    if computed is None:
        return None, None, "missing_cost"
    return clean, computed, None


# ---------------------------------------------------------------------------
# Scope & privacy helpers
# ---------------------------------------------------------------------------


def _require_scope(scope: Scope) -> Scope:
    if not isinstance(scope, Scope):
        raise ScopeError(f"Expected Scope instance, got {type(scope).__name__}")
    return scope


def _mem0_user_key(scope: Scope) -> str:
    """Deterministic SHA-256 key encoding namespace + tenant + user + profile."""
    payload = json.dumps(
        [scope.namespace, scope.tenant_id, scope.user_id, scope.profile_id],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _user_scope_prefix(scope: Scope) -> str:
    """Deterministic SHA-256 prefix for (namespace, tenant_id, user_id) across profiles."""
    payload = json.dumps(
        [scope.namespace, scope.tenant_id, scope.user_id],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _owner_keys(namespace: str, tenant_id: str, agent_id: str) -> tuple[str, str]:
    """Hashed (tenant, tenant + agent) keys: enough to find rows, without storing the ids."""
    return tuple(hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
                 for parts in ([namespace, tenant_id], [namespace, tenant_id, agent_id]))


def _escape_scope_value(val: Any) -> str:
    """Mirror mem0.memory.main._escape_scope_value for SQLite messages.session_scope."""
    return str(val).replace("%", "%25").replace("&", "%26").replace("=", "%3D")


def _session_scope_key(user_key: str, agent_id: str) -> str:
    """Mirror mem0.memory.main._build_session_scope({'user_id': ..., 'agent_id': ...})."""
    parts = [
        f"agent_id={_escape_scope_value(agent_id)}",
        f"user_id={_escape_scope_value(user_key)}",
    ]
    return "&".join(parts)


def _trusted_scope_metadata(scope: Scope) -> dict[str, str]:
    return {
        "anril_scope_prefix": scope.cache_prefix(),
        "anril_user_scope_prefix": _user_scope_prefix(scope),
        "anril_namespace": scope.namespace,
        "anril_tenant_id": scope.tenant_id,
        "anril_user_id": scope.user_id,
        "anril_profile_id": scope.profile_id,
        "anril_agent_id": scope.agent_id,
    }


def _extract_item_meta(item: dict[str, Any]) -> dict[str, Any]:
    meta = item.get("metadata")
    if isinstance(meta, dict):
        return meta
    return {}


def _verify_item_scope(scope: Scope, item: dict[str, Any], *, context: str) -> None:
    """Fail loudly if a Mem0 item does not strictly match every field of `scope`."""
    expected_uk = _mem0_user_key(scope)
    expected_sp = scope.cache_prefix()
    meta = _extract_item_meta(item)

    actual_uk = item.get("user_id")
    actual_agent = item.get("agent_id")
    if actual_uk != expected_uk or actual_agent != scope.agent_id:
        raise ScopeError(f"Scope identity mismatch during {context}.")

    if meta.get("anril_scope_prefix") != expected_sp:
        raise ScopeError(f"Scope prefix mismatch during {context}.")
    if (
        meta.get("anril_namespace") != scope.namespace
        or meta.get("anril_tenant_id") != scope.tenant_id
        or meta.get("anril_user_id") != scope.user_id
        or meta.get("anril_profile_id") != scope.profile_id
        or meta.get("anril_agent_id") != scope.agent_id
    ):
        raise ScopeError(f"Scope metadata mismatch during {context}.")


def _sanitize_caller_metadata(scope: Scope, metadata: dict[str, Any] | None, *, allow_scope_overwrite: bool) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    if metadata is not None:
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be a dict or None.")
        trusted = _trusted_scope_metadata(scope)
        expected_uk = _mem0_user_key(scope)
        for key, value in metadata.items():
            if key in _RESERVED_SCOPE_META_KEYS:
                if not allow_scope_overwrite:
                    raise ScopeError(f"Caller metadata may not set reserved scope key {key!r}.")
                if key in trusted and value != trusted[key]:
                    raise ScopeError(f"Conflicting metadata scope key {key!r}.")
                if key == "user_id" and value != expected_uk:
                    raise ScopeError("Conflicting metadata user_id.")
                if key == "agent_id" and value != scope.agent_id:
                    raise ScopeError("Conflicting metadata agent_id.")
                if key == "run_id" and value is not None:
                    raise ScopeError("Caller metadata may not override run_id.")
                continue
            clean[key] = value
    if allow_scope_overwrite:
        clean.update(_trusted_scope_metadata(scope))
    return clean


def _validate_filter_tree(node: Any, expected_uk: str, scope: Scope, trusted: dict[str, Any]) -> None:
    if isinstance(node, list):
        for item in node:
            _validate_filter_tree(item, expected_uk, scope, trusted)
        return
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        if key in ("AND", "OR", "NOT"):
            _validate_filter_tree(value, expected_uk, scope, trusted)
            continue
        if key == "user_id" and value != expected_uk:
            raise ScopeError("Conflicting nested filter user_id.")
        if key == "agent_id" and value != scope.agent_id:
            raise ScopeError("Conflicting nested filter agent_id.")
        if key == "run_id":
            raise ScopeError("Caller filters may not specify run_id.")
        if key in trusted and value != trusted[key]:
            raise ScopeError(f"Conflicting nested filter scope key {key!r}.")


def _sanitize_caller_filters(scope: Scope, filters: dict[str, Any] | None) -> dict[str, Any]:
    expected_uk = _mem0_user_key(scope)
    trusted = _trusted_scope_metadata(scope)
    out: dict[str, Any] = {}
    if filters is not None:
        if not isinstance(filters, dict):
            raise ValueError("filters must be a dict or None.")
        for key, value in filters.items():
            if key in ("AND", "OR", "NOT"):
                _validate_filter_tree(value, expected_uk, scope, trusted)
                out[key] = value
                continue
            if key == "user_id":
                if value != expected_uk:
                    raise ScopeError("Conflicting filter user_id.")
                continue
            if key == "agent_id":
                if value != scope.agent_id:
                    raise ScopeError("Conflicting filter agent_id.")
                continue
            if key == "run_id":
                raise ScopeError("Caller filters may not specify run_id.")
            if key in trusted:
                if value != trusted[key]:
                    raise ScopeError(f"Conflicting filter scope key {key!r}.")
                continue
            out[key] = value
    # Always pin trusted scope identity keys on top.
    out["user_id"] = expected_uk
    out["agent_id"] = scope.agent_id
    return out


def _normalize_expiration_date_input(expiration_date: Any) -> str | None:
    """Convert date/datetime/ISO timestamp strings to YYYY-MM-DD for mem0ai 2.2.1."""
    if expiration_date is None:
        return None
    if isinstance(expiration_date, datetime):
        return expiration_date.date().isoformat()
    if hasattr(expiration_date, "isoformat") and not isinstance(expiration_date, str):
        return expiration_date.isoformat()
    raw = str(expiration_date).strip()
    if not raw:
        return None
    if "T" in raw or " " in raw or raw.endswith("Z"):
        iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        try:
            return datetime.fromisoformat(iso).date().isoformat()
        except ValueError:
            pass
    return raw


def _normalize_messages(messages: str | dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, str]]:
    if isinstance(messages, str):
        return [{"role": "user", "content": messages}]
    if isinstance(messages, dict):
        return [dict(messages)]
    if isinstance(messages, list):
        if not messages:
            raise ValueError("messages must not be empty.")
        normalized: list[dict[str, str]] = []
        for msg in messages:
            if not isinstance(msg, dict) or "role" not in msg or "content" not in msg:
                raise ValueError("Each message must be a dict containing 'role' and 'content'.")
            normalized.append(dict(msg))
        return normalized
    raise ValueError("messages must be str, dict, or list[dict].")


def _strip_code_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _classify_native_llm_response(raw: Any) -> tuple[str, list[dict[str, Any]], str | None]:
    """Validate Mem0's native `{"memory": [{"text": "..."}, ...]}` LLM response contract."""
    if not isinstance(raw, str):
        return ("malformed_llm_output", [], f"non_string_response:{type(raw).__name__}")
    stripped = _strip_code_fences(raw)
    if not stripped:
        return ("malformed_llm_output", [], "empty_response")
    try:
        parsed = json.loads(stripped, strict=False)
    except json.JSONDecodeError as exc:
        return ("malformed_llm_output", [], f"invalid_json:{exc.msg}")
    if not isinstance(parsed, dict):
        return ("malformed_llm_output", [], f"root_not_object:{type(parsed).__name__}")
    if "memory" not in parsed:
        return ("malformed_llm_output", [], "missing_memory_key")
    items = parsed["memory"]
    if not isinstance(items, list):
        return ("malformed_llm_output", [], f"memory_not_list:{type(items).__name__}")
    valid_items: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            return ("malformed_llm_output", [], f"memory_item_not_object:{idx}")
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            return ("malformed_llm_output", [], f"memory_item_missing_text:{idx}")
        valid_items.append(item)
    if not valid_items:
        return ("no_memory", [], None)
    return ("ok", valid_items, None)


_SAID_ON: ContextVar[str | None] = ContextVar("mem0_said_on", default=None)
_SAID_AT: ContextVar[str | None] = ContextVar("mem0_said_at", default=None)
_SHOWN: ContextVar[dict[str, str] | None] = ContextVar("mem0_shown_memories", default=None)
_SAID: ContextVar[str] = ContextVar("mem0_said_words", default="")
_CUSTOM_INSTRUCTIONS: ContextVar[str] = ContextVar("mem0_custom_instructions", default="")


@contextlib.contextmanager
def said_on(day: str | None, at: datetime | None = None):
    """The person's own calendar day (YYYY-MM-DD) for the messages saved inside. None: Mem0 uses its UTC clock.
    ``at``: the exact moment, kept with each memory so that a message arriving late never beats a newer one."""
    token, moment = _SAID_ON.set(day), _SAID_AT.set(at.isoformat() if at is not None else None)
    try:
        yield
    finally:
        _SAID_AT.reset(moment)
        _SAID_ON.reset(token)


@contextlib.contextmanager
def anril_rules(said: str = "", custom_instructions: str = ""):
    """Saves made inside get Anril's writer rules and labels. Everything else that uses Mem0 in this process (the
    older host, the evaluation tools) keeps its prompt exactly as it was. ``said``: the person's own new message.
    ``custom_instructions``: optional per-agent extraction instructions from MemoryExtractionConfig."""
    token, words = _SHOWN.set({}), _SAID.set(said)
    extra_tok = _CUSTOM_INSTRUCTIONS.set(custom_instructions or "")
    try:
        yield
    finally:
        _CUSTOM_INSTRUCTIONS.reset(extra_tok)
        _SAID.reset(words)
        _SHOWN.reset(token)


def _date_messages(mm) -> None:
    """Mem0's prompt builder takes dates and extra rules, but its ``add`` passes no dates. Mem0's own prompt text
    is untouched; inside ``anril_rules`` ours go in its Custom Instructions section, the same for every agent."""
    build = mm.generate_additive_extraction_prompt
    if getattr(build, "_anril_dated", False):
        return

    def dated(*args, **kwargs):
        if day := _SAID_ON.get():
            kwargs.update(current_date=day, timestamp=day)
        if (shown := _SHOWN.get()) is not None:
            shown.update({str(m["id"]): m["text"] for m in kwargs.get("existing_memories") or ()})
            base_custom = kwargs.get("custom_instructions")
            agent_custom = _CUSTOM_INSTRUCTIONS.get().strip()
            combined = "\n\n".join(part for part in (base_custom, agent_custom) if part) or None
            kwargs["custom_instructions"] = memory_rules.with_rules(combined)
        return build(*args, **kwargs)

    dated._anril_dated = True
    mm.generate_additive_extraction_prompt = dated


def _require_mem0(mem0_dir: pathlib.Path | str | None = None):
    """Import real `mem0ai` with telemetry forcibly disabled and MEM0_DIR isolated."""
    os.environ["MEM0_TELEMETRY"] = "false"
    if mem0_dir is not None:
        iso_dir = pathlib.Path(mem0_dir)
        iso_dir.mkdir(parents=True, exist_ok=True)
        os.environ["MEM0_DIR"] = str(iso_dir)
    elif not os.environ.get("MEM0_DIR"):
        os.environ["MEM0_DIR"] = str(pathlib.Path(tempfile.gettempdir()) / "anril-mem0-isolated-config")
    with _MEM0_IMPORT_LOCK:
        try:
            import mem0
            import mem0.memory.main as mm
            import mem0.memory.telemetry as tel
            from mem0.configs.base import MemoryConfig as Mem0MemoryConfig
            from mem0.embeddings.base import EmbeddingBase
            from mem0.llms.base import LLMBase
            from mem0.utils.factory import EmbedderFactory, LlmFactory
        except ImportError as exc:
            raise ProviderUnavailableError(
                "mem0ai is not installed in this Python environment. "
                "Use the isolated mem0 site-packages (`.venv-mem0`) — never production requirements.txt."
            ) from exc
        tel.MEM0_TELEMETRY = False
        mm.MEM0_TELEMETRY = False
        _date_messages(mm)
        return mem0, mm, tel, Mem0MemoryConfig, EmbeddingBase, LLMBase, EmbedderFactory, LlmFactory


# ---------------------------------------------------------------------------
# Embedding bridge (Gemini Embedding 2, fixed 768 dims)
# ---------------------------------------------------------------------------


def _validate_vector(vec: Any, expected_dims: int) -> list[float]:
    if isinstance(vec, (str, bytes, bytearray, dict)) or not isinstance(vec, Sequence):
        raise ValueError(f"Embedding vector must be a numeric sequence, got {type(vec).__name__}.")
    if len(vec) != expected_dims:
        raise ValueError(f"Expected {expected_dims}-dim embedding vector, got {len(vec)}.")
    out: list[float] = []
    for idx, val in enumerate(vec):
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError(f"Embedding element at index {idx} must be finite float/int, got {type(val).__name__}.")
        fval = float(val)
        if not math.isfinite(fval):
            raise ValueError(f"Embedding element at index {idx} is non-finite ({fval!r}).")
        out.append(fval)
    return out


class NativeEmbedderBridge:
    """Offline/injectable bridge locked to Gemini Embedding 2 (768 dims).

    Enforces:
    - Fixed `(EMBEDDING_MODEL, EMBEDDING_DIMS)` = `("gemini-embedding-2", 768)`.
    - Separate document vs query task preparation (`RETRIEVAL_DOCUMENT` vs `RETRIEVAL_QUERY`).
    - Tenant/user/profile/agent/action-scoped cache keys (`cache_key(scope, text, action)`).
    - Strict rejection of wrong dimensions, booleans, NaN, and Inf values.
    - Explicit failure propagation (never silently falls back to zeros or another model).
    - Optional `spend_guard` (wrapping the single `SpendLedger`) reserve/settle hook
      around every uncached embed dispatch. Cache hits incur zero reservations and zero spend.
    """

    def __init__(
        self,
        embed_fn: EmbedCallable,
        *,
        model: str = EMBEDDING_MODEL,
        dims: int = EMBEDDING_DIMS,
        document_task: str = "RETRIEVAL_DOCUMENT",
        query_task: str = "RETRIEVAL_QUERY",
        document_prefix: str = "",
        query_prefix: str = "",
        spend_guard: SpendGuard | None = None,
        spend_ledger: SpendLedger | SpendGuard | Any | None = None,
        embed_usd_per_1m_tokens: float | None = None,
        provider: str = "google",
        engine_name: str = "mem0_native",
        worker_id: str | None = None,
        enable_cache: bool = True,
    ) -> None:
        if not callable(embed_fn) and not hasattr(type(embed_fn), "dispatch_reserved"):
            raise ProviderUnavailableError("Explicit embed_fn callable is required; silent default embedders are forbidden.")
        if (model, dims) != (EMBEDDING_MODEL, EMBEDDING_DIMS):
            raise ValueError(
                f"Fixed embedding contract requires ({EMBEDDING_MODEL!r}, {EMBEDDING_DIMS}), "
                f"got ({model!r}, {dims!r})."
            )
        guard, legacy = _resolve_spend_hooks(spend_guard, spend_ledger)
        self._embed_fn = embed_fn
        self.model = model
        self.dims = dims
        self.document_task = document_task
        self.query_task = query_task
        self.document_prefix = document_prefix
        self.query_prefix = query_prefix
        self._spend_guard = guard
        self._legacy_spend_hook = legacy
        self._spend_ledger = guard.ledger if guard is not None else legacy
        self._embed_usd_per_1m_tokens = embed_usd_per_1m_tokens
        self._provider = provider
        self._engine_name = engine_name
        self._worker_id = worker_id
        self._enable_cache = enable_cache
        self._cache: dict[str, list[float]] = {}
        self._lock = threading.RLock()
        self.total_calls = 0
        self.document_calls = 0
        self.query_calls = 0
        self.cache_hits = 0

    def _normalize_action(self, action: str | None) -> tuple[str, str, str]:
        raw = (action or "document").strip().lower()
        if raw in ("search", "query", "retrieval_query"):
            return ("query", self.query_task, self.query_prefix)
        if raw in ("add", "update", "document", "doc", "retrieval_document"):
            return ("document", self.document_task, self.document_prefix)
        raise ValueError(f"Unsupported embedding action: {action!r}")

    def cache_key(self, scope: Scope, text: str, action: str | None = "document") -> str:
        """Compute tenant/user/profile/agent/action-isolated embedding cache key."""
        _require_scope(scope)
        norm_action, task_type, prefix = self._normalize_action(action)
        payload = json.dumps(
            [
                self.model,
                self.dims,
                scope.namespace,
                scope.tenant_id,
                scope.user_id,
                scope.profile_id,
                scope.agent_id,
                norm_action,
                task_type,
                prefix,
                str(text or ""),
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _dispatch(self, text: str, action: str | None, *, scope: Scope | None = None) -> list[float]:
        norm_action, task_type, prefix = self._normalize_action(action)
        raw_text = str(text or "")
        prepared = f"{prefix}{raw_text}" if prefix else raw_text

        ckey: str | None = None
        if self._enable_cache and scope is not None:
            ckey = self.cache_key(scope, raw_text, norm_action)
            with self._lock:
                cached = self._cache.get(ckey)
                if cached is not None:
                    self.cache_hits += 1
                    return list(cached)

        reservation_id: str | None = None
        est_usd: float | None = None
        est_tokens: int | None = None
        if self._spend_guard is not None:
            rate = (
                self._embed_usd_per_1m_tokens
                if self._embed_usd_per_1m_tokens is not None
                else self._spend_guard.default_embed_usd_per_1m_tokens
            )
            est_tokens = estimate_embedding_tokens(prepared)
            est_usd = estimate_embedding_usd(prepared, rate)
            reservation_id = self._spend_guard.reserve_embedding(
                idempotency_key=f"emb-{norm_action}-{uuid.uuid4().hex[:16]}",
                engine=self._engine_name,
                provider=self._provider,
                model_id=self.model,
                estimated_usd=est_usd,
                action=norm_action,
                worker_id=self._worker_id,
            )
            self._spend_guard.record_dispatched(
                reservation_id,
                kind="embedding",
                engine=self._engine_name,
                model_id=self.model,
            )
        elif self._legacy_spend_hook is not None:
            reservation_id = self._legacy_spend_hook.reserve(
                kind=f"embed_{norm_action}",
                model=self.model,
                scope_prefix=scope.cache_prefix() if scope is not None else None,
                estimate_key=ckey or hashlib.sha256(prepared.encode("utf-8")).hexdigest(),
            )

        try:
            if hasattr(type(self._embed_fn), "dispatch_reserved"):
                raw_vec = self._embed_fn.dispatch_reserved(self._spend_guard, reservation_id, prepared, task_type)
            else:
                raw_vec = self._embed_fn(prepared, task_type)
        except Exception as exc:
            if self._spend_guard is not None and reservation_id is not None:
                self._spend_guard.mark_uncertain(
                    reservation_id,
                    error_code=f"embed_error:{type(exc).__name__}",
                )
            elif self._legacy_spend_hook is not None and reservation_id is not None:
                self._legacy_spend_hook.settle(reservation_id, ok=False, error=type(exc).__name__)
            raise

        try:
            vec = _validate_vector(raw_vec.get("vector") if isinstance(raw_vec, dict) else raw_vec, self.dims)
        except Exception as exc:
            if self._spend_guard is not None and reservation_id is not None:
                self._spend_guard.record_validated(
                    reservation_id,
                    ok=False,
                    reason="invalid_embedding_vector",
                )
                self._spend_guard.mark_uncertain(
                    reservation_id,
                    error_code="invalid_embedding_vector",
                )
            elif self._legacy_spend_hook is not None and reservation_id is not None:
                self._legacy_spend_hook.settle(reservation_id, ok=False, error=type(exc).__name__)
            raise

        if self._spend_guard is not None and reservation_id is not None:
            usage = raw_vec.get("usage") if isinstance(raw_vec, dict) else None
            tokens = usage.get("embedding_tokens") if isinstance(usage, dict) else None
            response_model = raw_vec.get("model") if isinstance(raw_vec, dict) else None
            response_provider = raw_vec.get("provider") if isinstance(raw_vec, dict) else None
            if (isinstance(tokens, bool) or not isinstance(tokens, int) or tokens <= 0
                    or response_model != self.model or response_provider != self._provider):
                self._spend_guard.record_validated(reservation_id, ok=False, reason="invalid_embedding_usage")
                self._spend_guard.mark_uncertain(reservation_id, error_code="invalid_embedding_usage")
                raise RuntimeError("Paid embedding response did not include verified usage and model")
            actual_usd = (ceil_usd(usage["cost_usd"]) if "cost_usd" in usage
                          else ceil_usd(tokens * rate / 1_000_000))
            self._spend_guard.record_validated(reservation_id, ok=True)
            self._spend_guard.settle_call(reservation_id, actual_usd=actual_usd,
                usage={"embedding_tokens": tokens, "cost_usd": actual_usd}, http_status=200,
                provider=response_provider, model_id=response_model)
        elif self._legacy_spend_hook is not None and reservation_id is not None:
            self._legacy_spend_hook.settle(
                reservation_id,
                ok=True,
                usage={"model": self.model, "dims": self.dims, "action": norm_action, "chars": len(prepared)},
            )

        with self._lock:
            self.total_calls += 1
            if norm_action == "query":
                self.query_calls += 1
            else:
                self.document_calls += 1
            if ckey is not None:
                if len(self._cache) >= 2048:   # a long-running service must not keep every question ever asked
                    del self._cache[next(iter(self._cache))]
                self._cache[ckey] = list(vec)
        return list(vec)

    def embed_document(self, text: str, *, scope: Scope | None = None) -> list[float]:
        return self._dispatch(text, "document", scope=scope)

    def embed_query(self, text: str, *, scope: Scope | None = None) -> list[float]:
        return self._dispatch(text, "query", scope=scope)

    def embed(self, text: str, memory_action: str | None = None, *, scope: Scope | None = None) -> list[float]:
        return self._dispatch(text, memory_action, scope=scope)

    def embed_batch(
        self,
        texts: Sequence[str],
        memory_action: str | None = "add",
        *,
        scope: Scope | None = None,
    ) -> list[list[float]]:
        return [self._dispatch(t, memory_action, scope=scope) for t in texts]

    def snapshot_counters(self) -> dict[str, int]:
        with self._lock:
            return {
                "total_calls": self.total_calls,
                "document_calls": self.document_calls,
                "query_calls": self.query_calls,
                "cache_hits": self.cache_hits,
            }


# ---------------------------------------------------------------------------
# Writer adapter (all 8 candidates from shared/registry.py, Mem0 JSON contract)
# ---------------------------------------------------------------------------


class NativeWriterAdapter:
    """Offline-safe adapter wrapping any of the 8 writer models in `shared/registry.py`.

    Preserves Mem0's own native extraction prompts and `{"memory": [{"text": "..."}]}`
    response contract (never forces Anril's custom `unified-writer-2` schema).
    All live compatibility is explicitly marked `"unverified_offline_only"`.
    """

    live_compatibility = "unverified_offline_only"

    def __init__(
        self,
        model_id: str,
        *,
        transport: TransportCallable,
        registry: Registry | None = None,
        spend_guard: SpendGuard | None = None,
        spend_ledger: SpendLedger | SpendGuard | Any | None = None,
        engine_name: str = "mem0_native",
        worker_id: str | None = None,
        live_mode: bool = False,
    ) -> None:
        if live_mode:
            raise ProviderUnavailableError(
                "Live writer calls are disabled in offline Mem0 Native mode (Rs 0 budget)."
            )
        if not callable(transport) and not hasattr(type(transport), "dispatch_reserved"):
            raise ProviderUnavailableError("Explicit offline transport callable is required.")
        guard, legacy = _resolve_spend_hooks(spend_guard, spend_ledger)
        self.registry = registry or Registry()
        self.spec: ModelSpec = self.registry.get(model_id)
        if not self.spec.enabled:
            raise ProviderUnavailableError(f"Writer model is disabled: {model_id}")
        self.model_id = self.spec.model_id
        self.provider = self.spec.provider
        self._transport = transport
        self._spend_guard = guard
        self._legacy_spend_hook = legacy
        self._spend_ledger = guard.ledger if guard is not None else legacy
        self._engine_name = engine_name
        self._worker_id = worker_id
        self._lock = threading.RLock()
        self.call_count = 0
        self.last_usage: dict[str, Any] | None = None

    @classmethod
    def supported_model_ids(cls, registry: Registry | None = None) -> tuple[str, ...]:
        return (registry or Registry()).ids()

    def build_request(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        """Build provider-shaped request payload without imposing Anril's custom schema."""
        return _build_provider_payload(self.spec, messages)

    def generate_response(
        self,
        messages: list[dict[str, str]],
        *,
        scope: Scope | None = None,
    ) -> str:
        payload = self.build_request(messages)
        estimate_key = hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()

        reservation_id: str | None = None
        if self._spend_guard is not None:
            # The provider must receive the same generation bound reserved in the ledger.
            limit = self.spec.max_output_tokens or 800
            if self.provider == "google":
                payload.setdefault("generationConfig", {})["maxOutputTokens"] = limit
            else:
                payload["max_tokens"] = limit
            est_usd = estimate_writer_usd(self.spec, messages, limit)
            reservation_id = self._spend_guard.reserve_writer(
                idempotency_key=f"w-{uuid.uuid4().hex[:16]}",
                engine=self._engine_name,
                category="native",
                provider=self.provider,
                model_id=self.model_id,
                estimated_usd=est_usd,
                worker_id=self._worker_id,
            )
            self._spend_guard.record_dispatched(
                reservation_id,
                kind="writer",
                engine=self._engine_name,
                model_id=self.model_id,
            )
        elif self._legacy_spend_hook is not None:
            reservation_id = self._legacy_spend_hook.reserve(
                kind="llm_extract",
                model=self.model_id,
                scope_prefix=scope.cache_prefix() if scope is not None else None,
                estimate_key=estimate_key,
            )

        try:
            if hasattr(type(self._transport), "dispatch_reserved"):
                status, body = self._transport.dispatch_reserved(
                    self._spend_guard, reservation_id, self.provider, payload, self.spec.timeout_seconds
                )
            else:
                status, body = self._transport(self.provider, payload, self.spec.timeout_seconds)
        except Exception as exc:
            if self._spend_guard is not None and reservation_id is not None:
                if isinstance(exc, _WriterRateLimitError):
                    self._spend_guard.release_rate_limited(reservation_id, http_status=429)
                else:
                    self._spend_guard.mark_uncertain(
                        reservation_id,
                        error_code=f"transport_error:{type(exc).__name__}",
                    )
            elif self._legacy_spend_hook is not None and reservation_id is not None:
                self._legacy_spend_hook.settle(reservation_id, ok=False, error=type(exc).__name__)
            raise

        if self._spend_guard is not None and reservation_id is not None:
            if status == 429:
                has_charge, _ = _check_429_charge(body)
                if has_charge:
                    self._spend_guard.mark_uncertain(
                        reservation_id,
                        error_code="http_429_with_charge",
                        http_status=429,
                    )
                else:
                    self._spend_guard.release_rate_limited(reservation_id, http_status=429)
                raise _WriterRateLimitError("rate_limited")

            if status != 200:
                self._spend_guard.mark_uncertain(
                    reservation_id,
                    error_code=f"http_{status}",
                    http_status=status,
                )
                raise RuntimeError(f"provider_status_{status}")

            if not isinstance(body, dict):
                self._spend_guard.mark_uncertain(
                    reservation_id,
                    error_code="provider_body_not_object",
                    http_status=200,
                )
                raise RuntimeError("provider_body_not_an_object")

            if "error" in body and body["error"] is not None:
                self._spend_guard.mark_uncertain(
                    reservation_id,
                    error_code="http_200_embedded_error",
                    http_status=200,
                )
                raise RuntimeError("provider_error_in_200_response")

            try:
                text, parsed_usage = _parse_provider_response(self.spec, status, body)
            except Exception as exc:
                self._spend_guard.mark_uncertain(
                    reservation_id,
                    error_code=f"parse_error:{type(exc).__name__}",
                    http_status=status,
                )
                raise

            # Provider mismatch guard (only when provider explicitly returned in body)
            returned_provider = self.provider
            if "provider" in body and body["provider"] is not None:
                if not isinstance(body["provider"], str) or body["provider"].strip().casefold() != self.provider.strip().casefold():
                    self._spend_guard.record_validated(reservation_id, ok=False, reason="provider_mismatch")
                    self._spend_guard.mark_uncertain(
                        reservation_id,
                        error_code="provider_mismatch",
                        http_status=200,
                    )
                    raise RuntimeError("provider_mismatch")
                returned_provider = body["provider"]

            # Model mismatch guard
            returned_model = parsed_usage.get("model")
            if not isinstance(returned_model, str) or returned_model.strip() != self.model_id:
                self._spend_guard.record_validated(reservation_id, ok=False, reason="model_mismatch")
                self._spend_guard.mark_uncertain(
                    reservation_id,
                    error_code="model_mismatch",
                    http_status=200,
                )
                raise RuntimeError(f"model_mismatch:{returned_model}")

            # Truncated output guard (potentially billed -> hold, never release)
            if parsed_usage.get("truncated"):
                self._spend_guard.record_validated(reservation_id, ok=False, reason="truncated_output")
                self._spend_guard.mark_uncertain(
                    reservation_id,
                    error_code="truncated_output",
                    http_status=200,
                )
                raise RuntimeError("truncated_output")

            # Strict raw usage & cost check (rejects missing/negative/NaN/Inf/bool/malformed)
            clean_usage, actual_usd, usage_err = _extract_strict_writer_usage(self.spec, body)
            if usage_err is not None or clean_usage is None or actual_usd is None:
                self._spend_guard.record_validated(reservation_id, ok=False, reason=usage_err or "missing_usage")
                self._spend_guard.mark_uncertain(
                    reservation_id,
                    error_code=usage_err or "missing_usage",
                    http_status=200,
                )
                raise RuntimeError(usage_err or "missing_usage")

            # Malformed Mem0 JSON contract: NEVER release potentially billed reservation.
            out_status, _, _ = _classify_native_llm_response(text)
            if out_status == "malformed_llm_output":
                self._spend_guard.record_validated(reservation_id, ok=False, reason="malformed_llm_output")
                self._spend_guard.mark_uncertain(
                    reservation_id,
                    error_code="malformed_llm_output",
                    http_status=200,
                )
                usage = {
                    **parsed_usage,
                    "provider": self.provider,
                    "live_compatibility": self.live_compatibility,
                }
                with self._lock:
                    self.call_count += 1
                    self.last_usage = usage
                return text

            self._spend_guard.record_validated(reservation_id, ok=True)
            self._spend_guard.settle_call(
                reservation_id,
                actual_usd=actual_usd,
                usage=clean_usage,
                http_status=200,
                provider=returned_provider,
                model_id=returned_model,
            )

            usage = {
                **parsed_usage,
                "provider": self.provider,
                "live_compatibility": self.live_compatibility,
            }
            with self._lock:
                self.call_count += 1
                self.last_usage = usage
            return text

        try:
            text, parsed_usage = _parse_provider_response(self.spec, status, body)
        except Exception as exc:
            if self._legacy_spend_hook is not None and reservation_id is not None:
                self._legacy_spend_hook.settle(reservation_id, ok=False, error=type(exc).__name__)
            raise

        usage = {
            **parsed_usage,
            "provider": self.provider,
            "live_compatibility": self.live_compatibility,
        }
        if self._legacy_spend_hook is not None and reservation_id is not None:
            self._legacy_spend_hook.settle(reservation_id, ok=True, usage=usage)

        with self._lock:
            self.call_count += 1
            self.last_usage = usage
        return text

    def __call__(self, messages: list[dict[str, str]]) -> str:
        return self.generate_response(messages)


# ---------------------------------------------------------------------------
# Mem0 Native Engine
# ---------------------------------------------------------------------------


class _Call(threading.local):
    """Who the current operation belongs to and what it cost, kept per thread so two people never mix.

    Mem0 reaches its embedder and writer on the calling thread; only its vector lookups use a pool.
    """

    scope: Scope | None = None
    trace: dict[str, Any] | None = None
    llm = documents = queries = 0
    embed_error: str | None = None
    refused: set = frozenset()   # memories the store has not accepted yet
    labels: dict = {}            # memory text → the writer's labels, stored with the memory


class Mem0NativeEngine:
    """Thin, production-shaped wrapper around genuine `mem0ai` 2.2.1 with `infer=True`."""

    def __init__(
        self,
        *,
        storage_dir: pathlib.Path | str | None = None,
        collection_name: str | None = None,
        dedicated_storage: DedicatedQdrantConfig | None = None,
        postgres: Any = None,
        embedder: NativeEmbedderBridge,
        writer: NativeWriterAdapter | None = None,
        llm_fn: LLMCallable | None = None,
        live_mode: bool = False,
        embedding_model: str = EMBEDDING_MODEL,
        embedding_dims: int = EMBEDDING_DIMS,
    ) -> None:
        if live_mode:
            raise ProviderUnavailableError(
                "Live calls via Mem0NativeEngine are disabled in this offline build (Rs 0 only)."
            )
        if (embedding_model, embedding_dims) != (EMBEDDING_MODEL, EMBEDDING_DIMS):
            raise ValueError(
                f"Mem0NativeEngine is locked to ({EMBEDDING_MODEL!r}, {EMBEDDING_DIMS}), "
                f"got ({embedding_model!r}, {embedding_dims!r})."
            )
        if not isinstance(embedder, NativeEmbedderBridge):
            raise ProviderUnavailableError(
                "Explicit NativeEmbedderBridge is required; silent default embedders are forbidden."
            )
        if writer is None and llm_fn is None:
            raise ProviderUnavailableError(
                "Explicit NativeWriterAdapter or llm_fn is required; silent default OpenAI LLM is forbidden."
            )
        if writer is not None and llm_fn is not None:
            raise ValueError("Provide either writer or llm_fn, not both.")
        if writer is not None and not isinstance(writer, NativeWriterAdapter):
            raise TypeError("writer must be a NativeWriterAdapter instance.")
        if llm_fn is not None and not callable(llm_fn):
            raise TypeError("llm_fn must be callable.")

        remote_config = None
        self._endpoint_digest = None
        # Postgres mode (a release_b_pg.PgTarget): vectors and Mem0's history live in Postgres, nothing on disk.
        self._pg = self._pgv = self._pgh = None
        if postgres is not None:
            if dedicated_storage is not None or storage_dir is not None:
                raise ValueError("Postgres storage excludes a storage directory and a Qdrant server")
            from . import mem0_postgres as pgstore
            self._pgmod, self._pg = pgstore, release_b_pg_open(postgres)
            collection_name = collection_name or pgstore.MEMORY_TABLE
            if collection_name != pgstore.MEMORY_TABLE:
                raise ValueError("Postgres storage uses the fixed Release B memory table")
            pgstore.verify_store_meta(self._pg, model=embedding_model, dims=embedding_dims)
            self._pgh = pgstore.PgHistoryManager(self._pg)
        if dedicated_storage is not None:
            if not storage_dir or not pathlib.Path(storage_dir).is_absolute() or fcntl is None:
                raise ValueError("Dedicated storage needs an absolute, persistent history directory and POSIX locks")
            remote_config, self._endpoint_digest = dedicated_vector_store(dedicated_storage)
            if collection_name is not None and collection_name != dedicated_storage.collection_name:
                raise ValueError("Dedicated collection name mismatch")
            collection_name = dedicated_storage.collection_name

        isolated_mem0_dir = (pathlib.Path(storage_dir) / ".mem0") if storage_dir is not None else None
        mem0, mm, tel, Mem0MemoryConfig, EmbeddingBase, LLMBase, EmbedderFactory, LlmFactory = _require_mem0(
            mem0_dir=isolated_mem0_dir
        )
        self.mem0_version = str(getattr(mem0, "__version__", "unknown"))
        self.telemetry_enabled = bool(getattr(tel, "MEM0_TELEMETRY", False) or getattr(mm, "MEM0_TELEMETRY", False))
        if self.telemetry_enabled:
            raise RuntimeError("MEM0_TELEMETRY could not be disabled.")

        self.embedder = embedder
        self.writer = writer
        self._llm_fn = llm_fn
        self.embedding_model = embedding_model
        self.embedding_dims = embedding_dims

        self._owns_temp_dir = storage_dir is None and self._pg is None
        self._temp_dir = tempfile.TemporaryDirectory(prefix="anril-mem0-native-") if self._owns_temp_dir else None
        if self._pg is not None:     # nothing of this engine is a local file
            self.storage_dir = self.qdrant_dir = self.history_db_path = self._lock_path = self._meta_path = None
        else:
            self.storage_dir = pathlib.Path(self._temp_dir.name if self._temp_dir else storage_dir)
            self.storage_dir.mkdir(parents=True, exist_ok=True)
            self.qdrant_dir = self.storage_dir / "qdrant"
            self.history_db_path = self.storage_dir / "history.db"
            self._lock_path = self.storage_dir / _LOCK_FILENAME
            self._meta_path = self.storage_dir / _META_FILENAME
        self._lock_fh = None
        self.collection_name = collection_name or f"anril_native_{uuid.uuid4().hex[:12]}"

        # One storage change at a time. A dedicated server can answer lookups meanwhile;
        # the embedded store is not thread-safe, so there lookups take the same lock.
        self._lock = threading.RLock()
        self._counter_lock = threading.Lock()
        self._searches = threading.Condition()
        self._active_searches = 0
        self.concurrent_search = dedicated_storage is not None or self._pg is not None
        self._closed = False
        self._call = _Call()
        self.llm_calls = 0
        self.embed_calls = 0
        self.document_embed_calls = 0
        self.query_embed_calls = 0

        if self._pg is None:
            self._acquire_storage_lock()
        try:
            if self._pg is None:
                self._validate_or_write_store_meta()

            engine_ref = self

            class _InjectedEmbedder(EmbeddingBase):
                def embed(self, text: str, memory_action: str | None = None) -> list[float]:
                    call = engine_ref._call
                    if call.embed_error:
                        # Mem0 retries a failed batch text by text. The first failure may already be
                        # billed, so nothing more is sent for this operation.
                        raise RuntimeError("embedding already failed in this operation")
                    try:
                        vec = engine_ref.embedder.embed(text, memory_action, scope=call.scope)
                    except Exception as exc:
                        call.embed_error = type(exc).__name__
                        raise
                    is_query = (memory_action or "").strip().lower() in ("search", "query", "retrieval_query")
                    if is_query:
                        call.queries += 1
                    else:
                        call.documents += 1
                    with engine_ref._counter_lock:
                        engine_ref.embed_calls += 1
                        if is_query:
                            engine_ref.query_embed_calls += 1
                        else:
                            engine_ref.document_embed_calls += 1
                    return vec

                def embed_batch(self, texts: list[str], memory_action: str = "add") -> list[list[float]]:
                    return [self.embed(t, memory_action) for t in texts]

            class _InjectedLLM(LLMBase):
                def generate_response(
                    self,
                    messages: list[dict[str, str]],
                    tools: list[dict] | None = None,
                    tool_choice: str = "auto",
                    **kwargs,
                ) -> str:
                    with engine_ref._counter_lock:
                        engine_ref.llm_calls += 1
                    engine_ref._call.llm += 1
                    scope = engine_ref._call.scope
                    if engine_ref.writer is not None:
                        raw = engine_ref.writer.generate_response(messages, scope=scope)
                        lab.capture_writer(engine_ref.writer)
                    else:
                        assert engine_ref._llm_fn is not None
                        raw = engine_ref._llm_fn(messages)
                    status, valid_items, err_detail = _classify_native_llm_response(raw)
                    if (shown := _SHOWN.get()) is not None:
                        engine_ref._call.labels, extra = memory_rules.read_labels(valid_items, shown, _SAID.get())
                        if extra:   # saved by Mem0 like any other memory of this message
                            valid_items = [*valid_items, *extra]
                            raw = json.dumps({"memory": valid_items}, ensure_ascii=False)
                    trace = engine_ref._call.trace
                    if trace is not None:
                        trace["status"] = status
                        trace["error"] = err_detail
                        trace["extracted_count"] = len(valid_items)
                        trace["system_prompt_has_additive_extractor"] = bool(
                            messages
                            and "You are a Memory Extractor" in str(messages[0].get("content", ""))
                        )
                        trace["system_prompt_has_unified_writer_2"] = any(
                            "unified-writer-2" in str(m.get("content", "")) for m in messages
                        )
                    return raw

            with _FACTORY_PATCH_LOCK:
                orig_emb = EmbedderFactory.create
                orig_llm = LlmFactory.create
                try:
                    # Never instantiate OpenAI or touch OPENAI_API_KEY.
                    EmbedderFactory.create = staticmethod(lambda *a, **kw: _InjectedEmbedder())
                    LlmFactory.create = staticmethod(lambda *a, **kw: _InjectedLLM())
                    if self._pg is not None:
                        remote_config = {"provider": "pgvector", "config": {
                            "collection_name": self.collection_name, "embedding_model_dims": self.embedding_dims,
                            "connection_string": "postgresql://release-b-managed-pool/unused"}}
                    cfg = Mem0MemoryConfig(
                        vector_store=remote_config or {
                            "provider": "qdrant",
                            "config": {
                                "collection_name": self.collection_name,
                                "embedding_model_dims": self.embedding_dims,
                                "path": str(self.qdrant_dir),
                                "on_disk": True,
                            },
                        },
                        history_db_path=str(self.history_db_path) if self._pg is None else ":memory:",
                    )
                    if self._pg is not None:
                        from mem0.utils.factory import VectorStoreFactory
                        orig_sqlite, orig_store = mm.SQLiteManager, VectorStoreFactory.__dict__["create"]
                        pgstore, pg_db, pgh = self._pgmod, self._pg, self._pgh
                        mm.SQLiteManager = lambda _path=None: pgh
                        def create_pg_store(provider, config):
                            if provider != "pgvector":
                                raise RuntimeError("Postgres mode refuses a non-pgvector Mem0 store")
                            return pgstore.ReleaseBPGVector(
                                db=pg_db, **(config if isinstance(config, dict) else config.model_dump()))
                        VectorStoreFactory.create = staticmethod(create_pg_store)
                    memory_class = mm.Memory if self._pg is None else self._pgmod.tenant_bound_memory(mm.Memory)
                    self._memory = memory_class(cfg)
                    # Mem0 opens its store of names lazily and skips cleaning it until then, so after a
                    # restart a deleted person's names would stay. Opening it here also avoids a race.
                    self._memory.entity_store
                    if self._pg is not None and (self._memory.db is not self._pgh
                            or not isinstance(self._memory.vector_store, self._pgmod.ReleaseBPGVector)
                            or not isinstance(self._memory.entity_store, self._pgmod.ReleaseBPGVector)):
                        raise RuntimeError("Mem0 did not use the required Postgres stores")
                    self._watch_inserts(self._memory.vector_store)
                finally:
                    EmbedderFactory.create = orig_emb
                    LlmFactory.create = orig_llm
                    if self._pg is not None:
                        mm.SQLiteManager = orig_sqlite
                        VectorStoreFactory.create = orig_store
        except Exception:
            self._release_storage_lock()
            if self._temp_dir is not None:
                try:
                    self._temp_dir.cleanup()
                except Exception:
                    pass
            raise

    # ------------------------------------------------------------------
    # Lock & store metadata guards
    # ------------------------------------------------------------------

    def _acquire_storage_lock(self) -> None:
        fh = open(self._lock_path, "a+", encoding="utf-8")
        if fcntl is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                fh.close()
                raise RuntimeError(
                    f"storage_dir {str(self.storage_dir)!r} is already locked by another "
                    "Mem0NativeEngine process. Embedded Qdrant+SQLite supports single-process access only "
                    "(see STORAGE_TOPOLOGY_NOTES)."
                ) from exc
        fh.seek(0)
        fh.truncate()
        fh.write(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "collection_name": self.collection_name,
                    "opened_at": utcnow().isoformat(),
                }
            )
        )
        fh.flush()
        self._lock_fh = fh

    def _release_storage_lock(self) -> None:
        fh = self._lock_fh
        self._lock_fh = None
        if fh is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                fh.close()
            except Exception:
                pass

    def _validate_or_write_store_meta(self) -> None:
        expected = {
            "engine": "mem0_native",
            "mem0_version": self.mem0_version,
            "collection_name": self.collection_name,
            "embedding_model": self.embedding_model,
            "embedding_dims": self.embedding_dims,
        }
        if self._endpoint_digest:
            expected["endpoint_sha256"] = self._endpoint_digest
        if self._meta_path.exists():
            existing = json.loads(self._meta_path.read_text(encoding="utf-8"))
            for key in ("embedding_model", "embedding_dims", "endpoint_sha256"):
                if existing.get(key) != expected.get(key):
                    raise ValueError(
                        f"Storage metadata mismatch for {key}: existing={existing.get(key)!r} "
                        f"vs requested={expected.get(key)!r}."
                    )
            if existing.get("collection_name") != self.collection_name:
                raise ValueError(
                    f"Storage metadata mismatch for collection_name: "
                    f"existing={existing.get('collection_name')!r} vs requested={self.collection_name!r}."
                )
        else:
            self._meta_path.write_text(json.dumps(expected, indent=2, sort_keys=True), encoding="utf-8")

    def _watch_inserts(self, store) -> None:
        """Mem0 tries a failed batch again one by one, then only logs what still failed and returns the rest.
        The writer's labels and the moment a fact was said go in with the memory itself, never in a second write."""
        insert = store.insert

        def watched(vectors, payloads=None, ids=None):
            for payload in payloads or ():
                payload.update(self._call.labels.get(payload.get("data"), {}))
                if at := _SAID_AT.get():
                    payload[memory_rules.SAID_AT_KEY] = at
            self._call.refused = self._call.refused | set(ids or ())
            result = insert(vectors=vectors, payloads=payloads, ids=ids)
            self._call.refused = self._call.refused - set(ids or ())
            return result

        store.insert = watched

    def _begin_call(self, scope: Scope) -> _Call:
        call = self._call
        call.scope, call.trace, call.embed_error, call.refused, call.labels = scope, {}, None, set(), {}
        call.llm = call.documents = call.queries = 0
        return call

    @contextlib.contextmanager
    def _reading(self):
        """A lookup. Closing waits for it; on a dedicated server a write in progress does not delay it."""
        if not self.concurrent_search:
            with self._lock:
                self._ensure_open()
                yield
            return
        with self._searches:
            self._ensure_open()
            self._active_searches += 1
        try:
            yield
        finally:
            with self._searches:
                self._active_searches -= 1
                self._searches.notify_all()

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("Mem0NativeEngine is closed.")

    # ------------------------------------------------------------------
    # SQLite history.db privacy scrubbing (verified COUNT(*) == 0)
    # ------------------------------------------------------------------

    def _scrub_history_rows(self, mem0_ids: Sequence[str], *, vacuum: bool = False) -> int:
        ids = [str(mid) for mid in mem0_ids if mid]
        if self._pgh is not None:
            return self._pgh.scrub_history(ids)
        if not ids or not self.history_db_path.exists():
            return 0
        chunk_size = 500
        deleted = 0
        with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
            conn.execute("PRAGMA secure_delete = ON")
            for start in range(0, len(ids), chunk_size):
                chunk = ids[start : start + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(f"DELETE FROM history WHERE memory_id IN ({placeholders})", chunk)
                deleted += int(cur.rowcount or 0)
            conn.commit()
            for start in range(0, len(ids), chunk_size):
                chunk = ids[start : start + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                rem = conn.execute(
                    f"SELECT COUNT(*) FROM history WHERE memory_id IN ({placeholders})", chunk
                ).fetchone()[0]
                if rem != 0:
                    raise RuntimeError(f"Privacy invariant violated: {rem} history rows remained after scrub.")
            if vacuum:
                conn.execute("VACUUM")
        return deleted

    def _scrub_messages_for_session(self, session_scope: str, *, vacuum: bool = False) -> int:
        if self._pgh is not None:
            return self._pgh.scrub_session_messages(session_scope)
        if not session_scope or not self.history_db_path.exists():
            return 0
        with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
            conn.execute("PRAGMA secure_delete = ON")
            cur = conn.execute("DELETE FROM messages WHERE session_scope = ?", (session_scope,))
            conn.commit()
            deleted = int(cur.rowcount or 0)
            rem = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE session_scope = ?", (session_scope,)
            ).fetchone()[0]
            if rem != 0:
                raise RuntimeError(f"Privacy invariant violated: {rem} message rows remained after scrub.")
            if vacuum and deleted > 0:
                conn.execute("VACUUM")
            return deleted

    def _drop_exchange_text(self, session_scope: str, held: list | None) -> int:
        """An exchange that stored no memory must leave no raw text. On Postgres it was never written; the files
        cannot tell this exchange's rows from earlier ones, so there the person's whole window goes."""
        if held is None:
            return self._scrub_messages_for_session(session_scope)
        dropped = sum(len(messages) for messages, _ in held)
        held.clear()
        return dropped

    def _register_user_session(self, scope: Scope, session_scope: str) -> None:
        if self._pgh is not None:
            self._pgh.register_session(_user_scope_prefix(scope), session_scope,
                                       *_owner_keys(scope.namespace, scope.tenant_id, scope.agent_id))
            return
        if not self.history_db_path.exists():
            return
        up = _user_scope_prefix(scope)
        with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS anril_user_sessions (user_scope_prefix TEXT, session_scope TEXT, PRIMARY KEY(user_scope_prefix, session_scope))"
            )
            conn.execute(
                "INSERT OR IGNORE INTO anril_user_sessions (user_scope_prefix, session_scope) VALUES (?, ?)",
                (up, session_scope),
            )
            # Whose raw messages these are, so an agent or a tenant can be erased without naming each person.
            conn.execute("CREATE TABLE IF NOT EXISTS anril_session_owners (session_scope TEXT PRIMARY KEY, "
                         "tenant_key TEXT NOT NULL, agent_key TEXT NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO anril_session_owners VALUES (?, ?, ?)",
                         (session_scope, *_owner_keys(scope.namespace, scope.tenant_id, scope.agent_id)))
            conn.commit()

    def _scrub_orphaned_user_sessions(self, scope: Scope) -> int:
        if self._pgh is not None:
            return self._pgh.scrub_orphaned_user_sessions(_user_scope_prefix(scope))
        if not self.history_db_path.exists():
            return 0
        up = _user_scope_prefix(scope)
        deleted = 0
        with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
            conn.execute("PRAGMA secure_delete = ON")
            tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='anril_user_sessions'"
            ).fetchone()
            if not tbl:
                return 0
            rows = conn.execute(
                "SELECT session_scope FROM anril_user_sessions WHERE user_scope_prefix = ?", (up,)
            ).fetchall()
            for (ss,) in rows:
                cur = conn.execute("DELETE FROM messages WHERE session_scope = ?", (ss,))
                deleted += int(cur.rowcount or 0)
            conn.execute("DELETE FROM anril_user_sessions WHERE user_scope_prefix = ?", (up,))
            conn.commit()
            if deleted > 0:
                conn.execute("VACUUM")
        return deleted

    def _scrub_messages_for_user_key(self, user_key: str) -> int:
        if self._pgh is not None:
            return self._pgh.scrub_user_messages(user_key)
        if not user_key or not self.history_db_path.exists():
            return 0
        with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
            conn.execute("PRAGMA secure_delete = ON")
            cur = conn.execute("DELETE FROM messages WHERE session_scope LIKE ?", (f"%{user_key}%",))
            conn.commit()
            deleted = int(cur.rowcount or 0)
            if deleted > 0:
                conn.execute("VACUUM")
            return deleted

    def _scrub_matching_message_content(self, session_scope: str, text: str) -> int:
        if self._pgh is not None:
            return self._pgh.scrub_matching_content(session_scope, text)
        if not session_scope or not text or not self.history_db_path.exists():
            return 0
        with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
            conn.execute("PRAGMA secure_delete = ON")
            cur = conn.execute(
                "DELETE FROM messages WHERE session_scope = ? AND content = ?",
                (session_scope, text),
            )
            conn.commit()
            deleted = int(cur.rowcount or 0)
            if deleted > 0:
                conn.execute("VACUUM")
            return deleted

    def _scroll_page(self, spec: dict[str, str], offset, limit: int, *, entities: bool = False):
        """One page of points whose payload equals every ``spec`` entry: (points, next offset or None)."""
        store = self._memory.entity_store if entities else self._memory.vector_store
        if self._pgv_store(store):
            return store.scroll(spec, limit, offset)
        from qdrant_client.models import FieldCondition, Filter, MatchValue
        return store.client.scroll(
            collection_name=store.collection_name, limit=limit, offset=offset, with_payload=True, with_vectors=False,
            scroll_filter=Filter(must=[FieldCondition(key=k, match=MatchValue(value=v)) for k, v in spec.items()]))

    def _delete_matching(self, spec: dict[str, str], *, entities: bool = False) -> None:
        store = self._memory.entity_store if entities else self._memory.vector_store
        if self._pgv_store(store):
            store.delete_matching(spec)
            return
        from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue
        store.client.delete(collection_name=store.collection_name, wait=True, points_selector=FilterSelector(
            filter=Filter(must=[FieldCondition(key=k, match=MatchValue(value=v)) for k, v in spec.items()])))

    def _count_matching(self, spec: dict[str, str]) -> int:
        store = self._memory.vector_store
        if self._pgv_store(store):
            return store.count_matching(spec)
        from qdrant_client.models import FieldCondition, Filter, MatchValue
        return store.client.count(collection_name=store.collection_name, exact=True, count_filter=Filter(
            must=[FieldCondition(key=k, match=MatchValue(value=v)) for k, v in spec.items()])).count

    def _pgv_store(self, store) -> bool:
        return self._pg is not None and hasattr(store, "scroll") and hasattr(store, "delete_matching")

    def _get_owned_item(self, scope: Scope, memory_id: str, *, context: str) -> dict[str, Any] | None:
        item = self._memory.get(memory_id)
        if item is None:
            if self._pg is not None and self._pgmod.exists_in_any_scope(self._memory.vector_store, memory_id):
                # Row-level security hides another tenant's row, but "still stored under another scope" must not
                # read as "gone" (verify_absent relies on it), exactly as in the file stores.
                raise ScopeError(f"Scope identity mismatch during {context}.")
            return None
        _verify_item_scope(scope, item, context=context)
        return item

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @lab.native_stage("native_extraction")
    def add_messages(
        self,
        scope: Scope,
        messages: str | dict[str, Any] | list[dict[str, Any]],
        *,
        metadata: dict[str, Any] | None = None,
        expiration_date: Any = None,
    ) -> dict[str, Any]:
        """Run genuine Mem0 OSS 2.2.1 `infer=True` ingestion with native prompt & contract."""
        _require_scope(scope)
        norm_messages = _normalize_messages(messages)
        meta = _sanitize_caller_metadata(scope, metadata, allow_scope_overwrite=True)
        uk = _mem0_user_key(scope)
        session_scope = _session_scope_key(uk, scope.agent_id)

        with self._lock:
            self._ensure_open()
            self._register_user_session(scope, session_scope)
            call = self._begin_call(scope)
            history_scrubbed = 0
            held: list | None = [] if self._pgh is not None else None
            try:
                with self._pgh.hold_messages(held) if held is not None else contextlib.nullcontext():
                    res = self._memory.add(
                        norm_messages,
                        user_id=uk,
                        agent_id=scope.agent_id,
                        metadata=meta,
                        expiration_date=expiration_date,
                        infer=True,
                    )
                if held and (res or {}).get("results") and (call.trace or {}).get("status") != "malformed_llm_output":
                    for saved, saved_scope in held:
                        self._pgh.save_messages(saved, saved_scope)
            except Exception as exc:
                llm_trace = dict(call.trace or {})
                history_scrubbed = self._drop_exchange_text(session_scope, held)
                is_malformed = llm_trace.get("status") == "malformed_llm_output"
                return {
                    "results": [],
                    "native_status": "malformed_llm_output" if is_malformed else "error",
                    "llm_calls": call.llm,
                    "embed_calls": call.documents + call.queries,
                    "history_scrubbed": history_scrubbed,
                    "error": llm_trace.get("error") if is_malformed else f"{type(exc).__name__}: {exc}",
                    "trace": {
                        "infer": True,
                        "document_embed_calls": call.documents,
                        "query_embed_calls": call.queries,
                        "messages_scrubbed": history_scrubbed,
                        "llm_trace": llm_trace,
                    },
                }
            finally:
                llm_trace = dict(call.trace or {})
                call.scope, call.trace, call.labels = None, None, {}

            results = list((res or {}).get("results") or [])
            llm_status = llm_trace.get("status")
            llm_err = llm_trace.get("error")

            if llm_status == "malformed_llm_output":
                history_scrubbed = self._drop_exchange_text(session_scope, held)
                return {
                    "results": [],
                    "native_status": "malformed_llm_output",
                    "llm_calls": call.llm,
                    "embed_calls": call.documents + call.queries,
                    "history_scrubbed": history_scrubbed,
                    "error": llm_err,
                    "trace": {
                        "infer": True,
                        "document_embed_calls": call.documents,
                        "query_embed_calls": call.queries,
                        "messages_scrubbed": history_scrubbed,
                        "llm_trace": llm_trace,
                    },
                }

            if not results and call.embed_error:
                # Mem0 only logs this and returns nothing, which would read as "nothing to remember".
                history_scrubbed = self._drop_exchange_text(session_scope, held)
                return {
                    "results": [],
                    "native_status": "error",
                    "llm_calls": call.llm,
                    "embed_calls": call.documents + call.queries,
                    "history_scrubbed": history_scrubbed,
                    "error": f"memory_embedding_failed: {call.embed_error}",
                    "trace": {
                        "infer": True,
                        "document_embed_calls": call.documents,
                        "query_embed_calls": call.queries,
                        "messages_scrubbed": history_scrubbed,
                        "llm_trace": llm_trace,
                    },
                }

            if not results:
                # Privacy trap fix: Mem0 unconditionally persists raw messages to SQLite `messages`
                # even when infer=True extracts zero memories or hash-deduplicates everything.
                history_scrubbed = self._drop_exchange_text(session_scope, held)
                return {
                    "results": [],
                    "native_status": "no_memory",
                    "llm_calls": call.llm,
                    "embed_calls": call.documents + call.queries,
                    "history_scrubbed": history_scrubbed,
                    "error": None,
                    "trace": {
                        "infer": True,
                        "document_embed_calls": call.documents,
                        "query_embed_calls": call.queries,
                        "messages_scrubbed": history_scrubbed,
                        "llm_trace": llm_trace,
                    },
                }

            lost = bool(call.refused or call.embed_error)
            return {
                "results": results,
                "native_status": "partial" if lost else "ok",
                "llm_calls": call.llm,
                "embed_calls": call.documents + call.queries,
                "history_scrubbed": history_scrubbed,
                "error": "some_memories_not_saved" if lost else None,
                "trace": {
                    "infer": True,
                    "document_embed_calls": call.documents,
                    "query_embed_calls": call.queries,
                    "messages_scrubbed": history_scrubbed,
                    "llm_trace": llm_trace,
                },
            }

    @lab.native_stage("native_search")
    def search(
        self,
        scope: Scope,
        query: str,
        *,
        top_k: int = 20,
        threshold: float = 0.0,
        filters: dict[str, Any] | None = None,
        explain: bool = True,
        show_expired: bool = False,
    ) -> list[dict[str, Any]]:
        _require_scope(scope)
        effective_filters = _sanitize_caller_filters(scope, filters)

        with self._reading():
            call = self._begin_call(scope)
            try:
                res = self._memory.search(
                    query,
                    top_k=top_k,
                    threshold=threshold,
                    filters=effective_filters,
                    explain=explain,
                    show_expired=show_expired,
                )
            finally:
                call.scope = call.trace = None

            items = list((res or {}).get("results") or [])
            for item in items:
                _verify_item_scope(scope, item, context="search")
            return items

    def get(self, scope: Scope, memory_id: str) -> dict[str, Any] | None:
        _require_scope(scope)
        with self._lock:
            self._ensure_open()
            return self._get_owned_item(scope, memory_id, context="get")

    def _find_imported_item(
        self,
        scope: Scope,
        *,
        migration_id: str,
        source_record_id: str,
        import_key: str,
    ) -> dict[str, Any] | None:
        """Exact scope + provenance lookup for idempotent direct import (includes expired items)."""
        uk = _mem0_user_key(scope)
        sp = scope.cache_prefix()
        base = {"user_id": uk, "agent_id": scope.agent_id, "anril_scope_prefix": sp}
        # When an explicit override import_key is supplied (e.g. a delta replacement imported
        # before deleting the superseded record), match ONLY that exact import_key so we never
        # return the superseded record as already_imported.
        default_key = f"{migration_id}:{source_record_id}"
        candidates: tuple[dict[str, str], ...] = ({**base, "import_key": import_key},)
        if import_key == default_key:
            candidates = candidates + ({**base, "migration_id": migration_id, "source_record_id": source_record_id},)
        for flt in candidates:
            points, _ = self._scroll_page(flt, None, 5)
            for pt in points or []:
                payload = dict(getattr(pt, "payload", None) or {})
                item = {
                    "id": str(getattr(pt, "id", "")),
                    "memory": str(payload.get("data") or ""),
                    "user_id": payload.get("user_id"),
                    "agent_id": payload.get("agent_id"),
                    "created_at": payload.get("created_at"),
                    "updated_at": payload.get("updated_at"),
                    "expiration_date": payload.get("expiration_date"),
                    "metadata": payload,
                }
                _verify_item_scope(scope, item, context="import_fact_idempotency")
                return item
        return None

    def import_fact(
        self,
        scope: Scope,
        text: str,
        *,
        source_record_id: str,
        migration_id: str,
        metadata: dict[str, Any] | None = None,
        created_at: str | None = None,
        expiration_date: Any = None,
        import_key: str | None = None,
    ) -> dict[str, Any]:
        """Direct non-inference import (`infer=False`) into genuine Mem0 OSS storage.

        Guarantees:
        - ZERO LLM calls (only embeds the fact text once via `NativeEmbedderBridge`).
        - Idempotent on `(scope, import_key)` / `(scope, migration_id, source_record_id)`:
          re-importing returns `status="already_imported"` with 0 embed calls and 0 LLM calls.
        - Preserves original `created_at` and provenance metadata.
        - Enforces strict tenant/agent/user/profile isolation and scrubs any accidental
          SQLite `messages` row matching the imported text.
        """
        _require_scope(scope)
        clean_text = str(text or "").strip()
        if not clean_text:
            raise ValueError("Imported fact text must not be empty.")
        src_id = str(source_record_id or "").strip()
        mig_id = str(migration_id or "").strip()
        if not src_id or not mig_id:
            raise ValueError("source_record_id and migration_id are required for import_fact.")
        effective_key = str(import_key).strip() if import_key else f"{mig_id}:{src_id}"
        norm_exp = _normalize_expiration_date_input(expiration_date)
        meta = _sanitize_caller_metadata(scope, metadata, allow_scope_overwrite=True)
        meta["migration_id"] = mig_id
        meta["source_record_id"] = src_id
        meta["import_key"] = effective_key
        meta["imported_via"] = "direct_non_inference"
        if created_at is not None and str(created_at).strip():
            meta["created_at"] = str(created_at).strip()

        uk = _mem0_user_key(scope)
        session_scope = _session_scope_key(uk, scope.agent_id)

        with self._lock:
            self._ensure_open()
            existing = self._find_imported_item(
                scope,
                migration_id=mig_id,
                source_record_id=src_id,
                import_key=effective_key,
            )
            if existing is not None:
                return {
                    "id": existing["id"],
                    "memory": existing["memory"],
                    "status": "already_imported",
                    "native_status": "already_imported",
                    "embed_calls": 0,
                    "llm_calls": 0,
                    "messages_scrubbed": 0,
                    "import_key": effective_key,
                    "created_at": existing.get("created_at"),
                    "expiration_date": existing.get("expiration_date"),
                    "metadata": existing.get("metadata") or {},
                }

            self._register_user_session(scope, session_scope)
            call = self._begin_call(scope)
            messages_scrubbed = 0
            try:
                res = self._memory.add(
                    [{"role": "user", "content": clean_text}],
                    user_id=uk,
                    agent_id=scope.agent_id,
                    metadata=meta,
                    expiration_date=norm_exp,
                    infer=False,
                )
            finally:
                call.scope = call.trace = None
                # Defense-in-depth: mem0ai 2.2.1 infer=False does not write to `messages`,
                # but scrub any row matching this exact imported text even on error if that changes.
                messages_scrubbed = self._scrub_matching_message_content(session_scope, clean_text)

            if call.llm != 0:
                raise RuntimeError(f"Non-inference invariant violated: import_fact made {call.llm} LLM call(s).")

            results = list((res or {}).get("results") or [])
            if call.refused or call.embed_error or not results:
                reason = f"embed_error:{call.embed_error}" if call.embed_error else "direct_import_failed"
                raise RuntimeError(f"import_fact failed for {effective_key}: {reason}")

            mem_id = str(results[0].get("id") or "")
            stored = self._get_owned_item(scope, mem_id, context="import_fact_postcheck")
            if stored is None:
                raise RuntimeError(f"import_fact postcheck failed: {mem_id!r} not readable in scope.")

            return {
                "id": mem_id,
                "memory": str(stored.get("memory") or clean_text),
                "status": "imported",
                "native_status": "ok",
                "embed_calls": call.documents + call.queries,
                "llm_calls": 0,
                "messages_scrubbed": messages_scrubbed,
                "import_key": effective_key,
                "created_at": stored.get("created_at"),
                "expiration_date": stored.get("expiration_date"),
                "metadata": _extract_item_meta(stored),
            }

    def list_imported_records(
        self,
        scope: Scope,
        *,
        migration_id: str | None = None,
        include_expired: bool = True,
    ) -> list[dict[str, Any]]:
        """List records imported via `import_fact` strictly within `scope`."""
        _require_scope(scope)
        uk = _mem0_user_key(scope)
        scroll_filter = {"user_id": uk, "agent_id": scope.agent_id, "anril_scope_prefix": scope.cache_prefix(),
                         "imported_via": "direct_non_inference"}
        if migration_id is not None:
            scroll_filter["migration_id"] = str(migration_id)
        today_str = utcnow().date().isoformat()
        items: list[dict[str, Any]] = []
        with self._lock:
            self._ensure_open()
            offset = None
            while True:
                points, offset = self._scroll_page(scroll_filter, offset, 1_000)
                for pt in points or []:
                    payload = dict(getattr(pt, "payload", None) or {})
                    exp = payload.get("expiration_date")
                    if not include_expired and isinstance(exp, str) and exp and exp < today_str:
                        continue
                    item = {
                        "id": str(getattr(pt, "id", "")),
                        "memory": str(payload.get("data") or ""),
                        "user_id": payload.get("user_id"),
                        "agent_id": payload.get("agent_id"),
                        "created_at": payload.get("created_at"),
                        "updated_at": payload.get("updated_at"),
                        "expiration_date": exp,
                        "metadata": payload,
                    }
                    _verify_item_scope(scope, item, context="list_imported_records")
                    items.append(item)
                if offset is None:
                    break
        items.sort(key=lambda r: (str((r.get("metadata") or {}).get("source_record_id") or ""), r["id"]))
        return items

    def get_all(self, scope: Scope, *, limit: int | None = None) -> list[dict[str, Any]]:
        """Every unexpired memory in scope (or the first `limit`), read page by page.

        `Memory.get_all` is a single scroll that drops the next-page offset, so it silently cuts off.
        Filters, expiry rule and item shape are the ones mem0ai 2.2.1 `get_all` uses.
        """
        from mem0.memory.main import MemoryItem, _payload_is_expired, _validate_and_trim_entity_id

        _require_scope(scope)
        if limit is not None and (not isinstance(limit, int) or limit < 0):
            raise ValueError("limit must be a non-negative integer or None.")
        filters = {"user_id": _validate_and_trim_entity_id(_mem0_user_key(scope), "user_id"),
                   "agent_id": _validate_and_trim_entity_id(scope.agent_id, "agent_id")}
        promoted = ("user_id", "agent_id", "run_id", "actor_id", "role", "attributed_to", "expiration_date")
        core = {"data", "hash", "created_at", "updated_at", "id", "text_lemmatized", *promoted}
        items: list[dict[str, Any]] = []
        with self._lock:
            self._ensure_open()
            offset = None
            while limit is None or len(items) < limit:
                points, offset = self._scroll_page(filters, offset, _LIST_PAGE_SIZE)
                for point in points or []:
                    payload = point.payload
                    if _payload_is_expired(payload):
                        continue
                    item = MemoryItem(
                        id=point.id,
                        memory=payload.get("data", ""),
                        hash=payload.get("hash"),
                        created_at=payload.get("created_at"),
                        updated_at=payload.get("updated_at"),
                    ).model_dump(exclude={"score"})
                    item.update({key: payload[key] for key in promoted if key in payload})
                    extra = {key: value for key, value in payload.items() if key not in core}
                    if extra:
                        item["metadata"] = extra
                    _verify_item_scope(scope, item, context="get_all")
                    items.append(item)
                if offset is None:
                    break
        return items if limit is None else items[:limit]

    def update(
        self,
        scope: Scope,
        memory_id: str,
        *,
        text: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _require_scope(scope)
        if text is None and metadata is None:
            raise ValueError("At least one of text or metadata must be provided.")
        if text is not None and not str(text).strip():
            raise ValueError("Updated memory text must not be empty.")
        clean_meta = _sanitize_caller_metadata(scope, metadata, allow_scope_overwrite=False) if metadata is not None else None

        with self._lock:
            self._ensure_open()
            existing = self._get_owned_item(scope, memory_id, context="update")
            if existing is None:
                raise ValueError(f"Memory with id {memory_id!r} not found.")
            call = self._begin_call(scope)
            try:
                res = self._memory.update(memory_id, text=text, metadata=clean_meta)
            finally:
                call.scope = call.trace = None
            updated = self._get_owned_item(scope, memory_id, context="update_postcheck")
            return {
                "id": memory_id,
                "memory": updated.get("memory") if updated else (text or existing.get("memory")),
                "metadata": _extract_item_meta(updated) if updated else _extract_item_meta(existing),
                "message": (res or {}).get("message", "Memory updated successfully!"),
            }

    def delete(self, scope: Scope, memory_id: str) -> dict[str, Any]:
        _require_scope(scope)
        uk = _mem0_user_key(scope)
        session_scope = _session_scope_key(uk, scope.agent_id)
        with self._lock:
            self._ensure_open()
            existing = self._get_owned_item(scope, memory_id, context="delete")
            if existing is None:
                scrubbed = self._scrub_history_rows([memory_id])
                return {
                    "deleted": False,
                    "id": memory_id,
                    "history_scrubbed": scrubbed,
                    "messages_scrubbed": 0,
                    "message": f"Memory {memory_id!r} not found.",
                }
            prev_text = str(existing.get("memory") or "")
            res = self._memory.delete(memory_id)
            history_scrubbed = self._scrub_history_rows([memory_id], vacuum=True)
            messages_scrubbed = self._scrub_messages_for_session(session_scope, vacuum=True)
            return {
                "deleted": True,
                "id": memory_id,
                "history_scrubbed": history_scrubbed,
                "messages_scrubbed": messages_scrubbed,
                "message": (res or {}).get("message", "Memory deleted successfully!"),
            }

    def delete_scope(self, scope: Scope, *, user_level: bool = False) -> dict[str, Any]:
        """Delete all memories for this exact scope, or all profiles/agents for this user (`user_level=True`)."""
        _require_scope(scope)
        expected_sp = scope.cache_prefix()
        expected_uk = _mem0_user_key(scope)
        session_scopes: set[str] = {_session_scope_key(expected_uk, scope.agent_id)}
        deleted_ids: list[str] = []
        entity_owners = {(expected_uk, scope.agent_id)}

        with self._lock:
            self._ensure_open()
            self._delete_entities(user_id=expected_uk, agent_id=scope.agent_id)
            partition = {"anril_namespace": scope.namespace, "anril_tenant_id": scope.tenant_id,
                         "anril_user_id": scope.user_id}
            if not user_level:
                partition["anril_scope_prefix"] = expected_sp
            offset = None
            while True:
                points, offset = self._scroll_page(partition, offset, 1_000)
                for pt in points or []:
                    payload = dict(getattr(pt, "payload", None) or {})
                    if user_level:
                        match = (
                            payload.get("anril_namespace") == scope.namespace
                            and payload.get("anril_tenant_id") == scope.tenant_id
                            and payload.get("anril_user_id") == scope.user_id
                        )
                    else:
                        match = (
                            payload.get("anril_scope_prefix") == expected_sp
                            and payload.get("anril_namespace") == scope.namespace
                            and payload.get("anril_tenant_id") == scope.tenant_id
                            and payload.get("anril_user_id") == scope.user_id
                            and payload.get("anril_profile_id") == scope.profile_id
                            and payload.get("anril_agent_id") == scope.agent_id
                        )
                    if not match:
                        continue
                    mid = str(getattr(pt, "id", ""))
                    if not mid:
                        continue
                    pt_uk = payload.get("user_id")
                    pt_agent = payload.get("agent_id")
                    if pt_uk and pt_agent:
                        session_scopes.add(_session_scope_key(str(pt_uk), str(pt_agent)))
                    owner = (str(pt_uk), str(pt_agent))
                    if owner not in entity_owners:   # names first, so a failed erase can still be found and retried
                        self._delete_entities(user_id=owner[0], agent_id=owner[1])
                        entity_owners.add(owner)
                    self._memory.delete(mid)
                    deleted_ids.append(mid)
                if offset is None:
                    break

            history_scrubbed = self._scrub_history_rows(deleted_ids, vacuum=True)
            messages_scrubbed = sum(self._scrub_messages_for_session(ss, vacuum=False) for ss in session_scopes)
            if self._pgh is not None:
                self._pgh.erase_sessions(list(session_scopes))
            if user_level:
                messages_scrubbed += self._scrub_messages_for_user_key(expected_uk)
                messages_scrubbed += self._scrub_orphaned_user_sessions(scope)
            elif messages_scrubbed > 0 and self._pg is None:
                with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
                    conn.execute("VACUUM")
            return {
                "deleted_count": len(deleted_ids),
                "deleted_ids": deleted_ids,
                "user_level": user_level,
                "history_scrubbed": history_scrubbed,
                "messages_scrubbed": messages_scrubbed,
            }

    def _delete_entities(self, **match: str) -> None:
        """Remove names Mem0 linked to deleted memories. Its own clean-up hides errors; this one raises."""
        self._delete_matching(match, entities=True)

    def delete_partition(self, *, namespace: str, tenant_id: str, agent_id: str | None = None) -> dict[str, Any]:
        """Erase every person's memories for one tenant, or for one of its agents."""
        if any(not isinstance(value, str) or not value.strip()
               for value in (namespace, tenant_id, "-" if agent_id is None else agent_id)):
            raise ValueError("Deleting a partition needs a namespace and a tenant")
        wanted = {"anril_namespace": namespace, "anril_tenant_id": tenant_id}
        if agent_id is not None:
            wanted["anril_agent_id"] = agent_id
        tenant_key, agent_key = _owner_keys(namespace, tenant_id, agent_id or "")
        column, owner = ("tenant_key", tenant_key) if agent_id is None else ("agent_key", agent_key)
        ids: list[str] = []
        owners: set[tuple[str, str]] = set()
        with self._lock:
            self._ensure_open()
            offset = None
            while True:
                points, offset = self._scroll_page(wanted, offset, 1_000)
                for point in points or []:
                    ids.append(str(point.id))
                    owners.add((str(point.payload.get("user_id")), str(point.payload.get("agent_id"))))
                if offset is None:
                    break
            if self._pgh is not None:
                known, sessions = {"postgres"}, self._pgh.owned_sessions(column, owner)
            else:
                with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
                    known = {row[0] for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE name IN ('anril_session_owners', 'anril_user_sessions')")}
                    sessions = {row[0] for row in conn.execute(
                        f"SELECT session_scope FROM anril_session_owners WHERE {column} = ?", (owner,))
                    } if "anril_session_owners" in known else set()
            sessions |= {_session_scope_key(user, agent) for user, agent in owners}
            # Names first and vectors last: a failure part-way leaves the memories findable for the next try.
            for user, agent in owners:
                self._delete_entities(user_id=user, agent_id=agent)
            history_scrubbed = self._scrub_history_rows(ids)
            messages_scrubbed = sum(self._scrub_messages_for_session(session) for session in sessions)
            self._delete_matching(wanted)
            if self._count_matching(wanted):
                raise RuntimeError("Privacy invariant violated: memories remained after deletion")
            if self._pgh is not None:
                self._pgh.erase_sessions(sorted(sessions))
            else:
                with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
                    conn.execute("PRAGMA secure_delete = ON")
                    for table in known:
                        conn.executemany(f"DELETE FROM {table} WHERE session_scope = ?", [(row,) for row in sessions])
                    conn.commit()
                    conn.execute("VACUUM")
            return {"deleted_count": len(ids), "history_scrubbed": history_scrubbed,
                    "messages_scrubbed": messages_scrubbed}

    def expire_messages(self, *, namespace: str, tenant_id: str, agent_id: str, cutoff: datetime) -> int:
        """Delete one agent's saved "last messages" older than ``cutoff``. The memories themselves stay."""
        agent_key = _owner_keys(namespace, tenant_id, agent_id)[1]
        with self._lock:
            self._ensure_open()
            if self._pgh is not None:
                return self._pgh.expire_messages(agent_key, cutoff)
            with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
                if conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('messages', 'anril_session_owners')"
                                ).fetchone()[0] < 2:
                    return 0
                conn.execute("PRAGMA secure_delete = ON")
                gone = conn.execute(
                    "DELETE FROM messages WHERE julianday(created_at) < julianday(?) AND session_scope IN "
                    "(SELECT session_scope FROM anril_session_owners WHERE agent_key = ?)",
                    (cutoff.astimezone(timezone.utc).isoformat(), agent_key)).rowcount
                conn.commit()
                return gone

    def history(self, scope: Scope, memory_id: str) -> list[dict[str, Any]]:
        _require_scope(scope)
        with self._lock:
            self._ensure_open()
            existing = self._get_owned_item(scope, memory_id, context="history")
            if existing is None:
                return []
            return list(self._memory.history(memory_id) or [])

    def get_capabilities(self) -> dict[str, Any]:
        return {
            "engine": "mem0_native",
            "mem0_version": self.mem0_version,
            "infer_default": True,
            "native_extraction_prompt": True,
            "telemetry_enabled": False,
            "live_mode_allowed": False,
            "embedding_model": self.embedding_model,
            "embedding_dims": self.embedding_dims,
            "writer_model": self.writer.model_id if self.writer is not None else "custom_offline_llm_fn",
            "writer_live_compatibility": (
                self.writer.live_compatibility if self.writer is not None else "unverified_offline_only"
            ),
            "storage_dir": None if self._pg is not None else str(self.storage_dir),
            "qdrant_dir": None if self._endpoint_digest or self._pg is not None else str(self.qdrant_dir),
            "history_db_path": None if self._pg is not None else str(self.history_db_path),
            "collection_name": self.collection_name,
            "supports_hybrid_search": self._pg is not None,
            "supports_entity_boost": False,
            "supports_expiry": True,
            "supports_explain": True,
            "supports_history": True,
            "supports_hard_delete_scrub": True,
            "privacy_traps_fixed": sorted(MEM0_PRIVACY_TRAPS_FIXED.keys()),
            "storage_topology_notes": {
                "storage_mode": "postgres_pgvector_plus_postgres_history",
                "multi_worker_safe": True,
                "requires_persistent_history_volume": False,
            } if self._pg is not None else STORAGE_TOPOLOGY_NOTES if not self._endpoint_digest else {
                "storage_mode": "dedicated_qdrant_plus_sqlite",
                "multi_worker_safe": False,
                "requires_persistent_history_volume": True,
            },
        }

    def close(self) -> None:
        with self._lock:
            with self._searches:
                if self._closed:
                    return
                self._closed = True
                self._searches.wait_for(lambda: not self._active_searches, timeout=30)
            vs = getattr(self._memory, "vector_store", None)
            client = getattr(vs, "client", None)
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            db = getattr(self._memory, "db", None)
            conn = getattr(db, "connection", None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            try:
                self._memory.close()
            except Exception:
                pass
            self._release_storage_lock()
            if self._temp_dir is not None:
                try:
                    self._temp_dir.cleanup()
                except Exception:
                    pass


def _in_tenant(method):
    """Postgres mode: run the call inside its tenant's scope, so every row Mem0 reads or writes for it
    (vectors, history, messages) is tenant-protected by the database. Other modes are untouched."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        if self._pg is None:
            return method(self, *args, **kwargs)
        scope = args[0] if args else kwargs.get("scope")
        tenant = getattr(scope, "tenant_id", None) or kwargs.get("tenant_id")
        if not tenant:
            return method(self, *args, **kwargs)
        with self._pgmod.tenant_context(tenant):
            return method(self, *args, **kwargs)
    return wrapper


for _name in ("add_messages", "search", "get", "import_fact", "list_imported_records", "get_all", "update",
              "delete", "delete_scope", "delete_partition", "expire_messages", "history"):
    setattr(Mem0NativeEngine, _name, _in_tenant(getattr(Mem0NativeEngine, _name)))
del _name
