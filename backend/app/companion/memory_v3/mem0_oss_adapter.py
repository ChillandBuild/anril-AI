"""Isolated benchmark adapter wrapping the REAL `mem0ai` OSS engine (v2.2.1).

Strictly for offline/sandbox benchmarking — NOT wired into production routing or
`backend/requirements.txt`. Keeps the existing `Mem0OfflineAdapter` stub untouched.

Safety & isolation guarantees:
- Forces `MEM0_TELEMETRY=false` BEFORE importing `mem0` AND sets module-level flags `False`.
- Never instantiates OpenAI LLM or embedding defaults; `OPENAI_API_KEY` is never read.
- Uses an isolated local Qdrant path + isolated SQLite `history.db` (never `~/.mem0/history.db`).
- Encodes full Anril `Scope` (`namespace`, `tenant_id`, `user_id`, `profile_id`, `agent_id`)
  into Mem0's `(user_id, agent_id)` AND verifies `metadata.anril_scope_prefix` on every
  read/update/forget/explain.
- Scrubs deleted plaintext rows from Mem0's SQLite `history.db` on `forget()`, because raw
  `mem0.Memory.delete()` leaves `old_memory`/`new_memory` text inside `history`!
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import tempfile
import threading
import uuid
from collections import defaultdict, deque
from datetime import datetime
from typing import Any, Callable

# MUST precede any mem0 import so PostHog telemetry is never initialized.
os.environ["MEM0_TELEMETRY"] = "false"

from app.companion.memory_v3.contracts import (
    AmbiguityState,
    EngineCapabilities,
    ForgetResult,
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    ProviderUnavailableError,
    Provenance,
    RetrievalCandidate,
    RetrievalResult,
    Scope,
    ScopeError,
    Sensitivity,
    utcnow,
)
from app.companion.memory_v3.memory_search import Embedder, LocalFakeEmbedder

# Lazy-loaded mem0 handles (only imported when Mem0OssAdapter is instantiated).
_MEM0_IMPORT_LOCK = threading.Lock()
_DEFAULT_EMBED_DIMS = 128

# Explicit gap matrix comparing Mem0 OSS 2.2.1 native capabilities vs Anril needs.
MEM0_OSS_FEATURE_GAPS: dict[str, dict[str, str]] = {
    "semantic_vector_search": {"native": "yes", "note": "Local Qdrant cosine search works out of the box."},
    "bm25_hybrid_search": {"native": "optional_extra", "note": "Disabled unless fastembed (`mem0ai[extras]`) is installed."},
    "entity_lemma_boost": {"native": "optional_extra", "note": "Disabled unless spaCy (`mem0ai[nlp]`) is installed."},
    "expiration_date": {"native": "yes", "note": "Native `expiration_date` + `show_expired=False` filtering."},
    "score_explain": {"native": "yes", "note": "Native `search(..., explain=True)` returns `score_details`."},
    "history_audit": {"native": "yes_with_privacy_gap", "note": "Stores ADD/UPDATE/DELETE in SQLite; raw delete() keeps plaintext unless scrubbed."},
    "hard_delete_scrub": {"native": "wrapper_required", "note": "Adapter explicitly purges SQLite history rows on forget()."},
    "multi_tenant_profile_scope": {"native": "wrapper_required", "note": "Encodes namespace/tenant/user/profile into user_id + metadata double-check."},
    "tentative_unknown_ownership": {"native": "no", "note": "Not native; requires Anril wrapper metadata + filtering."},
    "delivery_gated_clarification": {"native": "no", "note": "Not native; requires Anril wrapper."},
    "safety_ttl_urgent_bypass": {"native": "no", "note": "Not native; urgent safety lookup must bypass vector search."},
    "versioned_clash_notes": {
        "native": "no",
        "note": (
            "Mem0 OSS 2.2.1 is ADD-only and drops linked_memory_ids; adapter captures lineage + "
            "relation types deterministically. Note: anril_subject is populated on save(..., subject=...) "
            "and not yet emitted by ingest_messages() infer=True."
        ),
    },
    "birth_chart_invalidation": {"native": "no", "note": "Client-specific AstroTamil workflow stays in Anril wrapper."},
    "custom_event_timestamp": {"native": "cloud_only", "note": "OSS SDK rejects `timestamp` on add(); adapter tracks `anril_observed_at` in metadata."},
}

LLMCallable = Callable[[list[dict[str, str]]], str]

# Static, client-agnostic extraction rules appended to the END of Mem0's static system prompt
# so OpenRouter/provider prompt caching remains intact after a single cache write.
ANRIL_WRITER_RULES = """

## Anril Accuracy & Ownership Rules (Multilingual)

Apply these rules strictly to every extraction from New Messages:

1. **Speaker, recipient, and action responsibility**:
   - Preserve exact actor roles: who performed an action, who offered or promised to act, who will check or confirm something, and who received an action.
   - Pay close attention to reported speech and fused quotative/indirect-speech verb endings across languages (including Tamil, Tanglish, Hindi, and other agglutinative or code-switched speech). Never turn "someone said they would check/do X" into "User is checking/doing X".
   - Preserve commitment strength and qualifiers: distinguish confirmed decisions from tentative offers, unconfirmed plans, hopes, and approximate quantities (e.g., "about 1-2", "not confirmed yet", "may").
   - When the user instructs how replies should be phrased or formatted, preserve who is speaking to whom.

2. **Pronouns, omitted subjects, and genuine ambiguity**:
   - When New Messages contains an omitted subject or a polite/honorific third-person or gender-neutral pronoun shared across multiple people, resolve it using the **most recent compatible referent** in Last k Messages — do NOT jump back to an older entity merely because it appears prominently in Existing Memories.
   - Do NOT copy an unverified name from an earlier extracted memory if New Messages does not name that person.
   - If two or more prior people remain genuinely plausible, keep the referent explicitly neutral/uncertain (e.g., "the person just discussed") rather than guessing a name.
   - Do NOT infer gender, age, date, occasion, or motive unless explicitly stated in New Messages.

3. **Cross-turn rationale, intention, negation, and conditions**:
   - When New Messages is a direct follow-up giving a reason, purpose, condition, or clarification for the immediately preceding message (including omitted-subject purpose clauses), attach that rationale to the **user's request, preference, or statement** from that preceding turn. Do NOT reassign the reason to a third party's own habit or statement mentioned inside the follow-up.
   - Preserve negations, self-corrections, and conditions/dependencies accurately without inverting meaning.

4. **Strict source grounding (no context leakage)**:
   - Extract facts ONLY from New Messages. Never re-extract facts that appear solely in Last k Messages or Existing Memories.
   - Do NOT add speculative connections or extra details from Existing Memories that New Messages did not state.

5. **Typed memory links (`link_relations`)**:
   - Keep `linked_memory_ids` for exact same-entity/same-fact links using only IDs from Existing Memories.
   - Whenever you include `linked_memory_ids`, also include an optional `"link_relations"` object mapping each linked ID string to one of:
     - `"correction"`: explicitly corrects an inaccurate earlier fact about the SAME person/subject
     - `"update"`: confirmed new status or decision superseding an earlier state of the SAME person/subject
     - `"temporary"`: short-term or one-off change/visit that does NOT permanently replace the baseline fact
     - `"conflict"`: contradicts an earlier fact without confirmation of which is true (keep both unresolved)
     - `"related"`: same entity/topic or additional detail that does NOT supersede the earlier fact
   - Never mark a link as `"correction"` or `"update"` if it concerns a different person or subject.

