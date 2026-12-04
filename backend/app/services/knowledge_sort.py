"""Knowledge Auto-Sort -- spec: docs/superpowers/specs/2026-09-18-knowledge-auto-sort-design.md

An uploaded document is cut into sections and each section is labelled RULE, FACT,
MIXED or JUNK by the tenant's own AI model. Rules are merged into a proposed
Description, facts are kept WORD FOR WORD for RAG, junk is left out. The result is
parked as a pending knowledge_reviews row; nothing reaches replies until the client
approves it through apply_review().

Why full_text must become facts-only: when retrieval matches nothing,
knowledge_service._full_text_context injects every indexed document's full_text. A raw
rulebook left there would come back into the prompt, labelled as facts, on every miss."""
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

from app.db.supabase import get_supabase
from app.services import knowledge_sort_gate as gate
from app.services.business_lines import column_missing
from app.services import knowledge_versions as versions
from app.services.knowledge_kit import scrub_placeholders, split_kit, strip_example
from app.services.description_diff import (
    apply_hunks,
    client_lines,
    closest_line,
    diff_hunks,
    insert_under_heading,
    lines_of,
    normalize,
    normalize_text,
    remove_lines,
    replace_exact_line,
)
from app.services.knowledge_sections import Section, critical_tokens, split_sections, unverified_tokens, verify_fact

logger = logging.getLogger(__name__)

SOFT_WORD_LIMIT = 700
_PURPOSE = "knowledge_sort"
# The labelling answer copies fact sentences back word for word, so it can be as long as
# the batch itself. 6,000 chars echoed in full is ~1,900 tokens, inside the 2,500-token
# answer cap; at 12,000 a fact-heavy batch came back cut off (kelirsm, 2026-12-03).
_LABEL_BATCH_CHARS = 6_000
_COMPILE_BATCH_CHARS = 16_000
_OTHER_FACTS_BUDGET_CHARS = 20_000
_PREVIEW_CHARS = 600
_LABELS = {"RULE", "FACT", "MIXED", "JUNK"}

NO_MODEL_MESSAGE = "Anril couldn't sort this file because no AI model is set up for your account."
BLANK_NOTE = "You left this blank in your file. Fill it in, then upload the file again."


# ─── Errors (routes map .status to the HTTP status; str(e) is the plain-language detail) ──

class KnowledgeError(Exception):
    status = 400
    message = "Something went wrong."

    def __init__(self, message: str | None = None):
        super().__init__(message or self.message)


class SortError(KnowledgeError):
    message = "Anril couldn't sort this file. Try Re-sort."


class UnreadableResultError(SortError):
    """Neither model answer was a readable JSON object. cut_off: the last answer stopped
    mid-object, i.e. it ran out of answer room rather than being nonsense."""
    message = "Anril couldn't read the sorting result. Try Re-sort."

    def __init__(self, message: str | None = None, *, cut_off: bool = False):
        super().__init__(message)
        self.cut_off = cut_off


# The AI provider refusing the client's own key: wrong or switched off (401/403), out of credits
# (402), model not offered to it (404), rate limited (429). Theirs to fix, so the gate must not
# lock the file or page the operator. A 5xx is the provider's outage and does count.
_CLIENT_AI_ACCOUNT_STATUSES = frozenset({401, 402, 403, 404, 429})


def _fail_kind(exc: BaseException) -> str | None:
    """The sort gate's name for a failure (knowledge_sort_gate.py counts repeats by it).
    None: not counted, because the message is one the client can act on themselves."""
    if isinstance(exc, UnreadableResultError):
        return "answer_cut_off" if exc.cut_off else "answer_unreadable"
    if isinstance(exc, KnowledgeError):
        return None
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in _CLIENT_AI_ACCOUNT_STATUSES:
        return None
    return f"internal:{type(exc).__name__}"


class NotFoundError(KnowledgeError):
    status = 404
    message = "Not found."


class StaleError(KnowledgeError):
    status = 409
    message = "Your Description changed since this was prepared. Re-sort to see the latest."


class EmptyDescriptionError(KnowledgeError):
    status = 422
    message = (
        "This would leave your Description empty, so Anril still wouldn't know who it is. "
        "Write a short Description first, or upload a file that describes your business."
    )


class OwnerRequiredError(KnowledgeError):
    status = 403
    message = "Only an account owner can change the Description."


class AboutTooLongError(KnowledgeError):
    status = 400
    message = "That business's About would go over 4,000 characters. Shorten it first, then move this file."


class ProfileTooLongError(KnowledgeError):
    status = 422
    message = "This would make your profile too long."


# ─── Model calls ──────────────────────────────────────────────────────────────

def _unfenced(raw: str | None) -> str:
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)


def _looks_cut_off(raw: str | None) -> bool:
    """An object was started and never closed: the answer hit its token cap. Decided by walking
    the braces (ignoring those inside strings), not by the last character: an answer cut right
    after an inner "}" must still count, or the failure kind would flip from try to try and the
    sort gate would never see the same failure twice."""
    text = _unfenced(raw)
    depth, in_string, escaped, opened = 0, False, False, False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = opened  # quotes only matter once an object has started
        elif ch == "{":
            depth, opened = depth + 1, True
        elif ch == "}" and depth:
            depth -= 1
    return opened and (depth > 0 or in_string)


def _parse_json(raw: str | None) -> dict:
    text = _unfenced(raw)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in model output")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("model output is not a JSON object")
    return data


async def _llm_json(system: str, user: str, *, tenant_id: str, max_tokens: int) -> dict:
    """Call the tenant's own reply model and parse a JSON object, retrying once on a
    parse failure. Every provider is reached through _llm_chat so its per-provider
    quirks (Gemini thinking level, GPT-5 reasoning params) are already handled."""
    from app.services.ai_reply import _llm_chat

    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    raw = None
    for attempt in range(2):
        try:
            raw = await _llm_chat(
                messages, max_tokens=max_tokens, tenant_id=tenant_id, purpose=_PURPOSE, temperature=0.1
            )
        except RuntimeError as e:
            if "not configured" in str(e):
                raise SortError(NO_MODEL_MESSAGE) from e
            raise
        try:
            return _parse_json(raw)
        except (ValueError, json.JSONDecodeError) as e:
            logger.warning(
                f"knowledge_sort: unparseable model output (attempt {attempt + 1}, {len(raw or '')} chars, "
                f"cap {max_tokens} tokens) for tenant {tenant_id}: {e}"
            )
            messages = messages + [
                {"role": "assistant", "content": raw or ""},
                {"role": "user", "content": "That was not valid JSON. Reply again with only the JSON object."},
            ]
    raise UnreadableResultError(cut_off=_looks_cut_off(raw))


_LABEL_SYSTEM = """You sort a business's uploaded document for its WhatsApp sales assistant.

Each section is marked <<s1>>, <<s2>>, ... Label every section with exactly one of:
- RULE: tells the assistant how to behave -- tone, language, spelling, greetings, closings, what never to say, conversation flows, when to recommend something, reply length, example replies.
- FACT: something a customer could ask about -- prices, packages, features, policies, FAQs, addresses, timings, links.
- MIXED: contains both rules and facts.
- JUNK: not meant for the assistant -- a pasted chat with an AI ("I agree", "I'd replace this section with"), editor notes, placeholders like "attach the link", or a repeat of an earlier section.

For a MIXED section, "facts" lists the fact sentences COPIED EXACTLY from the section. Never reword, translate, summarise or combine them. Never change a number, price or link. For every other label, "facts" is [].

Reply with only JSON:
{"sections": [{"id": "s1", "label": "RULE", "facts": [], "note": "one short reason"}]}"""


