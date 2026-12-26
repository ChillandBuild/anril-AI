"""Long-term memory search (migration 256): old chat, diary lines and closed facts the card can't hold.

Written: the night sweep and same-day refresh index the messages they just read (windows of WINDOW
messages, both sides, OVERLAP shared with the window before); the diary job indexes each new line;
closing a fact indexes it ("Lived in Chennai (until Mar 2026)"). A one-time backfill indexes old history.
Read, on every Level 2 reply (in parallel with the card and the knowledge lookup):
  embed the person's message plus their 2 before it → top CANDIDATES by vector and by trigram
  (Tanglish spellings: "romba" / "rombha") → fused with RRF → only pieces above a similarity floor →
  pieces the prompt already shows are dropped → at most MAX_HITS, at most BLOCK_CAP characters.
Example (June, Karthik): "Bruno epdi irukan nu nenaikkiringa?" finds the 12 Mar window
"my dog Bruno got sick, vet said 2 weeks rest", though Bruno never made the 60-fact card.
Scope follows the card: character scope searches this character's pieces; business scope every
character's of this business. Text is never logged.
"""
import asyncio
import logging
from datetime import date

from app.companion import request_diagnostics
from app.companion import memory_card, memory_embed, playground, store

logger = logging.getLogger(__name__)

WINDOW = 8
OVERLAP = 2
MSG_CAP = 500           # characters per message inside a stored window
CANDIDATES = 20         # per half (vector, trigram)
MAX_HITS = 5
BLOCK_CAP = 1200
HIT_CAP = 350           # characters per hit in the prompt
RRF_K = 60
# Floors (bake-off 2026-11-11, 81 search queries + 30 no-answer asks, en/ta/ta-en): a piece is kept only
# if one half is this sure. Gemini 0.70 keeps 77% of right pieces and lets 10% of no-answer asks through.
VECTOR_FLOOR = 0.70
TRIGRAM_FLOOR = 0.47
# How the trigram half joins the ranking (set by the bake-off): "hybrid" = every trigram candidate
# adds to RRF; "gated" = only trigram candidates at or above TRIGRAM_FLOOR do (exact names and numbers
# still help, weak word overlap can't push the right piece down); "vector" = trigram is ignored.
# Bake-off: vector 0.882, gated 0.876 (same hit@5 in every language), hybrid 0.833. Gated, because when
# the query embedding fails or times out it still finds exact names and numbers; "vector" would find nothing.
FUSION = "gated"
QUERY_EMBED_SECONDS = 2.0   # a slow embedding API costs the reply at most this; trigram still runs
MIN_TRIGRAM_WORDS = 2       # "ok" / "hi" would match any window holding that word
INDEX_NOW_SECONDS = 1.5     # card v2: embedding limit when a turn is indexed at once; slower = stored with no vector
HEADER = "From earlier conversations (old, dated; the card above wins if they disagree):"


def _line(m: dict) -> str:
    """One stored line. Long digit runs become [number]; a message naming a secret (OTP, password,
    Aadhaar...) is left out entirely, like the card and the diary do."""
    who = "Person" if m["role"] == "user" else "Character"
    text = memory_card._unfenced(m["content"])[:MSG_CAP]
    if memory_card.names_secret(text):
        return f"{who}: (private detail left out)"
    return f"{who}: {memory_card.redact(text)}"


def _trigram_query(message: str) -> str:
    words = [w for w in message.split() if any(ch.isalnum() for ch in w)]
    return message[:500] if len(words) >= MIN_TRIGRAM_WORDS else ""


def windows(messages: list[dict], before: list[dict]) -> list[list[dict]]:
    """Windows of WINDOW messages stepping WINDOW - OVERLAP, over `before` (the OVERLAP messages
    already indexed) + `messages`; only windows holding at least one new message."""
    seq = before[-OVERLAP:] + messages
    new_ids = {m["id"] for m in messages}
    out, step = [], WINDOW - OVERLAP
    for start in range(0, max(len(seq) - OVERLAP, 1), step):
        win = seq[start:start + WINDOW]
        if any(m["id"] in new_ids for m in win):
            out.append(win)
    return out


