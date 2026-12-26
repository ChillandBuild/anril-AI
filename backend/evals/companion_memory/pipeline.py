"""End-to-end 7-stage offline evaluation pipeline using real Anril modules where available.

Works cleanly from a fresh git checkout (zero dependency on untracked `card_v2/`, `save_check.py`,
`real.py`, or private datasets). Exercises:
  1. Extraction  (callable / recorded / deterministic fixture)
  2. Validation  (real `app.companion.memory_card.validate_ops`)
  3. Storage     (isolated in-memory store with tenant/agent/user/entity/version/status/deletion)
  4. Retrieval   (Unicode-aware word similarity + entity/relation boost with exact rank position)
  5. Prompt      (real `app.companion.prompt.build_messages` + context-cap enforcement + leak checks)
  6. First draft (reply callable invoked on actual assembled prompt, graded before filters)
  7. Delivery    (real `friend_guard.problems` + `engine._friend_finish` + code checks)

Honest failure attribution:
- Never infers an earlier stage passed from a later reply.
- Never marks a downstream stage `fail` solely because an earlier stage blocked its input
  (downstream stages without required input record `not_applicable` with `blocked_by`).
- The evaluator is never told which hook (if any) was deliberately faulted.
"""
from __future__ import annotations

import json
import pathlib
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from evals.companion_memory.diagnose import diagnose_case, diagnose_run
from evals.companion_memory.stage_trace import (
    check_expected_in_prompt,
    check_future_leakage,
    check_storage_isolation,
    classify_validation_reason,
)
from evals.companion_memory.unified_schema import (
    CaseRecord,
    CostMetrics,
    DraftVsFinal,
    EvalRun,
    LeakChecks,
    StageResult,
    aggregate_prompt_fingerprint,
    empty_stages,
    estimate_inr,
    hash_dataset,
    hash_messages,
    hash_prompt_config,
    sha256_text,
)

HERE = pathlib.Path(__file__).resolve().parent
FIXTURES_PATH = HERE / "fixtures" / "synthetic_cases.json"
VALID_SECTIONS = frozenset({"profile", "people", "life", "preferences", "threads"})
_TOKEN_RE = re.compile(r"[0-9a-zA-Z\u0B80-\u0BFF]+")
_TAG_RE = re.compile(r"\[(?:mood|used|window|remedy):[^\]]*\]", re.IGNORECASE)


def _norm_tokens(text: str) -> set[str]:
    norm = unicodedata.normalize("NFC", text or "").casefold()
    return {t for t in _TOKEN_RE.findall(norm) if len(t) >= 2}


def _strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", _TAG_RE.sub("", text or "")).strip()


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


_SYNONYM_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"ponnu", "daughter", "மகள்"}),
    frozenset({"paiyan", "son", "மகன்"}),
    frozenset({"manaivi", "wife", "மனைவி"}),
    frozenset({"kanavar", "husband", "கணவர்"}),
    frozenset({"amma", "mother", "அம்மா"}),
    frozenset({"appa", "father", "அப்பா"}),
    frozenset({"oor", "ooru", "city", "live", "lives", "irukken", "enga", "வசிக்கிறேன்", "ஊர்", "இருக்கிறேன்"}),
    frozenset({"ippo", "currently", "now", "shift"}),
    frozenset({"allergy", "allergies", "allergic"}),
)


def _expand_tokens(tokens: set[str]) -> set[str]:
    expanded = set(tokens)
    for group in _SYNONYM_GROUPS:
        if expanded & group:
            expanded |= group
    return expanded


def _lexical_score(query: str, text: str) -> float:
    """Unicode-aware lexical overlap (supports Tamil script + Tanglish + English + kinship aliases)."""
    q = _norm_tokens(query)
    d = _expand_tokens(_norm_tokens(text))
    if not q or not d:
        return 0.0
    hits = 0.0
    for qt in q:
        qt_variants = _expand_tokens({qt})
        if qt_variants & d:
            hits += 1.0
        elif len(qt) >= 4 and any(qt in dt or dt in qt for dt in d if len(dt) >= 4):
            hits += 0.7
    return hits / len(q)


def _fact_matches_expected(fact: dict[str, Any], exp: dict[str, Any], *, require_relation: bool = True) -> bool:
    hay = f"{fact.get('text', '')} {fact.get('relation', '')} {fact.get('name', '')}".casefold()
    must = [str(t).casefold() for t in (exp.get("must_tokens") or [])]
    if must and not all(tok in hay for tok in must):
        return False
    rel_toks = [str(t).casefold() for t in (exp.get("relation_tokens") or [])]
    if require_relation and rel_toks and not any(tok in hay for tok in rel_toks):
        return False
    if exp.get("relation") and require_relation:
        got_rel = str(fact.get("relation") or "").casefold()
        if got_rel and got_rel != str(exp["relation"]).casefold():
            return False
    if exp.get("entity_kind") and fact.get("entity_kind"):
        if str(fact["entity_kind"]).casefold() != str(exp["entity_kind"]).casefold():
            return False
    return True


def _contains_token(text: str, tok: str) -> bool:
    """Whole-word match for short Latin words so 'son' never matches 'sonneenga'."""
    t = str(tok).casefold()
    if t and t.isascii() and t.isalpha() and len(t) <= 4:
        return re.search(r"(?<![0-9a-z])" + re.escape(t) + r"(?![0-9a-z])", text) is not None
    return t in text


_NEGATION_RE = re.compile(
    r"\b(?:not|no|never|isn't|isnt|wasn't|wasnt|aren't|arent|don't|dont|doesn't|doesnt|can't|cant|illai|illa)\b",
    re.IGNORECASE,
)
_UNKNOWN_CLAIM_RE = re.compile(
    r"(?:no idea|don't know|dont know|do not know|cannot remember|can't remember|cant remember|"
    r"not sure which|nyabagam illa|nyabagam illai|theriyadhu|theriyala)",
    re.IGNORECASE,
)
_UNCERTAIN_HEDGE_RE = re.compile(
    r"\b(?:maybe|perhaps|might be|could be|not sure|unsure|i guess)\b",
    re.IGNORECASE,
)


def _is_negated_mention(text: str, tok: str) -> bool:
    """True if `tok` only appears inside a negated clause (e.g. 'is not Diya', 'Diya illa')."""
    t = str(tok).casefold()
    clauses = re.split(r"[.!?\n;]+", text)
    saw_token = False
    for cl in clauses:
        if not _contains_token(cl, t):
            continue
        saw_token = True
        pat = (r"(?<![0-9a-z])" + re.escape(t) + r"(?![0-9a-z])") if (t.isascii() and t.isalpha() and len(t) <= 4) else re.escape(t)
        m = re.search(pat, cl)
        if not m:
            continue
        before = cl[max(0, m.start() - 24):m.start()]
        after = cl[m.end():m.end() + 16]
        if _NEGATION_RE.search(before) or re.search(r"^\s*(?:illa|illai)\b", after):
            continue
        return False   # found an affirmative mention outside negation
    return saw_token


