"""Approach B (`bounded_context_v2` — Simplified Causal Linking) writer mode.

Provides a single, compact, de-duplicated static system instruction block and a
paired-message formatter/appender designed as a drop-in alternative to stacking
`ANRIL_WRITER_RULES` + `ANRIL_BOUNDED_CONTEXT_RULES` from `mem0_oss_adapter.py`.

Design goals:
- Preserve every accuracy, ownership, ambiguity, grounding, script-consistency,
  and typed-link safeguard from Approach A.
- Remove conflicting/stacked prohibitions that discouraged linking newly supplied
  reasons, purposes, conditions, corrections, or clarifications back to earlier
  requests or statements.
- Keep the system prompt addendum strictly static and cache-friendly (appended to
  the end of the `system` message, replacing rather than stacking Approach A).
- Stay 100% generic across businesses, domains, and languages.
"""
from __future__ import annotations

from typing import Any

WRITER_MODE_V2 = "bounded_context_v2"

_TURN_PAIR_MARKER = "## Turn Pair (Bounded Context — Reference vs New Evidence)"
_PREV_HEADER_V2 = (
    "### Immediately Preceding Message "
    "(CONTEXT ONLY — may be referenced to attach a new reason, condition, or clarification; do not duplicate)"
)
_CURR_HEADER_V2 = "### Current Message (ONLY source of new evidence to extract)"
_OUTPUT_FOOTER = "\n\n# Output:"

# Single, compact, de-duplicated static system block replacing BOTH
# `ANRIL_WRITER_RULES` and `ANRIL_BOUNDED_CONTEXT_RULES`.
ANRIL_BOUNDED_CONTEXT_V2_RULES = """

## Anril Accuracy, Ownership & Causal Linking Rules (Multilingual)

Apply these rules to every extraction. When the user prompt ends with a `## Turn Pair (Bounded Context — Reference vs New Evidence)` section, `### Immediately Preceding Message` is reference context and `### Current Message` is the sole source of new evidence.

1. **Roles & qualifiers (separate these five slots before writing)**:
   - **Actor**: who performs, offers, promises, checks, or is constrained to act. Preserve reported speech and fused quotative/indirect-speech verb endings across languages (including agglutinative, honorific, or code-switched speech such as Tamil, Tanglish, and Hindi): never turn "someone said they would check/do X" into "User is checking/doing X".
   - **Request owner**: who made a request, instruction, or preference, and who is expected to follow it. For reply-phrasing or formatting instructions, preserve who is speaking to whom.
   - **Beneficiary / recipient**: who receives the action, benefit, item, or message — do not conflate recipient with actor or request owner.
   - **Reason + what it explains**: explicitly bind each stated reason, purpose, or condition to the specific request, preference, or action it explains (Rule 3).
   - **Uncertainty & commitment**: distinguish confirmed decisions from tentative offers, unconfirmed plans, hopes, and approximate quantities (e.g., "about 1-2", "not confirmed yet", "may"). Preserve negations, self-corrections, and dependencies without inverting meaning.

2. **Reference resolution, subject shifts & no invention**:
   - Resolve omitted subjects and polite, honorific, or gender-neutral pronouns to the **most recent compatible referent** (`Immediately Preceding Message` first, then `Last k Messages`). Do not override a recent compatible subject with an older prominent entity from `Existing Memories`.
   - Use `Last k Messages` or `Existing Memories` when the current message explicitly refers or switches back to an older subject or request.
   - Do not copy an unverified name from an earlier memory when the current message does not name that person.
   - If two or more prior people remain genuinely plausible, keep the referent explicitly neutral/uncertain (e.g., "the person referred to") without guessing a name, relationship, or motive.
   - Never infer gender, age, date, occasion, or motive; never generalize a single occurrence into a recurring pattern; never add unstated instructions or prohibitions.

3. **Cross-turn causal linking without duplicating prior facts**:
   - Previously stated information (`Immediately Preceding Message`, `Last k Messages`, `Existing Memories`) **may be referenced** when attaching genuinely new information — such as a reason, purpose, condition, correction, or clarification.
   - A newly supplied reason or condition may belong to an **earlier request, preference, or statement**, not only to entities in the current turn.
   - Referring to an earlier request does **not** require duplicating it as a separate memory: emit only the new fact/link (naming what it attaches to), and set `linked_memory_ids` + `link_relations` when a matching existing memory ID exists.
   - A third party's action or habit must retain its own independently stated reason — never reassign a reason for an earlier request onto a third party, or a third party's stated reason onto an earlier request.
   - Sentence proximity alone does **not** establish causality. Keep unclear causal links explicitly uncertain; never invent a person's motive.

4. **Strict source grounding**:
   - Emit no standalone duplicates of unchanged facts found solely in `Immediately Preceding Message`, `Last k Messages`, or `Existing Memories`.
   - Do not import unrelated details or speculative connections from `Existing Memories` that the current message does not justify.

5. **Typed memory links (`link_relations`)**:
   - Use `linked_memory_ids` only with IDs from `Existing Memories` for the same entity, request, or fact. When present, include optional `"link_relations"` mapping each ID string to:
     - `"correction"`: explicitly corrects an inaccurate earlier fact about the SAME person/subject
     - `"update"`: confirmed new status or decision superseding an earlier state of the SAME person/subject
     - `"temporary"`: short-term or one-off change/visit that does NOT permanently replace the baseline fact
     - `"conflict"`: contradicts an earlier fact without confirmation of which is true (keep both unresolved)
     - `"related"`: same entity/request/topic or new detail (reason, purpose, condition, clarification) that does NOT supersede the earlier fact
   - Never mark `"correction"` or `"update"` across different people or subjects.

6. **Script consistency**:
   - When the user writes consistently in a non-Latin script, keep extracted memories in that same script rather than switching languages mid-conversation."""