async def index_messages(tenant_id: str, companion_id: str, end_user_id: str, messages: list[dict],
                         zone, *, embed_timeout: float | None = None) -> int:
    """Stores the search windows for messages a memory run just read. Returns the count.
    embed_timeout: past it the windows are stored with no vector (the hourly job fills it in)."""
    if not messages:
        return 0
    cutoff = await store.read_after(tenant_id, end_user_id)  # set when an owner deleted a memory
    before = store.after_cutoff(
        await store.messages_before(tenant_id, companion_id, end_user_id, messages[0]["created_at"], OVERLAP),
        cutoff)
    from app.companion.memory_sweep import NOT_KEPT, _drop_turns
    before = await _drop_turns(tenant_id, companion_id, end_user_id, before, NOT_KEPT)   # the overlap too
    messages = store.after_cutoff(messages, cutoff, roles=("assistant",))  # the person's own words were erased
    if not messages:
        return 0
    wins = windows(messages, before)
    texts = ["\n".join(_line(m) for m in w) for w in wins]
    if embed_timeout is None:
        vectors = await memory_embed.embed(texts, "document", tenant_id)
    else:
        try:
            vectors = await asyncio.wait_for(memory_embed.embed(texts, "document", tenant_id), embed_timeout)
        except asyncio.TimeoutError:
            logger.warning("companion %s: embedding timed out, %d window(s) stored with no vector",
                           companion_id, len(texts))
            vectors = [None] * len(texts)
    rows = [{"tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id,
             "kind": "messages", "source_key": str(w[0]["id"]),
             "day": memory_card.local_day_of(w[0]["created_at"], zone).isoformat(),
             "text": t[:4000], "embedding": _vec(v)} for w, t, v in zip(wins, texts, vectors)]
    await store.upsert_chunks(rows)
    return len(rows)


async def index_recent(tenant_id: str, companion_id: str, end_user_id: str, zone, count: int = 40) -> int:
    """Card v2: the newest `count` messages are searchable right after a reply, before the save job runs.
    The embedding gets INDEX_NOW_SECONDS; past it (or on an error) the window is stored with no vector, and
    trigram search finds it anyway. Honors the owner-delete cutoff like index_messages. Never raises."""
    try:
        # The unread messages after the save watermark, not simply the newest few: the windows then start at
        # the same message the save job's own indexing starts at, so both write the same source_keys and the
        # job's upsert replaces these rows (with a vector) instead of adding overlapping copies every turn.
        mark = (await store.get_state(tenant_id, companion_id, end_user_id)).get("last_message_at")
        messages = await store.messages_after(tenant_id, companion_id, end_user_id, mark, count)
        return await index_messages(tenant_id, companion_id, end_user_id, messages, zone,
                                    embed_timeout=INDEX_NOW_SECONDS)
    except Exception as exc:
        logger.warning("companion %s: indexing the newest turn failed (%s)", companion_id, type(exc).__name__)
        return 0


async def index_diary(tenant_id: str, companion_id: str, end_user_id: str, day: str, text: str) -> None:
    [vector] = await memory_embed.embed([text], "document", tenant_id)
    await store.upsert_chunks([{"tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id,
                                "kind": "diary", "source_key": day, "day": day, "text": text,
                                "embedding": _vec(vector)}])


async def index_facts(tenant_id: str, companion_id: str, end_user_id: str, facts: list[dict],
                      today: date) -> None:
    """Facts as the card would show them: closed ("Lived in Chennai (until Mar 2026)") and active
    ("Lives in Bengaluru (since Mar 2026)"). Active ones are indexed so a fact the 2,000-character card
    had no room for is still found; a fact the card does show is never repeated (render_hits).
    One piece per fact: closing or rewording a fact replaces its piece."""
    if not facts:
        return
    texts = [memory_card._fact_line(f) for f in facts]
    vectors = await memory_embed.embed(texts, "document", tenant_id)
    rows = [{"tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id,
             "kind": "fact", "source_key": str(f["id"]),
             "day": (memory_card._norm_date(f.get("valid_to")) or memory_card._norm_date(f.get("valid_from"))
                     or today.isoformat()),
             "text": t, "embedding": _vec(v)} for f, t, v in zip(facts, texts, vectors)]
    await store.upsert_chunks(rows)


