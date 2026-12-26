"""Structured semantic extraction writer for Mem0 OSS (`structured_context` mode).

Approach C: within the **single existing Mem0 extraction call**, ask the writer
LLM to emit minimal, optional structured semantic slots alongside each memory
item, then deterministically validate the JSON and render canonical natural-language
memory `text` with **zero extra LLM calls**.

Storage note:
    Converted items intentionally retain the `"semantic"` dictionary so Stage 3 /
    evaluation runners can inspect and audit extracted slots. Mem0 OSS Qdrant
    persists only the deterministically rendered canonical `text` in Stage 4.

Token budget note:
    `STRUCTURED_MAX_TOKENS = 700` vs Approach A's `max_tokens = 400`.
    In `bounded_context` evaluation without structured JSON, Luna already reached
    334 output+reasoning tokens, so a 400-token cap risks mid-JSON truncation when
    emitting optional `semantic` objects. 700 gives comfortable headroom for valid
    structured output plus reasoning while bounding runaway generations.
"""

from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import dataclass, field
from typing import Any

from .mem0_oss_adapter import (
    ANRIL_WRITER_RULES,
    VALID_LINK_RELATIONS,
    append_turn_pair,
    apply_writer_rules,
    format_turn_pair_block,
)

logger = logging.getLogger(__name__)

# Approach A (`bounded_context`) used max_tokens=400, where Luna already hit 334
# output+reasoning tokens without structured JSON; 700 avoids mid-JSON truncation.
STRUCTURED_MAX_TOKENS = 700

VALID_EVIDENCE_TYPES = frozenset({"explicit", "reported", "implied", "inferred", "unknown"})
VALID_COMMITMENT_STATUSES = frozenset({"confirmed", "tentative", "conditional", "cancelled", "unknown"})
VALID_REASON_FOR_ENUM = frozenset({"request", "action", "third_party_action", "user_request", "unknown"})

STRUCTURED_STRING_FIELDS: tuple[str, ...] = (
    "actor",
    "action",
    "request_owner",
    "recipient",
    "beneficiary",
    "supporting_fact",
    "reason",
    "reason_for",
    "uncertainty",
    "condition",
)

SEMANTIC_FIELDS: tuple[str, ...] = (
    "actor",
    "action",
    "request_owner",
    "recipient",
    "beneficiary",
    "supporting_fact",
    "reason",
    "reason_for",
    "source_message_ids",
    "evidence_type",
    "uncertainty",
    "condition",
    "commitment_status",
    "negated",
)
_SEMANTIC_FIELD_SET = frozenset(SEMANTIC_FIELDS)

_PERSON_ROLE_FIELDS: tuple[str, ...] = ("actor", "recipient", "beneficiary", "request_owner")
_NON_DEFAULT_EVIDENCE_BADGES = frozenset({"reported", "inferred", "implied", "unknown"})
_CODE_FENCE_RE = re.compile(r"\A```(?:json)?\s*\n(.*?)\n```\Z", re.S | re.I)
_USER_WORD_RE = re.compile(r"^\s*(?:the\s+)?(?:user|speaker|self|me|i)\s*$", re.I)
_UNCONFIRMED_UNCERTAINTY_RE = re.compile(
    r"\b(?:unconfirmed|not (?:yet )?confirmed|pending confirmation|not finalized|not decided|cancelled|canceled|tentative)\b",
    re.I,
)

STRUCTURED_CLASSIFICATIONS: tuple[str, ...] = (
    "fully_structured",
    "partially_structured",
    "text_only",
    "validation_failed",
    "valid_empty",
    "conversion_failed",
    "stored_structured",
)

_TURN_PAIR_MARKER = "## Turn Pair (Bounded Context — Reference vs New Evidence)"
_PREV_HEADER_STRUCTURED = (
    "### Immediately Preceding Message "
    "(CONTEXT ONLY — may be referenced to attach a new reason, condition, or clarification; do not duplicate)"
)
_CURR_HEADER_STRUCTURED = "### Current Message (ONLY source of new evidence to extract)"
_OUTPUT_FOOTER = "\n\n# Output:"