_COMPILE_SYSTEM = """You maintain the always-on instructions ("Description") for a business's WhatsApp sales assistant. The assistant re-reads the whole Description before every reply, so it must be short, clear and free of contradictions.

You get the CURRENT DESCRIPTION and NEW RULES taken from an uploaded document. Produce the updated Description, plus any handover line found in the rules.

How to write it:
- Keep every line of the current Description word for word, unless a new rule contradicts it.
- Merge the new rules in as short plain lines under UPPERCASE headings, in this order, using only the ones you need: ABOUT US, HOW CUSTOMERS BUY, WHO WE TALK TO, HOW TO SOUND, YOUR JOB IN EVERY CONVERSATION, WHAT YOU MUST NEVER DO, BUSINESS HOURS AND CONTACT, WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM. Headings already in the current Description stay as they are.
- Section routing is strict:
  - HOW CUSTOMERS BUY is ONLY the steps to buy or book, where to do it, and AT MOST ONE line summarising price. Never a price list, package breakdown, FAQ or policy.
  - Conversation-flow rules -- when or how often to recommend something, what to do when the customer shares X, when to ask a follow-up question -- go under YOUR JOB IN EVERY CONVERSATION, never under HOW CUSTOMERS BUY.
  - Price lists, package breakdowns, FAQs and policies NEVER go in the Description at all -- they are looked up separately from Documents -- unless a line identical in substance is already in the current Description.
- Never include rules about WHICH LANGUAGE to reply in (that is a setting); keep style/phrases/spellings.
- Contact and hours are never dropped. A line giving a phone number, WhatsApp number, email, address to visit or opening hours goes, word for word, under BUSINESS HOURS AND CONTACT (keep every number exactly).
- Which situations need a person (a complaint, a refund, a custom order) is a rule: it goes under YOUR JOB IN EVERY CONVERSATION.
- The ONE sentence the assistant should SAY to the customer when it brings the team in, in the business's own words, goes in "handover", not in the Description; "" if none is present in these rules. Keep WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM as it is when the current Description already has it.
- Drop generic good behaviour that every assistant already follows (no guarantees, no invented facts, be polite, keep it short, no pressure, honesty about being AI).
- When one new rule says it overrides or replaces another, keep only the winning one.
- Write each rule once. Drop example conversations unless one exact phrase must be used word for word.
- No markdown: no #, no **, no >, no tables. Plain lines; "- " bullets are fine.
- At most 700 words. When a section is over its word limit, shorten or merge lines in that section; keep total under 700.

Conflicts: when the new rules disagree with the current Description, or with each other, and you cannot tell which is right, put NEITHER version in the Description and list it in "conflicts".

Reply with only JSON:
{"description": "the full updated Description", "handover": "one sentence in the business's own words, or \"\"", "conflicts": [{"topic": "short", "heading": "HEADING IT BELONGS UNDER", "option_a": "one line", "source_a": "current Description or this file", "option_b": "one line", "source_b": "this file"}]}"""


_DISAGREE_SYSTEM = """You check whether newly uploaded facts disagree with what a business's assistant already knows -- for example a different price, a different number of free questions, a different link.

You get NEW FACTS, the CURRENT DESCRIPTION, and OTHER FILES (each marked <<file name>>). Report only real disagreements about the same thing. Do not report things that are merely missing.

For a disagreement with the Description, copy the Description's exact line into "existing_line" and write "proposed_line": that same line with only the disagreeing value changed to the new one.

Reply with only JSON:
{"disagreements": [{"where": "description or file", "document_name": "file name, or null for the description", "topic": "short", "new_value": "as written in the new facts", "existing_value": "as written in the existing text", "existing_line": "description only", "proposed_line": "description only"}]}"""


# ─── Labelling and bucketing ──────────────────────────────────────────────────

@dataclass
class Label:
    label: str
    facts: list[str]
    note: str


@dataclass
class Buckets:
    facts: list[str] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)
    left_out: list[dict] = field(default_factory=list)


def _batches(texts: list, limit: int, size=len):
    batch, used = [], 0
    for item in texts:
        n = size(item)
        if batch and used + n > limit:
            yield batch
            batch, used = [], 0
        batch.append(item)
        used += n
    if batch:
        yield batch


async def _label_batch(tenant_id: str, batch: list[Section]) -> list:
    """The model's raw label entries for one batch of sections."""
    user = "\n\n".join(f"<<{s.id}>>\n{s.text}" for s in batch)
    try:
        data = await _llm_json(_LABEL_SYSTEM, user, tenant_id=tenant_id, max_tokens=2_500)
    except UnreadableResultError:
        # Most likely cut off (see _LABEL_BATCH_CHARS): halve the batch. One section always fits.
        if len(batch) == 1:
            raise
        mid = len(batch) // 2
        return await _label_batch(tenant_id, batch[:mid]) + await _label_batch(tenant_id, batch[mid:])
    entries = data.get("sections")
    return entries if isinstance(entries, list) else []


async def label_sections(tenant_id: str, sections: list[Section]) -> dict[str, Label]:
    labels: dict[str, Label] = {}
    for batch in _batches(sections, _LABEL_BATCH_CHARS, size=lambda s: len(s.text)):
        ids = {s.id for s in batch}
        for item in await _label_batch(tenant_id, batch):
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or "").strip()
            label = str(item.get("label") or "").strip().upper()
            if sid not in ids or label not in _LABELS:
                continue
            facts = [str(f).strip() for f in (item.get("facts") or []) if str(f).strip()] if label == "MIXED" else []
            labels[sid] = Label(label=label, facts=facts, note=str(item.get("note") or "")[:200])
    return labels


async def label_document(tenant_id: str, text: str) -> tuple[list[Section], dict[str, Label]]:
    """Split and label one document: by heading when it is a Business Kit file, by the
    model otherwise. Shared with evals/knowledge_sort/run_kit_eval.py."""
    kit = split_kit(text)
    if kit is None:
        sections = split_sections(text)
        return sections, await label_sections(tenant_id, sections)
    return await _label_kit(tenant_id, kit)


async def _label_kit(tenant_id: str, kit: list[tuple[str | None, str]]) -> tuple[list[Section], dict[str, Label]]:
    """Kit headings are labelled by heading, whole; only text outside them is sent to the
    model (split as usual). A Kit section is never cut, so a heading's text can't be
    packed together with its neighbour's."""
    sections: list[Section] = []
    fixed: dict[str, Label] = {}
    loose: list[Section] = []
    for label, text in kit:
        for part in [text] if label else [s.text for s in split_sections(text)]:
            section = Section(id=f"s{len(sections) + 1}", text=part)
            sections.append(section)
            if label:
                fixed[section.id] = Label(label=label, facts=[], note="Kit heading")
            else:
                loose.append(section)
    labels = await label_sections(tenant_id, loose) if loose else {}
    return sections, {**labels, **fixed}


_MIN_MIXED_RULES_WORDS = 3


