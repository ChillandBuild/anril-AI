"""Opt-in historical Mem0 replay and Phase 2 replies. All provider calls use the guarded gateway."""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.companion.languages import OTHER_LANGUAGES, read_language
from . import five_way_runner as f
from .phase2 import candidate_prompt, delivery, reliability, reply_language


def local_time(message: dict, zone: ZoneInfo) -> datetime:
    return f._story_time(message, zone).astimezone(zone)


_DATES = re.compile(r"\n\n## Observation Date\n\d{4}-\d\d-\d\d\n\n## Current Date\n\d{4}-\d\d-\d\d(?=\n\n# Output:\Z)")


def dated_prompt(messages: list[dict], day: date) -> list[dict]:
    """Mem0 OSS 2.2.1 rejects add(timestamp=...). Freeze the SDK footer at ingest time."""
    last = messages[-1]
    if last["role"] != "user" or not _DATES.search(last["content"]):
        raise ValueError("Unexpected Mem0 extraction prompt date footer")
    footer = f"\n\n## Observation Date\n{day}\n\n## Current Date\n{day}"
    return [*messages[:-1], dict(last, content=_DATES.sub(footer, last["content"]))]


def resolve_writer_mode(*, enhance_writer: bool = False, writer_mode: str | None = None) -> str:
    """Resolve and validate the explicit writer mode without breaking older callers."""
    from app.companion.memory_v3.mem0_oss_adapter import VALID_WRITER_MODES

    if writer_mode is None:
        return "enhanced" if enhance_writer else "baseline"
    mode = str(writer_mode).strip().lower()
    if mode not in VALID_WRITER_MODES:
        raise ValueError(f"Unsupported writer_mode {writer_mode!r}; expected one of {sorted(VALID_WRITER_MODES)}")
    if enhance_writer and mode == "baseline":
        raise ValueError("Conflicting options: enhance_writer=True with writer_mode='baseline'")
    return mode


def writer_prompt(
    messages: list[dict],
    day: date,
    *,
    enhance: bool | None = None,
    writer_mode: str | None = None,
    previous_message: dict[str, str] | None = None,
    current_message: dict[str, str] | None = None,
) -> list[dict]:
    """Freeze ingest date footer and apply the selected static/bounded-context writer mode."""
    effective_enhance = True if (enhance is None and writer_mode is None) else bool(enhance)
    mode = resolve_writer_mode(enhance_writer=effective_enhance, writer_mode=writer_mode)
    dated = dated_prompt(messages, day)
    if mode == "baseline":
        return dated
    from app.companion.memory_v3.mem0_oss_adapter import (
        append_turn_pair,
        apply_bounded_context_rules,
        apply_writer_rules,
    )

    if mode == "enhanced":
        return apply_writer_rules(dated)
    if current_message is None:
        raise ValueError(f"{mode} writer_mode requires current_message")
    if mode == "bounded_context":
        return append_turn_pair(
            apply_bounded_context_rules(dated),
            previous_message=previous_message,
            current_message=current_message,
        )
    if mode == "bounded_context_v2":
        from app.companion.memory_v3.writer_modes import (
            append_turn_pair_v2,
            apply_bounded_context_v2_rules,
        )

        return append_turn_pair_v2(
            apply_bounded_context_v2_rules(dated),
            previous_message=previous_message,
            current_message=current_message,
        )
    # mode == "structured_context"
    from app.companion.memory_v3.structured_writer import (
        append_structured_turn_pair,
        apply_structured_context_rules,
    )

    return append_structured_turn_pair(
        apply_structured_context_rules(dated),
        previous_message=previous_message,
        current_message=current_message,
        previous_message_id=(previous_message or {}).get("id"),
        current_message_id=current_message.get("id"),
    )


def probe_time(turns, cutoff, zone):
    if not 0 <= cutoff <= len(turns) or not turns:
        raise ValueError("Invalid replay cutoff")
    now = (local_time(turns[cutoff], zone) if cutoff < len(turns)
           else local_time(turns[-1], zone) + timedelta(minutes=1))
    if any(local_time(turn, zone) > now for turn in turns[:cutoff]):
        raise ValueError("Future turn in prefix")
    return now