# Static, client-agnostic rules appended after ANRIL_WRITER_RULES in the system prompt
# so provider prompt caching remains intact after a single prefix write.
ANRIL_STRUCTURED_CONTEXT_RULES = """

## Anril Structured Semantic Extraction (`structured_context`)

Return ONLY valid JSON: `{"memory": [...]}`. Return `{"memory": []}` when the current message contains no new durable fact or preference.

Each item in `"memory"` uses Mem0-compatible fields plus a required `"semantic"` object:
- `"id"` (string, required): item ID.
- `"attributed_to"` (string, optional): speaker/owner of the memory when known.
- `"linked_memory_ids"` (list of strings, optional): IDs from Existing Memories for the exact same entity/fact.
- `"link_relations"` (object, optional): maps each ID present in `"linked_memory_ids"` to one of `"correction"`, `"update"`, `"temporary"`, `"conflict"`, `"related"`, `"linked"`.
- `"text"` (string, optional): brief fallback summary (canonical text is rebuilt deterministically from `"semantic"`).
- `"semantic"` (object, required for each extracted item): include **ONLY** keys genuinely supported by the current message (omit unsupported keys; never output empty or whitespace-only filler fields). Ordinary `text`-only items without substantive `"semantic"` slots (`"action"` or `"supporting_fact"`) fail schema validation. Standalone facts or preferences only need `"action"` (or `"supporting_fact"`) plus `"evidence_type"` — never invent actors, motives, or relationships:
  - `"actor"`: who performs, offers, promises, or is constrained to do the action.
  - `"action"`: short action, state, preference, or request (preserve negation).
  - `"request_owner"`: who made a request or preference.
  - `"recipient"`: who receives the action or is asked to follow the request.
  - `"beneficiary"`: who benefits from the request or action.
  - `"supporting_fact"`: independent contextual fact referenced by the memory (e.g., alongside a reason).
  - `"reason"`: explicitly stated reason or purpose (omit or null if unstated).
  - `"reason_for"`: **what specific request or action `"reason"` explains** — one of `"request"`, `"action"`, `"third_party_action"`, `"user_request"`, `"unknown"`, or a short target phrase naming that request/action. Never set `"reason_for"` to a bare person's name.
  - `"source_message_ids"`: list of non-empty message ID strings actually referenced — cite ONLY the visible `id:` values shown in the prompt (never fabricate IDs).
  - `"evidence_type"`: one of `"explicit"`, `"reported"`, `"implied"`, `"inferred"`, `"unknown"`.
  - `"uncertainty"`: explicit note of what is unconfirmed, conditional, or ambiguous.
  - `"condition"`: stated condition or dependency.
  - `"commitment_status"`: one of `"confirmed"`, `"tentative"`, `"conditional"`, `"cancelled"`, `"unknown"`.
  - `"negated"`: boolean `true` when the core statement or action is negated.

Strict accuracy rules:
1. **Context vs new evidence**: When a `## Turn Pair` block is present, `Immediately Preceding Message` is reference context ONLY — you may reference it to attach a new reason, condition, or clarification (or fill `"reason_for"` / `"supporting_fact"`), but never duplicate old facts as standalone memories.
2. **Causal discipline**: Never invent motives and never collapse an uncertain causal link into certainty (use `"reason_for": "unknown"` and record `"uncertainty"`). Preserve genuine third-party reasons as owned by that third party (`"reason_for": "third_party_action"` or a phrase describing that party's action).
3. **Reported speech & omitted subjects**: Keep reported/quoted claims marked `"evidence_type": "reported"` with the actual actor; do not attribute them to the speaker. Keep ambiguous referents neutral and note `"uncertainty"`.
4. **Script consistency**: Keep extracted values in the same script/language used by the user (e.g., Tamil or Tanglish stays Tamil or Tanglish).
5. **No speculation**: Omit any `"semantic"` field not grounded in the message."""


@dataclass(frozen=True)
class StructuredValidationError:
    """Single deterministic validation failure against the structured extraction schema."""

    index: int
    code: str
    field: str
    detail: str


@dataclass
class StructuredItemReport:
    """Per-item classification, missing recommended metadata, and validation diagnostics."""

    index: int
    item_id: str | None
    classification: str
    missing_fields: list[str] = field(default_factory=list)
    errors: list[StructuredValidationError] = field(default_factory=list)
    raw_item: dict[str, Any] | None = None
    converted_item: dict[str, Any] | None = None


@dataclass
class StructuredParseResult:
    """Result of strict JSON parsing, schema validation, and deterministic text conversion."""

    ok: bool
    items: list[dict[str, Any]] = field(default_factory=list)
    raw_items: list[dict[str, Any]] = field(default_factory=list)
    errors: list[StructuredValidationError] = field(default_factory=list)
    item_reports: list[StructuredItemReport] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    raw_response: str = ""


def _empty_stats() -> dict[str, int]:
    """Return a zero-initialized count dict across all 7 structured parse/storage buckets."""
    return {name: 0 for name in STRUCTURED_CLASSIFICATIONS}