def mixed_rules_text(section_text: str, facts: list[str]) -> str:
    """The rules left in a MIXED section once its copied fact sentences are cut out.
    Facts were copied verbatim (spec §4.1's labelling contract), so plain substring
    removal finds them exactly; this runs for verified AND unverified facts alike --
    an unverified fact is still text the section no longer needs in its rules. If
    fewer than 3 words survive, the section was almost entirely facts and contributes
    nothing to rules (a bare price list must never become a "rule")."""
    text = section_text
    for fact in facts:
        if fact:
            text = text.replace(fact, "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text if len(text.split()) >= _MIN_MIXED_RULES_WORDS else ""


def bucket_sections(sections: list[Section], labels: dict[str, Label]) -> Buckets:
    """FACT sections go to RAG verbatim. MIXED sections feed the rules with their
    copied facts cut out (mixed_rules_text), and those facts go to RAG only if every
    number/link in them is in the section (spec §4.3). A section the model skipped is
    left out rather than guessed -- guessing FACT would put rules back into retrieval."""
    b = Buckets()
    for s in sections:
        lab = labels.get(s.id)
        if lab is None:
            b.left_out.append({"text": s.text[:_PREVIEW_CHARS], "note": "Anril couldn't tell what this part is, so it was left out."})
        elif lab.label == "FACT":
            b.facts.append(s.text)
        elif lab.label == "RULE":
            b.rules.append(s.text)
        elif lab.label == "MIXED":
            rules_text = mixed_rules_text(s.text, lab.facts)
            if rules_text:
                b.rules.append(rules_text)
            for fact in lab.facts:
                (b.facts if verify_fact(fact, s.text) else b.unverified).append(fact)
        else:
            b.left_out.append({"text": s.text[:_PREVIEW_CHARS], "note": lab.note or "Not meant for Anril."})
    return b


# ─── Compiling the Description ────────────────────────────────────────────────

def _clean_conflicts(items, start: int) -> list[dict]:
    out: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        a = str(item.get("option_a") or "").strip()
        b = str(item.get("option_b") or "").strip()
        if not a or not b or normalize(a) == normalize(b):
            continue
        out.append({
            "id": f"c{start + len(out) + 1}",
            "topic": str(item.get("topic") or "").strip()[:120],
            "heading": normalize(str(item.get("heading") or "")).upper()[:60],
            "option_a": a[:500],
            "source_a": str(item.get("source_a") or "").strip()[:80],
            "option_b": b[:500],
            "source_b": str(item.get("source_b") or "").strip()[:80],
        })
    return out


_PHONE_RE = re.compile(r"(?:\+?91[\s-]?)?(?:\d[\s-]?){7,}\d")
_HANDOVER_HINT_RE = re.compile(r"\b(call|contact|talk|speak|whatsapp|reach|number|meet|complaint|manager)\b", re.IGNORECASE)


def _is_handover_line(line: str) -> bool:
    return bool(_PHONE_RE.search(line)) and bool(_HANDOVER_HINT_RE.search(line))


_TIME_RE = re.compile(r"\b\d{1,2}(?:[:.]\d{2})?\s?(?:am|pm)\b", re.IGNORECASE)
_HOURS_HINT_RE = re.compile(
    r"\b(open|opens|opening|close|closes|closed|hours|timings?|daily|everyday|weekdays?|working|"
    r"mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:r|rs|rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b",
    re.IGNORECASE,
)
_CONTACT_SECTIONS = frozenset({"hours_contact", "handover"})  # lines here are already where they belong


def _is_hours_line(line: str) -> bool:
    return bool(_TIME_RE.search(line)) and bool(_HOURS_HINT_RE.search(line))


def _append_to_section(lines: list[str], key: str, heading: str, new_lines: list[str]) -> list[str]:
    """Add lines at the end of the section with this key; add the section (heading
    included) at the end of the text when it isn't there. Lines already present in the
    section are not added twice."""
    from app.services import business_profile as bp

    start = next((i for i, line in enumerate(lines) if bp.section_key_for_heading(line) == key), None)
    if start is None:
        block = [heading, *new_lines]
        return [*lines, "", *block] if any(line.strip() for line in lines) else block
    end = start + 1
    while end < len(lines) and not (bp.section_key_for_heading(lines[end]) or bp.looks_like_heading(lines[end])):
        end += 1
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    present = {normalize(line) for line in lines[start + 1:end]}
    fresh = [line for line in new_lines if normalize(line) not in present]
    return [*lines[:end], *fresh, *lines[end:]]


def strip_handover_lines(text: str, handover: str) -> tuple[str, str]:
    """Deterministic safety net, independent of what the model claimed. A line with a
    phone number next to a word like "call" or "contact", or with opening hours, is
    contact information: it is ROUTED to the BUSINESS HOURS AND CONTACT section, never
    deleted. Lines already under that section or under WHAT ANRIL SAYS WHEN IT BRINGS IN
    YOUR TEAM stay where they are. If the model's own "handover" (the sentence Anril says
    to the customer) came back empty, the first phone-and-call line is offered as the
    suggestion for the 8th section; the client decides whether to use it."""
    from app.services import business_profile as bp

    hours = bp._SECTION_BY_KEY["hours_contact"]
    kept: list[str] = []
    routed: list[str] = []
    fallback = ""
    current: str | None = None
    for line in text.split("\n"):
        key = bp.section_key_for_heading(line)
        if key or bp.looks_like_heading(line):
            current = key
            kept.append(line)
            continue
        phone_line = _is_handover_line(line)
        if current not in _CONTACT_SECTIONS and (phone_line or _is_hours_line(line)):
            routed.append(line.strip())
            if phone_line and not fallback:
                fallback = line.strip()
            continue
        kept.append(line)
    merged = _append_to_section(kept, hours.key, hours.heading, routed) if routed else kept
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(merged)).strip()
    return cleaned, (handover or fallback)


# Sentence ends, but not after the titles that precede a contact's name ("Mr. Ganesan").
_SENTENCE_SPLIT_RE = re.compile(r"(?<!Mr\.)(?<!Ms\.)(?<!Dr\.)(?<!Mrs\.)(?<=[.!?])\s+|\n+")


def _source_handover_sentence(source: str) -> str:
    """The first sentence in the uploaded file that gives a phone number to reach a
    person. Copied verbatim, so its number is by definition the file's own."""
    for sentence in _SENTENCE_SPLIT_RE.split(source or ""):
        if _is_handover_line(sentence):
            return sentence.strip()
    return ""


def verified_handover(handover: str, source: str) -> str:
    """The suggested line for the client's WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM
    section must never carry a contact the file
    doesn't contain: live-tested, the model offered 9840012345 for a file whose number
    was 97890 33445. The file's own phone sentence wins when there is one (verbatim,
    and it has the number the model sometimes drops); otherwise the model's line is
    kept only if every number/link/email in it appears in the file."""
    from_source = _source_handover_sentence(source)
    if from_source:
        return from_source
    candidate = (handover or "").strip()
    if candidate and not unverified_tokens(candidate, source):
        return candidate
    return ""


async def compile_description(tenant_id: str, current: str, rules: list[str]) -> tuple[str, list[dict], str]:
    """Fold the rules into the Description batch by batch, so a very long rulebook never
    has to fit one request. Each round's output is the next round's CURRENT. handover is
    the last non-empty one the model reported across rounds; strip_handover_lines then
    routes any contact or hours line it left in the wrong section."""
    description = current
    conflicts: list[dict] = []
    handover = ""
    for batch in _batches(rules, _COMPILE_BATCH_CHARS):
        user = (
            f"CURRENT DESCRIPTION:\n{description.strip() or '(empty)'}\n\n"
            "NEW RULES:\n" + "\n\n---\n\n".join(batch)
        )
        data = await _llm_json(_COMPILE_SYSTEM, user, tenant_id=tenant_id, max_tokens=3_000)
        proposed = str(data.get("description") or "").strip()
        if proposed:
            description = proposed
        conflicts += _clean_conflicts(data.get("conflicts"), start=len(conflicts))
        batch_handover = str(data.get("handover") or "").strip()
        if batch_handover:
            handover = batch_handover
    description, handover = strip_handover_lines(description, handover)
    return description, conflicts, handover


_CONDENSE_SYSTEM = """You shorten ONE section of a business's WhatsApp assistant profile so it fits its word limit. Keep every business-specific rule and exact phrase; drop repetition first, then anything less essential. Never invent a new rule.

Reply with only JSON:
{"text": "the shortened section, plain lines only"}"""


async def _condense_section(tenant_id: str, heading: str, word_limit: int, text: str) -> str:
    user = f"SECTION: {heading}\nWORD LIMIT: {word_limit} words\n\nTEXT:\n{text}"
    try:
        data = await _llm_json(_CONDENSE_SYSTEM, user, tenant_id=tenant_id, max_tokens=800)
    except KnowledgeError as e:
        logger.warning(f"knowledge_sort: condensing {heading} failed for tenant {tenant_id}: {e}")
        return ""
    return str(data.get("text") or "").strip()


