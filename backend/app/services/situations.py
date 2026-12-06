"""Situations: cards of WHEN (the customer's situation) -> DO (what the assistant does).

Stored as ai_teach_items rows of kind "answer" (prompt = WHEN, reply = DO). This module holds the
paste parser, Tamil-safe keyword matching, semantic matching through the match_situations RPC,
and the prompt block. Customers write English, Tamil script and Tanglish (Tamil in Latin letters),
so nothing here uses \\w or \\b: both mishandle Tamil combining marks.

Which cards go into a reply: all of them while they fit in ALL_IN_CHARS, otherwise the TOP_N that
best match the customer's message: by shared words (MATCH_MODE), or for a tenant that opted in by
meaning (embeddings first, keywords if that finds nothing or fails)."""
import logging
import re
import unicodedata
from dataclasses import dataclass

from app.config_dynamic import get_setting
from app.db.supabase import get_supabase
from app.services import ai_teach, business_lines, knowledge_versions
from app.services.knowledge_service import _line_args

logger = logging.getLogger(__name__)

MAX_WHEN = 160
MAX_DO = 800
ALL_IN_CHARS = 2500
TOP_N = 3
# Measured 2026-12-07 on evals/situations (49 messages, EN / Tamil / Tanglish, 30 cards, two businesses):
# the cut-offs with zero false hits and the most hits. Semantic at 0.55 still missed 9 of 12 Tamil and
# 11 of 13 Tanglish messages (Jina scores Tanglish 0.04-0.30 even when the right card ranks first), so
# matching by meaning is off by default (spec 6.2: keyword ships first, embeddings follow).
MIN_SIMILARITY = 0.55
KEYWORD_CUTOFF = 0.5
MATCH_MODE = "keyword"  # default; a tenant opts in with the situations_match_mode setting = "semantic"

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


# Words that frame a WHEN line ("Customer says ...", "someone asks if ...", "... என்று கேட்டால்")
# without saying anything about the situation. They are not counted, so "Customer says just tell me
# or stop asking" is scored on just / tell / me / stop / asking. Measured in Task 13 (evals/situations).
_WHEN_FRAMING = frozenset({
    "customer", "customers", "client", "user", "lead", "someone", "somebody", "anyone",
    "says", "said", "asks", "asked", "ask", "wants", "writes", "mentions",
    "if", "whether", "or", "and", "the", "an", "of", "to", "for", "about", "is", "are",
    "they", "their", "them", "it", "that", "this", "with", "in", "on", "at", "by", "from", "like",
    "nu", "kekuranga", "kekkuranga", "solranga", "sonna", "kettal", "kettaal",
    "கேட்டால்", "என்று", "என்றால்", "அல்லது", "சொன்னால்", "வாடிக்கையாளர்",
})
_PULLI = "\u0bcd"   # the Tamil virama (pulli)
_TAMIL_STEM_MIN = 4    # code points: விலை, தமிழ (தமிழ் without its pulli)


def _is_tamil(word: str) -> bool:
    return any("\u0b80" <= ch <= "\u0bff" for ch in word)


def _same_word(a: str, b: str) -> bool:
    """Equal, or (Tamil only) one is the other plus a case or verb ending: விலை / விலையை,
    தமிழ் / தமிழில். The shorter word, less a final pulli, must be at least _TAMIL_STEM_MIN code
    points and start the longer one, so பொருத்தம் / பொருள் and ஆப் / ஆப்பிள் stay apart.
    Known limits (pinned in tests): a stem that is also a different word's start still matches
    (வேலை "work" / வேலைக்காரி "servant"), and a stem that changes before its ending is missed
    (ஜாதகம் / ஜாதகத்தை: -ம் becomes -த்த)."""
    if a == b:
        return True
    if not (_is_tamil(a) and _is_tamil(b)):
        return False
    short, long_ = sorted((a, b), key=len)
    stem = short[:-1] if short.endswith(_PULLI) else short
    return len(stem) >= _TAMIL_STEM_MIN and long_.startswith(stem)


def keyword_score(when: str, message: str) -> float:
    """The share of the WHEN's words that appear in the message (0.0 when the WHEN has none).
    Framing words are left out of the WHEN unless it has nothing else; Tamil words match their
    suffixed forms (see _same_word)."""
    wanted = set(tokens(when))
    wanted = (wanted - _WHEN_FRAMING) or wanted
    if not wanted:
        return 0.0
    got = set(tokens(message))
    return sum(1 for w in wanted if w in got or any(_same_word(w, g) for g in got)) / len(wanted)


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


