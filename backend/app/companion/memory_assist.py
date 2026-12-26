"""Optional AI-assisted configuration helpers and honest model comparison builder (Phase 1).

Design invariants:
- Strictly optional and user-triggered: ZERO calls are ever added to production chats.
- Uses ONLY the client's explicitly picked writer model via the managed gateway (no default model,
  no silent substitution, no client BYOK).
- Suggestions are NEVER persisted automatically; the caller previews and explicitly approves before applying.
- Model comparison never fabricates pricing, measured accuracy, or latency: unavailable data is `None`.
- Never surfaces verified/unverified model badges or restrictions.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from . import config_catalog as catalog
from .agent_config import (
    MAX_EXTRACTION_RULE_CHARS,
    MAX_EXTRACTION_RULES,
    ConfigError,
    MemoryExtractionConfig,
    _assert_no_secrets,
    _extraction_from_dict,
)
from .release_b_engines.retrieval_plus import DEFAULT_CATEGORIES

MAX_BUSINESS_BRIEF_CHARS = 1500
MAX_SUGGESTED_CATEGORIES = 10
_CATEGORY_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")


class AssistUnavailableError(RuntimeError):
    """Raised when optional AI assistance cannot run (e.g., no writer model or credentials configured)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class AssistReply:
    text: str
    model_id: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None


WriterCall = Callable[[list[dict[str, str]], str], AssistReply]


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        match = re.search(r"\{.*\}", text, flags=re.S)
        if not match:
            raise ValueError("Assistant did not return valid JSON.") from exc
        parsed = json.loads(match.group(0))
    if not isinstance(parsed, dict):
        raise ValueError("Assistant response must be a JSON object.")
    return parsed


def _sanitize_brief(brief: str) -> str:
    cleaned = (brief or "").strip()
    if not cleaned:
        raise ConfigError("Describe your business or assistant before asking for suggestions.")
    if len(cleaned) > MAX_BUSINESS_BRIEF_CHARS:
        raise ConfigError(f"Description must be {MAX_BUSINESS_BRIEF_CHARS} characters or fewer.")
    _assert_no_secrets({"brief": cleaned})
    return cleaned


