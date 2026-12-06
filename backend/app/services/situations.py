"""Situations: cards of WHEN (the customer's situation) -> DO (what the assistant does).

Stored as ai_teach_items rows of kind "answer" (prompt = WHEN, reply = DO). This module holds the
paste parser, Tamil-safe keyword matching, semantic matching through the match_situations RPC,
and the prompt block. Customers write English, Tamil script and Tanglish (Tamil in Latin letters),
so nothing here uses \\w or \\b: both mishandle Tamil combining marks.

Which cards go into a reply: all of them while they fit in ALL_IN_CHARS, otherwise the TOP_N that
best match the customer's message (embeddings first, keywords if that finds nothing or fails)."""
import logging
import re
import unicodedata
from dataclasses import dataclass

from app.config_dynamic import get_setting
from app.db.supabase import get_supabase
from app.services import business_lines
from app.services.knowledge_service import _line_args

logger = logging.getLogger(__name__)

MAX_WHEN = 160
MAX_DO = 800
ALL_IN_CHARS = 2500
TOP_N = 3
MIN_SIMILARITY = 0.5   # provisional: Task 13 measures it on Tamil and Tanglish
KEYWORD_CUTOFF = 0.5   # provisional: Task 13

_CARD_OVERHEAD = 12    # "- WHEN: " + " -> DO: " style framing, counted per card for the all-in budget
_PROBLEM_TEXT_MAX = 300


def _squash(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


# ---------- paste parser ----------

@dataclass
class PasteResult:
    cards: list[dict]
    problems: list[dict]


_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})
# A WHEN:/DO: label: any case, optional bullet (- * •), optional **bold**, ASCII or full-width colon.
_LABEL = re.compile(r"^\s*[-*•]?\s*\**\s*(when|do)\s*\**\s*[:：]\s*\**\s*(.*)$", re.IGNORECASE)