def _match_mode(tenant_id: str) -> str:
    """"semantic" only for a tenant whose situations_match_mode setting says so and whose knowledge
    search is not keyword-only (kb_retrieval_mode=keyword, e.g. no Jina key); otherwise MATCH_MODE."""
    try:
        mode = str(get_setting("situations_match_mode", fallback=MATCH_MODE, tenant_id=tenant_id)
                   or MATCH_MODE).strip().lower()
        if mode == "semantic" and str(get_setting("kb_retrieval_mode", fallback="semantic", tenant_id=tenant_id)
                                      or "semantic").strip().lower() == "keyword":
            return "keyword"
        return mode
    except Exception as e:
        logger.warning("Could not read the situation match mode for tenant %s: %s", tenant_id, e)
        return MATCH_MODE


def _keyword_cards(cards: list[dict], message: str) -> list[dict]:
    scored = [(keyword_score(c["when"], message), i, c) for i, c in enumerate(cards)]
    best = sorted((t for t in scored if t[0] > 0 and t[0] >= KEYWORD_CUTOFF), key=lambda t: (-t[0], t[1]))
    return [{**c, "score": score} for score, _, c in best[:TOP_N]]


async def select_cards(db, tenant_id: str, message: str, line_scope) -> tuple[list[dict], str]:
    """The cards that go into this reply and how they were chosen: "all", "semantic" or "keyword".

    1. Read the tenant's cards (scoped to the lead's business).
    2. All of them fit in ALL_IN_CHARS: send them all (no embedding call).
    3. Otherwise, for a tenant that opted in to matching by meaning (_match_mode), use embeddings
       (TOP_N cards).
    4. Everyone else, or if that found nothing or failed: score every card by shared words (this is
       also what reaches a card whose embedding is not filled yet; a card with a missing embedding
       next to cards that did match by meaning stays unreachable until the backfill runs)."""
    cards = _read_cards(db, tenant_id, line_scope)
    if not cards:
        return [], "all"
    if sum(len(c["when"]) + len(c["do"]) + _CARD_OVERHEAD for c in cards) <= ALL_IN_CHARS:
        return cards, "all"

    if _match_mode(tenant_id) == "semantic":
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


async def situations_for(db, tenant_id, message, line_scope) -> dict:
    """{"text", "cards": [{"when","do"}], "mode"} for this message: the prompt text plus what the sandbox
    and "What Anril saw" show, from ONE matching pass. Never raises: a Situations problem must not
    stop a reply (it comes back as empty text, no cards, mode "all")."""
    try:
        cards, mode = await select_cards(db, tenant_id, message, line_scope)
        return {
            "text": format_block(cards, mode),
            "cards": [{"when": c["when"], "do": c["do"]} for c in cards],
            "mode": mode,
        }
    except Exception as e:
        logger.warning("Situations block failed for tenant %s: %s", tenant_id, e)
        return {"text": "", "cards": [], "mode": "all"}


async def situations_block(db, tenant_id, message, line_scope) -> tuple[str, list[dict]]:
    """The prompt text and the cards shown. Never raises (see situations_for)."""
    out = await situations_for(db, tenant_id, message, line_scope)
    return out["text"], out["cards"]


# ---------- the cards themselves: limits, saving, history ----------
# Cards are ai_teach_items rows of kind "answer" (prompt = WHEN, reply = DO). Every route that
# writes one goes through here, so the 160/800 limits and the version history live in one place.

def check_when(when) -> str:
    """The WHEN line, squashed, or a TeachError (422) in the owner's words."""
    when = _squash(when)
    if not when:
        raise ai_teach.TeachError("Write the WHEN line first.")
    if len(when) > MAX_WHEN:
        raise ai_teach.TeachError(f"WHEN is {len(when)} characters; the most is {MAX_WHEN}.")
    return when


def clip_when(text) -> str:
    """A customer's own message as a WHEN line: squashed, and cut to MAX_WHEN at a word boundary.
    Used where the text is not typed by the owner (a "couldn't answer" question), so there is
    nothing for them to shorten; the owner's own WHEN is checked by check_when instead."""
    text = _squash(text)
    if len(text) <= MAX_WHEN:
        return text
    cut = text[:MAX_WHEN]
    if text[MAX_WHEN] != " " and " " in cut:
        cut = cut[:cut.rindex(" ")]
    return cut.rstrip()