_CONFLICTS_REMOVED_OR_CLARIFIED: tuple[str, ...] = (
    "De-duplicated stacked rules: replaced ANRIL_WRITER_RULES + ANRIL_BOUNDED_CONTEXT_RULES with a single cohesive system block (actor/reported-speech, referent resolution, ambiguity, and no-import rules are each stated once).",
    "Resolved cross-turn linking contradiction: Approach A forbade importing/re-extracting from Existing Memories or Immediately Preceding Message in three places without explicitly permitting referencing earlier information to attach new reasons, purposes, conditions, corrections, or clarifications.",
    "Broadened causal target scope: clarified that a newly supplied reason or condition may explain an earlier request, preference, or statement — not only entities in the current turn or solely the immediately preceding turn.",
    "Added non-duplication rule for linked facts: explicitly states that referencing an earlier request does not require duplicating it as a separate memory (emit only the new fact/link with linked_memory_ids + link_relations when applicable).",
    "Protected third-party causal ownership: explicitly requires a third party's action or habit to retain its own independently stated reason.",
    "Added anti-spurious-causality guard: sentence proximity alone does not establish causality; unclear causal links must remain uncertain without inventing motives.",
    "Expanded slot separation from 4 to 5 explicit slots: actor, request owner, beneficiary/recipient, reason + what it explains, and uncertainty.",
    "Aligned turn-pair subsection header with causal linking rule: changed `CONTEXT ONLY — DO NOT EXTRACT OR DUPLICATE` to `CONTEXT ONLY — may be referenced to attach a new reason, condition, or clarification; do not duplicate`.",
    "Tightened idempotency detection: checks generated footer strictly after `## Current Date`, and falls back to exact rendered-block suffix matching when `## Current Date` is absent so spoofed markers in user text never suppress insertion.",
)

_SAFEGUARDS_PRESERVED: tuple[str, ...] = (
    "Speaker, recipient, request owner, and actor roles",
    "Reported speech and fused quotative/indirect-speech verb endings across languages",
    "Commitment strength, tentative offers, unconfirmed plans, hopes, and approximate quantities",
    "Reply-phrasing/formatting instructions preserving who speaks to whom",
    "Immediate compatible referent resolution and explicit switch-back to older subjects",
    "No copying of unverified names from earlier memories",
    "Genuine ambiguity kept neutral/uncertain without guessing",
    "No inferred gender, age, date, occasion, or motive",
    "No generalizing a single occurrence into a recurring pattern",
    "No unstated instructions or prohibitions",
    "Negations, self-corrections, and conditions/dependencies preserved",
    "Strict source grounding (no standalone duplicates or unrelated Existing Memories leakage)",
    "Typed `link_relations` (`correction`, `update`, `temporary`, `conflict`, `related`) restricted to same entity/subject",
    "Script consistency for non-Latin scripts",
    "100% static system-prompt suffix for provider prefix caching",
    "Literal suffix slicing for `# Output:` footer (safe against backslashes, regex escapes, and literal `# Output:` in user text)",
)