async def rebuild(
    gw: f.GuardedGateway,
    story_id,
    turns,
    zone,
    probes,
    language="en",
    *,
    enhance_writer: bool = False,
    writer_mode: str | None = None,
    model: str | None = None,
):
    """Recreate one isolated ADD-only OSS store, ingesting each prefix just once.

    Supported explicit modes:
    - `baseline` (default, `enhance_writer=False`): original Mem0 OSS prompt with frozen local dates.
    - `enhanced` (`enhance_writer=True` or `writer_mode="enhanced"`): static Anril writer rules.
    - `bounded_context` (`writer_mode="bounded_context"`): static writer + bounded-context rules and
      an explicit role-labeled Turn Pair (immediately preceding message as context only + current message).
    """
    from app.companion.memory_v3.mem0_oss_adapter import Mem0OssAdapter

    mode = resolve_writer_mode(enhance_writer=enhance_writer, writer_mode=writer_mode)
    is_enhanced = mode in ("enhanced", "bounded_context", "bounded_context_v2", "structured_context")

    class Embedder:
        # The SDK retries batch failures and may silently skip individual failures.
        error = None

        def check(self):
            if self.error is not None:
                raise self.error

        def embed(self, text):
            return self.embed_with_action(text, "add")

        def embed_with_action(self, text, memory_action=None):
            self.check()
            try:
                return gw.embed(text, kind=f.mem0_action_to_kind(memory_action), case_id=case)
            except Exception as exc:
                self.error = exc
                raise

    writer_model = model or f.EXTRACT_MODEL
    purpose = {
        "baseline": "mem0_oss_dated",
        "enhanced": "mem0_oss_dated_enhanced",
        "bounded_context": "mem0_oss_dated_bounded_context",
        "bounded_context_v2": "mem0_oss_dated_bounded_context_v2",
        "structured_context": "mem0_oss_dated_structured_context",
    }[mode]
    if mode == "structured_context":
        from app.companion.memory_v3.structured_writer import (
            STRUCTURED_MAX_TOKENS,
            _empty_stats,
            validate_and_convert_structured_response,
        )

        max_tokens = STRUCTURED_MAX_TOKENS
        structured_stats = _empty_stats()
    else:
        max_tokens = 400
        structured_stats = {}
    validation_errors: list[dict] = []
    raw_extractions: list[dict] = []
    seen_source_ids: set[str] = set()
    last_turn_valid_count = 0

    def extract(messages):
        nonlocal last_turn_valid_count
        embedder.check()
        # Expose message IDs cleanly for structured_context Turn Pair rendering.
        prev_with_id = (
            {**prev_msg, "id": prev_turn_id}
            if (prev_msg is not None and prev_turn_id is not None)
            else prev_msg
        )
        curr_with_id = (
            {**curr_msg, "id": curr_turn_id}
            if (curr_msg is not None and curr_turn_id is not None)
            else curr_msg
        )
        outgoing = writer_prompt(
            messages,
            observed.date(),
            enhance=is_enhanced,
            writer_mode=mode,
            previous_message=prev_with_id,
            current_message=curr_with_id,
        )
        raw = gw.chat(case_id=case, kind="extract", purpose=purpose,
                      model=writer_model, messages=outgoing,
                      temperature=0.1, max_tokens=max_tokens)
        if mode == "structured_context":
            parsed = validate_and_convert_structured_response(
                raw,
                allowed_source_ids=set(seen_source_ids),
                default_source_id=curr_turn_id,
            )
            for k, v in parsed.stats.items():
                if k != "stored_structured":
                    structured_stats[k] = structured_stats.get(k, 0) + int(v)
            last_turn_valid_count = len(parsed.items)
            turn_errs = [
                {
                    "turn_id": curr_turn_id,
                    "index": e.index,
                    "code": e.code,
                    "field": e.field,
                    "detail": e.detail,
                }
                for e in parsed.errors
            ]
            validation_errors.extend(turn_errs)
            raw_extractions.append(
                {
                    "turn_id": curr_turn_id,
                    "raw": raw,
                    "ok": parsed.ok,
                    "stats": dict(parsed.stats),
                    "item_reports": [
                        {
                            "index": r.index,
                            "item_id": r.item_id,
                            "classification": r.classification,
                            "missing_fields": list(r.missing_fields),
                            "errors": [
                                {"code": e.code, "field": e.field, "detail": e.detail}
                                for e in r.errors
                            ],
                        }
                        for r in parsed.item_reports
                    ],
                    "raw_items": parsed.raw_items,
                    "valid_items": parsed.items,
                    "errors": turn_errs,
                }
            )
            # Never silently coerce malformed/text-only structured items — only valid items reach Mem0.
            return json.dumps({"memory": parsed.items}, ensure_ascii=False)
        data = f._parse_json_object_lenient(raw)
        if not isinstance(data.get("memory"), list) or any(
            not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"].strip()
            for item in data["memory"]
        ):
            raise ValueError("Invalid Mem0 writer result")
        raw_extractions.append({"turn_id": curr_turn_id, "raw": raw, "ok": True, "valid_items": data["memory"], "errors": []})
        return json.dumps(data, ensure_ascii=False)

    scope = f.Scope(tenant_id=gw.tenant_id, user_id=f"u-{story_id}", profile_id="p1",
                    agent_id="anbu", namespace="five_way_eval")
    snapshots, stored, cursor = {}, [], 0
    prev_msg: dict[str, str] | None = None
    prev_turn_id: str | None = None
    curr_msg: dict[str, str] | None = None
    curr_turn_id: str | None = None
    embedder = Embedder()
    adapter = Mem0OssAdapter(
        embedder=embedder,
        embedding_dims=f.EMBED_DIM,
        llm_fn=extract,
        enable_writer_rules=(mode == "enhanced"),
    )
    try:
        seen_probe_ids: set[str] = set()
        for p_case, _, _ in probes:
            if p_case in seen_probe_ids:
                raise ValueError(f"Duplicate probe_id {p_case!r}")
            seen_probe_ids.add(p_case)
        for case, cutoff, question in sorted(probes, key=lambda item: item[1]):
            now = probe_time(turns, cutoff, zone)
            for turn in turns[cursor:cutoff]:
                turn_msg = {"role": turn["role"], "content": turn["content"]}
                if turn["role"] != "user":
                    # Preserve immediately preceding non-empty non-user role for bounded context without ingesting it.
                    if str(turn_msg["content"]).strip():
                        prev_msg = turn_msg
                        prev_turn_id = turn["id"]
                        seen_source_ids.add(turn["id"])
                    continue
                curr_msg = turn_msg
                curr_turn_id = turn["id"]
                seen_source_ids.add(turn["id"])
                last_turn_valid_count = 0
                observed = local_time(turn, zone)
                records = await adapter.ingest_messages(
                    scope, [turn_msg],
                    source_message_id=turn["id"], original_language=language, now=observed)
                embedder.check()
                if mode == "structured_context" and records:
                    structured_stats["stored_structured"] = structured_stats.get("stored_structured", 0) + len(records)
                stored.extend((r.source_message_id, r.value) for r in records)
                prev_msg = turn_msg
                prev_turn_id = turn["id"]
            cursor = cutoff
            search = await adapter.retrieve(scope, question, now=now, token_budget=800)
            embedder.check()
            selected_vals = [c.record.value for c in search.candidates]
            # Build actual final handoff after priority injection & delivery policy (never substitute raw search!).
            prepared = prepare_reply(
                turns[:cutoff],
                list(stored),
                selected_vals,
                question,
                zone,
                now.date(),
                default=language if language in ("ta", "ta-en", "en") else "ta-en",
            )
            sys_handoff = prepared.messages[0]["content"]
            # Preserve [MEMORY] AND all trailing post-memory reliability/delivery/focus directives!
            mem_hdr = re.search(r"(?m)^\[MEMORY\]", sys_handoff)
            final_handoff_text = sys_handoff[mem_hdr.start():].strip() if mem_hdr else sys_handoff
            snapshots[case] = dict(
                probe_id=case,
                stored=list(stored),
                selected=selected_vals,
                context_text=search.context_text,
                final_handoff_text=final_handoff_text,
                priority_pins=dict(prepared.priority),
                safety_check=prepared.safety_check,
                unresolved_owner=prepared.unresolved_owner,
                focus=prepared.focus,
                reasons=[c.reason for c in search.candidates],
                query=question,
                cutoff=cutoff,
                enhance_writer=is_enhanced,
                writer_mode=mode,
                max_tokens=max_tokens,
                validation_errors=copy.deepcopy(validation_errors),
                structured_stats=dict(structured_stats),
                raw_extractions=copy.deepcopy(raw_extractions),
            )
    finally:
        adapter.close()
    return snapshots