async def enforce_section_limits(tenant_id: str, text: str) -> str:
    """Parse the compiled Description into its fixed sections (business_profile.SECTIONS)
    and, for each one over its word limit, ask the model to rewrite ONLY that section to
    fit -- once, never looping. If the rewrite doesn't fit either, the shorter of the two
    wins. Text outside the known sections (parsed.other) is preserved untouched."""
    from app.services import business_profile

    parsed = business_profile.parse(text)
    if not parsed.sections:
        return text
    sections = dict(parsed.sections)
    for section in business_profile.SECTIONS:
        current_text = sections.get(section.key, "")
        if not current_text or business_profile.word_count(current_text) <= section.word_limit:
            continue
        condensed = await _condense_section(tenant_id, section.heading, section.word_limit, current_text)
        if not condensed or business_profile.word_count(condensed) >= business_profile.word_count(current_text):
            continue
        if section.key in _CONTACT_SECTIONS and critical_tokens(current_text) - critical_tokens(condensed):
            continue  # a shortened contact section must keep every number, email and link
        sections[section.key] = condensed
    return business_profile.render(sections, parsed.other)


# ─── Price and fact disagreements (spec §6.5) ─────────────────────────────────

def validate_disagreements(
    items,
    *,
    new_facts: str,
    description: str,
    other_docs: dict[str, str],
    client_line_set: set[str],
) -> list[dict]:
    """Keep only disagreements whose quoted values really are in the texts they claim
    to come from -- a made-up conflict must never reach the client."""
    desc_lines = {normalize(line): line for line in lines_of(description) if normalize(line)}
    out: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        new_value = str(item.get("new_value") or "").strip()
        existing_value = str(item.get("existing_value") or "").strip()
        new_tokens, old_tokens = critical_tokens(new_value), critical_tokens(existing_value)
        if not new_tokens or new_tokens == old_tokens or unverified_tokens(new_value, new_facts):
            continue
        base = {
            "id": f"d{len(out) + 1}",
            "topic": str(item.get("topic") or "").strip()[:120],
            "new_value": new_value[:200],
            "existing_value": existing_value[:200],
        }
        where = str(item.get("where") or "").strip().lower()
        if where == "description":
            existing_line = desc_lines.get(normalize(str(item.get("existing_line") or "")))
            proposed_line = str(item.get("proposed_line") or "").strip()
            if not existing_line or not proposed_line or normalize(proposed_line) == normalize(existing_line):
                continue
            if unverified_tokens(existing_value, existing_line) or unverified_tokens(proposed_line, existing_line, new_facts):
                continue
            out.append({
                **base,
                "where": "description",
                "document_name": None,
                "existing_line": existing_line,
                "proposed_line": proposed_line,
                "client_line": normalize(existing_line) in client_line_set,
            })
        elif where == "file":
            name = str(item.get("document_name") or "").strip()
            source = other_docs.get(name)
            if source is None or unverified_tokens(existing_value, source):
                continue
            out.append({**base, "where": "file", "document_name": name, "existing_line": None, "proposed_line": None, "client_line": False})
    return out


def _disagree_user(new_facts: str, description: str, others: dict[str, str]) -> str:
    parts = [f"NEW FACTS:\n{new_facts}", f"CURRENT DESCRIPTION:\n{description.strip() or '(empty)'}"]
    if others:
        parts.append("OTHER FILES:\n" + "\n\n".join(f"<<{name}>>\n{text}" for name, text in others.items()))
    return "\n\n".join(parts)


# ─── Database helpers ─────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_doc(db, tenant_id: str, document_id: str, columns: str = "*") -> dict | None:
    res = (
        db.table("knowledge_documents")
        .select(columns)
        .eq("id", str(document_id))
        .eq("tenant_id", tenant_id)
        .limit(1)
        .execute()
    )
    return (res.data or [None])[0]


def machine_lines(db, tenant_id: str, exclude: frozenset | set = frozenset()) -> set[str]:
    """Every Description line a sorted document claims (spec §6.1)."""
    rows = db.table("knowledge_documents").select("id,rule_lines").eq("tenant_id", tenant_id).execute().data or []
    out: set[str] = set()
    for row in rows:
        if row["id"] in exclude:
            continue
        out |= {normalize(line) for line in (row.get("rule_lines") or []) if normalize(line)}
    return out


def _doc_rule_lines(db, tenant_id: str, document_id: str | None) -> list[str]:
    if not document_id:
        return []
    doc = _get_doc(db, tenant_id, document_id, "id,rule_lines")
    return [normalize(line) for line in ((doc or {}).get("rule_lines") or []) if normalize(line)]


def _other_docs_facts(db, tenant_id: str, campaign_tag_id: str | None, exclude: set) -> dict[str, str]:
    """Facts of other SORTED documents a customer in this scope could also be served.
    Legacy documents are skipped: their full_text is the raw file, up to 50,000 chars."""
    rows = (
        db.table("knowledge_documents")
        .select("id,name,full_text,campaign_tag_id,sorted_at,status")
        .eq("tenant_id", tenant_id)
        .eq("status", "indexed")
        .execute()
        .data
        or []
    )
    out: dict[str, str] = {}
    budget = _OTHER_FACTS_BUDGET_CHARS
    for row in rows:
        text = (row.get("full_text") or "").strip()
        if row["id"] in exclude or not row.get("sorted_at") or not text:
            continue
        if campaign_tag_id and row.get("campaign_tag_id") not in (None, campaign_tag_id):
            continue
        if len(text) > budget:
            continue
        out[row["name"]] = text
        budget -= len(text)
    return out


def _owned_pending_review(db, tenant_id: str, document_id: str) -> dict:
    """The document's pending review, but only if the DOCUMENT belongs to this tenant.
    A review row's tenant_id alone is not proof: its document_id foreign key doesn't
    check tenancy, so a forged row could otherwise point at another tenant's file
    (security review 2026-09-18)."""
    if not _get_doc(db, tenant_id, document_id, "id"):
        raise NotFoundError("Document not found.")
    review = _pending_review(db, tenant_id, document_id)
    if not review:
        raise NotFoundError("There's no review waiting for this file.")
    return review


def _pending_review(db, tenant_id: str, document_id: str) -> dict | None:
    res = (
        db.table("knowledge_reviews")
        .select("*")
        .eq("tenant_id", tenant_id)
        .eq("document_id", str(document_id))
        .eq("status", "pending")
        .order("created_at", desc=True)
        .limit(1)
        .execute()
    )
    return (res.data or [None])[0]


def _latest_review(db, tenant_id: str, document_id: str) -> dict | None:
    res = (
        db.table("knowledge_reviews")
        .select("*")
        .eq("tenant_id", tenant_id)
        .eq("document_id", str(document_id))
        .order("created_at", desc=True)
        .limit(1)
        .execute()
    )
    return (res.data or [None])[0]


# ─── Sorting ──────────────────────────────────────────────────────────────────