async def drop_facts(tenant_id: str, end_user_id: str, fact_ids: list[str]) -> None:
    await store.delete_chunks(tenant_id, end_user_id, kind="fact", source_keys=[str(i) for i in fact_ids])


def _vec(vector):
    from app.services.embeddings import to_pgvector
    return to_pgvector(vector) if vector else None


async def scope_companions(tenant_id: str, companion_id: str) -> list[str]:
    if await store.get_memory_scope(tenant_id) == "business":
        return [str(c["id"]) for c in await store.list_companions(tenant_id)] or [companion_id]
    return [companion_id]


def fuse(rows: list[dict]) -> list[dict]:
    """RRF over the 'vector' and 'trigram' lists (trigram as FUSION says); a piece passes if either
    counted half clears its floor.
    Best first, each with its best vector and trigram score."""
    by_id: dict[str, dict] = {}
    for source in ("vector", "trigram"):
        ranked = sorted((r for r in rows if r.get("source") == source
                         and (source == "vector" or FUSION == "hybrid"
                              or (FUSION == "gated" and float(r["score"]) >= TRIGRAM_FLOOR))),
                        key=lambda r: -float(r["score"]))
        for rank, r in enumerate(ranked, 1):
            hit = by_id.setdefault(str(r["id"]), {**{k: r[k] for k in ("id", "kind", "day", "text")},
                                                  "companion_id": r.get("companion_id"),
                                                  "rrf": 0.0, "vector": 0.0, "trigram": 0.0})
            hit["rrf"] += 1.0 / (RRF_K + rank)
            hit[source] = max(hit[source], float(r["score"]))
    ov = playground.current()
    floor = ov.memory_floor if ov is not None and ov.memory_floor is not None else VECTOR_FLOOR
    passed = [h for h in by_id.values() if h["vector"] >= floor or h["trigram"] >= TRIGRAM_FLOOR]
    if ov is not None:   # the Playground also shows what fell below the floor
        kept = {h["id"] for h in passed}
        ov.memory_candidates[:] = [{**h, "kept": h["id"] in kept}
                                   for h in sorted(by_id.values(), key=lambda h: -h["rrf"])]
    return sorted(passed, key=lambda h: -h["rrf"])


def rewritten_queries(rewrite, message: str) -> list[str]:
    """The English and the Tamil-script version of the message from the shared rewrite, when they say
    something the typed message does not. [] with no rewrite, a failed one, or an English message.
    Example: "amma surgery epdi pochu" -> ["How did my mother's surgery go?", "அம்மாவின் அறுவை சிகிச்சை எப்படி நடந்தது?"]."""
    if rewrite is None or getattr(rewrite, "failed", False):
        return []
    out: list[str] = []
    seen = {" ".join((message or "").casefold().split())}
    for text in (rewrite.english_query, rewrite.tamil_query):
        key = " ".join((text or "").casefold().split())
        if key and key not in seen:
            seen.add(key)
            out.append(text.strip())
    return out


def best_rows(rows: list[dict]) -> list[dict]:
    """One row per (piece, list) with its best score, so a piece found by two versions of the question
    is ranked once in fuse, not twice."""
    best: dict[tuple, dict] = {}
    for r in rows:
        key = (str(r["id"]), r.get("source"))
        if key not in best or float(r["score"]) > float(best[key]["score"]):
            best[key] = r
    return list(best.values())