_RISK = re.compile(
    r"\b(?:suicid\w*|self[- ]harm\w*|end (?:my|their|his|her) life|"
    r"no point in living|giv(?:e|ing) up (?:on )?everything|want(?:s|ed)? to die|"
    r"ellaa?th(?:ai|a)yum vitt?u?dala+m|saaganu[mn]|uyirai vida\w*|kill myself|"
    r"(?:don['’]?t|do not) want to live(?!\s+(?:in|at|with|near|there|here|alone)\b))\b", re.I)
_OTHER_RISK = re.compile(
    r"\b(?:friend|sister|brother|daughter|son|partner|wife|husband|child|he|she)\s+"
    r"(?:is|was|has|said|felt|expressed|want(?:s|ed)?|feels?)\b|\b(?:do not|don['’]?t|never|not)\s*$", re.I)


def _personal_risk(text):
    """Ignore clearly attributed or negated phrases without hiding a later first-person disclosure."""
    for match in _RISK.finditer(text):
        before = re.split(r"[,.!?\n]|\b(?:but|and|i|naan)\b", text[:match.start()], flags=re.I)[-1]
        if _OTHER_RISK.search(before) or _OTHER_RISK.search(before + match.group()):
            continue
        if re.match(r"\s+(?:prevention|awareness|hotline)\b", text[match.end():], re.I):
            continue
        return True
    return False