def check_do(do) -> str:
    do = str(do or "").strip()
    if not do:
        raise ai_teach.TeachError("Write the DO line first.")
    if len(do) > MAX_DO:
        raise ai_teach.TeachError(f"DO is {len(do)} characters; the most is {MAX_DO}.")
    return do


_LINE_TAIL = re.compile(r"\nLINE: ([0-9a-fA-F-]{36})$")


def parse_version_content(content: str) -> tuple[str, str, str | None]:
    """Back from "WHEN: ...\nDO: ...[\nLINE: <id>]" to (when, do, business_line_id or None).
    Versions saved before the LINE line existed have none: they restore as before."""
    text = str(content or "")
    line_id = None
    m = _LINE_TAIL.search(text)
    if m:
        line_id, text = m.group(1), text[:m.start()]
    head, _, tail = text.partition("\nDO: ")
    return (head[len("WHEN: "):] if head.startswith("WHEN: ") else head), tail, line_id


def split_version_content(content: str) -> tuple[str, str]:
    """(when, do) of a version."""
    when, do, _ = parse_version_content(content)
    return when, do


def record_version(db, tenant_id: str, item: dict, reason: str, user_id: str | None, *, strict: bool = False) -> None:
    """Saves the card's WHEN/DO (and its business) as a history row.

    Create and edit are best-effort (strict=False): the card is already saved, and a history problem
    (the table not migrated yet, say) must never block or fail a save. A delete is strict: it is the
    only copy of the card, so if the history cannot be written the delete is refused (503)."""
    try:
        knowledge_versions.save_situation_version(
            db, tenant_id, item["id"], _squash(item.get("prompt")), str(item.get("reply") or "").strip(),
            reason, user_id, line_id=item.get("business_line_id"))
    except Exception as e:
        logger.warning("Could not save a version of situation %s for tenant %s: %s", item.get("id"), tenant_id, e)
        if strict:
            raise ai_teach.TeachError("Could not save the history for this delete. Try again.", 503) from None


def get_card_row(db, tenant_id: str, item_id: str) -> dict:
    """This business's card row, or a 404 TeachError (a word or another business's id is not a card)."""
    try:
        rows = ai_teach._rows(ai_teach._run(lambda: (
            db.table("ai_teach_items").select("*").eq("id", item_id).eq("tenant_id", tenant_id)
            .eq("kind", "answer").limit(1).execute())))
    except ai_teach.TableMissing:
        raise
    except Exception:       # a malformed id is just "not found", never a 500
        rows = []
    if not rows:
        raise ai_teach.TeachError("Not found.", 404)
    return rows[0]


def _card_view(row: dict, line_names: dict, embedded: set) -> dict:
    line_id = row.get("business_line_id")
    return {
        "id": row["id"],
        "when": _squash(row.get("prompt")),
        "do": str(row.get("reply") or "").strip(),
        "source": row.get("source"),
        "business_line_id": line_id,
        "line_name": line_names.get(line_id, "another business") if line_id else "Shared",
        "updated_at": row.get("updated_at"),
        "has_embedding": row["id"] in embedded,
    }


def card_view(db, tenant_id: str, row: dict) -> dict:
    """One saved row in the shape the API returns."""
    return _card_view(row, _line_names(db, tenant_id), _embedded_ids(db, tenant_id, [row["id"]]))


def _line_names(db, tenant_id: str) -> dict:
    try:
        rows = db.table("business_lines").select("id,name").eq("tenant_id", tenant_id).execute().data or []
    except Exception:
        return {}
    return {r["id"]: (r.get("name") or "").strip() or "another business" for r in rows if r.get("id")}


def _embedded_ids(db, tenant_id: str, ids: list | None = None) -> set:
    """Ids of cards whose WHEN has an embedding. A light query on purpose: the vector itself is
    never selected. Column missing (migration 372 not applied): nobody has one, and never a 500."""
    try:
        q = (db.table("ai_teach_items").select("id").eq("tenant_id", tenant_id).eq("kind", "answer")
             .not_.is_("when_embedding", "null"))
        if ids is not None:
            q = q.in_("id", ids)
        return {r["id"] for r in q.execute().data or []}
    except Exception as e:
        logger.warning("Could not read which situations have an embedding for tenant %s: %s", tenant_id, e)
        return set()