async def search(tenant_id: str, companion_id: str, end_user_id: str, message: str, *,
                 today: date | None = None, model: str | None = None, with_recent: bool = True,
                 rewrite=None) -> list[dict]:
    """Fused hits for this message ([] on any error: a reply never waits on a broken search).
    with_recent=False searches the text alone (the Playground's Search tab and the agentic tool,
    whose query is already the question).
    rewrite (the shared kb Rewrite) adds its English and Tamil-script versions as extra searches: Priya's
    "amma surgery epdi pochu" is also searched as "How did my mother's surgery go?", which is how the
    fact line "Mother's surgery is on Friday" is worded. The message as typed is always searched too,
    with the same floors, so a rewrite can only add hits."""
    try:
        before = []
        if with_recent:
            recent = await store.recent_messages(tenant_id, companion_id, end_user_id, limit=4)
            before = [m["content"] for m in recent if m["role"] == "user"][-2:]
        query = "\n".join(before + [message])
        extra = rewritten_queries(rewrite, message)
        companions = await scope_companions(tenant_id, companion_id)
        try:
            vectors = list(await asyncio.wait_for(
                memory_embed.embed([query] + extra, "query", tenant_id, model=model, retries=False),
                QUERY_EMBED_SECONDS))
        except asyncio.TimeoutError:
            request_diagnostics.failed("memory_retrieval")
            logger.warning("companion %s: memory search embedding timed out", companion_id)
            vectors = []
        vectors += [None] * (1 + len(extra) - len(vectors))
        asks = [(vector, _trigram_query(text)) for vector, text in zip(vectors, [message] + extra)]
        asks = [(vector, words) for vector, words in asks if vector is not None or words]
        if not asks:
            return []
        found = await asyncio.gather(*(store.match_chunks(tenant_id, companions, end_user_id, vector, words,
                                                          CANDIDATES) for vector, words in asks),
                                     return_exceptions=True)
        failed = [part for part in found if isinstance(part, BaseException)]
        if failed:   # the other versions' hits are kept: a rewrite can only add
            request_diagnostics.failed("memory_retrieval")
            logger.warning("companion %s: %d of %d memory searches failed (%s)", companion_id, len(failed),
                           len(found), type(failed[0]).__name__)
        rows = best_rows([row for part in found if not isinstance(part, BaseException) for row in part])
        hits = fuse(rows)
        playground.note(f"Memories: {len(rows)} candidates, {len(hits)} passed the floor")
        playground.used_memories(len(hits))
        return hits
    except Exception as exc:
        request_diagnostics.failed("memory_retrieval")
        logger.warning("companion %s: memory search failed (%s)", companion_id, type(exc).__name__)
        return []


def _max_hits() -> int:
    ov = playground.current()
    return ov.results if ov is not None and ov.results else MAX_HITS


def _full_date(value) -> str:
    """'2026-03-01' → '1 Mar 2026' (old pieces need the year)."""
    try:
        d = date.fromisoformat(str(value)[:10])
    except ValueError:
        return ""
    return f"{memory_card._day_label(d.isoformat())} {d.year}"


def _hit_text(hit: dict) -> str:
    """A message window shows only what the person said; diary and fact pieces show as they are."""
    if hit["kind"] == "messages":
        said = [line[len("Person: "):] for line in hit["text"].splitlines() if line.startswith("Person: ")]
        text = " / ".join(said)
    else:
        text = hit["text"]
    text = " ".join(text.split())
    return text if len(text) <= HIT_CAP else text[:HIT_CAP - 1].rstrip() + "…"


def render_hits(hits: list[dict], *, shown: str = "", today: date | None = None) -> str:
    """The prompt block, or "" when nothing passed. Today's chat is left to the recap and the window;
    a diary line or fact the prompt already shows is not repeated."""
    lines: list[str] = []
    for hit in hits:
        if today and hit["kind"] == "messages" and str(hit.get("day"))[:10] == today.isoformat():
            continue
        if hit["kind"] in ("diary", "fact") and hit["text"] in shown:
            continue
        text = _hit_text(hit)
        if not text:
            continue
        line = f"- {_full_date(hit.get('day'))}: {text}"
        if len("\n".join([HEADER] + lines + [line])) > BLOCK_CAP:
            break
        lines.append(line)
        if len(lines) == _max_hits():
            break
    return "\n".join([HEADER] + lines) if lines else ""