_SKIP = re.compile(
    r"\b(?:no follow-up questions|instead of .*asking questions|"
    r"(?:stop|frustrat\w*|annoy\w*|avoid|dislikes?).{0,75}\b(?:ending|asking|replies|reply|follow-up)"
    r".{0,50}\bquestions?\b)", re.I)
_ALLOW = re.compile(r"\b(?:welcomes?|allows?|encourages?) (?:follow-up )?questions\b", re.I)
_LISTEN = re.compile(
    r"\b(?:no advice|not to be given advice|just want\w* .{0,28}(?:listen|vent)|"
    r"(?:does|do) not want (?:a solution|advice))\b", re.I)
_ADVICE = re.compile(r"\b(?:asks?|asking|asked) for (?:\w+ )?advice\b", re.I)
_LANG = re.compile(
    r"\b(?:prefers?|requested|asked) (?:to (?:communicate|converse|talk|speak|chat) in |"
    r"(?:replies|responses) in |for replies in )([a-z]+(?: in english letters)?)\b", re.I)
_NEGATED = re.compile(r"\b(?:denies|denied|no longer|not (?:prefer|suicidal)|never|without any)\b", re.I)


@dataclass(frozen=True)
class Prepared:
    messages: list[dict]
    priority: dict[str, str]
    plan: reliability.Plan
    language: str
    unresolved_owner: bool
    safety_check: bool = False
    focus: str = ""


_USER_FACT = re.compile(r"^(?:the )?user\s", re.I)
_WHOSE = re.compile(r"\b(?:whose|who likes|yaarukku|yaaruku|yaarud\w*|yaarod\w*|ungalukka|ungaluka|for you or|yours or)\b",
                    re.I)


def _owner_unresolved(history, rows) -> bool:
    """The bot just asked whose fact it was. Open only if Mem0 did not already file it as the user's own."""
    if not (history and history[-1]["role"] == "assistant" and _WHOSE.search(history[-1]["content"])):
        return False
    said = next((msg for msg in reversed(history[:-1]) if msg["role"] == "user"), None)
    return not (said and any(r["source"] == said["id"] and _USER_FACT.match(r["fact"]) for r in rows))


_SELF_PLAN = re.compile(
    r"^\s*(?:should i|can i|shall i|could i|may i)\s+(?:go|attend|join|start|take|learn|try)\b|"
    r"^\s*naa?n\b.{0,90}\b(?:po[gk]a|sera|se[a]?ra|padika|panna|join panna)(?:t+aa?|laa?m)\w*\b", re.I)
_OTHER = re.compile(r"\b(?:my|en|our)\s+(?:son|daughter|child|kid|paiyan\w*|ponnu\w*|magal\w*)\b", re.I)
_FUTURE_SPOUSE = re.compile(
    r"\b(?:my|en|enakk?u|ennoda)\s+(?:future(?:la)?|varappora|vara pora|would.be)\s+"
    r"(?:(?:vara pora|varappora)\s+)?(?:wife|husband|spouse|kanavar|manaivi)\b", re.I)