def _normalize_slug(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", (raw or "").strip().lower()).strip("_")
    return slug[:48]


def _clean_rules(items: Any, limit: int = MAX_EXTRACTION_RULES, max_chars: int = MAX_EXTRACTION_RULE_CHARS) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            continue
        cleaned = " ".join(item.split()).strip()
        if not cleaned or len(cleaned) > max_chars:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= limit:
            break
    return out


def suggest_extraction_instructions(
    *,
    writer_model_id: str | None,
    business_brief: str,
    languages: Sequence[str] = ("en",),
    detail_level: str = "balanced",
    existing_draft: Mapping[str, Any] | None = None,
    writer_call: WriterCall,
) -> dict[str, Any]:
    """Generate a previewable MemoryExtractionConfig draft without persisting anything."""
    if not writer_model_id:
        raise AssistUnavailableError(
            "writer_not_selected",
            "Choose a memory writer model before generating custom instruction suggestions.",
        )
    brief = _sanitize_brief(business_brief)
    safe_detail = detail_level if detail_level in ("concise", "balanced", "detailed") else "balanced"
    safe_langs = [str(l).strip() for l in languages if isinstance(l, str) and str(l).strip()][:5] or ["en"]
    existing_summary = ""
    if existing_draft:
        current = _extraction_from_dict(dict(existing_draft))
        existing_summary = json.dumps(
            {
                "customer_instructions": current.customer_instructions[:400],
                "assistant_instructions": current.assistant_instructions[:400],
                "remember_rules": list(current.remember_rules[:6]),
                "ignore_rules": list(current.ignore_rules[:6]),
            },
            ensure_ascii=False,
        )

    system_prompt = (
        "You design memory extraction rules for a customer chat assistant. "
        "Return ONLY valid JSON with keys: "
        '"customer_instructions" (string, <=600 chars), '
        '"assistant_instructions" (string, <=600 chars), '
        '"remember_rules" (array of up to 8 short strings), '
        '"ignore_rules" (array of up to 8 short strings). '
        "Never include API keys, passwords, or secrets. Keep rules generic to the business described. "
        "Never instruct the assistant to fabricate facts or save OTPs/passwords/one-off codes."
    )
    user_prompt = json.dumps(
        {
            "business_brief": brief,
            "languages": safe_langs,
            "detail_level": safe_detail,
            "current_draft": existing_summary or None,
        },
        ensure_ascii=False,
    )

    started = time.monotonic()
    reply = writer_call(
        [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
        writer_model_id,
    )
    latency_ms = round((time.monotonic() - started) * 1000)

    parsed = _extract_json_object(reply.text)
    _assert_no_secrets(parsed)
    draft = MemoryExtractionConfig(
        mode="guided",
        customer_instructions=str(parsed.get("customer_instructions") or "").strip()[:1000],
        assistant_instructions=str(parsed.get("assistant_instructions") or "").strip()[:1000],
        remember_rules=tuple(_clean_rules(parsed.get("remember_rules"))),
        ignore_rules=tuple(_clean_rules(parsed.get("ignore_rules"))),
        languages=tuple(safe_langs),
        detail_level=safe_detail,  # type: ignore[arg-type]
    )
    draft.validate()
    return {
        "suggestion": draft.to_dict(),
        "model_used": reply.model_id,
        "usage": {
            "input_tokens": reply.input_tokens,
            "output_tokens": reply.output_tokens,
            "cost_usd": reply.cost_usd,
            "latency_ms": latency_ms,
        },
        "applied": False,
        "note": "Preview only. Nothing is saved until you click Apply to draft and save settings.",
    }


def suggest_memory_categories(
    *,
    writer_model_id: str | None,
    business_brief: str,
    existing_categories: Sequence[str] = (),
    writer_call: WriterCall,
) -> dict[str, Any]:
    """Suggest business-specific memory categories without modifying saved settings."""
    if not writer_model_id:
        raise AssistUnavailableError(
            "writer_not_selected",
            "Choose a memory writer model before generating category suggestions.",
        )
    brief = _sanitize_brief(business_brief)
    taken = {c.strip().lower() for c in (*DEFAULT_CATEGORIES, *existing_categories) if isinstance(c, str)}

    system_prompt = (
        "Suggest custom memory categories for a customer chat assistant. "
        "Return ONLY valid JSON with key \"categories\": an array of up to 8 objects "
        "with keys \"name\" (lowercase snake_case slug, 2-48 chars) and \"reason\" (short plain sentence). "
        "Do not repeat any already-existing category."
    )
    user_prompt = json.dumps(
        {"business_brief": brief, "existing_categories": sorted(taken)},
        ensure_ascii=False,
    )

    started = time.monotonic()
    reply = writer_call(
        [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
        writer_model_id,
    )
    latency_ms = round((time.monotonic() - started) * 1000)

    parsed = _extract_json_object(reply.text)
    _assert_no_secrets(parsed)
    raw_items = parsed.get("categories")
    if not isinstance(raw_items, list):
        raise ValueError("Assistant response must include a 'categories' list.")

    suggestions: list[dict[str, str]] = []
    seen = set(taken)
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        slug = _normalize_slug(str(item.get("name") or ""))
        if not slug or not _CATEGORY_SLUG_RE.match(slug) or slug in seen:
            continue
        reason = " ".join(str(item.get("reason") or "").split()).strip()[:200]
        if not reason:
            continue
        seen.add(slug)
        suggestions.append({"name": slug, "reason": reason})
        if len(suggestions) >= MAX_SUGGESTED_CATEGORIES:
            break

    return {
        "categories": suggestions,
        "model_used": reply.model_id,
        "usage": {
            "input_tokens": reply.input_tokens,
            "output_tokens": reply.output_tokens,
            "cost_usd": reply.cost_usd,
            "latency_ms": latency_ms,
        },
        "applied": False,
        "note": "Preview only. Select the categories you want and click Add selected categories.",
    }


def build_model_comparison(
    models: Sequence[catalog.ModelEntry] | None = None,
    *,
    measurements: Mapping[str, Mapping[str, Any]] | None = None,
    include_pricing: bool = True,
) -> list[dict[str, Any]]:
    """Build honest model comparison rows from the server catalogue plus real measured evidence only.

    - Never fabricates accuracy, latency, or failure rates.
    - Never emits verified/unverified model labels or gates.
    - `include_pricing=False` hides price numbers for callers without pricing visibility.
    """
    entries = models if models is not None else catalog.MODEL_CATALOG
    measured_map = measurements or {}
    rows: list[dict[str, Any]] = []
    for entry in entries:
        if entry.lifecycle_status == "disabled":
            continue
        m = measured_map.get(entry.model_id) or {}
        rate = catalog.price_at(entry) if include_pricing else None
        rows.append({
            "model_id": entry.model_id,
            "display_name": entry.display_name,
            "provider": entry.provider,
            "can_reply": entry.can_reply,
            "can_write": entry.can_write,
            "service_tier": entry.service_tier,
            "supports_tools": entry.supports_tools,
            "supports_structured_output": entry.supports_structured_output,
            "supports_streaming": entry.supports_streaming,
            "pricing": (
                {
                    "input_usd_per_1m": rate[0],
                    "output_usd_per_1m": rate[1],
                    "source": "catalogue_reference",
                }
                if include_pricing and rate is not None
                else None
            ),
            "measured_median_latency_ms": m.get("median_latency_ms"),
            "measured_p95_latency_ms": m.get("p95_latency_ms"),
            "measured_error_rate": m.get("error_rate"),
            "measured_accuracy": m.get("accuracy"),
            "sample_count": int(m.get("sample_count") or 0),
            "evidence_source": m.get("evidence_source"),
            "notes": entry.notes or "",
        })
    return rows