def list_cards(db, tenant_id: str) -> dict:
    """{"cards": newest first, "total_chars", "all_in"} for the Situations tab."""
    rows = ai_teach.list_items(db, tenant_id, "answer")
    names, embedded = _line_names(db, tenant_id), _embedded_ids(db, tenant_id)
    view = [_card_view(r, names, embedded) for r in rows]
    total = sum(len(c["when"]) + len(c["do"]) + _CARD_OVERHEAD for c in view)
    return {"cards": view, "total_chars": total, "all_in": total <= ALL_IN_CHARS}


def create_card(db, tenant_id: str, when, do, *, user_id: str | None, line: dict | None = None,
                source: str = "manual", reason: str = "edit") -> dict:
    """Saves one card (same WHEN again updates that card) and its history row. Returns the row."""
    item = ai_teach.save_item(db, tenant_id, "answer", check_when(when), check_do(do),
                              source=source, user_id=user_id, line=line)
    record_version(db, tenant_id, item, reason, user_id)
    return item


def edit_card(db, tenant_id: str, item_id: str, when, do, *, user_id: str | None, line: dict | None = None,
              reason: str = "edit") -> dict:
    """Changes the fields sent (None = not sent), checking the limits for those fields only, so an
    old card that is over the new limit can still have its other line edited."""
    old = get_card_row(db, tenant_id, item_id)
    new_when = None if when is None else check_when(when)
    new_do = None if do is None else check_do(do)
    if not _has_version(db, tenant_id, item_id):
        record_version(db, tenant_id, old, "baseline", user_id)     # the text before the first recorded edit
    # A changed WHEN must not keep matching by its old meaning: clear the stored embedding in the same
    # update, so even a failed re-embed (a background task) cannot leave the old vector in force.
    stale = {"when_embedding": None} if new_when is not None and new_when != _squash(old.get("prompt")) else None
    item = ai_teach.update_item(db, tenant_id, item_id, new_when, new_do, line=line, extra=stale)
    record_version(db, tenant_id, item, reason, user_id)
    return item


def _has_version(db, tenant_id: str, item_id: str) -> bool:
    try:
        return bool(knowledge_versions.list_situation_versions(db, tenant_id, item_id, limit=1))
    except Exception:
        return True      # no history table to write to either: do not try to write a baseline


def remove_card(db, tenant_id: str, item_id: str, *, user_id: str | None) -> dict:
    """Deletes a card. Its last WHEN/DO is kept as a "delete" version so it can be brought back."""
    old = get_card_row(db, tenant_id, item_id)
    if not _has_version(db, tenant_id, item_id):
        record_version(db, tenant_id, old, "baseline", user_id)
    record_version(db, tenant_id, old, "delete", user_id, strict=True)   # no history, no delete
    ai_teach.delete_item(db, tenant_id, item_id)
    return old


def _line_exists(db, tenant_id: str, line_id: str) -> bool:
    try:
        found = (db.table("business_lines").select("id").eq("tenant_id", tenant_id).eq("id", line_id)
                 .limit(1).execute().data or [])
    except Exception:
        return False
    return bool(found)


def restore_card(db, tenant_id: str, version_id: str, *, user_id: str | None) -> dict:
    """Puts a version's WHEN/DO back: updates the card if it still exists, recreates it if it was deleted."""
    version = knowledge_versions.get_situation_version(db, tenant_id, version_id)
    if not version:
        raise ai_teach.TeachError("Not found.", 404)
    when, do, line_id = parse_version_content(version.get("content"))
    # An archived business keeps its cards; a deleted one is gone, so the card goes back to Shared.
    # A version with no LINE row was Shared: None is passed on explicitly, because line=None means
    # "unchanged" to edit_card.
    line = {"business_line_id": line_id if line_id and _line_exists(db, tenant_id, line_id) else None}
    try:
        get_card_row(db, tenant_id, version["teach_item_id"])
    except ai_teach.TeachError as exc:
        if exc.status != 404:
            raise
        return create_card(db, tenant_id, when, do, user_id=user_id, line=line, reason="restore")
    return edit_card(db, tenant_id, version["teach_item_id"], when, do, user_id=user_id, line=line, reason="restore")