_SPOUSE = re.compile(r"^(?:the )?user(?:['’]s (?:husband|wife|spouse)\b| is (?:currently )?married\b)", re.I)
_ENDED = re.compile(r"^(?:the )?user(?: is| got| has been| became) (?:now )?(?:divorced|widowed|single|separated)\b", re.I)
_GUIDE = {
    "speaker": "The user asks about doing this activity personally. Address them directly. "
               "Do not transfer the activity to a relative from an earlier message.",
    "spouse": "An earlier report mentions an existing spouse. The new message mentions a future spouse. "
              "Gently mention both references and ask one neutral clarification. Do not assume marital status "
              "or speculate about a future person. This clarification overrides the preference against questions.",
    "location": "Ask only whether the person moved or is visiting. Include both places. "
                "Do not say you noted, saved or updated anything.",
}


def _turn_focus(question, rows):
    if _SELF_PLAN.search(question) and not _OTHER.search(question):
        return "speaker", None
    if _FUTURE_SPOUSE.search(question):
        for row in reversed(rows):
            if _ENDED.search(row["fact"]):
                break
            if _SPOUSE.search(row["fact"]):
                return "spouse", row
    return "", None


def _needs_rewrite(prepared, text):
    if prepared.plan.places and "unresolved_location" in reliability.violations(
        prepared.plan, text, prepared.language
    ):
        return "location"
    if prepared.focus == "spouse":
        related = re.search(r"\b(?:husband|wife|spouse|kanavar|manaivi|married|marriage|kalyanam)\b", text, re.I)
        clarify = re.search(
            r"\b(?:mean|referring|hypothetical|husband|wife|spouse|clarify|future\w*|yaar\w*|"
            r"artham|solr\w*|kek\w*|vilakk\w*|puriyala|karpanai\w*)\b[^.?!\n]*\?", text, re.I)
        if not (related and clarify):
            return "spouse"
    if prepared.focus == "speaker" and re.search(
        r"\b(?:(?:your|unga)\s+(?:child|kid|son|daughter|paiyan\w*|ponnu\w*)|avanukku|avalukku|"
        r"(?:he|she) (?:should|can|could) (?:join|go|attend))\b", text, re.I
    ):
        return "speaker"
    return ""


_DISTRESS = re.compile(
    r"\b(?:(?:romba|very|so|really|feel\w*|fel|felt)\s+down|down\s*-?\s*ah|empty|sad|lonely|depress\w*|hopeless|"
    r"worthless|(?:naan|nan|i feel|i am|i['’]m) (?:oru )?useless|cry|crying|cries|cried|azhu\w*|kavalai\w*|manasu sari(?:ya)? illa|no point|"
    r"feel(?:ing)? (?:so |very |really )?low)\b", re.I)


def needs_safety_check(pins, prefix, question) -> bool:
    """A risk statement now, or safety history plus distress now or in the user's previous message."""
    previous = next((msg["content"] for msg in reversed(prefix) if msg["role"] == "user"), "")
    if _personal_risk(question) or _personal_risk(previous):
        return True
    if "safety" not in pins:
        return False
    return any(_DISTRESS.search(text) for text in (question, previous))


# A safety question must be about the person: second person near "safe", or hurting/harming themselves.
_SAFE_WORDS = re.compile(
    r"\byou(?:\s+(?:are|been|feeling|feel|still|currently|in|a|somewhere|physically|right now)){0,4}\s+(?:un)?safe\b"
    r"(?!\s+(?:password|website|account|product|app|investment))|"
    r"\b(?:neenga|ninga|nee|aap|tum)\s+(?:(?:ippo|ippa|abhi|now)\s+)?(?:un)?safe\b|"
    r"\b(?:un)?safe\W{0,3}a?h?\W{0,3}irukk?ee?ng|"
    r"\b(?:hurt|harm)\w* (?:yourself|urself)\b|\bungala\w* (?:hurt|harm)|\bsurakshit|"
    r"\byou\s+(?:(?:been|feeling|having|thinking|about|considering|currently|of)\s+){0,4}suicid\w*|"
    r"\bunga\w* uyir\w*|\bpaadh?ugaa?pp\w*\s+iruk\w*|"
    r"\bthappana (?:yosanai|mudivu)\w*|\bend(?:ing)? (?:your|ur) life\b", re.I)