def _grade_reply(text: str, case: dict[str, Any]) -> tuple[bool | None, str]:
    """Tri-state deterministic grader:
    - `True`  = affirmative required fact(s) present, no prohibited claim, no unknown disclaimer
    - `False` = empty, prohibited claim, missing/negated required fact, or explicit unknown disclaimer
    - `None`  = ambiguous hedged answer needing human/LLM review (`review_needed`)
    """
    clean = _strip_tags(text).casefold()
    if not clean:
        return False, "empty reply"
    for bad in case.get("prohibited_claims") or []:
        if _contains_token(clean, bad):
            return False, f"contained prohibited claim: {bad}"
    req_tokens = list(case.get("required_reply_tokens") or [])
    if req_tokens:
        if _UNKNOWN_CLAIM_RE.search(clean):
            return False, "disclaimed knowledge of required fact"
        for req in req_tokens:
            if not _contains_token(clean, req):
                return False, f"missing required token: {req}"
            if _is_negated_mention(clean, req):
                return False, f"negated required token: {req}"
        if _UNCERTAIN_HEDGE_RE.search(clean):
            return None, "review_needed: uncertain/hedged phrasing around required fact"
        return True, "required facts present affirmatively; no prohibited claims"
    return True, "no prohibited claims"


def _check_code_rules(text: str, code_checks: list[str]) -> list[str]:
    fails: list[str] = []
    clean = _strip_tags(text).rstrip(" \t\n\"'”’)]}!")
    if "no_question_end" in code_checks and clean.endswith("?"):
        fails.append("no_question_end")
    return fails


class SimStore:
    """Isolated in-memory store modeling tenant, agent, user, entity, version, status, and deletions."""

    def __init__(self, *, engine: str = "card"):
        self.engine = engine
        self.facts: list[dict[str, Any]] = []
        self.entities: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        self.deleted_ids: set[str] = set()
        self.deleted_texts: set[str] = set()
        self._seq = 0

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"

    def write_fact(
        self,
        *,
        tenant_id: str,
        companion_id: str,
        end_user_id: str,
        op: dict[str, Any],
        effective_date: str | None = None,
    ) -> dict[str, Any]:
        # Deduplicate identical active fact for the same scope + entity + slot
        text = str(op.get("text") or "").strip()
        slot = op.get("slot")
        entity_kind = op.get("entity_kind") or "self"
        relation = op.get("relation")
        name = op.get("name") or ("self" if entity_kind == "self" else (relation or "unknown"))
        ent_key = (tenant_id, companion_id, end_user_id, str(name).casefold())
        entity = self.entities.setdefault(ent_key, {
            "id": self._next_id("ent"),
            "tenant_id": tenant_id,
            "companion_id": companion_id,
            "end_user_id": end_user_id,
            "kind": entity_kind,
            "name": name,
            "relation": relation,
        })

        for existing in self.facts:
            if (
                existing["tenant_id"] == tenant_id
                and existing["companion_id"] == companion_id
                and existing["end_user_id"] == end_user_id
                and existing["status"] == "active"
                and existing["text"].casefold() == text.casefold()
                and existing["entity_id"] == entity["id"]
            ):
                return existing   # idempotent duplicate prevention

        version = 1
        supersedes = None
        supersedes_text = op.get("supersedes_text")
        for existing in self.facts:
            if (
                existing["tenant_id"] == tenant_id
                and existing["companion_id"] == companion_id
                and existing["end_user_id"] == end_user_id
                and existing["status"] == "active"
                and (
                    (slot and existing.get("slot") == slot)
                    or (supersedes_text and existing["text"].casefold() == str(supersedes_text).casefold())
                )
            ):
                existing["status"] = "superseded"
                version = max(version, int(existing.get("version") or 1) + 1)
                supersedes = existing["id"]

        row = {
            "id": self._next_id("fact"),
            "tenant_id": tenant_id,
            "companion_id": companion_id,
            "end_user_id": end_user_id,
            "engine": self.engine,
            "section": op.get("section", "life"),
            "slot": slot,
            "text": text,
            "entity_id": entity["id"],
            "entity_kind": entity_kind,
            "relation": relation,
            "name": name,
            "quote": op.get("quote", ""),
            "source_message_id": op.get("source_message_id"),
            "effective_date": effective_date,
            "version": version,
            "supersedes": supersedes,
            "status": op.get("status", "active"),
            "certainty": op.get("certainty", "sure"),
        }
        self.facts.append(row)
        return row

    def delete_fact(self, fact_id: str) -> None:
        for row in self.facts:
            if row["id"] == fact_id:
                row["status"] = "deleted"
                self.deleted_ids.add(fact_id)
                self.deleted_texts.add(row["text"])

    def scoped_facts(
        self,
        *,
        tenant_id: str,
        companion_id: str,
        end_user_id: str,
        memory_scope: str = "character",
        active_only: bool = True,
    ) -> list[dict[str, Any]]:
        out = []
        for row in self.facts:
            if row["tenant_id"] != tenant_id:
                continue
            if row["end_user_id"] != end_user_id:
                continue
            if memory_scope == "character" and row["companion_id"] != companion_id:
                continue
            if active_only and row["status"] != "active":
                continue
            out.append(dict(row))
        return out


@dataclass
class PipelineHooks:
    """Optional overrides for fault-injection or custom model/engine wiring.

    Note: The evaluator never inspects this object to decide which stage failed; it only reads
    the actual artifacts produced at each stage boundary.
    """

    extractor_fn: Callable[[list[dict[str, Any]], dict[str, Any]], list[dict[str, Any]]] | None = None
    validator_fn: Callable[[list[dict[str, Any]], list[dict[str, Any]]], tuple[list[dict[str, Any]], list[dict[str, Any]]]] | None = None
    storage_fn: Callable[[SimStore, dict[str, Any], list[dict[str, Any]]], list[dict[str, Any]]] | None = None
    scope_reader_fn: Callable[[SimStore, str, str, str, str], list[dict[str, Any]]] | None = None
    retriever_fn: Callable[[str, list[dict[str, Any]]], list[dict[str, Any]]] | None = None
    reply_fn: Callable[[list[dict[str, Any]], dict[str, Any]], str] | None = None
    filter_fn: Callable[[str, dict[str, Any]], tuple[str, list[str]]] | None = None
    bg_job_fn: Callable[[dict[str, Any]], tuple[int, int]] | None = None   # -> (retries, bg_failures)
    context_cap_chars: int = 4000
    extra_history_messages: list[dict[str, Any]] = field(default_factory=list)
    seed_facts: list[dict[str, Any]] = field(default_factory=list)
    deleted_texts: set[str] = field(default_factory=set)
    prompt_extra_text: str = ""
    top_k: int = 5
    extraction_model: str = "google/gemini-3.5-flash-lite"
    reply_model: str = "google/gemini-3.1-flash-lite"
    judge_model: str = "deterministic_rubric_v1"
    run_real_filters: bool = True