def format_structured_turn_pair_block(
    previous_message: dict[str, str] | None,
    current_message: dict[str, str],
    *,
    previous_message_id: str | None = None,
    current_message_id: str | None = None,
) -> str:
    """Render the structured turn pair with visible `id:` lines and non-duplicating headers."""
    prev_id = _clean_str(previous_message_id) or (
        _clean_str(previous_message.get("id")) if isinstance(previous_message, dict) else ""
    )
    if previous_message and str(previous_message.get("content") or "").strip():
        prev_role = str(previous_message.get("role") or "user").strip()
        prev_content = str(previous_message.get("content") or "")
        prev_lines = []
        if prev_id:
            prev_lines.append(f"id: {prev_id}")
        prev_lines.append(f"role: {prev_role}")
        prev_lines.append(f"content: {prev_content}")
        prev_body = "\n".join(prev_lines)
    else:
        prev_body = "(none — first message in conversation)"

    curr_id = _clean_str(current_message_id) or (
        _clean_str(current_message.get("id")) if isinstance(current_message, dict) else ""
    )
    curr_role = str(current_message.get("role") or "user").strip()
    curr_content = str(current_message.get("content") or "")
    curr_lines = []
    if curr_id:
        curr_lines.append(f"id: {curr_id}")
    curr_lines.append(f"role: {curr_role}")
    curr_lines.append(f"content: {curr_content}")
    curr_body = "\n".join(curr_lines)

    return (
        f"{_TURN_PAIR_MARKER}\n"
        f"{_PREV_HEADER_STRUCTURED}\n"
        f"{prev_body}\n"
        f"{_CURR_HEADER_STRUCTURED}\n"
        f"{curr_body}"
    )


def append_structured_turn_pair(
    messages: list[dict[str, str]],
    *,
    previous_message: dict[str, str] | None,
    current_message: dict[str, str],
    previous_message_id: str | None = None,
    current_message_id: str | None = None,
) -> list[dict[str, str]]:
    """Idempotently insert the structured Turn Pair immediately before the final `# Output:` footer.

    Uses literal suffix slicing (never regex replacement strings) so backslashes,
    regex escapes, literal `# Output:`, and spoofed markers inside untrusted message
    text are preserved verbatim without mutating the input list.
    """
    out = [dict(m) for m in messages]
    if not out:
        return out
    last = out[-1]
    if last.get("role") != "user":
        return out
    content = str(last.get("content") or "")
    block = format_structured_turn_pair_block(
        previous_message,
        current_message,
        previous_message_id=previous_message_id,
        current_message_id=current_message_id,
    )

    # Check idempotency strictly in the generated footer after `## Current Date` (never raw user text).
    tail_idx = content.rfind("## Current Date")
    if tail_idx != -1:
        footer_zone = content[tail_idx:]
        if f"\n\n{_TURN_PAIR_MARKER}\n" in footer_zone:
            return out
    elif content.endswith(f"\n\n{block}{_OUTPUT_FOOTER}") or content.endswith(f"\n\n{block}"):
        return out

    if content.endswith(_OUTPUT_FOOTER):
        new_content = f"{content[:-len(_OUTPUT_FOOTER)]}\n\n{block}{_OUTPUT_FOOTER}"
    else:
        new_content = f"{content}\n\n{block}"
    out[-1] = {**last, "content": new_content}
    return out