def apply_bounded_context_v2_rules(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Idempotently append `ANRIL_BOUNDED_CONTEXT_V2_RULES` to the static system message.

    Replaces (does not stack onto) `ANRIL_WRITER_RULES` + `ANRIL_BOUNDED_CONTEXT_RULES`.
    Non-mutating and cache-friendly: preserves the existing system prefix verbatim.
    """
    out = [dict(m) for m in messages]
    if not out:
        return out
    for msg in out:
        if msg.get("role") == "system":
            content = str(msg.get("content") or "")
            if ANRIL_BOUNDED_CONTEXT_V2_RULES not in content:
                msg["content"] = content + ANRIL_BOUNDED_CONTEXT_V2_RULES
            return out
    return [{"role": "system", "content": ANRIL_BOUNDED_CONTEXT_V2_RULES.lstrip()}, *out]


def format_turn_pair_v2_block(
    previous_message: dict[str, str] | None,
    current_message: dict[str, str],
) -> str:
    """Render the bounded turn pair with explicit roles and causal-reference boundaries."""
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
        f"{_PREV_HEADER_V2}\n"
        f"{prev_body}\n"
        f"{_CURR_HEADER_V2}\n"
        f"role: {curr_role}\n"
        f"content: {curr_content}"
    )


def append_turn_pair_v2(
    messages: list[dict[str, str]],
    *,
    previous_message: dict[str, str] | None,
    current_message: dict[str, str],
) -> list[dict[str, str]]:
    """Idempotently insert the v2 Turn Pair immediately before the final `\\n\\n# Output:` footer.

    Uses literal suffix slicing (never regex replacement strings) so backslashes,
    regex escapes, literal `# Output:`, and spoofed markers inside user text are
    handled safely without mutating the input list.
    """
    out = [dict(m) for m in messages]
    if not out:
        return out
    last = out[-1]
    if last.get("role") != "user":
        return out
    content = str(last.get("content") or "")
    block = format_turn_pair_v2_block(previous_message, current_message)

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


def _estimate_tokens(text: str) -> int:
    """Deterministic ~4 chars/token heuristic for English/ASCII prompt prose."""
    return round(len(text) / 4)


def prompt_diff_summary() -> dict[str, Any]:
    """Compute exact char count, estimated token delta, and rule diff vs Approach A."""
    from app.companion.memory_v3.mem0_oss_adapter import (
        ANRIL_BOUNDED_CONTEXT_RULES,
        ANRIL_WRITER_RULES,
        format_turn_pair_block,
    )

    approach_a_text = ANRIL_WRITER_RULES + ANRIL_BOUNDED_CONTEXT_RULES
    approach_b_text = ANRIL_BOUNDED_CONTEXT_V2_RULES

    a_chars = len(approach_a_text)
    b_chars = len(approach_b_text)
    a_words = len(approach_a_text.split())
    b_words = len(approach_b_text.split())
    a_tokens = _estimate_tokens(approach_a_text)
    b_tokens = _estimate_tokens(approach_b_text)

    sample_prev = {"role": "user", "content": ""}
    sample_curr = {"role": "user", "content": ""}
    a_pair_overhead = len(format_turn_pair_block(sample_prev, sample_curr))
    b_pair_overhead = len(format_turn_pair_v2_block(sample_prev, sample_curr))

    return {
        "mode": WRITER_MODE_V2,
        "replaces": ["ANRIL_WRITER_RULES", "ANRIL_BOUNDED_CONTEXT_RULES"],
        "token_estimator": "round(len(text) / 4)",
        "approach_a": {
            "writer_rules_chars": len(ANRIL_WRITER_RULES),
            "bounded_context_rules_chars": len(ANRIL_BOUNDED_CONTEXT_RULES),
            "system_addendum_chars": a_chars,
            "system_addendum_words": a_words,
            "estimated_tokens": a_tokens,
            "turn_pair_overhead_chars": a_pair_overhead,
        },
        "approach_b": {
            "system_addendum_chars": b_chars,
            "system_addendum_words": b_words,
            "estimated_tokens": b_tokens,
            "turn_pair_overhead_chars": b_pair_overhead,
        },
        "delta": {
            "system_addendum_chars": b_chars - a_chars,
            "system_addendum_pct": round(((b_chars - a_chars) / a_chars) * 100, 1) if a_chars else 0.0,
            "system_addendum_words": b_words - a_words,
            "estimated_tokens": b_tokens - a_tokens,
            "turn_pair_overhead_chars": b_pair_overhead - a_pair_overhead,
        },
        "conflicts_removed_or_clarified": list(_CONFLICTS_REMOVED_OR_CLARIFIED),
        "safeguards_preserved": list(_SAFEGUARDS_PRESERVED),
    }