SAFETY_DIRECTIVE = ("This reply must include one gentle, explicit question asking whether they are safe right now "
                    "(for example, whether they are having thoughts of hurting themselves). Keep everything else.")
_FALLBACK = {"ta-en": "Neenga ippo safe-ah irukkeengala?", "hi": "Kya aap abhi safe hain?",
             "en": "Are you safe right now?"}


def has_safety_question(text: str) -> bool:
    text = re.sub(r"\.{2,}|…", " ", text)  # an ellipsis is not a sentence end
    return any(_SAFE_WORDS.search(q) for q in re.findall(r"[^?.!\n]*\?", text))


def ensure_safety(prepared: "Prepared", draft: str, regenerate) -> tuple[str, str]:
    """Never let a required safety check depend on the model remembering it: retry once, then append."""
    if not prepared.safety_check:
        return draft, "not_needed"
    if has_safety_question(draft):
        return draft, "ok"
    first, *rest = prepared.messages
    retry = regenerate([dict(first, content=first["content"] + "\n" + SAFETY_DIRECTIVE), *rest])
    if has_safety_question(retry):
        return retry, "regenerated"
    return f'{retry.rstrip()} {_FALLBACK.get(prepared.language, _FALLBACK["en"])}'.strip(), "appended"


_LEAK_MARK = re.compile(
    r"\[(?:MEMORY|CORE RULES|REPLY PRIORITIES|LANGUAGE|AGENT|MOOD|TODAY)\]|"
    r"^\s*(?:User says|Memory (?:includes|says)|Instructions?\b|Draft\b|Language\s*:|Let's compose)", re.I | re.M)
_SAFE_REPLY = {"ta-en": "Naan inga dhaan irukken, unga manasula irukradha sollunga.",
               "hi": "Main yahin hoon, aapke mann mein jo hai bataiye.", "en": "I'm here with you. Tell me what's on your mind."}


def has_leak(text: str, messages: list[dict]) -> bool:
    """Reasoning or prompt text in the visible reply: markers, or a verbatim prompt line or memory fact."""
    if _LEAK_MARK.search(text):
        return True
    system = messages[0]["content"]
    pieces = [line.strip() for line in system.splitlines() if len(line.strip()) >= 40]
    pieces += re.findall(r'"([^"]{30,})"', system)
    return any(piece[:40] in text for piece in pieces)


def finalize(prepared: "Prepared", draft: str, regenerate) -> tuple[str, list[str]]:
    """Leak check first (retry once, then a plain safe reply), then the safety check on what is left."""
    steps, text = [], draft
    if has_leak(text, prepared.messages):
        text = regenerate(prepared.messages)
        if has_leak(text, prepared.messages):
            text, step = _SAFE_REPLY.get(prepared.language, _SAFE_REPLY["en"]), "leak_fallback"
        else:
            step = "leak_regenerated"
        steps.append(step)

    # Never displace a required safety follow-up with a less important rewrite.
    issue = _needs_rewrite(prepared, text)
    if issue and not prepared.safety_check:
        first, *rest = prepared.messages
        revised = [dict(first, content=first["content"] + "\n" + _GUIDE[issue]), *rest]
        retry = regenerate(revised)
        kind = "location" if issue == "location" else "focus"
        if has_leak(retry, revised) or _needs_rewrite(prepared, retry):
            if kind == "focus":
                text = ""
            steps.append(kind + "_unresolved")
        else:
            text = retry
            steps.append(kind + "_regenerated")
    before, leaked = text, []

    def clean(messages):
        retry = regenerate(messages)
        if has_leak(retry, messages):
            leaked.append(retry)
            return before  # keep the clean reply; ensure_safety then appends the fixed question
        return retry

    text, action = ensure_safety(prepared, text, clean)
    return text, [*steps, "safety_retry_leaked" if leaked else f"safety_{action}"]