async def run_sort(
    db,
    *,
    tenant_id: str,
    document_id: str,
    source_text: str,
    truncated: bool,
    campaign_tag_id: str | None,
    replaces_document_id: str | None,
    origin: str,
    user_id: str | None,
) -> dict:
    """Sort one document and park the result as the document's pending review."""
    # Kit template example and unfilled placeholders go before anything else sees the
    # text, so neither can become a fact, a rule or a handover line.
    source_text, blanks = scrub_placeholders(strip_example(source_text))
    sections, labels = await label_document(tenant_id, source_text)
    b = bucket_sections(sections, labels)
    b.left_out.extend({"text": blank[:_PREVIEW_CHARS], "note": BLANK_NOTE} for blank in blanks)

    # Campaign-scoped rules are left out: the Description applies to every campaign
    # (spec §4.5, decided 2026-09-18).
    rules, left_out_rules = b.rules, []
    if campaign_tag_id and b.rules:
        rules, left_out_rules = [], [r[:_PREVIEW_CHARS] for r in b.rules]

    base = versions.current_description_version(db, tenant_id)
    current = base.get("content") or ""
    compile_base = current
    if replaces_document_id:
        # Lines only the replaced file claimed are dropped before compiling; if the new
        # version still says them, the compile puts them back and the diff nets out.
        shared = machine_lines(db, tenant_id, exclude={replaces_document_id, document_id})
        compile_base = remove_lines(current, set(_doc_rule_lines(db, tenant_id, replaces_document_id)) - shared)

    if rules:
        proposed, conflicts, handover = await compile_description(tenant_id, compile_base, rules)
    else:
        proposed, conflicts, handover = compile_base, [], ""
    proposed = await enforce_section_limits(tenant_id, proposed)
    handover = verified_handover(handover, source_text)

    facts_text = "\n\n".join(b.facts).strip()
    disagreements: list[dict] = []
    if facts_text:
        others = _other_docs_facts(db, tenant_id, campaign_tag_id, exclude={document_id, replaces_document_id})
        if current.strip() or others:
            data = await _llm_json(
                _DISAGREE_SYSTEM, _disagree_user(facts_text, current, others), tenant_id=tenant_id, max_tokens=1_500
            )
            disagreements = validate_disagreements(
                data.get("disagreements"),
                new_facts=facts_text,
                description=current,
                other_docs=others,
                client_line_set=client_lines(current, machine_lines(db, tenant_id)),
            )

    current_norm = {normalize(line) for line in lines_of(current)}
    proposed_rule_lines = list(dict.fromkeys(
        normalize(line) for line in lines_of(proposed) if normalize(line) and normalize(line) not in current_norm
    ))

    (
        db.table("knowledge_reviews")
        .update({"status": "discarded"})
        .eq("tenant_id", tenant_id)
        .eq("document_id", str(document_id))
        .eq("status", "pending")
        .execute()
    )
    return db.table("knowledge_reviews").insert({
        "tenant_id": tenant_id,
        "document_id": str(document_id),
        "base_version_id": base["id"],
        "proposed_description": proposed,
        "proposed_facts": facts_text,
        "proposed_rule_lines": proposed_rule_lines,
        "conflicts": conflicts,
        "fact_disagreements": disagreements,
        "unverified": b.unverified,
        "left_out": b.left_out,
        "left_out_rules": left_out_rules,
        "truncated": truncated,
        "replaces_document_id": replaces_document_id,
        "origin": origin,
        "status": "pending",
        "created_by": user_id,
        "suggested_handover": handover,
    }).execute().data[0]


def _gated(call, default=None):
    """Run one sort-gate step. The gate must never break a sort, so any error from it is
    logged and ignored (e.g. its table does not exist until migration 367 is applied)."""
    try:
        return call()
    except Exception as exc:
        logger.warning(f"knowledge_sort: sort gate step failed ({type(exc).__name__}: {exc})")
        return default


def _gate_closed(db, tenant_id: str, key: str | None) -> bool:
    return bool(_gated(lambda: gate.is_closed(gate.load(db, tenant_id, key)), False))


def _count_failure(db, tenant_id: str, key: str | None, document_name: str, exc: Exception) -> bool:
    """Tell the sort gate about a failed sort. True when this failure closed the gate, in which
    case the operator has been alerted."""
    kind = _fail_kind(exc)
    if not kind or not key:
        return False
    count = gate.record_failure(
        db, tenant_id, key, kind=kind, document_name=document_name, gate=gate.load(db, tenant_id, key)
    )
    if count < gate.GATE_AFTER:
        return False
    gate.alert_operator(db, tenant_id, key, document_name=document_name, kind=kind, count=count)
    return True


async def sort_document(*, tenant_id: str, document_id: str, user_id: str | None, replaces_document_id: str | None = None) -> None:
    """Background entry point for uploads and re-sorts. Never raises: a failure is
    written to the document as a plain-language message the client can act on.

    A document that is already live (status 'indexed', e.g. a legacy file being sorted
    for the first time) keeps serving replies throughout -- only sort_state changes."""
    from app.services.knowledge_service import _MAX_TEXT_CHARS

    db = get_supabase()
    doc = _get_doc(db, tenant_id, document_id, "id,name,status,source_text,campaign_tag_id")
    if not doc:
        return
    was_indexed = doc.get("status") == "indexed"
    if replaces_document_id is None and not was_indexed:
        # A re-sort of a not-yet-applied upload keeps the file it was replacing.
        replaces_document_id = (_latest_review(db, tenant_id, document_id) or {}).get("replaces_document_id")
    source = doc.get("source_text") or ""
    key = gate.source_hash(source)
    blocked = _gate_closed(db, tenant_id, key)
    try:
        if blocked:
            # This exact text already failed the same way twice on this code: no AI call.
            raise SortError(gate.BLOCKED_MESSAGE)
        await run_sort(
            db,
            tenant_id=tenant_id,
            document_id=document_id,
            source_text=source,
            truncated=len(source) >= _MAX_TEXT_CHARS,
            campaign_tag_id=doc.get("campaign_tag_id"),
            replaces_document_id=replaces_document_id,
            origin="resort" if was_indexed else "upload",
            user_id=user_id,
        )
        updates = {"sort_state": "review", "error_message": None}
        if not was_indexed:
            updates["status"] = "review_pending"
        _gated(lambda: gate.clear(db, tenant_id, key))
    except Exception as e:
        if isinstance(e, SortError):
            message = str(e)
        else:
            logger.exception(f"knowledge_sort: sorting failed for document {document_id}")
            message = SortError.message
        if not blocked and _gated(lambda: _count_failure(db, tenant_id, key, doc.get("name") or "", e), False):
            message = gate.BLOCKED_MESSAGE
        updates = {"sort_state": "failed", "error_message": message}
        if not was_indexed:
            updates["status"] = "failed"
    db.table("knowledge_documents").update(updates).eq("id", document_id).eq("tenant_id", tenant_id).execute()
    if key:
        # Its own write: before migration 367 the column is missing, and that must not lose the result above.
        _gated(lambda: db.table("knowledge_documents").update({"source_hash": key})
               .eq("id", document_id).eq("tenant_id", tenant_id).execute())


def prepare_resort(db, tenant_id: str, document_id: str) -> None:
    """Validate a re-sort request and mark the document as sorting. For a legacy
    document the raw text still lives in full_text, so it's copied to source_text."""
    doc = _get_doc(db, tenant_id, document_id, "id,status,sort_state,sorted_at,source_text,full_text")
    if not doc:
        raise NotFoundError("Document not found.")
    if doc.get("status") == "processing" or doc.get("sort_state") == "sorting":
        raise SortError("This file is already being sorted.")
    source = doc.get("source_text") or ("" if doc.get("sorted_at") else (doc.get("full_text") or ""))
    if not source.strip():
        raise SortError("There's no text to sort in this file. Upload it again.")
    if _gate_closed(db, tenant_id, gate.source_hash(source)):
        raise SortError(gate.BLOCKED_MESSAGE)
    updates = {"sort_state": "sorting", "error_message": None}
    if not doc.get("source_text"):
        updates["source_text"] = source
    if doc.get("status") != "indexed":
        updates["status"] = "processing"
    db.table("knowledge_documents").update(updates).eq("id", document_id).eq("tenant_id", tenant_id).execute()


# ─── Review ───────────────────────────────────────────────────────────────────

@dataclass
class ApplyChoices:
    base_version_id: str
    accepted_hunk_ids: list[str] = field(default_factory=list)
    conflict_choices: dict[str, str] = field(default_factory=dict)  # conflict id -> "a" | "b" | "none"
    accepted_update_ids: list[str] = field(default_factory=list)  # description disagreements to apply