def _split_blocks(text: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line:
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _block_cards(lines: list[str]) -> list[dict]:
    """One block's fields, as {"when": str|None, "do": str|None}. A label that is already filled
    starts a new card, so a missing blank line between two cards does not merge them."""
    cards: list[dict] = []
    current: dict | None = None
    field: str | None = None
    for line in lines:
        m = _LABEL.match(line)
        if m:
            field = m.group(1).lower()
            if current is None or current[field] is not None:
                current = {"when": None, "do": None}
                cards.append(current)
            current[field] = m.group(2).strip()
        elif current is not None and field is not None:
            current[field] = _squash(f"{current[field]} {line}")
        elif current is None:                    # text before any label (an intro line, for example)
            current = {"when": None, "do": None}
            cards.append(current)
    return cards


def parse_paste(text: str) -> PasteResult:
    """Plain text in blank-line-separated WHEN:/DO: blocks to cards; no AI. A block that cannot
    become a card is returned as a problem and nothing is saved for it."""
    cards: list[dict] = []
    problems: list[dict] = []
    clean = (text or "").replace("\r\n", "\n").replace("\r", "\n").translate(_QUOTES)
    for number, lines in enumerate(_split_blocks(clean), start=1):
        raw = "\n".join(lines)[:_PROBLEM_TEXT_MAX]
        for fields in _block_cards(lines):
            when, do = _squash(fields["when"]), _squash(fields["do"])
            errors: list[str] = []
            if fields["when"] is None and fields["do"] is None:
                errors.append("This block has no WHEN: and DO: lines.")
            elif fields["do"] is None:
                errors.append("This block has no DO: line.")
            elif fields["when"] is None:
                errors.append("This block has no WHEN: line.")
            else:
                if not when:
                    errors.append("WHEN is empty.")
                elif len(when) > MAX_WHEN:
                    errors.append(f"WHEN is {len(when)} characters; the most is {MAX_WHEN}.")
                if not do:
                    errors.append("DO is empty.")
                elif len(do) > MAX_DO:
                    errors.append(f"DO is {len(do)} characters; the most is {MAX_DO}.")
            if errors:
                problems.append({"block": number, "text": raw, "error": " ".join(errors)})
            else:
                cards.append({"when": when, "do": do})
    return PasteResult(cards=cards, problems=problems)


# ---------- keyword matching ----------

def _is_separator(ch: str) -> bool:
    # Whitespace, punctuation (P*) and symbols (S*) split words. Letters and combining marks (M*:
    # Tamil vowel signs and the pulli) stay inside a word.
    return ch.isspace() or unicodedata.category(ch)[0] in ("P", "S")


def tokens(text: str) -> list[str]:
    """Lower-cased words of at least 2 characters. Safe for Tamil script: splits only on whitespace,
    punctuation and symbols, never on combining marks."""
    out: list[str] = []
    word: list[str] = []
    for ch in (text or "").lower() + " ":
        if _is_separator(ch):
            if len(word) >= 2:
                out.append("".join(word))
            word = []
        else:
            word.append(ch)
    return out


def keyword_score(when: str, message: str) -> float:
    """The share of the WHEN's words that appear in the message (0.0 when the WHEN has none)."""
    wanted = set(tokens(when))
    if not wanted:
        return 0.0
    return len(wanted & set(tokens(message))) / len(wanted)


# ---------- embeddings ----------

async def embed_item(tenant_id: str, item_id: str, when: str) -> None:
    """Embed a card's WHEN line (as a passage) and store it. Best-effort: a failure is logged and
    the card still works, through keyword matching, until the backfill fills its embedding."""
    try:
        from app.services import embeddings

        vectors = await embeddings.embed_texts([when], input_type="document", tenant_id=tenant_id)
        if not vectors:
            return
        get_supabase().rpc("set_situation_embedding", {
            "p_tenant_id": tenant_id,
            "p_item_id": item_id,
            "p_embedding": embeddings.to_pgvector(vectors[0]),
        }).execute()
    except Exception as e:
        logger.warning("Could not embed situation %s for tenant %s: %s", item_id, tenant_id, e)


# ---------- choosing the cards for one reply ----------

def _read_cards(db, tenant_id: str, line_scope) -> list[dict]:
    scoped = bool(line_scope is not None and line_scope.active)
    res = (
        db.table("ai_teach_items")
        .select("id,prompt,reply,business_line_id" if scoped else "id,prompt,reply")
        .eq("tenant_id", tenant_id).eq("kind", "answer")
        .order("updated_at", desc=True)
        .execute()
    )
    data = getattr(res, "data", None)
    cards: list[dict] = []
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        if scoped and not business_lines.allows(line_scope, row.get("business_line_id")):
            continue
        when, do = _squash(row.get("prompt")), _squash(row.get("reply"))
        if when and do:
            cards.append({"id": row.get("id"), "when": when, "do": do})
    return cards


async def _semantic_cards(db, tenant_id: str, message: str, line_scope, by_id: dict[str, dict]) -> list[dict]:
    from app.services import embeddings

    vector = await embeddings.embed_query(message, tenant_id=tenant_id)
    res = db.rpc("match_situations", {
        "query_embedding": embeddings.to_pgvector(vector),
        "p_tenant_id": tenant_id,
        "match_count": TOP_N,
        "min_similarity": MIN_SIMILARITY,
        **_line_args(line_scope),
    }).execute()
    scoped = bool(line_scope is not None and line_scope.active)
    out: list[dict] = []
    for row in sorted(res.data or [], key=lambda r: r.get("similarity") or 0.0, reverse=True):
        similarity = row.get("similarity")
        if similarity is not None and similarity < MIN_SIMILARITY:
            continue
        if scoped and row.get("id") not in by_id:   # belt and braces: only cards this business may see
            continue
        when, do = _squash(row.get("prompt")), _squash(row.get("reply"))
        if when and do:
            out.append({"id": row.get("id"), "when": when, "do": do, "score": similarity})
        if len(out) == TOP_N:
            break
    return out


def _keyword_cards(cards: list[dict], message: str) -> list[dict]:
    scored = [(keyword_score(c["when"], message), i, c) for i, c in enumerate(cards)]
    best = sorted((t for t in scored if t[0] > 0 and t[0] >= KEYWORD_CUTOFF), key=lambda t: (-t[0], t[1]))
    return [{**c, "score": score} for score, _, c in best[:TOP_N]]


async def select_cards(db, tenant_id: str, message: str, line_scope) -> tuple[list[dict], str]:
    """The cards that go into this reply and how they were chosen: "all", "semantic" or "keyword".

    1. Read the tenant's cards (scoped to the lead's business).
    2. All of them fit in ALL_IN_CHARS: send them all (no embedding call).
    3. Otherwise, unless the tenant is in keyword mode, match by meaning (embeddings, TOP_N cards).
    4. If that found nothing or failed, score every card by shared words (this is also what reaches
       a card whose embedding is not filled yet; a card with a missing embedding next to cards that
       did match by meaning stays unreachable until the backfill runs)."""
    cards = _read_cards(db, tenant_id, line_scope)
    if not cards:
        return [], "all"
    if sum(len(c["when"]) + len(c["do"]) + _CARD_OVERHEAD for c in cards) <= ALL_IN_CHARS:
        return cards, "all"

    try:
        mode = (get_setting("kb_retrieval_mode", fallback="semantic", tenant_id=tenant_id) or "semantic").lower()
    except Exception as e:
        logger.warning("Could not read kb_retrieval_mode for tenant %s: %s", tenant_id, e)
        mode = "semantic"
    if mode != "keyword":
        try:
            found = await _semantic_cards(db, tenant_id, message, line_scope, {c["id"]: c for c in cards})
            if found:
                return found, "semantic"
        except Exception as e:
            logger.warning("Situation matching by meaning failed for tenant %s: %s", tenant_id, e)
    return _keyword_cards(cards, message), "keyword"


# ---------- prompt block ----------

def format_block(cards: list[dict], mode: str) -> str:
    if not cards:
        return ""
    heading = (
        "\n\nSITUATIONS (follow the one that fits):\n"
        if mode == "all"
        else "\n\nSITUATIONS THAT MATCH THIS MESSAGE (follow the one that fits):\n"
    )
    return heading + "\n".join(f"- WHEN: {_squash(c['when'])} → DO: {_squash(c['do'])}" for c in cards)


async def situations_block(db, tenant_id, message, line_scope) -> tuple[str, list[dict]]:
    """The prompt text and the cards shown (for the sandbox and "What Anril saw"). Never raises:
    a Situations problem must not stop a reply."""
    try:
        cards, mode = await select_cards(db, tenant_id, message, line_scope)
        return format_block(cards, mode), cards
    except Exception as e:
        logger.warning("Situations block failed for tenant %s: %s", tenant_id, e)
        return "", []