6. **Script consistency**:
   - When the user writes consistently in a non-Latin script, keep extracted memories in that same script rather than switching languages mid-conversation."""

# Static, client-agnostic rules for the opt-in `bounded_context` writer mode.
# Appended after ANRIL_WRITER_RULES in the static system message so prefix caching stays intact.
VALID_WRITER_MODES = frozenset(
    {"baseline", "enhanced", "bounded_context", "bounded_context_v2", "structured_context"}
)
_TURN_PAIR_MARKER = "## Turn Pair (Bounded Context — Reference vs New Evidence)"
_FINAL_OUTPUT_FOOTER_RE = re.compile(r"\n\n# Output:\Z")

ANRIL_BOUNDED_CONTEXT_RULES = """

## Anril Bounded Context & Turn-Pair Rules

When the user prompt ends with a `## Turn Pair (Bounded Context — Reference vs New Evidence)` section, follow these rules inside this single extraction call:

1. **Strict boundary (no duplicate writes)**:
   - `### Immediately Preceding Message` is **CONTEXT ONLY**. Never extract it again or emit a duplicate memory from it.
   - `### Current Message` is the **ONLY** source of new evidence to extract.
   - `Last k Messages` and `Existing Memories` remain available for earlier context (for example, when the current message explicitly switches back to an older subject).

2. **Separate four slots before writing each memory**:
   - **Actor**: who actually performs, offers, promises, or is constrained to do the action (preserving reported speech and indirect-speech verb endings).
   - **Request owner**: who made a request or preference, and who is expected to follow it.
   - **Reason / purpose**: identify explicitly whether a stated reason explains:
     (a) the request or preference in the immediately preceding message, OR
     (b) a third party's own separate action or habit stated in the current message.
     Never shift a reason that explains the immediately preceding request onto a third party's own habit. Equally, when a reason truly belongs to a third party, keep it owned by that third party.
   - **Uncertainty**: preserve what remains unconfirmed, conditional, or genuinely ambiguous. Do not generalize a single occurrence into a recurring pattern, and do not add unstated instructions or prohibitions.

3. **Subject shift & reference resolution**:
   - Resolve pronouns and omitted subjects against the most recent compatible referent in `Immediately Preceding Message` first — do NOT override a newly introduced compatible subject using an older or unrelated item from `Existing Memories`.
   - Use `Last k Messages` / `Existing Memories` when the current message explicitly refers or switches back to an older subject.
   - If two or more prior people remain genuinely plausible (ambiguous), retain uncertainty explicitly (e.g., "the person referred to") without inventing a name, relationship, or motive.
   - Do NOT import unrelated facts or details from `Existing Memories` into the new memory."""

VALID_LINK_RELATIONS = frozenset({"correction", "update", "temporary", "conflict", "related", "linked"})
_TYPED_EXPAND_RELATIONS = frozenset({"correction", "update", "temporary", "conflict"})
_SUPERSEDING_RELATIONS = frozenset({"correction", "update"})

# Generic multilingual cues (no client/domain/benchmark terms).
# Tightened to avoid firing on ordinary current-state queries (e.g. "How old is...", "call before Friday").
_HISTORICAL_QUERY_RE = re.compile(
    r"\b(?:what did (?:i|we) (?:say|think|mention|report|plan) (?:earlier|before|originally|previously)|"
    r"(?:earlier|previous|original|initial|old|former) (?:count|value|version|name|plan|status|date|time|number|note|answer|report)|"
    r"before the (?:correction|update|change)|used to (?:be|say|think|have)|originally|previously|"
    r"(?:munnadi|modhalla|mudhalla)\s+(?:naan\s+)?(?:enna|solli|sonn|irundh)|palaya\s+(?:kanakku|peru|plan|details?|value|number))\b"
    r"|முன்பு\s+(?:சொன்ன|நினைத்த|இருந்த)|முன்னாடி\s+(?:சொன்ன|இருந்த)|ஆரம்பத்தில்|பழைய\s+(?:கணக்கு|பெயர்|திட்டம்|நிலை)",
    re.I,
)
_UPDATE_CUE_RE = re.compile(
    r"\b(?:corrected|correction|no longer|instead of|changed (?:from|to|his|her|their|the)|"
    r"misheard|misread|misremember\w*|clarified|handed (?:\w+ )?over|"
    r"actual (?:total|count|name|number|value|date|time) (?:is|was)|"
    r"postponed|cancelled|rescheduled|turned out to be|is now|updated to|switched (?:from|to)|wrong(?:ly)?)\b"
    r"|தெளிவுபடுத்த|மாற்றி(?:ய|னார்|னாள்|யது|க்கொண்)|திருத்த|தவறாக|புரிந்துகொண்ட|ஒத்திவைக்க|தள்ளிப்போ|ரத்து|இனி இல்லை"
    r"|\b(?:maathi(?:t|tt|n|r)\w*|thapp(?:a|u)\w*|(?:vanthu|vandhu)duch\w*|change pann\w*|cancel pann\w*)\b",
    re.I,
)
_EXISTING_MEMORIES_RE = re.compile(r"## Existing Memories\n(.*?)(?:\n\n## |\Z)", re.S)


def apply_writer_rules(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Idempotently append static Anril writer rules to the system prompt (cache-friendly)."""
    out = [dict(m) for m in messages]
    if not out:
        return out
    for msg in out:
        if msg.get("role") == "system":
            if ANRIL_WRITER_RULES not in msg.get("content", ""):
                msg["content"] = msg.get("content", "") + ANRIL_WRITER_RULES
            return out
    return [{"role": "system", "content": ANRIL_WRITER_RULES.lstrip()}, *out]