def build_review_payload(db, tenant_id: str, document_id: str) -> dict:
    review = _owned_pending_review(db, tenant_id, document_id)
    doc = _get_doc(db, tenant_id, document_id, "id,name") or {}
    latest = versions.current_description_version(db, tenant_id)
    base = versions.get_version(db, tenant_id, review["base_version_id"]) if review.get("base_version_id") else None
    base_text = (base or {}).get("content") or ""
    proposed = review.get("proposed_description") or ""
    hunks = diff_hunks(base_text, proposed, machine_lines(db, tenant_id))
    replaces = None
    if review.get("replaces_document_id"):
        old = _get_doc(db, tenant_id, review["replaces_document_id"], "id,name")
        replaces = {"id": old["id"], "name": old["name"]} if old else None
    return {
        "review_id": review["id"],
        "document_id": str(document_id),
        "document_name": doc.get("name") or "",
        "origin": review.get("origin") or "upload",
        "stale": base is None or latest["id"] != review.get("base_version_id"),
        "base_version_id": review.get("base_version_id"),
        "base_description": base_text,
        "proposed_description": proposed,
        "hunks": [h.to_dict() for h in hunks],
        "conflicts": review.get("conflicts") or [],
        "fact_disagreements": review.get("fact_disagreements") or [],
        "facts": review.get("proposed_facts") or "",
        "unverified": review.get("unverified") or [],
        "left_out": review.get("left_out") or [],
        "left_out_rules": review.get("left_out_rules") or [],
        "truncated": bool(review.get("truncated")),
        "replaces_document": replaces,
        "word_count": len(proposed.split()),
        "soft_word_limit": SOFT_WORD_LIMIT,
        "suggested_handover": review.get("suggested_handover") or "",
    }


def compute_final_description(review: dict, base_text: str, machine: set[str], choices: ApplyChoices) -> tuple[str, list[str]]:
    """The Description the client approved, plus the normalised lines this document
    contributed to it. Pure -- the frontend mirrors it for its live preview."""
    hunks = diff_hunks(base_text, review.get("proposed_description") or "", machine)
    accepted = set(choices.accepted_hunk_ids)
    final = apply_hunks(base_text, hunks, accepted)
    new_lines = [normalize(line) for h in hunks if h.id in accepted for line in h.new_lines if normalize(line)]

    for conflict in review.get("conflicts") or []:
        pick = choices.conflict_choices.get(conflict.get("id"), "none")
        if pick in ("a", "b"):
            line = conflict["option_a" if pick == "a" else "option_b"]
            final = insert_under_heading(final, conflict.get("heading") or "", line)
            new_lines.append(normalize(line))

    accepted_updates = set(choices.accepted_update_ids)
    for d in review.get("fact_disagreements") or []:
        if d.get("where") == "description" and d.get("id") in accepted_updates:
            replaced = replace_exact_line(final, d.get("existing_line") or "", d.get("proposed_line") or "")
            if replaced is not None:  # the line was changed by an accepted hunk: skip
                final = replaced
                new_lines.append(normalize(d["proposed_line"]))

    return final.strip(), list(dict.fromkeys(new_lines))


def _check_profile_word_limit(text: str) -> None:
    """apply_review's own HARD_WORD_LIMIT gate -- until now only PUT /ai-tune/profile
    checked it, so a review could be applied straight past the limit."""
    from app.services import business_profile

    parsed = business_profile.parse(text)
    total = sum(business_profile.word_count(t) for t in parsed.sections.values()) + business_profile.word_count(parsed.other)
    if total > business_profile.HARD_WORD_LIMIT:
        raise ProfileTooLongError(
            f"This would make your profile {total} words; the limit is {business_profile.HARD_WORD_LIMIT}. "
            "Untick some changes or shorten the profile first."
        )


ABOUT_MAX = 4000   # business_lines.about check constraint


def _active_line(db, tenant_id: str, line_id: str) -> dict | None:
    """The tenant's ACTIVE business with this id, or None (archived, deleted, another tenant's)."""
    rows = (db.table("business_lines").select("id,name,about")
            .eq("id", str(line_id)).eq("tenant_id", tenant_id).eq("active", True)
            .limit(1).execute().data or [])
    return rows[0] if rows else None


def _merge_about(tenant_id: str, line_id: str, about: str, new_lines: list[str], *,
                 trim: bool = True) -> tuple[str, list[str]]:
    """(the About with the genuinely new rule lines appended, the lines actually added).
    Lines already there (case-insensitive) are skipped; with nothing to add the owner's text is
    returned untouched. Only when the result passes 4,000 chars are the OLDEST lines dropped from the
    top (that is the one time the text is reformatted) and one warning logged."""
    present = {normalize(line).lower() for line in lines_of(about)}
    added: list[str] = []
    for line in new_lines:
        key = normalize(line).lower()
        if key and key not in present:
            present.add(key)
            added.append(normalize(line))
    if not added:
        return about, []
    merged = (about if not about.strip() or about.endswith("\n") else about + "\n") + "\n".join(added)
    if not about.strip():
        merged = "\n".join(added)
    if len(merged) > ABOUT_MAX and trim:   # trim=False: the caller refuses instead of dropping lines
        lines = [line for line in lines_of(merged) if line.strip()]
        while len(lines) > 1 and len("\n".join(lines)) > ABOUT_MAX:
            lines.pop(0)
        merged = "\n".join(lines)[-ABOUT_MAX:]   # a single line longer than the cap keeps its tail
        kept = {normalize(line) for line in lines_of(merged)}
        added = [line for line in added if line in kept]
        logger.warning(f"knowledge_sort: tenant {tenant_id} business line {line_id}: About passed "
                       f"{ABOUT_MAX} characters, the oldest lines were dropped to keep the newest rules.")
    return merged, added


def apply_review(db, tenant_id: str, document_id: str, choices: ApplyChoices, *, user_id: str | None, is_owner: bool) -> dict:
    """Commit an approved review. Database writes only -- the caller schedules
    index_facts() so chunking/embedding never holds up the response; until the chunks
    exist the full-text fallback serves the new facts."""
    review = _owned_pending_review(db, tenant_id, document_id)
    latest = versions.current_description_version(db, tenant_id)
    if latest["id"] != review.get("base_version_id") or choices.base_version_id != review.get("base_version_id"):
        raise StaleError()

    base_text = latest.get("content") or ""
    final, new_lines = compute_final_description(review, base_text, machine_lines(db, tenant_id), choices)
    # A file that belongs to one business sends its rules to that business's About, never the
    # shared Description (the other business's leads would read them). None = Shared: today's path.
    line_id = _doc_line_id(db, tenant_id, document_id)
    if not line_id:
        _check_profile_word_limit(final)
    # An empty result is allowed (2026-09-20): a file that is all look-up facts gets
    # indexed even when nothing in it describes the business. The review screen warns
    # that Anril has no identity yet; it no longer refuses. An empty Description is
    # degraded, not broken -- _build_base_prompt() just omits the BUSINESS DESCRIPTION
    # block, so the developer-owned master prompt still governs the reply.
    line = _active_line(db, tenant_id, line_id) if line_id else None
    new_about = None
    if line_id:
        changed = False   # the shared Description is not touched by this file
        about = (line.get("about") or "") if line else ""
        new_about, added = _merge_about(tenant_id, line_id, about, new_lines) if line else (None, [])
        about_changed = bool(line) and normalize_text(new_about) != normalize_text(about)
        if about_changed and not is_owner:
            raise OwnerRequiredError(
                "Only an account owner can apply changes to a business's About text. Ask an owner to review this file."
            )
        if not line:
            logger.warning(f"knowledge_sort: tenant {tenant_id} document {document_id}: its business line "
                           f"{line_id} is archived or gone, so its rules were not written anywhere.")
        new_lines = added   # this file claims only the lines it actually put in the About
        scope_lines = {normalize(x) for x in lines_of(new_about or "")}
    else:
        changed = normalize_text(final) != normalize_text(base_text)
        if changed and not is_owner:
            raise OwnerRequiredError(
                "Only an account owner can apply changes to the Description. Ask an owner to review this file."
            )
        scope_lines = {normalize(line) for line in lines_of(final)}

    replaces = review.get("replaces_document_id")
    if replaces:
        new_lines += [line for line in _doc_rule_lines(db, tenant_id, replaces) if line in scope_lines]
    rule_lines = list(dict.fromkeys(new_lines))

    reason = "resort" if review.get("origin") == "resort" else "upload"
    if changed:
        versions.save_description(db, tenant_id, final, reason, user_id)
    elif line_id and about_changed:
        db.table("business_lines").update({"about": new_about}).eq("id", str(line_id)).eq("tenant_id", tenant_id).execute()

    facts = review.get("proposed_facts") or ""
    doc = _get_doc(db, tenant_id, document_id, "id,campaign_tag_id") or {}
    (
        db.table("knowledge_documents")
        .update({
            "full_text": facts,
            "rule_lines": rule_lines,
            "sorted_at": _now(),
            "status": "indexed",
            "sort_state": None,
            "error_message": None,
        })
        .eq("id", str(document_id))
        .eq("tenant_id", tenant_id)
        .execute()
    )
    versions.save_facts_version(db, tenant_id, str(document_id), facts, reason, user_id)
    # A legacy document's old chunks are the raw rulebook -- they must stop serving now.
    db.table("knowledge_chunks").delete().eq("document_id", str(document_id)).eq("tenant_id", tenant_id).execute()
    db.table("knowledge_reviews").update({"status": "applied"}).eq("id", review["id"]).eq("tenant_id", tenant_id).execute()
    if replaces:
        delete_document_row(db, tenant_id, replaces)

    return {
        "description_changed": changed,
        "base_was_empty": not base_text.strip(),
        "final_description": final,
        "facts": facts,
        "campaign_tag_id": doc.get("campaign_tag_id"),
    }