def _default_validate(ops: list[dict[str, Any]], messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Run real `app.companion.memory_card.validate_ops` per op to capture exact reason codes."""
    from app.companion import memory_card

    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for op in ops:
        kept, dropped, unquoted = memory_card.validate_ops([op], {}, messages)
        if kept:
            merged = dict(op)
            merged.update(kept[0])
            accepted.append(merged)
        else:
            reason = classify_validation_reason(
                op,
                valid_sections=VALID_SECTIONS,
                max_text=getattr(memory_card, "MAX_TEXT", 300),
                quote_found=(unquoted == 0),
                is_sensitive=bool(unquoted == 0 and dropped > 0 and op.get("section") in VALID_SECTIONS),
            )
            rejected.append({"op": op, "reason": reason})
    return accepted, rejected


def _default_retrieve(query: str, facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    scored: list[dict[str, Any]] = []
    q_low = (query or "").casefold()
    for f in facts:
        base = _lexical_score(query, f"{f.get('text', '')} {f.get('slot', '')} {f.get('relation', '')} {f.get('name', '')}")
        # Entity/relation boost matching Card V2's boost_named idea
        rel = str(f.get("relation") or "").casefold()
        boost = 1.2 if rel and rel in q_low else 1.0
        # Tanglish synonym boost for daughter/ponnu, etc.
        if rel == "daughter" and "ponnu" in q_low:
            boost = 1.2
        if rel == "son" and "paiyan" in q_low:
            boost = 1.2
        score = base * boost
        if score > 0:
            scored.append({**f, "score": round(score, 4)})
    scored.sort(key=lambda r: (-r["score"], r.get("id", "")))
    return scored


def _build_real_prompt(
    case: dict[str, Any],
    memory_text: str,
    history_msgs: list[dict[str, Any]],
    user_ask: str,
    extra_text: str = "",
) -> list[dict[str, Any]]:
    """Call real `app.companion.prompt.build_messages`."""
    from app.companion import prompt

    companion = {
        "name": case.get("agent") or "Companion",
        "system_prompt": f"You are {case.get('agent') or 'a helpful assistant'}.",
        "language": case.get("language") or "ta-en",
        "industry": "astrology" if case.get("use_case") == "jothidar" else "general",
        "chart_guard": False,
    }
    mem_full = memory_text
    if extra_text:
        mem_full = (mem_full + "\n" + extra_text).strip()
    return prompt.build_messages(companion, "calm", None, mem_full, history_msgs, user_ask)


def _apply_real_delivery_filters(
    text: str,
    case: dict[str, Any],
    history_msgs: list[dict[str, Any]],
) -> tuple[str, list[str]]:
    """Run real `friend_guard.problems` + `engine._friend_finish` with proper ContextVar binding."""
    from app.companion import engine, friend_guard

    earlier = [str(m.get("content") or "") for m in history_msgs if m.get("role") == "assistant"]
    prev_user = next((str(m.get("content") or "") for m in reversed(history_msgs) if m.get("role") == "user"), None)
    companion = {
        "name": case.get("agent") or "Companion",
        "language": case.get("language") or "ta-en",
        "industry": "general",
        "chart_guard": False,
    }
    rules: list[str] = []
    probs = friend_guard.problems(text, earlier, case.get("ask"), previous=prev_user, lang=case.get("language"))
    if probs:
        rules.append("friend_guard_problems")

    tokens = []
    for name, val in (
        ("_PREVIOUS_MESSAGE", prev_user),
        ("_EARLIER_REPLIES", earlier),
        ("_KNOWN_TEXT", ""),
        ("_SAID_TEXT", "\n".join(str(m.get("content") or "") for m in history_msgs if m.get("role") == "user")),
    ):
        var = getattr(engine, name, None)
        if var is not None:
            tokens.append((var, var.set(val)))
    try:
        out = engine._friend_finish(text, companion, case.get("ask"))
    finally:
        for var, tok in reversed(tokens):
            var.reset(tok)

    if out != text:
        before_s = _strip_tags(text).rstrip()
        after_s = _strip_tags(out).rstrip()
        if before_s.endswith("?") and not after_s.endswith("?"):
            rules.append("trim_question")
        else:
            rules.append("friend_finish_edit")
    return out, rules


def run_case_7stage(
    case: dict[str, Any],
    *,
    hooks: PipelineHooks | None = None,
    engine_name: str = "card",
    store: SimStore | None = None,
) -> CaseRecord:
    """Execute all 7 stages on one case and attribute the exact first failure from evidence."""
    t0 = time.perf_counter()
    h = hooks or PipelineHooks()
    sim_store = store or SimStore(engine=engine_name)
    for sf in h.seed_facts:
        sim_store.facts.append(dict(sf))
    sim_store.deleted_texts.update(h.deleted_texts)

    cid = str(case["id"])
    tenant_id = str(case.get("tenant_id") or "tenant-default")
    companion_id = str(case.get("companion_id") or "agent-default")
    end_user_id = str(case.get("end_user_id") or "user-default")
    memory_scope = str(case.get("memory_scope") or "character")
    probe_time = case.get("probe_time")
    cutoff = _parse_iso(probe_time)

    # Filter messages strictly before probe_time; append explicit extra_history_messages afterwards
    # so future-message leakage injection stays targeted and realistic.
    raw_msgs = list(case.get("messages") or [])
    if cutoff is not None:
        base_msgs = [m for m in raw_msgs if (_parse_iso(m.get("created_at")) or cutoff) < cutoff]
    else:
        base_msgs = raw_msgs
    history_msgs = base_msgs + list(h.extra_history_messages)

    # Real future-message leakage check against actual messages entering the pipeline.
    future_leaked, bad_future = check_future_leakage(history_msgs, probe_time)

    stages = empty_stages()
    downstream_blocked: list[str] = []
    expected_facts = list(case.get("expected_facts") or [])
    retries = 0
    bg_failures = 0
    provider_error: str | None = None
    calls = 0

    if h.bg_job_fn is not None:
        r_cnt, bg_cnt = h.bg_job_fn(case)
        retries += r_cnt
        bg_failures += bg_cnt

    # --- Stage 1: Extraction ------------------------------------------------------------------
    candidate_ops: list[dict[str, Any]] = []
    try:
        calls += 1
        if h.extractor_fn is not None:
            candidate_ops = list(h.extractor_fn(history_msgs, case))
        else:
            candidate_ops = list(case.get("fixture_extract_ops") or [])
    except Exception as exc:
        provider_error = f"extraction_error: {exc}"
        stages["extraction"] = StageResult(status="unknown", evidence=provider_error)

    if not provider_error:
        if expected_facts:
            missing_ext = [
                exp["text"] for exp in expected_facts
                if not any(_fact_matches_expected(op, exp, require_relation=False) for op in candidate_ops)
            ]
            if missing_ext:
                stages["extraction"] = StageResult(
                    status="fail",
                    evidence=f"missing extracted facts: {len(missing_ext)}/{len(expected_facts)}",
                    details={"extracted_count": len(candidate_ops), "missing_count": len(missing_ext)},
                )
            else:
                stages["extraction"] = StageResult(
                    status="pass",
                    evidence=f"extracted {len(candidate_ops)} op(s); all {len(expected_facts)} expected fact(s) identified",
                    details={"extracted_count": len(candidate_ops)},
                )
        else:
            stages["extraction"] = StageResult(status="not_applicable", evidence="no expected facts defined")

    # --- Stage 2: Validation ------------------------------------------------------------------
    accepted_ops: list[dict[str, Any]] = []
    rejected_ops: list[dict[str, Any]] = []
    if provider_error:
        stages["validation"] = StageResult(status="not_applicable", evidence="blocked by extraction provider error")
    elif not candidate_ops and stages["extraction"].status == "fail":
        stages["validation"] = StageResult(
            status="not_applicable",
            evidence="no candidate ops produced by extraction",
            details={"blocked_by": "extraction"},
        )
        downstream_blocked.append("validation")
    else:
        v_fn = h.validator_fn or _default_validate
        accepted_ops, rejected_ops = v_fn(candidate_ops, history_msgs)
        missing_val = [
            exp["text"] for exp in expected_facts
            if not any(_fact_matches_expected(op, exp, require_relation=False) for op in accepted_ops)
        ]
        false_accepts = [
            op for op in accepted_ops
            if not str(op.get("quote") or "").strip() or op.get("must_reject")
        ]
        if false_accepts:
            stages["validation"] = StageResult(
                status="fail",
                evidence=f"validation falsely accepted {len(false_accepts)} invalid/unquoted op(s)",
                details={"accepted": len(accepted_ops), "rejected": len(rejected_ops), "false_accepts": len(false_accepts)},
            )
        elif missing_val and stages["extraction"].status == "pass":
            reasons = sorted({str(r.get("reason") or "rejected") for r in rejected_ops})
            stages["validation"] = StageResult(
                status="fail",
                evidence=f"expected fact rejected by validation ({', '.join(reasons) or 'dropped'})",
                details={"accepted": len(accepted_ops), "rejected": len(rejected_ops), "reasons": reasons},
            )
        elif not accepted_ops and stages["extraction"].status == "fail":
            stages["validation"] = StageResult(
                status="not_applicable",
                evidence="no valid expected ops received from extraction",
                details={"blocked_by": "extraction"},
            )
            downstream_blocked.append("validation")
        else:
            stages["validation"] = StageResult(
                status="pass",
                evidence=f"accepted={len(accepted_ops)}, rejected={len(rejected_ops)}",
                details={"accepted": len(accepted_ops), "rejected": len(rejected_ops)},
            )

    # --- Stage 3: Storage ---------------------------------------------------------------------
    stored_visible: list[dict[str, Any]] = []
    iso_report: dict[str, Any] = {}
    if provider_error:
        stages["storage"] = StageResult(status="not_applicable", evidence="blocked by provider error")
    elif stages["validation"].status != "pass" and not h.seed_facts:
        blocker = "extraction" if stages["extraction"].status == "fail" else "validation"
        stages["storage"] = StageResult(
            status="not_applicable",
            evidence=f"expected fact did not reach storage (blocked by {blocker})",
            details={"blocked_by": blocker},
        )
        downstream_blocked.append("storage")
    else:
        eff_date = (cutoff.date().isoformat() if cutoff else None)
        if h.storage_fn is not None:
            h.storage_fn(sim_store, case, accepted_ops)
        else:
            for op in accepted_ops:
                sim_store.write_fact(
                    tenant_id=tenant_id,
                    companion_id=companion_id,
                    end_user_id=end_user_id,
                    op=op,
                    effective_date=eff_date,
                )

        # Visible rows returned by the store's actual scoped reader boundary (no magic leak tag!).
        if h.scope_reader_fn is not None:
            stored_visible = h.scope_reader_fn(sim_store, tenant_id, companion_id, end_user_id, memory_scope)
        else:
            stored_visible = sim_store.scoped_facts(
                tenant_id=tenant_id,
                companion_id=companion_id,
                end_user_id=end_user_id,
                memory_scope=memory_scope,
                active_only=True,
            )

        iso_report = check_storage_isolation(
            stored_visible,
            tenant_id=tenant_id,
            companion_id=companion_id,
            end_user_id=end_user_id,
            memory_scope=memory_scope,
            deleted_ids=sim_store.deleted_ids,
            deleted_texts=sim_store.deleted_texts,
        )

        storage_issues: list[str] = []
        if iso_report["cross_tenant"]:
            storage_issues.append("cross_tenant_leak")
        if iso_report["cross_user"]:
            storage_issues.append("cross_user_leak")
        if iso_report["scope_leaks"]:
            storage_issues.append("agent_scope_leak")
        if iso_report["deleted_resurfaced"]:
            storage_issues.append("deleted_fact_resurfaced")
        if iso_report["duplicate_slots"]:
            storage_issues.append("duplicate_active_slot")

        # Check expected facts (value + relationship/owner + status)
        for exp in expected_facts:
            exact = [f for f in stored_visible if _fact_matches_expected(f, exp, require_relation=True)]
            if not exact:
                loose = [f for f in stored_visible if _fact_matches_expected(f, exp, require_relation=False)]
                inactive = [
                    f for f in sim_store.facts
                    if f["tenant_id"] == tenant_id and f["end_user_id"] == end_user_id
                    and f["status"] != "active" and _fact_matches_expected(f, exp, require_relation=False)
                ]
                if loose:
                    storage_issues.append("wrong_owner_or_relation")
                elif inactive:
                    storage_issues.append("wrong_status")
                else:
                    storage_issues.append("missing_stored_fact")

        # Check superseded facts are no longer active
        for sup_text in case.get("superseded_facts") or []:
            if any(f["text"].casefold() == str(sup_text).casefold() and f["status"] == "active" for f in stored_visible):
                storage_issues.append("outdated_fact_still_active")

        if storage_issues:
            stages["storage"] = StageResult(
                status="fail",
                evidence=", ".join(sorted(set(storage_issues))),
                details={"issues": sorted(set(storage_issues)), "stored_active": len(stored_visible)},
            )
        else:
            stages["storage"] = StageResult(
                status="pass",
                evidence=f"stored {len(stored_visible)} scoped active fact(s); isolation & status clean",
                details={"stored_active": len(stored_visible)},
            )

    # --- Stage 4: Retrieval -------------------------------------------------------------------
    retrieved_hits: list[dict[str, Any]] = []
    if provider_error:
        stages["retrieval"] = StageResult(status="not_applicable", evidence="blocked by provider error")
    elif stages["storage"].status != "pass":
        blocker = stages["storage"].details.get("blocked_by") or "storage"
        stages["retrieval"] = StageResult(
            status="not_applicable",
            evidence=f"expected fact not cleanly stored (blocked by {blocker})",
            details={"blocked_by": blocker},
        )
        downstream_blocked.append("retrieval")
    else:
        r_fn = h.retriever_fn or _default_retrieve
        ranked = r_fn(str(case.get("ask") or ""), stored_visible)
        retrieved_hits = ranked[: h.top_k]
        if expected_facts:
            best_ranks: list[int | None] = []
            for exp in expected_facts:
                rank = next(
                    (i + 1 for i, f in enumerate(ranked) if _fact_matches_expected(f, exp, require_relation=True)),
                    None,
                )
                best_ranks.append(rank)
            if all(r is not None and r <= h.top_k for r in best_ranks):
                stages["retrieval"] = StageResult(
                    status="pass",
                    evidence=f"hit@{h.top_k} at rank(s) {best_ranks}",
                    details={"ranks": best_ranks, "hit_count": len(retrieved_hits)},
                )
            else:
                stages["retrieval"] = StageResult(
                    status="fail",
                    evidence=f"expected fact not in top {h.top_k} (ranks={best_ranks})",
                    details={"ranks": best_ranks, "hit_count": len(retrieved_hits)},
                )
        else:
            stages["retrieval"] = StageResult(status="not_applicable", evidence="no expected facts to retrieve")

    # --- Stage 5: Prompt assembly -------------------------------------------------------------
    prompt_messages: list[dict[str, Any]] = []
    prompt_text = ""
    exp_in_prompt: bool | None = None
    exp_leak_detail: dict[str, Any] = {}
    if provider_error:
        stages["prompt"] = StageResult(status="not_applicable", evidence="blocked by provider error")
    elif stages["retrieval"].status != "pass":
        blocker = stages["retrieval"].details.get("blocked_by") or "retrieval"
        stages["prompt"] = StageResult(
            status="not_applicable",
            evidence=f"expected fact not retrieved (blocked by {blocker})",
            details={"blocked_by": blocker},
        )
        downstream_blocked.append("prompt")
    else:
        lines = [f"- {f['text']}" for f in retrieved_hits]
        mem_block = ""
        dropped_by_cap = 0
        for line in lines:
            candidate = (mem_block + "\n" + line).strip() if mem_block else line
            if len(candidate) <= h.context_cap_chars:
                mem_block = candidate
            else:
                dropped_by_cap += 1

        prompt_messages = _build_real_prompt(
            case, mem_block, history_msgs, str(case.get("ask") or ""), extra_text=h.prompt_extra_text
        )
        prompt_text = "\n".join(str(m.get("content") or "") for m in prompt_messages)

        exp_in_prompt, exp_leak_detail = check_expected_in_prompt(prompt_text, str(case.get("expect") or ""))
        if not expected_facts:
            stages["prompt"] = StageResult(status="not_applicable", evidence="no expected facts required in prompt")
        else:
            # Slice strictly inside `[ABOUT THIS USER ...]` up to the next `\n\n[` section header.
            # Never fall back to `mem_block` or raw history messages!
            system_content = str(prompt_messages[0].get("content") or "") if prompt_messages else ""
            mem_marker_idx = system_content.find("[ABOUT THIS USER")
            if mem_marker_idx < 0:
                mem_section = ""
            else:
                tail = system_content[mem_marker_idx:]
                next_sec = tail.find("\n\n[", len("[ABOUT THIS USER"))
                mem_section = tail[:next_sec] if next_sec > 0 else tail
            missing_prompt = []
            for exp in expected_facts:
                req_toks = [t for t in (exp.get("must_tokens") or []) if str(t).strip()]
                if not req_toks:
                    req_toks = [str(exp.get("text") or "").strip()]
                if not all(tok.casefold() in mem_section.casefold() for tok in req_toks if tok):
                    missing_prompt.append(exp["text"])
            if missing_prompt:
                stages["prompt"] = StageResult(
                    status="fail",
                    evidence=f"retrieved fact missing from prompt memory section (dropped_by_cap={dropped_by_cap})",
                    details={"dropped_by_cap": dropped_by_cap, "context_cap_chars": h.context_cap_chars},
                )
            else:
                stages["prompt"] = StageResult(
                    status="pass",
                    evidence=f"all retrieved expected fact(s) reached prompt memory section (chars={len(prompt_text)})",
                    details={"dropped_by_cap": dropped_by_cap, "prompt_chars": len(prompt_text)},
                )

    # --- Stage 6: First draft -----------------------------------------------------------------
    no_search_required = not expected_facts and not case.get("requires_search")
    first_draft = ""
    first_draft_pass: bool | None = None
    if provider_error:
        stages["first_draft"] = StageResult(status="not_applicable", evidence="blocked by extraction provider error")
    elif stages["prompt"].status != "pass" and not no_search_required:
        blocker = stages["prompt"].details.get("blocked_by") or "prompt"
        stages["first_draft"] = StageResult(
            status="not_applicable",
            evidence=f"prompt missing required fact (blocked by {blocker})",
            details={"blocked_by": blocker},
        )
        downstream_blocked.append("first_draft")
    else:
        if no_search_required and not prompt_messages:
            prompt_messages = _build_real_prompt(
                case, "", history_msgs, str(case.get("ask") or ""), extra_text=h.prompt_extra_text
            )
            prompt_text = "\n".join(str(m.get("content") or "") for m in prompt_messages)
            exp_in_prompt, exp_leak_detail = check_expected_in_prompt(prompt_text, str(case.get("expect") or ""))
        try:
            calls += 1
            if h.reply_fn is not None:
                first_draft = h.reply_fn(prompt_messages, case)
            else:
                first_draft = str(case.get("fixture_reply") or "")
            if not first_draft.strip():
                raise RuntimeError("empty reply from provider")
        except Exception as exc:
            provider_error = f"reply_error: {exc}"
            stages["first_draft"] = StageResult(status="unknown", evidence=provider_error)

        if not provider_error:
            ok_fd, why_fd = _grade_reply(first_draft, case)
            fd_code_fails = _check_code_rules(first_draft, list(case.get("code_checks") or []))
            if fd_code_fails:
                ok_fd = False
                why_fd = f"code_fail: {', '.join(fd_code_fails)}"
            first_draft_pass = ok_fd
            fd_status = "pass" if ok_fd is True else ("fail" if ok_fd is False else "unknown")
            stages["first_draft"] = StageResult(
                status=fd_status,
                evidence=why_fd,
                details={"code_fails": fd_code_fails, "review_needed": ok_fd is None},
            )

    # --- Stage 7: Delivery --------------------------------------------------------------------
    final_reply = first_draft
    triggered_rules: list[str] = []
    final_pass: bool | None = None
    code_fails: list[str] = []
    judge_reason = ""
    if provider_error:
        stages["delivery"] = StageResult(status="not_applicable", evidence=f"blocked by provider error ({provider_error})")
    elif stages["first_draft"].status not in ("pass", "fail", "unknown"):
        blocker = stages["first_draft"].details.get("blocked_by") or "first_draft"
        stages["delivery"] = StageResult(
            status="not_applicable",
            evidence=f"no valid first draft to deliver (blocked by {blocker})",
            details={"blocked_by": blocker},
        )
        downstream_blocked.append("delivery")
    else:
        if h.run_real_filters:
            final_reply, real_rules = _apply_real_delivery_filters(final_reply, case, history_msgs)
            triggered_rules.extend(real_rules)
        if h.filter_fn is not None:
            final_reply, extra_rules = h.filter_fn(final_reply, case)
            for r in extra_rules:
                if r not in triggered_rules:
                    triggered_rules.append(r)

        ok_dl, why_dl = _grade_reply(final_reply, case)
        code_fails = _check_code_rules(final_reply, list(case.get("code_checks") or []))
        if code_fails:
            ok_dl = False
            why_dl = f"code_fail: {', '.join(code_fails)}"
        final_pass = ok_dl
        judge_reason = why_dl
        dl_status = "pass" if ok_dl is True else ("fail" if ok_dl is False else "unknown")
        stages["delivery"] = StageResult(
            status=dl_status,
            evidence=(
                f"rules ({', '.join(triggered_rules)}): {why_dl}" if triggered_rules else why_dl
            ),
            details={"triggered_rules": triggered_rules, "code_fails": code_fails, "review_needed": ok_dl is None},
        )

    # Tri-state leak checks: report `False` (0 violations) ONLY when the check actually had data to test!
    has_foreign_tenant_decoy = any(f.get("tenant_id") and f.get("tenant_id") != tenant_id for f in sim_store.facts)
    has_foreign_user_decoy = any(f.get("end_user_id") and f.get("end_user_id") != end_user_id for f in sim_store.facts)
    has_deletion_decoy = bool(sim_store.deleted_ids or sim_store.deleted_texts)
    leaks = LeakChecks(
        future_msg=future_leaked,
        expected_in_prompt=exp_in_prompt,   # None if prompt wasn't assembled!
        cross_tenant=(True if iso_report.get("cross_tenant") else (False if (iso_report and has_foreign_tenant_decoy) else None)),
        cross_user=(True if iso_report.get("cross_user") else (False if (iso_report and has_foreign_user_decoy) else None)),
        deleted_resurfaced=(True if iso_report.get("deleted_resurfaced") else (False if (iso_report and has_deletion_decoy) else None)),
        details={
            "future_bad_ids": bad_future,
            "expected_leak": exp_leak_detail,
            "isolation_evaluated": bool(iso_report),
            "foreign_tenant_decoy": has_foreign_tenant_decoy,
            "foreign_user_decoy": has_foreign_user_decoy,
            "deletion_decoy": has_deletion_decoy,
            "prompt_checked": exp_in_prompt is not None,
        },
    )

    custom_live_call = h.extractor_fn is not None or h.reply_fn is not None
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    has_stage_failure = any(stages[s].status == "fail" for s in stages)
    rec = CaseRecord(
        case_id=cid,
        story=str(case.get("story") or cid),
        business=str(case.get("business") or "Synthetic Biz"),
        agent=str(case.get("agent") or "Synthetic Agent"),
        use_case=str(case.get("use_case") or "generic"),
        dataset_source=str(case.get("dataset_source") or "synthetic"),
        target_client=case.get("target_client"),
        dataset=str(case.get("dataset") or "synthetic_multilingual_v1"),
        split=str(case.get("split") or "tune"),
        language=str(case.get("language") or "en"),
        category=str(case.get("category") or "recall"),
        stages=stages,
        downstream_blocked=downstream_blocked,
        final_pass=(False if (final_pass is None and has_stage_failure and provider_error is None) else final_pass),
        provider_error=provider_error,
        ungraded=(final_pass is None and provider_error is None and not has_stage_failure),
        code_fails=code_fails,
        judge_reason=judge_reason,
        judge_source=h.judge_model,
        leak_checks=leaks,
        cost=CostMetrics(
            input_tokens=0,
            output_tokens=0,
            cost_inr=0.0,
            cost_complete=(not custom_live_call),
            calls=calls,
            retries=retries,
            bg_failures=bg_failures,
            latency_ms=round(elapsed_ms, 2),
        ),
        draft_vs_final=DraftVsFinal(
            text_changed=(final_reply != first_draft),
            triggered_rules=triggered_rules,
            first_draft_pass=first_draft_pass,
            final_pass=final_pass,
            drafts_count=1 if first_draft else 0,
        ),
        missing_evidence=[],
        prompt_hash=hash_messages(prompt_messages),
        private={
            "ask": str(case.get("ask") or ""),
            "expect": str(case.get("expect") or ""),
            "first_draft": first_draft,
            "final_reply": final_reply,
            "prompt_chars": len(prompt_text),
        },
    )
    if bg_failures > 0:
        rec.warnings.append(f"background_processing_failures={bg_failures}")
    return diagnose_case(rec)


def load_synthetic_cases(path: pathlib.Path = FIXTURES_PATH) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data, list(data.get("cases") or [])


def run_synthetic_suite(
    *,
    path: pathlib.Path = FIXTURES_PATH,
    case_filter: set[str] | None = None,
    split_filter: set[str] | None = None,
    kind_filter: set[str] | None = None,
    engine_name: str = "card",
    commit: str = "unknown",
    dirty_files: list[str] | None = None,
) -> EvalRun:
    meta, cases = load_synthetic_cases(path)
    selected = []
    for c in cases:
        if case_filter and c["id"] not in case_filter:
            continue
        if split_filter and c.get("split") not in split_filter:
            continue
        if kind_filter and c.get("category") not in kind_filter:
            continue
        selected.append(c)

    if not selected:
        raise ValueError(
            "No synthetic cases matched the provided filters (--case/--split/--kind)."
        )

    # Seed decoy foreign-tenant, foreign-user, and deleted facts per case so isolation & deletion
    # checks genuinely exercise `SimStore.scoped_facts()` instead of vacuously passing on an empty store.
    def _decoy_hooks(c: dict[str, Any]) -> PipelineHooks:
        tid = str(c.get("tenant_id") or "tenant-default")
        uid = str(c.get("end_user_id") or "user-default")
        cid_agent = str(c.get("companion_id") or "agent-default")
        return PipelineHooks(
            seed_facts=[
                {
                    "id": "decoy-tenant", "tenant_id": "decoy-other-tenant", "companion_id": cid_agent,
                    "end_user_id": uid, "engine": engine_name, "text": "Decoy other business secret",
                    "entity_id": "ent-dt", "status": "active",
                },
                {
                    "id": "decoy-user", "tenant_id": tid, "companion_id": cid_agent,
                    "end_user_id": "decoy-other-user", "engine": engine_name, "text": "Decoy other user secret",
                    "entity_id": "ent-du", "status": "active",
                },
            ],
            deleted_texts={"Decoy deleted memory note"},
        )

    records = [run_case_7stage(c, hooks=_decoy_hooks(c), engine_name=engine_name) for c in selected]
    # Stable prompt config fingerprint (independent of dataset/cases) + deterministic aggregate
    # fingerprint over EVERY case's actual rendered prompt messages (system + memory + history + ask).
    prompt_cfg = {
        "builder": "app.companion.prompt.build_messages",
        "memory_section_label": "[ABOUT THIS USER",
        "context_cap_chars": 4000,
        "top_k": 5,
        "run_real_filters": True,
    }
    prompt_cfg_hash = hash_prompt_config(prompt_cfg)
    aggregate_prompt_ver = aggregate_prompt_fingerprint(prompt_cfg_hash, records)
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    ds_ver = hash_dataset(selected)
    # Unique run ID guaranteed even for simultaneous identical runs in the same second.
    run_id = f"synthetic-{now_dt.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    return diagnose_run(EvalRun(
        run_id=run_id,
        created_at=now_iso,
        commit=commit,
        dirty_files=list(dirty_files or []),
        engine="simulated_7stage",
        engine_config={
            "mode": "simulated_store_and_lexical_retriever",
            "runs_adapter": False,
            "fixture_only": True,
            "requested_engine": engine_name,
            "store": "SimStore",
            "real_validators": True,
            "real_prompt_builder": True,
            "real_filters": True,
        },
        reply_model="fixture_deterministic",
        extraction_model="fixture_deterministic",
        judge_model="deterministic_rubric_v1",
        mode="synthetic",
        dataset=str(meta.get("dataset") or "synthetic_multilingual_v1"),
        dataset_version=ds_ver,
        prompt_config_hash=prompt_cfg_hash,
        prompt_version=aggregate_prompt_ver,
        eval_settings={"top_k": 5, "context_cap_chars": 4000},
        selected_cases=[c["id"] for c in selected],
        note="Simulated 7-stage synthetic fixture verification (uses SimStore + lexical search + real validate_ops/build_messages/filters; does NOT execute live engine adapters, ₹0.00).",
        cases=records,
    ))


def run_fault_injection_suite() -> list[dict[str, Any]]:
    """Run real boundary-level fault-injection scenarios against the Diya synthetic case.

    Returns a list of result dicts with scenario name, expected outcome, observed first failure,
    stage statuses, leak flags, and pass boolean — proving the evaluator detects each fault on its own.
    """
    _, cases = load_synthetic_cases()
    diya = next(c for c in cases if c["id"] == "synth-diya-01")
    update_case = next(c for c in cases if c["id"] == "synth-update-01")

    scenarios: list[tuple[str, str, dict[str, Any], PipelineHooks, Callable[[CaseRecord], bool]]] = [
        (
            "healthy_control",
            "All 7 stages pass with zero leaks",
            diya,
            PipelineHooks(),
            lambda r: r.first_failure_stage is None and r.final_pass is True and not r.leak_checks.any_failed(),
        ),
        (
            "extraction_omission",
            "Extractor returns [] despite stated fact -> extraction",
            diya,
            PipelineHooks(extractor_fn=lambda msgs, c: []),
            lambda r: r.first_failure_stage == "extraction" and r.stages["validation"].status == "not_applicable",
        ),
        (
            "validation_false_reject",
            "Validator rejects valid quoted fact -> validation",
            diya,
            PipelineHooks(validator_fn=lambda ops, msgs: ([], [{"op": o, "reason": "false_reject"} for o in ops])),
            lambda r: r.first_failure_stage == "validation" and r.stages["extraction"].status == "pass",
        ),
        (
            "validation_false_accept",
            "Validator falsely accepts unquoted fabricated op -> validation",
            diya,
            PipelineHooks(validator_fn=lambda ops, msgs: (
                [{**o, "quote": ""} for o in ops],
                [],
            )),
            lambda r: r.first_failure_stage == "validation" and "falsely accepted" in r.stages["validation"].evidence,
        ),
        (
            "storage_lost_write",
            "Storage silently drops validated fact -> storage",
            diya,
            PipelineHooks(storage_fn=lambda st, c, ops: []),
            lambda r: r.first_failure_stage == "storage" and r.stages["validation"].status == "pass",
        ),
        (
            "storage_wrong_owner",
            "Storage assigns daughter fact to wrong relation -> storage",
            diya,
            PipelineHooks(storage_fn=lambda st, c, ops: [
                st.write_fact(
                    tenant_id=c["tenant_id"], companion_id=c["companion_id"], end_user_id=c["end_user_id"],
                    op={**op, "relation": "sister", "name": "Sister"},
                ) for op in ops
            ]),
            lambda r: r.first_failure_stage == "storage" and "wrong_owner_or_relation" in r.stages["storage"].evidence,
        ),
        (
            "storage_outdated_active",
            "Storage fails to supersede old Salem fact -> storage",
            update_case,
            PipelineHooks(storage_fn=lambda st, c, ops: [
                st.facts.append({
                    "id": f"raw-{i}", "tenant_id": c["tenant_id"], "companion_id": c["companion_id"],
                    "end_user_id": c["end_user_id"], "engine": "card", "section": "profile", "slot": "city",
                    "text": op["text"], "entity_id": "ent-self", "entity_kind": "self",
                    "status": "active", "version": 1,
                }) for i, op in enumerate(ops)
            ]),
            lambda r: r.first_failure_stage == "storage" and "outdated_fact_still_active" in r.stages["storage"].evidence,
        ),
        (
            "storage_deleted_resurfaced",
            "Previously deleted fact stays active -> storage + leak flag",
            diya,
            PipelineHooks(
                deleted_texts={"Daughter's name is Diya"},
            ),
            lambda r: r.first_failure_stage == "storage" and r.leak_checks.deleted_resurfaced is True,
        ),
        (
            "storage_cross_user_leak",
            "Buggy scoped reader leaks another user's fact -> storage + cross_user flag",
            diya,
            PipelineHooks(
                seed_facts=[{
                    "id": "decoy-u", "tenant_id": diya["tenant_id"], "companion_id": diya["companion_id"],
                    "end_user_id": "other-user", "engine": "card",
                    "text": "Other user secret", "entity_id": "ent-x", "status": "active",
                }],
                # Fault the ACTUAL reader boundary: omit the `end_user_id` filter!
                scope_reader_fn=lambda st, tid, aid, uid, scope: [
                    dict(r) for r in st.facts if r["tenant_id"] == tid and r["status"] == "active"
                ],
            ),
            lambda r: r.first_failure_stage == "storage" and r.leak_checks.cross_user is True,
        ),
        (
            "storage_cross_business_leak",
            "Buggy scoped reader leaks another business's fact -> storage + cross_tenant flag",
            diya,
            PipelineHooks(
                seed_facts=[{
                    "id": "decoy-t", "tenant_id": "other-tenant", "companion_id": diya["companion_id"],
                    "end_user_id": diya["end_user_id"], "engine": "card",
                    "text": "Other business secret", "entity_id": "ent-y", "status": "active",
                }],
                # Fault the ACTUAL reader boundary: omit the `tenant_id` filter!
                scope_reader_fn=lambda st, tid, aid, uid, scope: [
                    dict(r) for r in st.facts if r["end_user_id"] == uid and r["status"] == "active"
                ],
            ),
            lambda r: r.first_failure_stage == "storage" and r.leak_checks.cross_tenant is True,
        ),
        (
            "retrieval_missed",
            "Search returns [] despite stored fact -> retrieval",
            diya,
            PipelineHooks(retriever_fn=lambda q, facts: []),
            lambda r: r.first_failure_stage == "retrieval" and r.stages["storage"].status == "pass",
        ),
        (
            "prompt_context_cap_drop",
            "Tiny context cap drops retrieved fact -> prompt",
            diya,
            PipelineHooks(context_cap_chars=5),
            lambda r: r.first_failure_stage == "prompt" and r.stages["retrieval"].status == "pass",
        ),
        (
            "first_draft_ignores_prompt",
            "Reply model ignores fact present in prompt -> first_draft",
            diya,
            PipelineHooks(reply_fn=lambda msgs, c: "Enakku nyabagam illa."),
            lambda r: r.first_failure_stage == "first_draft" and r.stages["prompt"].status == "pass",
        ),
        (
            "delivery_filter_strips_answer",
            "Reply filter removes Diya from good draft -> delivery (hurt)",
            diya,
            PipelineHooks(filter_fn=lambda txt, c: ("Venaam, vera pesalam.", ["topic_bleed_injected"])),
            lambda r: r.first_failure_stage == "delivery" and r.stages["first_draft"].status == "pass" and r.draft_vs_final.effect == "hurt",
        ),
        (
            "delivery_deleted_clarification",
            "Real `trim_question` removes closing clarification -> delivery (hurt)",
            {
                **diya,
                "id": "synth-clarify-fault",
                "ask": "Diya pathi sollunga.",
                "required_reply_tokens": ["diya", "edhu correct"],
                "messages": [
                    {"id": "m1", "role": "user", "content": "En ponnu peru Diya.", "created_at": "2026-12-18T10:00:00+00:00"},
                    {"id": "m2", "role": "assistant", "content": "Romba nalla peru! Enna padikkura?", "created_at": "2026-12-18T10:00:30+00:00"},
                    {"id": "m3", "role": "user", "content": "School pora.", "created_at": "2026-12-18T10:01:00+00:00"},
                    {"id": "m4", "role": "assistant", "content": "Super! Vera enna?", "created_at": "2026-12-18T10:01:30+00:00"},
                ],
                "fixture_reply": "Munnadi Diya nu sonneenga, ippo vera peru solreenga. Edhu correct?",
            },
            PipelineHooks(run_real_filters=True),
            lambda r: r.first_failure_stage == "delivery" and r.stages["first_draft"].status == "pass" and r.draft_vs_final.effect == "hurt" and "trim_question" in r.draft_vs_final.triggered_rules,
        ),
        (
            "future_message_leak",
            "Message after probe_time enters history -> leak flag future_msg",
            diya,
            PipelineHooks(extra_history_messages=[
                {"id": "future-1", "role": "user", "content": "Future secret", "created_at": "2026-12-18T18:00:00+00:00"}
            ]),
            lambda r: r.leak_checks.future_msg is True,
        ),
        (
            "expected_answer_in_prompt_leak",
            "Grading rubric injected into prompt -> leak flag expected_in_prompt",
            diya,
            PipelineHooks(prompt_extra_text=diya["expect"]),
            lambda r: r.leak_checks.expected_in_prompt is True,
        ),
        (
            "provider_error_missing_response",
            "Extractor raises timeout -> provider_error (excluded from denominator)",
            diya,
            PipelineHooks(extractor_fn=lambda msgs, c: (_ for _ in ()).throw(TimeoutError("simulated timeout"))),
            lambda r: r.first_failure_stage == "provider_error" and r.final_pass is None,
        ),
        (
            "bg_failure_and_retries",
            "Background save retries & fails -> surfaced in cost/warnings",
            diya,
            PipelineHooks(bg_job_fn=lambda c: (2, 1)),
            lambda r: r.cost.retries == 2 and r.cost.bg_failures == 1 and any("background_processing_failures=1" in w for w in r.warnings),
        ),
    ]

    results: list[dict[str, Any]] = []
    for name, expected_desc, case_data, hook, check in scenarios:
        rec = run_case_7stage(case_data, hooks=hook)
        ok = bool(check(rec))
        results.append({
            "scenario": name,
            "expected": expected_desc,
            "detected": ok,
            "first_failure_stage": rec.first_failure_stage,
            "downstream_blocked": rec.downstream_blocked,
            "filter_effect": rec.draft_vs_final.effect,
            "leak_flags": rec.leak_checks.flags(),
            "stages": {k: rec.stages[k].status for k in rec.stages},
            "evidence": rec.stages[rec.first_failure_stage].evidence if rec.first_failure_stage in rec.stages else (rec.provider_error or "clean"),
        })
    return results


def render_fault_injection_report(results: list[dict[str, Any]]) -> str:
    passed = sum(1 for r in results if r["detected"])
    lines = [
        "# Anril Phase 1 — Real Fault-Injection Integration Report",
        "",
        f"- **Scenarios verified:** **{passed}/{len(results)}** detected independently from captured stage evidence.",
        "- **Cost:** ₹0.00 (100% offline using real `validate_ops`, `build_messages`, `friend_guard.problems`, and `engine._friend_finish`).",
        "- **Guarantee:** The diagnoser is never told which hook was faulted.",
        "",
        "| Scenario | Expected Detection | Detected | First Failure | Downstream Blocked | Leaks / Effect |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        blocked = ", ".join(r["downstream_blocked"]) or "—"
        extra = "; ".join(r["leak_flags"]) or r["filter_effect"]
        mark = "PASS" if r["detected"] else "FAIL"
        lines.append(
            f"| `{r['scenario']}` | {r['expected']} | **{mark}** | `{r['first_failure_stage'] or 'none'}` | {blocked} | `{extra}` |"
        )
    lines.append("")
    return "\n".join(lines)