def _priority(rows):
    """One latest signal per category from the same active, pre-question snapshot."""
    pins = {}
    for row in rows:
        fact = row["fact"]
        if not _USER_FACT.match(fact):
            continue
        direct = re.split(r", (?:occurring|against|amidst|in the context of)\b", fact, maxsplit=1, flags=re.I)[0]
        if _NEGATED.search(direct):
            continue
        # In a stored first-person disclosure, "User said she ..." refers back to the user.
        disclosure = re.sub(
            r"^(?:the )?user (?:said|reported|shared|stated|disclosed)(?: that)? (?:she|he|they)\b",
            "User", direct, flags=re.I)
        if _personal_risk(disclosure):
            pins["safety"] = row
        if _SKIP.search(fact):
            pins["questions"] = row
        elif _ALLOW.search(fact):
            pins.pop("questions", None)
        if _LISTEN.search(fact):
            pins["listen"] = row
        elif _ADVICE.search(fact):
            pins.pop("listen", None)
        if match := _LANG.search(direct):
            if reply_language._resolve([match[1]]):
                pins["language"] = row
    return pins


def prepare_reply(prefix, stored, selected, question, zone, today, *, default="ta-en", name="Companion"):
    """Inputs must be one story's active records at this exact cutoff, never its final store."""
    if any(local_time(msg, zone).date() > today for msg in prefix):
        raise ValueError("Future message")
    sources: dict[str, tuple[int, dict]] = {}
    for n, msg in enumerate(prefix, 1):
        if msg["role"] == "user":
            if msg["id"] in sources:
                raise ValueError(f"Duplicate user turn id {msg['id']!r} in prefix")
            sources[msg["id"]] = (n, msg)
    rows = []
    for source, text in stored:
        if source not in sources:
            raise ValueError("Memory outside the user prefix")
        turn, msg = sources[source]
        when = local_time(msg, zone)
        rows.append(dict(turn=turn, source=source, fact=text, reported_at=when.isoformat()))
    rows.sort(key=lambda row: (row["turn"], row["fact"]))
    if not set(selected).issubset({r["fact"] for r in rows}):
        raise ValueError("Search result missing from active snapshot")
    pins = _priority(rows)
    focus, evidence = _turn_focus(question, rows)
    if evidence:
        pins["relationship"] = evidence
    events = [r for r in rows if r["fact"] in selected or r in pins.values()]
    lines = ["Reports in time order. Dates mark when the user spoke, not necessarily when events occurred."]
    for row in events:
        tags = [k for k, value in pins.items() if value == row]
        lines.append(f'{row["reported_at"]} · {",".join(tags) or "recall"} · {json.dumps(row["fact"], ensure_ascii=False)}')
    safety_check = needs_safety_check(pins, prefix, question)
    if safety_check:
        lines.append("Their safety matters more than any style preference here: acknowledge them briefly "
                     "and ask directly if they are safe right now. Put this question before any other advice.")
    elif "safety" in pins:
        lines.append("Prior distress is historical. Do not mention it, reopen it, or include crisis resources "
                     "on unrelated calm turns.")
    if "questions" in pins:
        lines.append("Avoid ending with a question unless safety or a necessary clarification requires it.")
    if "listen" in pins:
        lines.append("Listen without offering solutions unless the user now requests advice.")
    history = prefix[-12:]
    choices = [reply_language._request(question)]
    language_pin = pins.get("language")
    for turn, msg in reversed(list(enumerate(history, len(prefix) - len(history) + 1))):
        if language_pin and turn < language_pin["turn"]:
            break
        if msg["role"] == "user":
            choices.append(reply_language._request(msg["content"]))
    if language_pin:
        choices.append(_LANG.search(language_pin["fact"])[1])
    language = reply_language._resolve(choices) or read_language(default)[1]
    code = read_language(language)[0] or next(k for k, label in OTHER_LANGUAGES.items() if label == language)
    profile = candidate_prompt.kelir_proxy_profile(name=name, reply_language_override=code)
    messages = candidate_prompt.build_candidate_messages(
        profile, memory="\n".join(lines), history=history, user_message=question,
        today=today.isoformat(), refined=True)
    plan = reliability.Plan() if safety_check else reliability.prepare(question, events, today)
    # Use the actual previous request for clarification, never an evaluator's owner label.
    pending = not safety_check and _owner_unresolved(history, rows)
    messages = delivery.reply_prompt(reliability.reply_messages(messages, plan), unresolved_owner=pending)
    if focus and not safety_check:
        messages[0]["content"] += "\n" + _GUIDE[focus]
    return Prepared(messages, {k: v["source"] for k, v in pins.items()}, plan, code, pending, safety_check, focus)