def _tenant_line(db, tenant_id: str, line_id: str) -> dict | None:
    """The tenant's business with this id, active or archived (an archived About still holds the
    rules a file put there while it was active)."""
    rows = (db.table("business_lines").select("id,about")
            .eq("id", str(line_id)).eq("tenant_id", tenant_id).limit(1).execute().data or [])
    return rows[0] if rows else None


def _append_to_description(text: str, new_lines: list[str]) -> tuple[str, list[str]]:
    """(the Description with the rule lines it does not already have appended, the lines added)."""
    present = {normalize(line).lower() for line in lines_of(text)}
    added: list[str] = []
    for line in new_lines:
        key = normalize(line).lower()
        if key and key not in present:
            present.add(key)
            added.append(normalize(line))
    if not added:
        return text, []
    return ((text.rstrip() + "\n") if text.strip() else "") + "\n".join(added), added


def relabel_document(db, tenant_id: str, document_id: str, new_line_id: str | None, *,
                     user_id: str | None, is_owner: bool) -> dict:
    """Moves a sorted file to another business (None = Shared) AND moves the rule lines it put in
    the Description or a business's About: out of the old place, into the new one. Lines another
    file also claims stay in the old place too; lines the owner already removed are not brought
    back. Owner-only when either text actually changes (same rule as apply_review)."""
    doc = _get_doc(db, tenant_id, document_id, "id,rule_lines")
    if not doc:
        raise NotFoundError("Document not found.")
    old_line_id = _doc_line_id(db, tenant_id, document_id)
    if (old_line_id or None) == (new_line_id or None):
        return {"id": str(document_id), "business_line_id": new_line_id}

    own = [normalize(line) for line in (doc.get("rule_lines") or []) if normalize(line)]
    old_text = new_text = None
    old_line = new_line = None
    if own:
        if old_line_id:
            old_line = _tenant_line(db, tenant_id, old_line_id)
            old_text = (old_line or {}).get("about") or ""
        else:
            old_text = versions.current_description(tenant_id) or ""
    present = {normalize(line) for line in lines_of(old_text or "")}
    moving = list(dict.fromkeys(line for line in own if line in present))
    # Lines another document also claims stay where they are (the same rule a delete uses).
    removable = set(moving) - machine_lines(db, tenant_id, exclude={str(document_id)})
    trimmed_old = remove_lines(old_text, removable) if removable else old_text
    old_changed = bool(removable) and (old_line is not None or not old_line_id) and \
        normalize_text(trimmed_old) != normalize_text(old_text)

    added: list[str] = []
    new_changed = False
    if moving:
        if new_line_id:
            new_line = _active_line(db, tenant_id, new_line_id)
            if new_line:
                about = new_line.get("about") or ""
                new_text, added = _merge_about(tenant_id, new_line_id, about, moving, trim=False)
                if len(new_text) > ABOUT_MAX:   # a move never silently drops the owner's oldest About lines
                    name = (new_line.get("name") or "").strip() or "That business's"
                    raise AboutTooLongError(f"{name} About would go over 4,000 characters. "
                                            "Shorten it first, then move this file.")
                new_changed = normalize_text(new_text) != normalize_text(about)
        else:
            base = versions.current_description(tenant_id) or ""
            new_text, added = _append_to_description(base, moving)
            new_changed = bool(added)
            if new_changed:
                _check_profile_word_limit(new_text)

    if new_line_id and moving and new_line is None:   # archived or gone: never drop the rules on the floor
        raise NotFoundError("That business wasn't found. Pick one of your active businesses.")
    if (old_changed or new_changed) and not is_owner:
        where = "the Description" if (not old_line_id or not new_line_id) else "a business's About text"
        raise OwnerRequiredError(f"Moving this file would change {where}, and only an account owner can do that.")

    # Write order: new place, then the file and its chunks, then trim the old place. A failure part-way
    # leaves at worst a harmless duplicate in the old place, never rules gone from both (an About has
    # no version history to recover them from).
    if new_changed:
        if new_line_id:
            db.table("business_lines").update({"about": new_text}) \
                .eq("id", str(new_line_id)).eq("tenant_id", tenant_id).execute()
        else:
            versions.save_description(db, tenant_id, new_text, "edit", user_id)

    # This file now claims only the lines it actually wrote to the new place.
    changes = {"business_line_id": new_line_id}
    if own:
        changes["rule_lines"] = added
    db.table("knowledge_documents").update(changes).eq("id", str(document_id)).eq("tenant_id", tenant_id).execute()
    db.table("knowledge_chunks").update({"business_line_id": new_line_id}) \
        .eq("document_id", str(document_id)).eq("tenant_id", tenant_id).execute()

    if old_changed:
        if old_line_id:
            db.table("business_lines").update({"about": trimmed_old}) \
                .eq("id", str(old_line_id)).eq("tenant_id", tenant_id).execute()
        else:
            versions.save_description(db, tenant_id, trimmed_old, "edit", user_id)
    return {"id": str(document_id), "business_line_id": new_line_id}


def discard_review(db, tenant_id: str, document_id: str) -> None:
    """A new upload that was never applied is deleted outright; a live document just
    drops the proposal and keeps working as before."""
    review = _owned_pending_review(db, tenant_id, document_id)
    db.table("knowledge_reviews").update({"status": "discarded"}).eq("id", review["id"]).eq("tenant_id", tenant_id).execute()
    doc = _get_doc(db, tenant_id, document_id, "id,status")
    if not doc:
        return
    if doc.get("status") != "indexed":
        delete_document_row(db, tenant_id, document_id)
    else:
        db.table("knowledge_documents").update({"sort_state": None}).eq("id", str(document_id)).eq("tenant_id", tenant_id).execute()


def _doc_line_id(db, tenant_id: str, document_id: str) -> str | None:
    """The business the document belongs to (None = Shared). Read separately so a database
    without migration 369 (no such column) just answers Shared instead of failing the index.
    Any other error is re-raised: guessing "Shared" on a timeout would expose a business's file."""
    try:
        rows = (db.table("knowledge_documents").select("business_line_id")
                .eq("id", str(document_id)).eq("tenant_id", tenant_id).limit(1).execute().data or [])
    except Exception as e:
        if not column_missing(e):
            raise
        return None
    return (rows[0] or {}).get("business_line_id") if rows else None