def apply_structured_context_rules(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Idempotently append static writer rules + structured extraction rules to system.

    Non-mutating and cache-safe: reuses the single static system message prefix.
    """
    out = apply_writer_rules(messages)
    if not out:
        return out
    for msg in out:
        if msg.get("role") == "system":
            if ANRIL_STRUCTURED_CONTEXT_RULES not in msg.get("content", ""):
                msg["content"] = msg.get("content", "") + ANRIL_STRUCTURED_CONTEXT_RULES
            return out
    return [
        {
            "role": "system",
            "content": (ANRIL_WRITER_RULES + ANRIL_STRUCTURED_CONTEXT_RULES).lstrip(),
        },
        *out,
    ]


def _normalize_token(value: str) -> str:
    return " ".join(value.strip().casefold().split())


def _strip_code_fence(text: str) -> str:
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def _extract_json_object(raw: str) -> tuple[Any, str | None]:
    """Strictly parse a top-level JSON value, allowing optional code fences or outer prose.

    Truncated or malformed outer JSON always fails rather than returning a partial inner dict.
    """
    if not isinstance(raw, str):
        return None, f"expected string response, got {type(raw).__name__}"
    stripped = raw.strip()
    if not stripped:
        return None, "empty response"

    candidate = _strip_code_fence(stripped)
    try:
        return json.loads(candidate), None
    except json.JSONDecodeError as direct_err:
        # Fallback: tolerate leading/trailing prose only if the FIRST `{` starts a complete object.
        first_brace = candidate.find("{")
        if first_brace == -1:
            return None, f"no JSON object found: {direct_err.msg}"
        decoder = json.JSONDecoder()
        try:
            obj, end_idx = decoder.raw_decode(candidate, first_brace)
        except json.JSONDecodeError as fallback_err:
            return None, f"malformed or truncated JSON: {fallback_err.msg} at pos {fallback_err.pos}"
        trailing = candidate[end_idx:].strip()
        if trailing and ("{" in trailing or "}" in trailing or "[" in trailing or "]" in trailing):
            return None, "trailing structural characters after JSON object"
        return obj, None


def _clean_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _validate_semantic(
    semantic: Any,
    index: int,
    *,
    allowed_source_ids: set[str] | None,
) -> tuple[dict[str, Any] | None, list[StructuredValidationError]]:
    errors: list[StructuredValidationError] = []
    if not isinstance(semantic, dict):
        errors.append(
            StructuredValidationError(
                index=index,
                code="invalid_semantic_type",
                field="semantic",
                detail=f"expected object, got {type(semantic).__name__}",
            )
        )
        return None, errors

    normalized: dict[str, Any] = {}

    for key in semantic:
        if key not in _SEMANTIC_FIELD_SET:
            errors.append(
                StructuredValidationError(
                    index=index,
                    code="unknown_semantic_field",
                    field=f"semantic.{key}",
                    detail=f"unexpected key {key!r}",
                )
            )

    for key in STRUCTURED_STRING_FIELDS:
        if key not in semantic or semantic[key] is None:
            continue
        val = semantic[key]
        if not isinstance(val, str):
            errors.append(
                StructuredValidationError(
                    index=index,
                    code="invalid_field_type",
                    field=f"semantic.{key}",
                    detail=f"expected string or null, got {type(val).__name__}",
                )
            )
            continue
        cleaned = val.strip()
        if not cleaned:
            errors.append(
                StructuredValidationError(
                    index=index,
                    code="whitespace_filler",
                    field=f"semantic.{key}",
                    detail=f"optional field {key!r} must be omitted or null instead of whitespace-only",
                )
            )
            continue
        normalized[key] = cleaned

    if "evidence_type" in semantic and semantic["evidence_type"] is not None:
        ev = semantic["evidence_type"]
        if not isinstance(ev, str) or ev.strip().lower() not in VALID_EVIDENCE_TYPES:
            errors.append(
                StructuredValidationError(
                    index=index,
                    code="invalid_evidence_type",
                    field="semantic.evidence_type",
                    detail=f"must be one of {sorted(VALID_EVIDENCE_TYPES)}, got {ev!r}",
                )
            )
        else:
            normalized["evidence_type"] = ev.strip().lower()

    if "commitment_status" in semantic and semantic["commitment_status"] is not None:
        cs = semantic["commitment_status"]
        if not isinstance(cs, str) or cs.strip().lower() not in VALID_COMMITMENT_STATUSES:
            errors.append(
                StructuredValidationError(
                    index=index,
                    code="invalid_commitment_status",
                    field="semantic.commitment_status",
                    detail=f"must be one of {sorted(VALID_COMMITMENT_STATUSES)}, got {cs!r}",
                )
            )
        else:
            normalized["commitment_status"] = cs.strip().lower()

    if "negated" in semantic and semantic["negated"] is not None:
        neg = semantic["negated"]
        if not isinstance(neg, bool):
            errors.append(
                StructuredValidationError(
                    index=index,
                    code="invalid_negated",
                    field="semantic.negated",
                    detail=f"expected boolean or null, got {type(neg).__name__}",
                )
            )
        else:
            normalized["negated"] = neg

    if "source_message_ids" in semantic and semantic["source_message_ids"] is not None:
        src_ids = semantic["source_message_ids"]
        if not isinstance(src_ids, list):
            errors.append(
                StructuredValidationError(
                    index=index,
                    code="invalid_source_message_ids",
                    field="semantic.source_message_ids",
                    detail=f"expected list of strings, got {type(src_ids).__name__}",
                )
            )
        else:
            valid_ids: list[str] = []
            for pos, src_id in enumerate(src_ids):
                if not isinstance(src_id, str) or not src_id.strip():
                    errors.append(
                        StructuredValidationError(
                            index=index,
                            code="invalid_source_message_id",
                            field=f"semantic.source_message_ids[{pos}]",
                            detail=f"expected non-empty string, got {src_id!r}",
                        )
                    )
                    continue
                cleaned_id = src_id.strip()
                if allowed_source_ids is not None and cleaned_id not in allowed_source_ids:
                    errors.append(
                        StructuredValidationError(
                            index=index,
                            code="invalid_source_message_id",
                            field=f"semantic.source_message_ids[{pos}]",
                            detail=f"source message id {cleaned_id!r} not in allowed_source_ids",
                        )
                    )
                    continue
                valid_ids.append(cleaned_id)
            if valid_ids:
                normalized["source_message_ids"] = valid_ids

    # Cross-field causal target validation: a stated reason must name its target request/action.
    reason_val = normalized.get("reason", "")
    reason_for_val = normalized.get("reason_for", "")
    if reason_val:
        if not reason_for_val:
            errors.append(
                StructuredValidationError(
                    index=index,
                    code="reason_missing_target",
                    field="semantic.reason_for",
                    detail="reason is set without reason_for specifying which request/action it explains",
                )
            )
        else:
            rf_norm = _normalize_token(reason_for_val)
            if rf_norm not in VALID_REASON_FOR_ENUM:
                person_names = {
                    _normalize_token(normalized[role_key])
                    for role_key in _PERSON_ROLE_FIELDS
                    if role_key in normalized
                }
                if rf_norm in person_names:
                    errors.append(
                        StructuredValidationError(
                            index=index,
                            code="reason_for_is_bare_person",
                            field="semantic.reason_for",
                            detail=(
                                f"reason_for {reason_for_val!r} matches a bare person role name "
                                "instead of a request, action, or enum value"
                            ),
                        )
                    )

    # High-precision cross-field incompatibility checks.
    rf_norm = _normalize_token(reason_for_val) if reason_for_val else ""
    req_owner_val = normalized.get("request_owner", "")
    if rf_norm == "user_request" and req_owner_val and not _USER_WORD_RE.search(req_owner_val):
        errors.append(
            StructuredValidationError(
                index=index,
                code="incompatible_fields",
                field="semantic.reason_for",
                detail=(
                    f"reason_for is 'user_request' but request_owner {req_owner_val!r} "
                    "does not refer to the user"
                ),
            )
        )

    commitment_val = normalized.get("commitment_status", "")
    uncertainty_val = normalized.get("uncertainty", "")
    if (
        commitment_val == "confirmed"
        and uncertainty_val
        and _UNCONFIRMED_UNCERTAINTY_RE.search(uncertainty_val)
    ):
        errors.append(
            StructuredValidationError(
                index=index,
                code="incompatible_fields",
                field="semantic.commitment_status",
                detail=(
                    f"commitment_status is 'confirmed' but uncertainty {uncertainty_val!r} "
                    "states it is unconfirmed/tentative/cancelled"
                ),
            )
        )

    return normalized, errors


def _validate_links(
    item: dict[str, Any],
    index: int,
) -> tuple[list[str] | None, dict[str, str] | None, list[StructuredValidationError]]:
    errors: list[StructuredValidationError] = []
    linked_ids: list[str] | None = None
    link_relations: dict[str, str] | None = None

    if "linked_memory_ids" in item and item["linked_memory_ids"] is not None:
        raw_links = item["linked_memory_ids"]
        if not isinstance(raw_links, list):
            errors.append(
                StructuredValidationError(
                    index=index,
                    code="invalid_linked_memory_ids",
                    field="linked_memory_ids",
                    detail=f"expected list of strings, got {type(raw_links).__name__}",
                )
            )
        else:
            cleaned_links: list[str] = []
            for pos, lid in enumerate(raw_links):
                if not isinstance(lid, str) or not lid.strip():
                    errors.append(
                        StructuredValidationError(
                            index=index,
                            code="invalid_linked_memory_ids",
                            field=f"linked_memory_ids[{pos}]",
                            detail=f"expected non-empty string, got {lid!r}",
                        )
                    )
                else:
                    cleaned_links.append(lid.strip())
            linked_ids = cleaned_links

    if "link_relations" in item and item["link_relations"] is not None:
        raw_rels = item["link_relations"]
        if not isinstance(raw_rels, dict):
            errors.append(
                StructuredValidationError(
                    index=index,
                    code="invalid_link_relations",
                    field="link_relations",
                    detail=f"expected object mapping id->relation, got {type(raw_rels).__name__}",
                )
            )
        else:
            cleaned_rels: dict[str, str] = {}
            for lid, rel in raw_rels.items():
                if not isinstance(lid, str) or not lid.strip():
                    errors.append(
                        StructuredValidationError(
                            index=index,
                            code="invalid_link_relations",
                            field="link_relations",
                            detail=f"link_relations key must be non-empty string, got {lid!r}",
                        )
                    )
                    continue
                if not isinstance(rel, str) or rel.strip().lower() not in VALID_LINK_RELATIONS:
                    errors.append(
                        StructuredValidationError(
                            index=index,
                            code="invalid_link_relations",
                            field=f"link_relations.{lid}",
                            detail=f"relation must be one of {sorted(VALID_LINK_RELATIONS)}, got {rel!r}",
                        )
                    )
                    continue
                cleaned_rels[lid.strip()] = rel.strip().lower()
            link_relations = cleaned_rels

    has_invalid_link_list = any(
        err.code == "invalid_linked_memory_ids" and err.field == "linked_memory_ids"
        for err in errors
    )
    if link_relations and not has_invalid_link_list:
        allowed_linked = set(linked_ids or [])
        for lid in link_relations:
            if lid not in allowed_linked:
                errors.append(
                    StructuredValidationError(
                        index=index,
                        code="orphan_link_relation",
                        field=f"link_relations.{lid}",
                        detail=(
                            f"link_relations key {lid!r} is missing from linked_memory_ids"
                        ),
                    )
                )

    return linked_ids, link_relations, errors


def render_semantic_memory_text(
    semantic: dict[str, Any] | None,
    *,
    fallback_text: str = "",
) -> str:
    """Deterministically convert validated `semantic` slots into unambiguous Mem0 text.

    Zero LLM calls. If both `semantic` (with substantive slots) and `fallback_text`
    exist, renders canonical text from `semantic` so no slot distinction can be dropped.
    """
    fallback = _clean_str(fallback_text)
    if not semantic or not isinstance(semantic, dict):
        return fallback

    actor = _clean_str(semantic.get("actor"))
    action = _clean_str(semantic.get("action"))
    request_owner = _clean_str(semantic.get("request_owner"))
    recipient = _clean_str(semantic.get("recipient"))
    beneficiary = _clean_str(semantic.get("beneficiary"))
    supporting_fact = _clean_str(semantic.get("supporting_fact"))
    reason = _clean_str(semantic.get("reason"))
    reason_for = _clean_str(semantic.get("reason_for"))
    evidence_type = _clean_str(semantic.get("evidence_type")).lower()
    uncertainty = _clean_str(semantic.get("uncertainty"))
    condition = _clean_str(semantic.get("condition"))
    commitment_status = _clean_str(semantic.get("commitment_status")).lower()
    negated = semantic.get("negated") is True

    has_substantive = any(
        (
            actor,
            action,
            request_owner,
            recipient,
            beneficiary,
            supporting_fact,
            reason,
            reason_for,
            uncertainty,
            condition,
            negated,
            evidence_type in _NON_DEFAULT_EVIDENCE_BADGES,
            bool(commitment_status and commitment_status != "confirmed"),
        )
    )
    if not has_substantive:
        return fallback

    badges: list[str] = []
    if evidence_type in _NON_DEFAULT_EVIDENCE_BADGES:
        badges.append(f"[{evidence_type}]")
    if negated:
        badges.append("[NEGATED]")

    used_supporting_as_core = False
    if actor and action:
        core = f"{actor}: {action}"
    elif action:
        core = action
    elif supporting_fact:
        core = supporting_fact
        used_supporting_as_core = True
    elif actor and fallback:
        core = f"{actor}: {fallback}"
    elif fallback:
        core = fallback
    elif actor:
        core = actor
    else:
        core = ""

    clauses: list[str] = []
    if core:
        clauses.append(core)
    if request_owner:
        clauses.append(f"requested by {request_owner}")
    if recipient:
        clauses.append(f"recipient: {recipient}")
    if beneficiary:
        clauses.append(f"beneficiary: {beneficiary}")
    if supporting_fact and not used_supporting_as_core:
        clauses.append(f"supporting fact: {supporting_fact}")
    if reason:
        if reason_for:
            clauses.append(f"reason for {reason_for}: {reason}")
        else:
            clauses.append(f"reason: {reason}")
    elif reason_for:
        clauses.append(f"reason target: {reason_for}")
    if condition:
        clauses.append(f"condition: {condition}")
    if commitment_status and commitment_status != "confirmed":
        clauses.append(f"status: {commitment_status}")
    if uncertainty:
        clauses.append(f"uncertainty: {uncertainty}")

    body = "; ".join(clauses)
    if badges and body:
        return f"{' '.join(badges)} {body}"
    if badges:
        return " ".join(badges)
    return body


def validate_and_convert_structured_response(
    raw: str,
    *,
    allowed_source_ids: set[str] | None = None,
    default_source_id: str | None = None,
) -> StructuredParseResult:
    """Strictly parse, validate, and convert a `structured_context` LLM JSON response.

    Never silently accepts malformed JSON, ordinary text-only items, or items with
    schema/causal errors. Converted items keep `"semantic"` for Stage 3/runner audit;
    Mem0 Qdrant persists the deterministically rendered `text` in Stage 4.
    """
    raw_preserved = raw if isinstance(raw, str) else repr(raw)
    stats = _empty_stats()

    payload, parse_err = _extract_json_object(raw)
    if parse_err is not None:
        stats["validation_failed"] = 1
        return StructuredParseResult(
            ok=False,
            errors=[
                StructuredValidationError(
                    index=-1,
                    code="invalid_json",
                    field="$",
                    detail=parse_err,
                )
            ],
            stats=stats,
            raw_response=raw_preserved,
        )

    if not isinstance(payload, dict) or not isinstance(payload.get("memory"), list):
        stats["validation_failed"] = 1
        return StructuredParseResult(
            ok=False,
            errors=[
                StructuredValidationError(
                    index=-1,
                    code="missing_memory_list",
                    field="memory",
                    detail="top-level JSON must be an object with a list under 'memory'",
                )
            ],
            stats=stats,
            raw_response=raw_preserved,
        )

    memory_list = payload["memory"]
    if not memory_list:
        stats["valid_empty"] = 1
        return StructuredParseResult(
            ok=True,
            items=[],
            raw_items=[],
            errors=[],
            item_reports=[],
            stats=stats,
            raw_response=raw_preserved,
        )

    raw_items: list[dict[str, Any]] = []
    converted_items: list[dict[str, Any]] = []
    all_errors: list[StructuredValidationError] = []
    item_reports: list[StructuredItemReport] = []

    for idx, entry in enumerate(memory_list):
        if not isinstance(entry, dict):
            err = StructuredValidationError(
                index=idx,
                code="invalid_item_type",
                field="$",
                detail=f"expected object, got {type(entry).__name__}",
            )
            all_errors.append(err)
            item_reports.append(
                StructuredItemReport(
                    index=idx,
                    item_id=None,
                    classification="validation_failed",
                    errors=[err],
                )
            )
            stats["validation_failed"] += 1
            continue

        raw_entry = dict(entry)
        raw_items.append(raw_entry)
        item_errors: list[StructuredValidationError] = []

        item_id = entry.get("id")
        clean_item_id: str | None = None
        if not isinstance(item_id, str) or not item_id.strip():
            item_errors.append(
                StructuredValidationError(
                    index=idx,
                    code="invalid_id",
                    field="id",
                    detail=f"expected non-empty string id, got {item_id!r}",
                )
            )
        else:
            clean_item_id = item_id.strip()

        attributed_to: str | None = None
        if "attributed_to" in entry and entry["attributed_to"] is not None:
            attr_val = entry["attributed_to"]
            if not isinstance(attr_val, str) or not attr_val.strip():
                item_errors.append(
                    StructuredValidationError(
                        index=idx,
                        code="invalid_attributed_to",
                        field="attributed_to",
                        detail=f"expected non-empty string or null, got {attr_val!r}",
                    )
                )
            else:
                attributed_to = attr_val.strip()

        raw_text = ""
        if "text" in entry and entry["text"] is not None:
            if not isinstance(entry["text"], str):
                item_errors.append(
                    StructuredValidationError(
                        index=idx,
                        code="invalid_text",
                        field="text",
                        detail=f"expected string or null, got {type(entry['text']).__name__}",
                    )
                )
            elif not entry["text"].strip():
                item_errors.append(
                    StructuredValidationError(
                        index=idx,
                        code="whitespace_filler",
                        field="text",
                        detail="optional field 'text' must be omitted or null instead of whitespace-only",
                    )
                )
            else:
                raw_text = entry["text"].strip()

        linked_ids, link_relations, link_errors = _validate_links(entry, idx)
        item_errors.extend(link_errors)

        normalized_semantic: dict[str, Any] | None = None
        if "semantic" in entry and entry["semantic"] is not None:
            normalized_semantic, sem_errors = _validate_semantic(
                entry["semantic"],
                idx,
                allowed_source_ids=allowed_source_ids,
            )
            item_errors.extend(sem_errors)

        has_action = bool(normalized_semantic and _clean_str(normalized_semantic.get("action")))
        has_supporting = bool(
            normalized_semantic and _clean_str(normalized_semantic.get("supporting_fact"))
        )
        has_core_slot = has_action or has_supporting
        has_other_semantic = bool(
            normalized_semantic
            and any(k != "source_message_ids" for k in normalized_semantic)
        )

        # Classify text-only items BEFORE any default_source_id auto-population so
        # auto-populated source_message_ids can never disguise an unstructured item.
        if item_errors:
            all_errors.extend(item_errors)
            item_reports.append(
                StructuredItemReport(
                    index=idx,
                    item_id=clean_item_id,
                    classification="validation_failed",
                    errors=item_errors,
                    raw_item=raw_entry,
                )
            )
            stats["validation_failed"] += 1
            continue

        if not has_core_slot:
            if raw_text and not has_other_semantic:
                err = StructuredValidationError(
                    index=idx,
                    code="text_only_unstructured",
                    field="semantic",
                    detail=(
                        "item contains only 'text' with no substantive semantic fields "
                        "(semantic.action or semantic.supporting_fact)"
                    ),
                )
                item_errors.append(err)
                all_errors.append(err)
                item_reports.append(
                    StructuredItemReport(
                        index=idx,
                        item_id=clean_item_id,
                        classification="text_only",
                        missing_fields=["action_or_supporting_fact", "evidence_type"],
                        errors=item_errors,
                        raw_item=raw_entry,
                    )
                )
                stats["text_only"] += 1
            elif raw_text:
                err = StructuredValidationError(
                    index=idx,
                    code="missing_core_semantic_slot",
                    field="semantic",
                    detail="semantic object must include 'action' or 'supporting_fact'",
                )
                item_errors.append(err)
                all_errors.append(err)
                item_reports.append(
                    StructuredItemReport(
                        index=idx,
                        item_id=clean_item_id,
                        classification="validation_failed",
                        missing_fields=["action_or_supporting_fact"],
                        errors=item_errors,
                        raw_item=raw_entry,
                    )
                )
                stats["validation_failed"] += 1
            else:
                err = StructuredValidationError(
                    index=idx,
                    code="missing_action_and_text",
                    field="text",
                    detail="item must have non-empty 'text', 'semantic.action', or 'semantic.supporting_fact'",
                )
                item_errors.append(err)
                all_errors.append(err)
                item_reports.append(
                    StructuredItemReport(
                        index=idx,
                        item_id=clean_item_id,
                        classification="validation_failed",
                        missing_fields=["action_or_supporting_fact"],
                        errors=item_errors,
                        raw_item=raw_entry,
                    )
                )
                stats["validation_failed"] += 1
            continue

        assert normalized_semantic is not None
        assert clean_item_id is not None

        # Recommended metadata check (never forces irrelevant actor/motive on simple facts/preferences).
        missing_fields: list[str] = []
        if not _clean_str(normalized_semantic.get("evidence_type")):
            missing_fields.append("evidence_type")
        rf_norm = _normalize_token(_clean_str(normalized_semantic.get("reason_for")))
        if rf_norm == "user_request" and not _clean_str(normalized_semantic.get("request_owner")):
            missing_fields.append("request_owner")
        if rf_norm == "third_party_action" and not _clean_str(normalized_semantic.get("actor")):
            missing_fields.append("actor")

        classification = "fully_structured" if not missing_fields else "partially_structured"

        # Attach caller-supplied default source ID only when grounded and absent.
        if (
            default_source_id
            and isinstance(default_source_id, str)
            and default_source_id.strip()
            and (allowed_source_ids is None or default_source_id.strip() in allowed_source_ids)
            and "source_message_ids" not in normalized_semantic
        ):
            normalized_semantic = {
                **normalized_semantic,
                "source_message_ids": [default_source_id.strip()],
            }

        try:
            rendered_text = render_semantic_memory_text(normalized_semantic, fallback_text=raw_text)
            if not _clean_str(rendered_text):
                raise ValueError("rendered text is empty")
        except Exception as exc:
            logger.exception("structured_writer conversion_failed at index=%d", idx)
            err = StructuredValidationError(
                index=idx,
                code="conversion_failed",
                field="text",
                detail=f"render_semantic_memory_text failed: {type(exc).__name__}: {exc}",
            )
            item_errors.append(err)
            all_errors.append(err)
            item_reports.append(
                StructuredItemReport(
                    index=idx,
                    item_id=clean_item_id,
                    classification="conversion_failed",
                    missing_fields=missing_fields,
                    errors=item_errors,
                    raw_item=raw_entry,
                )
            )
            stats["conversion_failed"] += 1
            continue

        converted: dict[str, Any] = {
            "id": clean_item_id,
            "text": rendered_text,
        }
        if attributed_to is not None:
            converted["attributed_to"] = attributed_to
        if linked_ids is not None:
            converted["linked_memory_ids"] = linked_ids
        if link_relations is not None:
            converted["link_relations"] = link_relations
        converted["semantic"] = normalized_semantic
        converted_items.append(converted)
        item_reports.append(
            StructuredItemReport(
                index=idx,
                item_id=clean_item_id,
                classification=classification,
                missing_fields=missing_fields,
                raw_item=raw_entry,
                converted_item=converted,
            )
        )
        stats[classification] += 1

    return StructuredParseResult(
        ok=len(all_errors) == 0,
        items=converted_items,
        raw_items=raw_items,
        errors=all_errors,
        item_reports=item_reports,
        stats=stats,
        raw_response=raw_preserved,
    )


def schema_summary() -> dict[str, Any]:
    """Return static prompt footprint, schema field list, and token budget recommendation."""
    structured_chars = len(ANRIL_STRUCTURED_CONTEXT_RULES)
    combined_chars = len(ANRIL_WRITER_RULES) + structured_chars
    return {
        "mode": "structured_context",
        "structured_rules_chars": structured_chars,
        "estimated_structured_rules_tokens": math.ceil(structured_chars / 4),
        "combined_rules_chars": combined_chars,
        "estimated_combined_rules_tokens": math.ceil(combined_chars / 4),
        "semantic_fields": list(SEMANTIC_FIELDS),
        "classifications": list(STRUCTURED_CLASSIFICATIONS),
        "valid_evidence_types": sorted(VALID_EVIDENCE_TYPES),
        "valid_commitment_statuses": sorted(VALID_COMMITMENT_STATUSES),
        "valid_reason_for_enum": sorted(VALID_REASON_FOR_ENUM),
        "valid_link_relations": sorted(VALID_LINK_RELATIONS),
        "recommended_max_tokens": STRUCTURED_MAX_TOKENS,
    }


__all__ = [
    "ANRIL_STRUCTURED_CONTEXT_RULES",
    "SEMANTIC_FIELDS",
    "STRUCTURED_CLASSIFICATIONS",
    "STRUCTURED_MAX_TOKENS",
    "STRUCTURED_STRING_FIELDS",
    "VALID_COMMITMENT_STATUSES",
    "VALID_EVIDENCE_TYPES",
    "VALID_REASON_FOR_ENUM",
    "StructuredItemReport",
    "StructuredParseResult",
    "StructuredValidationError",
    "append_structured_turn_pair",
    "append_turn_pair",
    "apply_structured_context_rules",
    "format_structured_turn_pair_block",
    "format_turn_pair_block",
    "render_semantic_memory_text",
    "schema_summary",
    "validate_and_convert_structured_response",
]