def apply_bounded_context_rules(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Idempotently append static writer rules + bounded-context turn-pair rules to system."""
    out = apply_writer_rules(messages)
    if not out:
        return out
    for msg in out:
        if msg.get("role") == "system":
            if ANRIL_BOUNDED_CONTEXT_RULES not in msg.get("content", ""):
                msg["content"] = msg.get("content", "") + ANRIL_BOUNDED_CONTEXT_RULES
            return out
    return [{"role": "system", "content": (ANRIL_WRITER_RULES + ANRIL_BOUNDED_CONTEXT_RULES).lstrip()}, *out]


def format_turn_pair_block(
    previous_message: dict[str, str] | None,
    current_message: dict[str, str],
) -> str:
    """Render the bounded immediate turn pair with explicit roles and extraction boundaries."""
    if previous_message and str(previous_message.get("content") or "").strip():
        prev_role = str(previous_message.get("role") or "user").strip()
        prev_content = str(previous_message.get("content") or "")
        prev_body = f"role: {prev_role}\ncontent: {prev_content}"
    else:
        prev_body = "(none — first message in conversation)"
    curr_role = str(current_message.get("role") or "user").strip()
    curr_content = str(current_message.get("content") or "")
    return (
        f"{_TURN_PAIR_MARKER}\n"
        f"### Immediately Preceding Message (CONTEXT ONLY — DO NOT EXTRACT OR DUPLICATE)\n"
        f"{prev_body}\n"
        f"### Current Message (ONLY SOURCE OF NEW EVIDENCE TO EXTRACT)\n"
        f"role: {curr_role}\n"
        f"content: {curr_content}"
    )


def append_turn_pair(
    messages: list[dict[str, str]],
    *,
    previous_message: dict[str, str] | None,
    current_message: dict[str, str],
) -> list[dict[str, str]]:
    """Idempotently insert the bounded Turn Pair immediately before the final `# Output:` footer.

    Uses literal suffix slicing (never `re.sub` replacement strings) so backslashes and regex
    group escapes in untrusted message content are preserved verbatim.
    """
    out = [dict(m) for m in messages]
    if not out:
        return out
    last = out[-1]
    if last.get("role") != "user":
        return out
    content = str(last.get("content") or "")
    # Check idempotency strictly in the generated footer after `## Current Date` (never raw user text).
    tail_idx = content.rfind("## Current Date")
    footer_zone = content[tail_idx:] if tail_idx != -1 else content[-len(_TURN_PAIR_MARKER) - 64 :]
    if _TURN_PAIR_MARKER in footer_zone:
        return out
    block = format_turn_pair_block(previous_message, current_message)
    suffix = "\n\n# Output:"
    if content.endswith(suffix):
        new_content = f"{content[:-len(suffix)]}\n\n{block}{suffix}"
    else:
        new_content = f"{content}\n\n{block}"
    out[-1] = {**last, "content": new_content}
    return out


def is_historical_query(query: str) -> bool:
    """Detect whether a user query explicitly asks about an earlier/superseded state."""
    return bool(_HISTORICAL_QUERY_RE.search(query or ""))


def _has_update_cue(text: str) -> bool:
    return bool(_UPDATE_CUE_RE.search(text or ""))


def _parse_existing_memories_block(messages: list[dict[str, str]]) -> dict[str, str]:
    """Parse Mem0's serialized `## Existing Memories` JSON list into `{idx_str: text}`."""
    if not messages:
        return {}
    user_text = str(messages[-1].get("content") or "")
    match = _EXISTING_MEMORIES_RE.search(user_text)
    if not match:
        return {}
    try:
        parsed = json.loads(match.group(1).strip())
    except Exception:
        return {}
    if not isinstance(parsed, list):
        return {}
    out: dict[str, str] = {}
    for entry in parsed:
        if isinstance(entry, dict) and entry.get("id") is not None and isinstance(entry.get("text"), str):
            out[str(entry["id"])] = entry["text"]
    return out


def _strip_code_fences(raw: str) -> str:
    txt = str(raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.I)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def _parse_llm_memory_items(raw: str) -> list[dict[str, Any]]:
    txt = _strip_code_fences(raw)
    if not txt:
        return []
    data = None
    try:
        data = json.loads(txt, strict=False)
    except Exception:
        # Match Mem0 OSS extract_json() fallback for prose-wrapped JSON so links are never dropped.
        try:
            from mem0.memory.utils import extract_json

            extracted = extract_json(txt)
            if extracted:
                data = json.loads(extracted, strict=False)
        except Exception:
            start = txt.find("{")
            end = txt.rfind("}")
            if start != -1 and end > start:
                try:
                    data = json.loads(txt[start : end + 1], strict=False)
                except Exception:
                    return []
    items = data.get("memory") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return [it for it in items if isinstance(it, dict) and isinstance(it.get("text"), str)]


def _subjects_compatible(old_rec: MemoryRecord, new_rec: MemoryRecord) -> bool:
    """Block supersession when both records carry explicit, different subjects."""
    s_old = (old_rec.subject or "").strip().casefold()
    s_new = (new_rec.subject or "").strip().casefold()
    if s_old and s_new and s_old != s_new:
        return False
    return True


def _effective_relation(raw_rel: str, new_text: str) -> str:
    rel = (raw_rel or "linked").strip().lower()
    if rel not in VALID_LINK_RELATIONS:
        rel = "linked"
    if rel == "linked" and _has_update_cue(new_text):
        return "update"
    return rel


def assemble_with_links(
    primary: list[RetrievalCandidate],
    query: str,
    *,
    lookup_record: Callable[[str], MemoryRecord | None],
    reverse_links: dict[str, list[tuple[str, str]]],
    token_budget: int = 800,
    max_companions: int = 6,
    max_depth: int = 3,
    max_untyped_fanout: int = 4,
    include_restricted: bool = False,
) -> tuple[list[RetrievalCandidate], str, int, bool, int]:
    """Deterministically expand correction/update/conflict/temporary links, enforce token budget
    in relevance order (never splitting pairs or emitting orphaned superseded facts), then format
    chronologically with status tags.

    Returns `(selected_candidates, context_text, token_estimate, truncated, total_available)`.
    """
    historical = is_historical_query(query)
    # Rank primary candidates by relevance descending (tie-break: newer first).
    ranked_primary = sorted(
        primary,
        key=lambda c: (-c.score, -c.record.observed_at.timestamp()),
    )
    primary_by_id: dict[str, RetrievalCandidate] = {c.record.id: c for c in ranked_primary}
    records_by_id: dict[str, MemoryRecord] = {c.record.id: c.record for c in ranked_primary}

    # Track semantic relationships among records participating in this retrieval.
    superseded_by: dict[str, tuple[str, str, str]] = {}  # old_id -> (terminal_id, date_str, rel)
    supersedes_rel: dict[str, str] = {}  # new_id -> rel ("correction" | "update")
    temporary_ids: set[str] = set()
    conflict_ids: set[str] = set()
    companion_reason: dict[str, str] = {}
    companions_used = 0

    # Map primary candidate id -> list of companion candidates pulled for it (atomic unit).
    bundles: list[list[RetrievalCandidate]] = []
    assigned_to_bundle: set[str] = set()

    def _safe_fetch(rid: str) -> MemoryRecord | None:
        if rid in records_by_id:
            return records_by_id[rid]
        rec = lookup_record(rid)
        if rec is None:
            return None
        if not include_restricted and (
            rec.sensitivity == Sensitivity.RESTRICTED_SAFETY or rec.kind == MemoryKind.SAFETY_STATE
        ):
            return None
        records_by_id[rid] = rec
        return rec

    def _record_superseding_edge(old_id: str, tgt_rec: MemoryRecord, eff_rel: str) -> None:
        new_key = (tgt_rec.observed_at, 1 if eff_rel == "correction" else 0, tgt_rec.id)
        existing = superseded_by.get(old_id)
        if existing is not None:
            ex_rec = records_by_id.get(existing[0])
            if ex_rec is not None:
                ex_key = (ex_rec.observed_at, 1 if existing[2] == "correction" else 0, ex_rec.id)
                if new_key <= ex_key:
                    supersedes_rel.setdefault(tgt_rec.id, eff_rel)
                    return
        superseded_by[old_id] = (tgt_rec.id, tgt_rec.observed_at.date().isoformat(), eff_rel)
        supersedes_rel[tgt_rec.id] = eff_rel

    def _collect_chain(root_rec: MemoryRecord) -> list[RetrievalCandidate]:
        nonlocal companions_used
        pulled: list[RetrievalCandidate] = []
        queue: deque[tuple[MemoryRecord, int]] = deque([(root_rec, 0)])
        visited: set[str] = {root_rec.id}
        while queue:
            cur_rec, depth = queue.popleft()
            if depth >= max_depth:
                continue
            edges = reverse_links.get(cur_rec.id) or []
            untyped_expanded = 0
            for target_id, raw_rel in edges:
                if target_id in visited or target_id == cur_rec.id:
                    continue
                rel_norm = (raw_rel or "linked").strip().lower()
                if rel_norm == "related":
                    continue
                is_already_primary = target_id in primary_by_id
                if not is_already_primary and companions_used >= max_companions:
                    continue
                tgt_rec = _safe_fetch(target_id)
                if tgt_rec is None:
                    continue
                # Deterministic cycle breaking on equal timestamps (older or lexicographically lower never supersedes).
                if (tgt_rec.observed_at, tgt_rec.id) <= (cur_rec.observed_at, cur_rec.id):
                    continue
                if rel_norm == "linked":
                    # Only expand legacy untyped links when the successor carries an explicit
                    # correction/update cue, capped at max_untyped_fanout per node.
                    if not _has_update_cue(tgt_rec.value):
                        continue
                    if not is_already_primary and untyped_expanded >= max_untyped_fanout:
                        continue
                elif rel_norm not in _TYPED_EXPAND_RELATIONS:
                    continue
                if not _subjects_compatible(cur_rec, tgt_rec):
                    continue

                eff_rel = _effective_relation(rel_norm, tgt_rec.value)
                visited.add(target_id)
                if eff_rel in _SUPERSEDING_RELATIONS:
                    _record_superseding_edge(cur_rec.id, tgt_rec, eff_rel)
                elif eff_rel == "temporary":
                    temporary_ids.add(tgt_rec.id)
                elif eff_rel == "conflict":
                    conflict_ids.add(cur_rec.id)
                    conflict_ids.add(tgt_rec.id)

                if is_already_primary:
                    cand = primary_by_id[target_id]
                    if target_id not in assigned_to_bundle:
                        pulled.append(cand)
                else:
                    if rel_norm == "linked":
                        untyped_expanded += 1
                    companions_used += 1
                    tag = f"companion_{eff_rel}"
                    companion_reason[target_id] = tag
                    base_score = primary_by_id[root_rec.id].score if root_rec.id in primary_by_id else 0.0
                    cand = RetrievalCandidate(
                        record=tgt_rec,
                        score=max(0.0, base_score - 0.001),
                        reason=f"{tag}(from={cur_rec.id})",
                        source_message_id=tgt_rec.source_message_id,
                        method="graph",
                    )
                    pulled.append(cand)
                queue.append((tgt_rec, depth + 1))
        return pulled

    # Collapse transitive supersession chains (A -> B -> C => A points to C, only C is current).
    def _terminal_superseder(rid: str) -> tuple[str, str, str] | None:
        cur = rid
        seen: set[str] = {cur}
        last_info: tuple[str, str, str] | None = None
        while cur in superseded_by:
            nxt_id, nxt_date, nxt_rel = superseded_by[cur]
            if nxt_id in seen:
                break
            seen.add(nxt_id)
            last_info = (nxt_id, nxt_date, nxt_rel)
            cur = nxt_id
        return last_info

    for cand in ranked_primary:
        rid = cand.record.id
        if rid in assigned_to_bundle:
            continue
        chain = _collect_chain(cand.record)
        bundle = [cand]
        for comp in chain:
            if comp.record.id not in assigned_to_bundle:
                bundle.append(comp)
        for item in bundle:
            assigned_to_bundle.add(item.record.id)
        bundles.append(bundle)

    # Resolve terminal labels helper.
    def _format_line(rec: MemoryRecord) -> str:
        date_str = rec.observed_at.date().isoformat()
        term = _terminal_superseder(rec.id)
        tags: list[str] = []
        if rec.id in conflict_ids:
            tags.append("unresolved conflict — needs confirmation")
        if rec.id in temporary_ids:
            tags.append("temporary change; does not replace baseline")
        if term is not None:
            _, term_date, _ = term
            if historical:
                tags.append("earlier/historical")
            else:
                tags.append(f"superseded by {term_date}; historical only")
        elif rec.id in supersedes_rel:
            rel_label = supersedes_rel[rec.id]
            tags.append(f"later {rel_label}" if historical else f"current {rel_label}")
        if tags:
            return f"- {date_str} · [{'; '.join(tags)}] {rec.value}"
        return f"- {date_str} · {rec.value}"

    def _est_tokens(line: str) -> int:
        return max(1, len(line) // 4)

    # Apply token budget atomically per bundle in relevance order so pairs are never split
    # and no superseded fact is ever emitted without its terminal correction.
    used_tokens = 0
    selected_map: dict[str, RetrievalCandidate] = {}
    truncated = False
    cand_by_id: dict[str, RetrievalCandidate] = {
        item.record.id: item for bundle in bundles for item in bundle
    }
    for bundle in bundles:
        bundle_ids = {item.record.id for item in bundle}
        if not historical:
            # Ensure no member is orphaned from a terminal superseder that was assigned to a skipped bundle.
            missing_terms = [
                _terminal_superseder(item.record.id)[0]
                for item in bundle
                if _terminal_superseder(item.record.id) is not None
                and _terminal_superseder(item.record.id)[0] not in bundle_ids
                and _terminal_superseder(item.record.id)[0] not in selected_map
            ]
            if missing_terms:
                truncated = True
                continue

        bundle_cost = sum(_est_tokens(_format_line(item.record)) for item in bundle)
        if used_tokens + bundle_cost <= token_budget:
            for item in bundle:
                selected_map[item.record.id] = item
            used_tokens += bundle_cost
        else:
            truncated = True
            # When the very first bundle overflows budget, prefer its terminal correction(s) over dumping an unbounded chain.
            if not selected_map:
                terminals = [
                    item
                    for item in bundle
                    if _terminal_superseder(item.record.id) is None and item.record.id in supersedes_rel
                ]
                fallback_items = terminals or bundle[:1]
                for item in fallback_items:
                    cost = _est_tokens(_format_line(item.record))
                    if not selected_map or used_tokens + cost <= token_budget:
                        selected_map[item.record.id] = item
                        used_tokens += cost
            elif not historical:
                # Still allow a non-superseded terminal correction inside the bundle if it fits alone.
                for item in bundle:
                    if _terminal_superseder(item.record.id) is None and item.record.id in supersedes_rel:
                        cost = _est_tokens(_format_line(item.record))
                        if used_tokens + cost <= token_budget:
                            selected_map[item.record.id] = item
                            used_tokens += cost

    # Sort ONLY the selected records chronologically for prompt display.
    selected = sorted(selected_map.values(), key=lambda c: c.record.observed_at)
    # Annotate reasons for transparency.
    annotated_selected: list[RetrievalCandidate] = []
    lines: list[str] = []
    for c in selected:
        rec = c.record
        extra: list[str] = []
        term = _terminal_superseder(rec.id)
        if term is not None:
            extra.append(f"superseded_by={term[0]}")
        elif rec.id in supersedes_rel:
            extra.append(f"current_{supersedes_rel[rec.id]}")
        if rec.id in temporary_ids:
            extra.append("temporary_change")
        if rec.id in conflict_ids:
            extra.append("unresolved_conflict")
        reason = c.reason if not extra else f"{c.reason};{','.join(extra)}"
        annotated_selected.append(
            RetrievalCandidate(
                record=rec,
                score=c.score,
                reason=reason,
                source_message_id=c.source_message_id,
                method=c.method,
            )
        )
        lines.append(_format_line(rec))

    total_available = max(len(primary), len(cand_by_id))
    return annotated_selected, "\n".join(lines), used_tokens, truncated, total_available


def _mem0_user_key(scope: Scope) -> str:
    payload = json.dumps(
        [scope.namespace, scope.tenant_id, scope.user_id, scope.profile_id],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


_FACTORY_PATCH_LOCK = threading.Lock()


def _require_mem0():
    """Import mem0 with telemetry forcibly disabled; fail explicitly if missing."""
    os.environ["MEM0_TELEMETRY"] = "false"
    with _MEM0_IMPORT_LOCK:
        try:
            import mem0
            import mem0.memory.main as mm
            import mem0.memory.telemetry as tel
            from mem0.configs.base import MemoryConfig
            from mem0.embeddings.base import EmbeddingBase
            from mem0.llms.base import LLMBase
            from mem0.utils.factory import EmbedderFactory, LlmFactory
        except ImportError as exc:
            raise ProviderUnavailableError(
                "mem0ai is not installed in this Python environment. "
                "Use the isolated eval venv (`.venv-mem0`) — never production requirements.txt."
            ) from exc
        tel.MEM0_TELEMETRY = False
        mm.MEM0_TELEMETRY = False
        return mem0, mm, tel, MemoryConfig, EmbeddingBase, LLMBase, EmbedderFactory, LlmFactory


def _default_offline_llm(messages: list[dict[str, str]]) -> str:
    """Zero-network fallback LLM returning empty additive memory when no mock LLM is supplied."""
    return '{"memory": []}'


def _parse_iso(val: Any, fallback: datetime) -> datetime:
    if isinstance(val, str) and val.strip():
        try:
            return datetime.fromisoformat(val.replace("Z", "+00:00"))
        except ValueError:
            pass
    return fallback


class Mem0OssAdapter:
    """Real `mem0ai` 2.2.1 adapter behind Anril's `EngineAdapter` contract."""

    def __init__(
        self,
        *,
        storage_dir: pathlib.Path | str | None = None,
        collection_name: str | None = None,
        embedder: Embedder | None = None,
        embedding_dims: int = _DEFAULT_EMBED_DIMS,
        llm_fn: LLMCallable | None = None,
        live_mode: bool = False,
        enable_writer_rules: bool = False,
    ) -> None:
        if live_mode:
            raise ProviderUnavailableError(
                "Live calls via Mem0OssAdapter are disabled in Step 1 (₹0 offline benchmark only)."
            )
        mem0, mm, tel, MemoryConfig, EmbeddingBase, LLMBase, EmbedderFactory, LlmFactory = _require_mem0()
        self.mem0_version = str(getattr(mem0, "__version__", "unknown"))
        self._owns_temp_dir = storage_dir is None
        self._temp_dir = tempfile.TemporaryDirectory(prefix="anril-mem0-oss-") if self._owns_temp_dir else None
        self.storage_dir = pathlib.Path(self._temp_dir.name if self._temp_dir else storage_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.qdrant_dir = self.storage_dir / "qdrant"
        self.history_db_path = self.storage_dir / "history.db"
        self.collection_name = collection_name or f"anril_eval_{uuid.uuid4().hex[:12]}"
        self._embedder = embedder or LocalFakeEmbedder(dimensions=embedding_dims)
        self._embedding_dims = embedding_dims
        self._llm_fn = llm_fn or _default_offline_llm
        self._enable_writer_rules = enable_writer_rules
        self._lock = threading.RLock()
        self._closed = False
        # Scoped Anril record_id -> Mem0 vector UUID (prevents cross-tenant ID collisions)
        self._anril_to_mem0: dict[str, dict[str, str]] = defaultdict(dict)
        self._mem0_owner: dict[str, str] = {}
        self._tombstones: dict[str, int] = {}
        # Scoped lineage indexes (rebuilt from Qdrant payload on open, pruned on forget()).
        self._record_text: dict[str, dict[str, str]] = defaultdict(dict)  # sp -> {rid: text}
        self._forward_links: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)  # sp -> {new_rid: {old_rid: rel}}
        self._reverse_links: dict[str, dict[str, list[tuple[str, str]]]] = defaultdict(lambda: defaultdict(list))  # sp -> {old_rid: [(new_rid, rel)]}
        self._pending_ingest_capture: dict[str, Any] | None = None
        self.llm_calls = 0
        self.embed_calls = 0

        adapter_ref = self

        class _InjectedEmbedder(EmbeddingBase):
            def embed(self, text: str, memory_action: str | None = None) -> list[float]:
                with adapter_ref._lock:
                    adapter_ref.embed_calls += 1
                raw_text = str(text or "")
                fn_with_action = getattr(adapter_ref._embedder, "embed_with_action", None)
                if callable(fn_with_action):
                    vec = fn_with_action(raw_text, memory_action)
                else:
                    vec = adapter_ref._embedder.embed(raw_text)
                if len(vec) != adapter_ref._embedding_dims:
                    raise ValueError(
                        f"Expected {adapter_ref._embedding_dims}-dim vector, got {len(vec)}"
                    )
                return list(vec)

        class _InjectedLLM(LLMBase):
            def generate_response(
                self,
                messages: list[dict[str, str]],
                tools: list[dict] | None = None,
                tool_choice: str = "auto",
                **kwargs,
            ) -> str:
                with adapter_ref._lock:
                    adapter_ref.llm_calls += 1
                prompt_msgs = (
                    apply_writer_rules(messages)
                    if adapter_ref._enable_writer_rules
                    else messages
                )
                cap = adapter_ref._pending_ingest_capture
                if cap is not None:
                    cap["existing_map"] = _parse_existing_memories_block(prompt_msgs)
                raw = adapter_ref._llm_fn(prompt_msgs)
                if cap is not None:
                    cap["items"] = _parse_llm_memory_items(raw)
                return raw

        try:
            with _FACTORY_PATCH_LOCK:
                orig_emb = EmbedderFactory.create
                orig_llm = LlmFactory.create
                try:
                    # Ensure OpenAI is NEVER instantiated or imported and OPENAI_API_KEY is never read.
                    EmbedderFactory.create = staticmethod(lambda *a, **kw: _InjectedEmbedder())
                    LlmFactory.create = staticmethod(lambda *a, **kw: _InjectedLLM())
                    cfg = MemoryConfig(
                        vector_store={
                            "provider": "qdrant",
                            "config": {
                                "collection_name": self.collection_name,
                                "embedding_model_dims": self._embedding_dims,
                                "path": str(self.qdrant_dir),
                                "on_disk": True,
                            },
                        },
                        history_db_path=str(self.history_db_path),
                    )
                    self._memory = mm.Memory(cfg)
                finally:
                    EmbedderFactory.create = orig_emb
                    LlmFactory.create = orig_llm

            # Rebuild record_id <-> mem0_id index if reopening an existing local store.
            self._sync_index_from_store()
        except Exception:
            if self._temp_dir is not None:
                try:
                    self._temp_dir.cleanup()
                except Exception:
                    pass
            raise

        self.capabilities = EngineCapabilities(
            name="mem0_oss",
            supports_hybrid_search=False,       # BM25 requires optional `fastembed` extra
            supports_corrections=True,          # native update() + ADD/UPDATE/DELETE history
            supports_conflict_tracking=False,   # no native clash-pair workflow
            supports_entity_ids=False,          # spaCy entity boost not installed; no entity_id key
            supports_expiry=True,               # native expiration_date + show_expired=False
            supports_explain=True,              # native search(explain=True) + history()
            supports_hard_delete=True,          # enforced via adapter SQLite history scrub
            implementation_status="implemented",
            verification_status="local_integration",
        )

    def _sync_index_from_store(self) -> None:
        new_anril_to_mem0: dict[str, dict[str, str]] = defaultdict(dict)
        new_mem0_owner: dict[str, str] = {}
        new_record_text: dict[str, dict[str, str]] = defaultdict(dict)
        new_forward: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
        new_reverse: dict[str, dict[str, list[tuple[str, str]]]] = defaultdict(lambda: defaultdict(list))

        all_points: list[Any] = []
        offset = None
        try:
            while True:
                points, offset = self._memory.vector_store.client.scroll(
                    collection_name=self.collection_name,
                    limit=1_000,
                    offset=offset,
                    with_payload=True,
                    with_vectors=False,
                )
                all_points.extend(points or [])
                if offset is None:
                    break
        except Exception:
            # Preserve existing in-memory indexes on transient scroll failure.
            return

        for pt in all_points:
            payload = dict(getattr(pt, "payload", None) or {})
            meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
            mid = str(getattr(pt, "id", ""))
            sp = payload.get("anril_scope_prefix") or meta.get("anril_scope_prefix")
            rid = str(payload.get("anril_record_id") or meta.get("anril_record_id") or mid)
            if sp and mid:
                sp_s = str(sp)
                new_anril_to_mem0[sp_s][rid] = mid
                new_mem0_owner[mid] = sp_s
                text = str(payload.get("data") or payload.get("memory") or "")
                if text:
                    new_record_text[sp_s][rid] = text
                links_to = payload.get("anril_links_to") or meta.get("anril_links_to") or []
                link_rels = payload.get("anril_link_relations") or meta.get("anril_link_relations") or {}
                if isinstance(links_to, list) and links_to:
                    rel_map: dict[str, str] = {}
                    for target_rid in links_to:
                        t_s = str(target_rid)
                        rel = str(link_rels.get(t_s) or "linked").lower() if isinstance(link_rels, dict) else "linked"
                        if rel not in VALID_LINK_RELATIONS:
                            rel = "linked"
                        rel_map[t_s] = rel
                        new_reverse[sp_s][t_s].append((rid, rel))
                    new_forward[sp_s][rid] = rel_map

        # Atomic swap after full paginated scroll succeeds.
        self._anril_to_mem0 = new_anril_to_mem0
        self._mem0_owner = new_mem0_owner
        self._record_text = new_record_text
        self._forward_links = new_forward
        self._reverse_links = new_reverse

    def _lookup_owned_record(self, scope: Scope, record_id: str) -> MemoryRecord | None:
        sp = scope.cache_prefix()
        mid = self._anril_to_mem0.get(sp, {}).get(record_id) or (record_id if record_id in self._mem0_owner else None)
        if mid is None or self._mem0_owner.get(mid) != sp:
            return None
        item = self._memory.get(mid)
        if item is None:
            return None
        meta = self._extract_meta(item)
        if meta.get("anril_scope_prefix") != sp:
            return None
        return self._item_to_record(scope, item)

    def _set_point_payload(self, mem0_id: str, payload: dict[str, Any]) -> None:
        self._memory.vector_store.client.set_payload(
            collection_name=self.collection_name,
            payload=payload,
            points=[mem0_id],
        )

    def _scrub_links_referencing(self, sp: str, deleted_ids: set[str]) -> None:
        """Remove deleted record IDs from in-memory link graphs and surviving Qdrant payloads."""
        if not deleted_ids:
            return
        for rid in list(deleted_ids):
            self._record_text[sp].pop(rid, None)
            self._forward_links[sp].pop(rid, None)
            self._reverse_links[sp].pop(rid, None)

        # Clean reverse edges pointing to any deleted target/source.
        for old_rid in list(self._reverse_links[sp].keys()):
            kept = [(nr, rel) for (nr, rel) in self._reverse_links[sp][old_rid] if nr not in deleted_ids]
            if kept:
                self._reverse_links[sp][old_rid] = kept
            else:
                self._reverse_links[sp].pop(old_rid, None)

        # Clean surviving forward links & rewrite Qdrant payload so zero dangling IDs persist.
        for surviving_rid, rel_map in list(self._forward_links[sp].items()):
            stale = [t for t in rel_map if t in deleted_ids]
            if not stale:
                continue
            for t in stale:
                rel_map.pop(t, None)
            if not rel_map:
                self._forward_links[sp].pop(surviving_rid, None)
            mid = self._anril_to_mem0.get(sp, {}).get(surviving_rid)
            if mid and self._mem0_owner.get(mid) == sp:
                links_to = list(rel_map.keys())
                supersedes = [t for t, r in rel_map.items() if r in _SUPERSEDING_RELATIONS]
                self._set_point_payload(
                    mid,
                    {
                        "anril_links_to": links_to,
                        "anril_link_relations": dict(rel_map),
                        "anril_supersedes": supersedes,
                    },
                )

    def _extract_meta(self, item: dict[str, Any]) -> dict[str, Any]:
        meta = item.get("metadata")
        if isinstance(meta, dict):
            return meta
        return {}

    def _record_to_metadata(self, scope: Scope, record: MemoryRecord) -> dict[str, Any]:
        return {
            "anril_scope_prefix": scope.cache_prefix(),
            "anril_namespace": scope.namespace,
            "anril_tenant_id": scope.tenant_id,
            "anril_user_id": scope.user_id,
            "anril_profile_id": scope.profile_id,
            "anril_agent_id": scope.agent_id,
            "anril_record_id": record.id,
            "anril_kind": record.kind.value,
            "anril_source_message_id": record.source_message_id,
            "anril_original_language": record.original_language,
            "anril_subject": record.subject,
            "anril_entity_id": record.entity_id,
            "anril_relationship": record.relationship,
            "anril_slot": record.slot,
            "anril_status": record.status.value,
            "anril_ambiguity": record.ambiguity.value,
            "anril_provenance": record.provenance.value,
            "anril_sensitivity": record.sensitivity.value,
            "anril_importance": float(record.importance),
            "anril_version": int(record.version),
            "anril_observed_at": record.observed_at.isoformat(),
            "anril_effective_at": record.effective_at.isoformat() if record.effective_at else record.observed_at.isoformat(),
            "anril_expires_at": record.expires_at.isoformat() if record.expires_at else None,
        }

    def _item_to_record(self, scope: Scope, item: dict[str, Any]) -> MemoryRecord:
        meta = self._extract_meta(item)
        now = utcnow()
        obs = _parse_iso(meta.get("anril_observed_at") or item.get("created_at"), now)
        eff = _parse_iso(meta.get("anril_effective_at"), obs)
        exp_raw = meta.get("anril_expires_at") or item.get("expiration_date")
        exp = _parse_iso(exp_raw, now) if exp_raw else None
        return MemoryRecord(
            id=str(meta.get("anril_record_id") or item["id"]),
            scope=scope,
            kind=MemoryKind(meta.get("anril_kind") or MemoryKind.FACT.value),
            value=str(item.get("memory") or ""),
            source_message_id=str(meta.get("anril_source_message_id") or "mem0_inferred"),
            original_language=str(meta.get("anril_original_language") or "en"),
            observed_at=obs,
            effective_at=eff,
            expires_at=exp,
            entity_id=meta.get("anril_entity_id"),
            subject=meta.get("anril_subject"),
            relationship=meta.get("anril_relationship"),
            slot=meta.get("anril_slot"),
            status=MemoryStatus(meta.get("anril_status") or MemoryStatus.ACTIVE.value),
            ambiguity=AmbiguityState(meta.get("anril_ambiguity") or AmbiguityState.CONFIRMED.value),
            provenance=Provenance(meta.get("anril_provenance") or Provenance.USER_STATEMENT.value),
            sensitivity=Sensitivity(meta.get("anril_sensitivity") or Sensitivity.NORMAL.value),
            importance=float(meta.get("anril_importance", 0.5)),
            version=int(meta.get("anril_version", 1)),
            tombstone_token=self._tombstones.get(scope.cache_prefix(), 0),
        )

    def _resolve_owned_mem0_id(self, scope: Scope, record_id: str) -> str | None:
        sp = scope.cache_prefix()
        mid = self._anril_to_mem0.get(sp, {}).get(record_id)
        if mid is None and record_id in self._mem0_owner:
            # Verify ownership before returning a raw mem0_id (preserves cross-scope ScopeError).
            mid = record_id
        if mid is None:
            # If another scope owns this Anril record_id and THIS scope does not, raise ScopeError.
            for other_sp, mapping in self._anril_to_mem0.items():
                if other_sp != sp and record_id in mapping:
                    raise ScopeError(f"Record {record_id!r} does not belong to requested scope.")
            return None
        owner_sp = self._mem0_owner.get(mid)
        if owner_sp is not None and owner_sp != sp:
            raise ScopeError(f"Record {record_id!r} does not belong to requested scope.")
        item = self._memory.get(mid)
        if item is None:
            return None
        meta_sp = self._extract_meta(item).get("anril_scope_prefix")
        if meta_sp != sp:
            raise ScopeError(f"Record {record_id!r} metadata conflicts with requested scope.")
        return mid

    def _scrub_history_rows(self, mem0_ids: list[str]) -> int:
        """Delete plaintext ADD/UPDATE/DELETE rows from Mem0's SQLite history.db (privacy gap fix)."""
        if not mem0_ids or not self.history_db_path.exists():
            return 0
        placeholders = ",".join("?" for _ in mem0_ids)
        with contextlib.closing(sqlite3.connect(str(self.history_db_path))) as conn:
            cur = conn.execute(f"DELETE FROM history WHERE memory_id IN ({placeholders})", mem0_ids)
            conn.commit()
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------------
    # EngineAdapter protocol
    # ------------------------------------------------------------------

    async def save(self, scope: Scope, record: MemoryRecord, *, now: datetime | None = None) -> MemoryRecord:
        scope.assert_matches(record.scope)
        ts = now or utcnow()
        sp = scope.cache_prefix()
        meta = self._record_to_metadata(scope, record)
        exp_str = record.expires_at.date().isoformat() if record.expires_at else None

        with self._lock:
            res = self._memory.add(
                [{"role": "user", "content": record.value}],
                user_id=_mem0_user_key(scope),
                agent_id=scope.agent_id,
                metadata=meta,
                expiration_date=exp_str,
                infer=False,
            )
            items = list((res or {}).get("results") or [])
            if not items:
                raise RuntimeError("Mem0 add() returned no created memory record.")
            mid = str(items[0]["id"])
            self._anril_to_mem0[sp][record.id] = mid
            self._mem0_owner[mid] = sp
            self._record_text[sp][record.id] = record.value
            return record

    async def ingest_messages(
        self,
        scope: Scope,
        messages: list[dict[str, str]],
        *,
        source_message_id: str = "mem0_batch",
        original_language: str = "en",
        now: datetime | None = None,
    ) -> list[MemoryRecord]:
        """Run Mem0's REAL `infer=True` extraction + reconciliation pipeline using the injected LLM."""
        ts = now or utcnow()
        sp = scope.cache_prefix()
        meta = {
            "anril_scope_prefix": sp,
            "anril_namespace": scope.namespace,
            "anril_tenant_id": scope.tenant_id,
            "anril_user_id": scope.user_id,
            "anril_profile_id": scope.profile_id,
            "anril_agent_id": scope.agent_id,
            "anril_source_message_id": source_message_id,
            "anril_original_language": original_language,
            "anril_observed_at": ts.isoformat(),
        }
        with self._lock:
            self._pending_ingest_capture = {"existing_map": {}, "items": [], "scope_prefix": sp}
            try:
                res = self._memory.add(
                    messages,
                    user_id=_mem0_user_key(scope),
                    agent_id=scope.agent_id,
                    metadata=meta,
                    infer=True,
                )
                cap_existing: dict[str, str] = dict(self._pending_ingest_capture.get("existing_map") or {})
                cap_items: list[dict[str, Any]] = list(self._pending_ingest_capture.get("items") or [])
            finally:
                self._pending_ingest_capture = None

            # Group captured LLM items by exact text so linked_memory_ids survive Mem0's drop.
            items_by_text: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
            for cit in cap_items:
                items_by_text[cit["text"]].append(cit)

            # Snapshot prior text -> record_ids strictly inside THIS scope before adding new records.
            prior_text_to_rids: dict[str, list[str]] = defaultdict(list)
            for pr_rid, pr_txt in self._record_text[sp].items():
                prior_text_to_rids[pr_txt].append(pr_rid)

            out: list[MemoryRecord] = []
            deleted_in_ingest: list[str] = []
            for item in (res or {}).get("results") or []:
                mid = str(item.get("id") or "")
                event = str(item.get("event") or "").upper()
                if not mid:
                    continue
                if event == "DELETE":
                    self._anril_to_mem0.get(sp, {}).pop(mid, None)
                    self._mem0_owner.pop(mid, None)
                    deleted_in_ingest.append(mid)
                    continue
                self._anril_to_mem0[sp][mid] = mid
                self._mem0_owner[mid] = sp
                fetched = self._memory.get(mid) or {"id": mid, "memory": item.get("memory", ""), "metadata": meta}
                mem_text = str(fetched.get("memory") or item.get("memory") or "")
                self._record_text[sp][mid] = mem_text

                # Resolve linked_memory_ids + optional link_relations strictly within scope.
                cit = items_by_text[mem_text].popleft() if items_by_text.get(mem_text) else None
                if cit:
                    raw_links = cit.get("linked_memory_ids") or []
                    raw_rels = cit.get("link_relations") if isinstance(cit.get("link_relations"), dict) else {}
                    rel_map: dict[str, str] = {}
                    if isinstance(raw_links, list):
                        for raw_lid in raw_links:
                            lid_s = str(raw_lid)
                            ex_text = cap_existing.get(lid_s)
                            if not ex_text:
                                continue
                            matches = prior_text_to_rids.get(ex_text) or []
                            # Skip ambiguous duplicate-text matches rather than guessing wrong.
                            if len(matches) != 1:
                                continue
                            target_rid = matches[0]
                            if target_rid == mid:
                                continue
                            rel = str(raw_rels.get(lid_s) or "linked").strip().lower()
                            if rel not in VALID_LINK_RELATIONS:
                                rel = "linked"
                            rel_map[target_rid] = rel
                    if rel_map:
                        supersedes = [t for t, r in rel_map.items() if r in _SUPERSEDING_RELATIONS]
                        self._set_point_payload(
                            mid,
                            {
                                "anril_links_to": list(rel_map.keys()),
                                "anril_link_relations": dict(rel_map),
                                "anril_supersedes": supersedes,
                            },
                        )
                        self._forward_links[sp][mid] = dict(rel_map)
                        for target_rid, rel in rel_map.items():
                            self._reverse_links[sp][target_rid].append((mid, rel))
                        fetched = self._memory.get(mid) or fetched

                out.append(self._item_to_record(scope, fetched))
            if deleted_in_ingest:
                self._scrub_links_referencing(sp, set(deleted_in_ingest))
                self._scrub_history_rows(deleted_in_ingest)
            return out

    async def retrieve(
        self,
        scope: Scope,
        query: str,
        *,
        now: datetime | None = None,
        token_budget: int = 800,
        recent_unsaved: list[dict[str, Any]] | None = None,
        include_tentative: bool = False,
    ) -> RetrievalResult:
        ts = now or utcnow()
        sp = scope.cache_prefix()
        filters = {"user_id": _mem0_user_key(scope), "agent_id": scope.agent_id}
        with self._lock:
            raw = self._memory.search(
                query,
                top_k=20,
                filters=filters,
                threshold=0.0,
                explain=True,
                show_expired=False,
            )
            items = list((raw or {}).get("results") or [])
            candidates: list[RetrievalCandidate] = []
            for item in items:
                meta = self._extract_meta(item)
                if meta.get("anril_scope_prefix") != sp:
                    continue
                rec = self._item_to_record(scope, item)
                if not rec.is_retrievable(ts, include_tentative=include_tentative):
                    continue
                score = float(item.get("score") or 0.0)
                sd = item.get("score_details") or {}
                reason = f"mem0_qdrant_semantic(score={score:.3f},bm25={sd.get('bm25_score', 0.0)})"
                candidates.append(
                    RetrievalCandidate(
                        record=rec,
                        score=score,
                        reason=reason,
                        source_message_id=rec.source_message_id,
                        method="vector",
                    )
                )

            # Expand corrections/updates/conflicts/temporary links deterministically,
            # enforce token_budget in relevance order (atomic pairs), then sort chronologically.
            def _lookup_active(rid: str) -> MemoryRecord | None:
                rec = self._lookup_owned_record(scope, rid)
                if rec is None or not rec.is_retrievable(ts, include_tentative=include_tentative):
                    return None
                return rec

            selected, ctx_body, used_tokens, truncated, total_avail = assemble_with_links(
                candidates,
                query,
                lookup_record=_lookup_active,
                reverse_links=self._reverse_links.get(sp, {}),
                token_budget=token_budget,
            )
            lines = ctx_body.splitlines() if ctx_body else []

            for msg in recent_unsaved or ():
                txt = str(msg.get("content") or "").strip()
                if txt:
                    lines.append(f"- [recent] {txt}")

            return RetrievalResult(
                candidates=tuple(selected),
                context_text="\n".join(lines),
                token_estimate=used_tokens,
                total_available=total_avail,
                truncated_for_budget=truncated,
                had_hits=bool(selected),
                empty_reason=None if selected else "no_matching_memories",
            )

    async def update(
        self,
        scope: Scope,
        record_id: str,
        *,
        new_value: str | None = None,
        status: MemoryStatus | None = None,
        ambiguity: AmbiguityState | None = None,
        now: datetime | None = None,
    ) -> MemoryRecord:
        with self._lock:
            mid = self._resolve_owned_mem0_id(scope, record_id)
            if mid is None:
                raise KeyError(f"Record {record_id!r} not found in scope.")
            existing = self._memory.get(mid)
            if existing is None:
                raise KeyError(f"Record {record_id!r} missing from Mem0 store.")
            meta = dict(self._extract_meta(existing))
            text = new_value if new_value is not None else str(existing.get("memory") or "")
            if status is not None:
                meta["anril_status"] = status.value
            if ambiguity is not None:
                meta["anril_ambiguity"] = ambiguity.value
            meta["anril_version"] = int(meta.get("anril_version", 1)) + 1
            self._memory.update(mid, text=text, metadata=meta)
            self._record_text[scope.cache_prefix()][record_id] = text
            refreshed = self._memory.get(mid) or {"id": mid, "memory": text, "metadata": meta}
            return self._item_to_record(scope, refreshed)

    async def forget(
        self,
        scope: Scope,
        *,
        record_id: str | None = None,
        all_for_scope: bool = False,
        now: datetime | None = None,
    ) -> ForgetResult:
        sp = scope.cache_prefix()
        deleted_anril_ids: list[str] = []
        deleted_mem0_ids: list[str] = []
        scrub_ids: set[str] = set()
        with self._lock:
            if record_id is not None:
                mid = self._resolve_owned_mem0_id(scope, record_id)
                if mid is not None:
                    existing = self._memory.get(mid) or {}
                    anril_rid = str(self._extract_meta(existing).get("anril_record_id") or record_id)
                    self._memory.delete(mid)
                    deleted_mem0_ids.append(mid)
                    deleted_anril_ids.append(anril_rid)
                    scrub_ids.update({anril_rid, record_id, mid})
                    self._anril_to_mem0.get(sp, {}).pop(anril_rid, None)
                    self._anril_to_mem0.get(sp, {}).pop(record_id, None)
                    self._mem0_owner.pop(mid, None)
            elif all_for_scope:
                # Paginate directly via Qdrant scroll so scopes >10,000 memories are fully purged.
                offset = None
                while True:
                    points, offset = self._memory.vector_store.client.scroll(
                        collection_name=self.collection_name,
                        limit=1_000,
                        offset=offset,
                        with_payload=True,
                        with_vectors=False,
                    )
                    for pt in points or []:
                        mid = str(getattr(pt, "id", ""))
                        payload = dict(getattr(pt, "payload", None) or {})
                        meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
                        rec_sp = payload.get("anril_scope_prefix") or meta.get("anril_scope_prefix")
                        if rec_sp != sp:
                            continue
                        self._memory.delete(mid)
                        deleted_mem0_ids.append(mid)
                        rid = str(payload.get("anril_record_id") or meta.get("anril_record_id") or mid)
                        deleted_anril_ids.append(rid)
                        scrub_ids.update({rid, mid})
                        self._anril_to_mem0.get(sp, {}).pop(rid, None)
                        self._mem0_owner.pop(mid, None)
                    if offset is None:
                        break
            else:
                raise ValueError("Pass either record_id or all_for_scope=True.")

            self._scrub_links_referencing(sp, scrub_ids)
            purged_hist = self._scrub_history_rows(deleted_mem0_ids)
            new_token = self._tombstones.get(sp, 0) + 1
            self._tombstones[sp] = new_token
            return ForgetResult(
                deleted_ids=tuple(deleted_anril_ids),
                purged_vectors=len(deleted_mem0_ids),
                purged_summaries=purged_hist,
                purged_cache_keys=0,
                cancelled_jobs=0,
                tombstone_token=new_token,
            )

    async def explain(self, scope: Scope, record_id: str) -> dict[str, Any]:
        with self._lock:
            mid = self._resolve_owned_mem0_id(scope, record_id)
            if mid is None:
                return {
                    "record_id": record_id,
                    "status": "not_found_or_deleted",
                    "engine": "mem0_oss",
                    "mem0_version": self.mem0_version,
                    "history": [],
                }
            item = self._memory.get(mid) or {}
            hist = self._memory.history(mid) or []
            return {
                "record_id": record_id,
                "mem0_id": mid,
                "engine": "mem0_oss",
                "mem0_version": self.mem0_version,
                "status": self._extract_meta(item).get("anril_status", "active"),
                "history_events": len(hist),
                "source_message_id": self._extract_meta(item).get("anril_source_message_id"),
                "feature_gaps": sorted(MEM0_OSS_FEATURE_GAPS.keys()),
            }

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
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
            if self._temp_dir is not None:
                try:
                    self._temp_dir.cleanup()
                except Exception:
                    pass