async def index_facts(tenant_id: str, document_id: str, facts: str, campaign_tag_id: str | None) -> None:
    """Chunk and embed a document's facts. Best-effort: on failure the full-text
    fallback still serves full_text, exactly as process_document always behaved."""
    from app.services.knowledge_service import _index_chunks

    if not (facts or "").strip():
        return
    db = get_supabase()
    try:
        await _index_chunks(document_id, tenant_id, facts, db, campaign_tag_id=campaign_tag_id,
                            business_line_id=_doc_line_id(db, tenant_id, document_id))
    except Exception as e:
        logger.error(f"knowledge_sort: embedding failed for {document_id}: {e}. Full-text fallback active.")


def delete_document_row(db, tenant_id: str, document_id: str) -> None:
    """Delete a document and its stored original. Chunks, reviews and facts versions go
    with it via ON DELETE CASCADE."""
    from app.services.knowledge_service import DOCS_BUCKET

    row = _get_doc(db, tenant_id, document_id, "id,storage_path")
    if not row:
        raise NotFoundError("Document not found.")
    if row.get("storage_path"):
        try:
            db.storage.from_(DOCS_BUCKET).remove([row["storage_path"]])
        except Exception as e:
            logger.warning(f"Knowledge document storage delete failed for {row['storage_path']}: {e}")
    db.table("knowledge_documents").delete().eq("id", str(document_id)).eq("tenant_id", tenant_id).execute()


# ─── Managing sorted documents (spec §6.2, §6.3, §7) ──────────────────────────

def _write_facts(db, tenant_id: str, document_id: str, text: str, reason: str, user_id: str | None) -> None:
    db.table("knowledge_documents").update({"full_text": text}).eq("id", str(document_id)).eq("tenant_id", tenant_id).execute()
    versions.save_facts_version(db, tenant_id, str(document_id), text, reason, user_id)
    # Stale chunks must stop serving; the caller re-indexes in the background.
    db.table("knowledge_chunks").delete().eq("document_id", str(document_id)).eq("tenant_id", tenant_id).execute()


def update_facts(db, tenant_id: str, document_id: str, text: str, user_id: str | None) -> dict:
    """Client edits or deletes facts in the lookup preview. A later re-upload of the
    same file brings deleted facts back -- nothing remembers the deletion."""
    doc = _get_doc(db, tenant_id, document_id, "id,sorted_at,campaign_tag_id")
    if not doc:
        raise NotFoundError("Document not found.")
    if not doc.get("sorted_at"):
        raise SortError("Sort this file before editing what Anril looks up from it.")
    text = (text or "").strip()
    _write_facts(db, tenant_id, document_id, text, "edit", user_id)
    return {"facts": text, "campaign_tag_id": doc.get("campaign_tag_id")}


def build_delete_preview(db, tenant_id: str, document_id: str) -> dict:
    """What deleting this document would remove. Lines another document also claims
    stay; lines the client has since edited are offered with Keep as the default."""
    doc = _get_doc(db, tenant_id, document_id, "id,name,rule_lines,full_text")
    if not doc:
        raise NotFoundError("Document not found.")
    latest = versions.current_description_version(db, tenant_id)
    # A file that belongs to a business put its rules in that business's About, so that is the
    # text a delete trims. An archived business: nothing to trim, and the Description is never touched.
    line_id = _doc_line_id(db, tenant_id, document_id)
    if line_id:
        line = _active_line(db, tenant_id, line_id)
        text = (line or {}).get("about") or ""
    else:
        text = latest.get("content") or ""
    lines = lines_of(text)

    own = {normalize(line) for line in (doc.get("rule_lines") or []) if normalize(line)}
    removable = own - machine_lines(db, tenant_id, exclude={str(document_id)})
    remove = [line for line in lines if normalize(line) in removable]

    present = {normalize(line) for line in lines}
    everyone = machine_lines(db, tenant_id)
    candidates = [line for line in lines if normalize(line) and normalize(line) not in everyone]
    edited: list[dict] = []
    seen: set[str] = set()
    for original in doc.get("rule_lines") or []:
        if normalize(original) in present:
            continue
        match = closest_line(original, candidates)
        if match and match not in seen:
            seen.add(match)
            edited.append({"original": original, "current": match})

    chunks = db.table("knowledge_chunks").select("id").eq("document_id", str(document_id)).eq("tenant_id", tenant_id).execute()
    return {
        "base_version_id": latest["id"],
        "document_name": doc.get("name") or "",
        "chunk_count": len(chunks.data or []),
        "has_facts": bool((doc.get("full_text") or "").strip()),
        "remove_lines": remove,
        "edited_lines": edited,
        "description_will_change": bool(remove) and not line_id,   # a business's file trims its About instead
    }


def delete_document(
    db,
    tenant_id: str,
    document_id: str,
    *,
    base_version_id: str | None,
    remove_edited: list[str],
    user_id: str | None,
    is_owner: bool,
) -> dict:
    preview = build_delete_preview(db, tenant_id, document_id)
    line_id = _doc_line_id(db, tenant_id, document_id)
    if not line_id and base_version_id is not None and base_version_id != preview["base_version_id"]:
        raise StaleError("Your Description changed since this was prepared. Close this and try again.")

    drop = {normalize(line) for line in preview["remove_lines"]}
    allowed_edited = {e["current"] for e in preview["edited_lines"]}
    drop |= {normalize(line) for line in remove_edited if line in allowed_edited}

    changed = False
    final = versions.current_description(tenant_id)
    if line_id:
        # The preview listed lines from the business's About: trim those there, leave the Description alone.
        line = _active_line(db, tenant_id, line_id)
        about = (line or {}).get("about") or ""
        trimmed = remove_lines(about, drop) if drop else about
        if line and normalize_text(trimmed) != normalize_text(about):
            if not is_owner:
                raise OwnerRequiredError(
                    "Deleting this file would change a business's About text, and only an account owner can do that."
                )
            db.table("business_lines").update({"about": trimmed}).eq("id", str(line_id)).eq("tenant_id", tenant_id).execute()
    elif drop:
        trimmed = remove_lines(final, drop)
        if normalize_text(trimmed) != normalize_text(final):
            if not is_owner:
                raise OwnerRequiredError(
                    "Deleting this file would change the Description, and only an account owner can do that."
                )
            versions.save_description(db, tenant_id, trimmed, "delete_document", user_id)
            final, changed = trimmed, True

    delete_document_row(db, tenant_id, document_id)
    return {"description_changed": changed, "final_description": final}


def restore_version(db, tenant_id: str, version_id: str, *, user_id: str | None, is_owner: bool) -> dict:
    """Save an older version as a new 'restore' version -- history is never rewritten,
    so a restore can itself be undone."""
    v = versions.get_version(db, tenant_id, version_id)
    if not v:
        raise NotFoundError("That version no longer exists.")
    content = v.get("content") or ""

    if v.get("kind") == "description":
        if not content.strip():
            raise EmptyDescriptionError("That version is empty. Restoring it would leave Anril without a Description.")
        latest = versions.current_description_version(db, tenant_id)
        base_text = latest.get("content") or ""
        if normalize_text(content) == normalize_text(base_text):
            return {"kind": "description", "description_changed": False, "final_description": base_text, "base_was_empty": False}
        if not is_owner:
            raise OwnerRequiredError()
        versions.save_description(db, tenant_id, content, "restore", user_id)
        return {"kind": "description", "description_changed": True, "final_description": content, "base_was_empty": not base_text.strip()}

    doc = _get_doc(db, tenant_id, v.get("document_id"), "id,sorted_at,campaign_tag_id")
    if not doc or not doc.get("sorted_at"):
        raise NotFoundError("That file no longer exists.")
    _write_facts(db, tenant_id, doc["id"], content, "restore", user_id)
    return {"kind": "facts", "document_id": doc["id"], "facts": content, "campaign_tag_id": doc.get("campaign_tag_id")}
