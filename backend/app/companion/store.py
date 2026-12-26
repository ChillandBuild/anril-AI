"""Every DB call for the companion tables. The only module that touches them.

Uses the service-role client (RLS bypassed), so EVERY query filters on tenant_id itself.
Sync supabase calls run in a thread so they don't block the event loop.
"""
import asyncio
import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from app.companion import playground_ids, request_diagnostics
from app.companion.models import CompanionSettings
from app.db.supabase import get_supabase
from app.services.pagination import fetch_all_rows

logger = logging.getLogger(__name__)


class DuplicateCompanionName(Exception):
    """This tenant already has a character with that name."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_unique_violation(exc: Exception) -> bool:
    return getattr(exc, "code", None) == "23505" or "23505" in str(exc) or "duplicate key" in str(exc)


def new_companion_row(tenant_id: str, settings: CompanionSettings) -> dict:
    """The insert for a new character. fact_card is left out while off (the column's own default is false), so
    creating a character never depends on that column (DRAFT_companion_fact_card.sql) until a business uses it."""
    row = {**settings.model_dump(mode="json"), "tenant_id": tenant_id}
    if not row.get("fact_card"):
        row.pop("fact_card", None)
    return row


def _missing_fact_card_column(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    return code in ("42703", "PGRST204") and "fact_card" in str(exc)


async def create_companion(tenant_id: str, settings: CompanionSettings) -> dict:
    row = new_companion_row(tenant_id, settings)

    def _q():
        return get_supabase().table("companions").insert(row).execute().data

    try:
        rows = await asyncio.to_thread(_q)
    except Exception as exc:
        if _is_unique_violation(exc):
            raise DuplicateCompanionName(settings.name) from exc
        if "fact_card" in row and _missing_fact_card_column(exc):
            if row.get("fact_card") is True:
                raise ValueError("Customer card migration (DRAFT_companion_fact_card.sql) has not been applied yet.") from exc
            logger.warning("companions.fact_card column missing; retrying insert without fact_card")
            fallback_row = {k: v for k, v in row.items() if k != "fact_card"}
            rows = await asyncio.to_thread(
                lambda: get_supabase().table("companions").insert(fallback_row).execute().data
            )
            return rows[0]
        raise
    return rows[0]


async def get_companion(tenant_id: str, companion_id: str) -> dict | None:
    def _q():
        return (
            get_supabase().table("companions").select("*")
            .eq("tenant_id", tenant_id).eq("id", companion_id)
            .limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0] if rows else None


def card_engine_serves(companion: dict) -> bool:
    """Whether the card memory jobs may work for this character. A retired or unknown engine gets none:
    it must not be processed as 'card'. (A missing value is 'card'.)"""
    return (companion.get("memory_engine") or "card") in ("card", "mem0_oss")


async def list_companions(tenant_id: str, *, archived: bool | None = None) -> list[dict]:
    """Every character (None: memory, privacy and forget-person must still see archived ones),
    only active ones (False: the Characters list and pickers) or only archived ones (True: the
    Archived tab, newest archive first)."""
    def _q():
        q = get_supabase().table("companions").select("*").eq("tenant_id", tenant_id)
        if archived is True:
            return q.not_.is_("archived_at", "null").order("archived_at", desc=True).execute().data
        if archived is False:
            q = q.is_("archived_at", "null")
        return q.order("created_at").execute().data
    return await asyncio.to_thread(_q) or []


async def archive_companion(tenant_id: str, companion_id: str) -> dict | None:
    """Hide it and stop it answering at once (status paused). Archiving twice keeps the first date.
    Returns the row, or None if it isn't this tenant's."""
    current = await get_companion(tenant_id, companion_id)
    if not current or current.get("archived_at"):
        return current
    return await update_companion(tenant_id, companion_id, {"archived_at": _now(), "status": "paused"})


async def restore_companion(tenant_id: str, companion_id: str) -> dict | None:
    """Back to the list as Draft, so it never goes Live again without the owner choosing to."""
    current = await get_companion(tenant_id, companion_id)
    if not current or not current.get("archived_at"):
        return current
    return await update_companion(tenant_id, companion_id, {"archived_at": None, "status": "draft"})


async def delete_companion(tenant_id: str, companion_id: str) -> bool:
    """Delete permanently. Its conversations, messages, memory and KB logs go with it (ON DELETE
    CASCADE on every companion_* child table). Collections and books belong to the business and stay."""
    from app.companion.memory_v3 import mem0_host, pilot
    from app.companion import memory_lab
    if memory_lab.erasure_enabled():
        await asyncio.to_thread(memory_lab.erase, tenant_id, agent=companion_id)
    await pilot.forget_agent(tenant_id, companion_id)
    await asyncio.to_thread(mem0_host.forget, tenant_id, companion_id)

    def _q():
        return (
            get_supabase().table("companions").delete()
            .eq("tenant_id", tenant_id).eq("id", companion_id).execute().data
        )
    return bool(await asyncio.to_thread(_q))


async def update_companion(tenant_id: str, companion_id: str, changes: dict) -> dict | None:
    """Apply a partial update. Returns the updated row, or None if it isn't this tenant's."""
    if not changes:
        return await get_companion(tenant_id, companion_id)
    payload = {**changes, "updated_at": _now()}
    payload.pop("tenant_id", None)
    payload.pop("id", None)

    def _q():
        return (
            get_supabase().table("companions").update(payload)
            .eq("tenant_id", tenant_id).eq("id", companion_id).execute().data
        )

    try:
        rows = await asyncio.to_thread(_q)
    except Exception as exc:
        if _is_unique_violation(exc):
            raise DuplicateCompanionName(changes.get("name", "")) from exc
        if "fact_card" in payload and _missing_fact_card_column(exc):
            if payload.get("fact_card") is True:
                raise ValueError("Customer card migration (DRAFT_companion_fact_card.sql) has not been applied yet.") from exc
            logger.warning("companions.fact_card column missing; retrying update without fact_card")
            fallback_payload = {k: v for k, v in payload.items() if k != "fact_card"}
            if set(fallback_payload.keys()) <= {"updated_at"}:
                return await get_companion(tenant_id, companion_id)
            rows = await asyncio.to_thread(
                lambda: get_supabase().table("companions").update(fallback_payload)
                .eq("tenant_id", tenant_id).eq("id", companion_id).execute().data
            )
            return rows[0] if rows else None
        raise
    return rows[0] if rows else None


async def tag_belongs_to_tenant(tenant_id: str, tag_id: str) -> bool:
    """A character's books tag must be one of this tenant's broadcast_tags."""
    def _q():
        return (
            get_supabase().table("broadcast_tags").select("id")
            .eq("tenant_id", tenant_id).eq("id", tag_id).limit(1).execute().data
        )
    return bool(await asyncio.to_thread(_q))


CONVERSATION_GAP = timedelta(hours=24)
MAX_CONTENT = 8000


def _parse_ts(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def find_or_create_end_user(tenant_id: str, external_user_id: str, display_name: str | None = None,
                                  timezone_name: str | None = None, profile_name: str | None = None) -> dict:
    """One row per person per business. first_seen_at / forgotten_at are never sent, so they survive.
    timezone_name (an IANA zone the API already validated) is saved when the app sends one.
    external_user_id is keys.person_key: "u42", or "u42~p7" for one of u42's profiles (its own row).
    profile_name (e.g. "Karthik", whose chart "u42~p7" is) is saved when the app sends one (migration 290)."""
    payload = {"tenant_id": tenant_id, "external_user_id": external_user_id, "last_seen_at": _now()}
    name = (display_name or "").strip()[:100]
    if name:
        payload["display_name"] = name
    profile = " ".join((profile_name or "").split())[:100]
    if profile:
        payload["profile_name"] = profile
    if timezone_name:
        payload["timezone"] = timezone_name

    def _q():
        return (
            get_supabase().table("companion_end_users")
            .upsert(payload, on_conflict="tenant_id,external_user_id").execute().data
        )
    return (await asyncio.to_thread(_q))[0]


async def set_crisis_until(tenant_id: str, end_user_id: str, until: str) -> None:
    """Lock this person's companion_end_users row until `until` (ISO timestamp) after distress words.
    Example: set_crisis_until('t1', 'u1', '2026-12-07T12:00:00+00:00') updates crisis_until for that row."""
    def _q():
        (
            get_supabase().table("companion_end_users").update({"crisis_until": until})
            .eq("tenant_id", tenant_id).eq("id", end_user_id).execute()
        )
    await asyncio.to_thread(_q)


async def set_chat_facts(tenant_id: str, end_user_id: str, facts: dict) -> None:
    """Save this person's merged life-fact record on companion_end_users.chat_facts.
    Example: set_chat_facts('t1', 'u1', {'marital_status': {'value': 'married', ...}})."""
    def _q():
        (
            get_supabase().table("companion_end_users").update({"chat_facts": facts})
            .eq("tenant_id", tenant_id).eq("id", end_user_id).execute()
        )
    await asyncio.to_thread(_q)


async def open_conversation(tenant_id: str, companion_id: str, end_user_id: str, default_mood: str) -> dict:
    """The live conversation for this (character, person), or a new one after 24 h of silence.
    A new one starts in the previous conversation's mood."""
    def _latest():
        return (
            get_supabase().table("companion_conversations").select("*")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .order("last_message_at", desc=True).limit(1).execute().data
        )
    rows = await asyncio.to_thread(_latest)
    previous = rows[0] if rows else None
    if previous and datetime.now(timezone.utc) - _parse_ts(previous["last_message_at"]) < CONVERSATION_GAP:
        return previous

    now = _now()
    row = {
        "tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id,
        "mood": previous["mood"] if previous else default_mood,
        "started_at": now, "last_message_at": now, "message_count": 0,
    }

    def _insert():
        return get_supabase().table("companion_conversations").insert(row).execute().data
    return (await asyncio.to_thread(_insert))[0]


async def save_message(tenant_id: str, conversation: dict, role: str, content: str,
                       *, mood: str | None = None, tool_calls: list[dict] | None = None,
                       basis: str | None = None, sources: list[dict] | None = None,
                       code_note: str | None = None, chips: list[str] | None = None,
                       reply_tag: str | None = None) -> dict:
    """basis / sources: where an assistant reply came from ("book", [{"document": "Book 7", ...}]).
    chips / reply_tag: a reply_format reply's 2 chips and tag (migration 386, recorded live as 385_companion_message_chips; the Home AI card's FU1, FU2).
    code_note: short reason why code wrote or changed an assistant reply (left out when None).
    Left out of the row when empty, so a character with no collection writes the same row as before."""
    row = {
        "tenant_id": tenant_id, "companion_id": conversation["companion_id"],
        "conversation_id": conversation["id"], "end_user_id": conversation["end_user_id"],
        "role": role, "content": content[:MAX_CONTENT], "mood": mood, "tool_calls": tool_calls,
    }
    if basis:
        row["basis"] = basis
        row["sources"] = sources or []
    if code_note:
        row["code_note"] = code_note[:300]
    if chips:
        row["chips"] = list(chips)
    if reply_tag:
        row["reply_tag"] = reply_tag
    count = conversation["message_count"] + 1  # read-modify-write: fine for v1, not atomic
    now = _now()

    def _q():
        db = get_supabase()
        saved = db.table("companion_messages").insert(row).execute().data[0]
        (
            db.table("companion_conversations").update({"message_count": count, "last_message_at": now})
            .eq("tenant_id", tenant_id).eq("id", conversation["id"]).execute()
        )
        return saved

    saved = await asyncio.to_thread(_q)
    conversation["message_count"], conversation["last_message_at"] = count, now
    return saved


async def set_conversation_mood(tenant_id: str, conversation_id: str, mood: str) -> None:
    def _q():
        (
            get_supabase().table("companion_conversations").update({"mood": mood})
            .eq("tenant_id", tenant_id).eq("id", conversation_id).execute()
        )
    await asyncio.to_thread(_q)


async def recent_messages(tenant_id: str, companion_id: str, end_user_id: str, limit: int = 10, *,
                          after: str | None = None) -> list[dict]:
    """Last `limit` messages of this character with this person, across conversations, oldest first.
    `after` (companion_end_users.chat_read_after): nothing sent at or before it is returned, so the
    character never re-reads the chat from before an owner deleted a memory."""
    def _q():
        q = (get_supabase().table("companion_messages").select("id, role, content, mood, created_at, code_note")
             .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id))
        if after:
            q = q.gt("created_at", after)
        return q.order("created_at", desc=True).limit(limit).execute().data
    rows = await asyncio.to_thread(_q) or []
    return list(reversed(rows))


async def asked_questions(tenant_id: str, companion_id: str, end_user_id: str, *, since: str, limit: int,
                          after: str | None = None) -> list[str]:
    """What this person asked this character after `since` (their own messages, secrets already hidden), the
    newest `limit`, oldest first: the questions a follow-up chip must not repeat (chip_repeats.py).
    Example: ["kalyanam eppo", "Velai kidaikuma?"]. `after`: as in recent_messages."""
    def _q():
        q = (get_supabase().table("companion_messages").select("content, created_at")
             .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
             .eq("role", "user").gt("created_at", since))
        if after:
            q = q.gt("created_at", after)
        return q.order("created_at", desc=True).limit(limit).execute().data
    rows = await asyncio.to_thread(_q) or []
    return [r["content"] for r in reversed(rows) if r.get("content")]


CHAT_SHOWN = 50   # Playground: how many saved messages come back on screen when the page opens


async def chat_history(tenant_id: str, companion_id: str, end_user_id: str, *, after: str | None = None,
                       limit: int = CHAT_SHOWN) -> list[dict]:
    """The Playground's saved chat with this character, oldest first, so the screen shows what the
    character itself reads. Example: [{"role": "user", "content": "Hii", ...}, {"role": "assistant", ...}].
    `after`: as in recent_messages (chat from before a deleted memory is not shown)."""
    def _q():
        q = (get_supabase().table("companion_messages")
             .select("role, content, mood, basis, sources, created_at")
             .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id))
        if after:
            q = q.gt("created_at", after)
        return q.order("created_at", desc=True).limit(limit).execute().data
    rows = await asyncio.to_thread(_q) or []
    return list(reversed(rows))


async def drop_last_turn(tenant_id: str, companion_id: str, end_user_id: str, question: str) -> bool:
    """Playground "Try again": deletes the newest question + answer of this person with this character,
    so the new answer replaces the old one instead of piling up in the history. Only when the newest two
    are exactly `question` (as saved) then its answer; otherwise nothing is deleted (False). Example: the
    reply to "Rasi?" failed, so it was never saved: Try again must not delete the "Hii" turn before it."""
    def _q():
        db = get_supabase()
        rows = (db.table("companion_messages").select("id, role, content")
                .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
                .order("created_at", desc=True).limit(2).execute().data) or []
        if [r["role"] for r in rows] != ["assistant", "user"] or rows[1]["content"] != question:
            return False
        for r in rows:
            db.table("companion_messages").delete().eq("tenant_id", tenant_id).eq("id", r["id"]).execute()
        return True
    return await asyncio.to_thread(_q)


# --- an owner deleted a memory: the person's own words leave the saved chat (migration 263) ------

ERASE_SCAN = 5000                   # newest messages / search pieces of the person that are checked
_PAGE = 1000                        # PostgREST returns at most 1000 rows per call
_LEFTOVER = re.compile(r"^[\W_]+|[\W_]+$")
_PLACEHOLDER = re.compile(r"\[(number|email)\]")


def _norm_map(text: str) -> tuple[str, list[int]]:
    """`text` as a receipt is compared (memory_card._norm_quote: case-folded, everything that is not a
    letter, a mark or a digit becomes one space), plus where each of its characters sits in `text`.
    "Amma-ku  sugar!" → ("amma ku sugar", [0, 1, 2, 3, 4, 5, 6, 7, 9, 10, 11, 12, 13])."""
    out: list[str] = []
    at: list[int] = []
    for i, ch in enumerate(text):
        category = unicodedata.category(ch)
        if category == "Cf":            # invisible joiners are dropped, not spaces
            continue
        if category[0] in "LMN":
            for folded in ch.casefold():
                out.append(folded)
                at.append(i)
        elif out and out[-1] != " ":
            out.append(" ")
            at.append(i)
    if out and out[-1] == " ":
        out.pop()
        at.pop()
    return "".join(out), at


def _quote_pattern(quote: str) -> "re.Pattern | None":
    """A whole-word pattern for `quote` over _norm_map text. The saved quote may hold "[number]" or
    "[email]" where the person typed digits or an address (memory_card.redact): those match the real thing.
    None for a quote with fewer than 3 characters of words."""
    quote = unicodedata.normalize("NFC", quote or "")
    parts: list[str] = []
    words = 0
    pieces = _PLACEHOLDER.split(quote)          # text, kind, text, kind, ..., text
    for i, piece in enumerate(pieces):
        if i % 2:
            last = not any(_norm_map(p)[0] for p in pieces[i + 1::2])
            parts.append(r"\d(?:[\d ]*\d)?" if piece == "number"
                         else r"\S+(?: \S+){0,3}" if last else r"\S+(?: \S+){0,5}?")
        else:
            norm = _norm_map(piece)[0]
            if norm:
                parts.append(re.escape(norm))
                words += len(norm)
    if words < 3:
        return None
    return re.compile(r"(?<!\S)" + " ".join(parts) + r"(?!\S)")


def quote_spans(text: str, quote: str) -> list[tuple[int, int]]:
    """Where `quote` sits in `text` as whole words, compared the way a receipt is (so "Amma-ku sugar"
    is found by the quote "amma ku sugar"). (start, end) pairs in `text`, which must be NFC."""
    pattern = _quote_pattern(quote)
    if pattern is None:
        return []
    norm, at = _norm_map(text)
    return [(at[m.start()], at[m.end() - 1] + 1) for m in pattern.finditer(norm) if m.end() > m.start()]


def cut_words(content: str, quote: str) -> str:
    """`content` without `quote`, tidied: "Amma-ku sugar problem. Naalaiku interview irukku" minus
    "amma ku sugar problem" → "Naalaiku interview irukku". "" when nothing is left; `content` itself
    when the quote is not in it."""
    text = unicodedata.normalize("NFC", content or "")
    spans = quote_spans(text, quote)
    if not spans:
        return content
    kept, last = [], 0
    for start, end in spans:
        kept.append(text[last:start])
        last = end
    kept.append(text[last:])
    cut = re.sub(r"\s{2,}", " ", " ".join(kept)).strip()
    cut = re.sub(r"^[\s.,;:!?\-]+", "", cut)
    return cut if re.sub(_LEFTOVER, "", cut) else ""


def _scan(build) -> list[dict]:
    """Up to ERASE_SCAN rows of `build()` (a fresh ordered query each call), read 1000 at a time."""
    rows: list[dict] = []
    while len(rows) < ERASE_SCAN:
        page = build().range(len(rows), len(rows) + _PAGE - 1).execute().data or []
        rows += page
        if len(page) < _PAGE:
            break
    return rows


async def erase_words(tenant_id: str, end_user_id: str, quote: str, *,
                      companion_id: str | None = None, message_ids: list[str] | None = None) -> dict:
    """Remove words from cited messages for one character or all saved messages for legacy deletes.
    Associated search pieces and messages with no text left are deleted. The words are matched
    the way the receipt was (case, punctuation and spacing do not matter).
    {"messages": n, "pieces": n, "capped": bool}; capped = the person has more saved chat than was
    checked. No marker is left: the person must not learn a delete exists."""
    if (companion_id is None) != (message_ids is None):
        raise ValueError("Scoped redaction requires a character and source message ids")
    if _quote_pattern(quote) is None or message_ids == []:
        return {"messages": 0, "pieces": 0, "capped": False}

    def _q():
        db = get_supabase()

        def scoped(q):
            q = q.eq("tenant_id", tenant_id).eq("end_user_id", end_user_id)
            return q.eq("companion_id", companion_id) if companion_id is not None else q

        def messages():
            q = scoped(db.table("companion_messages").select("id, content, created_at")).eq("role", "user")
            if message_ids is not None:
                q = q.in_("id", message_ids)
            return q.order("created_at", desc=True)

        rows = _scan(messages)
        starts = set()
        if message_ids is not None:
            # A search window stores the ID of its first message, not every contributing ID.
            from app.companion.memory_search import WINDOW
            for row in rows:
                starts.add(str(row["id"]))
                earlier = (scoped(db.table("companion_messages").select("id"))
                           .lt("created_at", row["created_at"]).order("created_at", desc=True)
                           .limit(WINDOW - 1).execute().data or [])
                starts.update(str(m["id"]) for m in earlier)
        changed = 0
        for row in rows:                      # read everything first: a delete would shift the pages
            content = row.get("content") or ""
            left = cut_words(content, quote)
            if left == content:
                continue
            q = db.table("companion_messages")
            q = q.update({"content": left}) if left else q.delete()
            scoped(q).eq("role", "user").eq("id", row["id"]).execute()
            changed += 1
        pieces = _scan(lambda: scoped(db.table("companion_memory_chunks").select("id, text, source_key"))
                       .eq("kind", "messages").order("created_at", desc=True))
        hit = [r["id"] for r in pieces
               if (message_ids is None or r.get("source_key") in starts)
               and quote_spans(unicodedata.normalize("NFC", r.get("text") or ""), quote)]
        for start in range(0, len(hit), 100):
            scoped(db.table("companion_memory_chunks").delete()).in_("id", hit[start:start + 100]).execute()
        return {"messages": changed, "pieces": len(hit),
                "capped": len(rows) >= ERASE_SCAN or len(pieces) >= ERASE_SCAN}
    return await asyncio.to_thread(_q)


async def set_read_after(tenant_id: str, end_user_id: str) -> str:
    """From now on no character reads this person's chat from before this moment (reply window,
    note-writer, search index, diary). The moment is the person's newest saved message, so it is on the
    database's clock like every message time (the app server's clock can be seconds off). Returns it."""
    def _q():
        db = get_supabase()
        newest = (db.table("companion_messages").select("created_at")
                  .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id)
                  .order("created_at", desc=True).limit(1).execute().data)
        edge = newest[0]["created_at"] if newest else _now()
        (db.table("companion_end_users").update({"chat_read_after": edge})
         .eq("tenant_id", tenant_id).eq("id", end_user_id).execute())
        return edge
    return await asyncio.to_thread(_q)


async def read_after(tenant_id: str, end_user_id: str) -> str | None:
    """companion_end_users.chat_read_after, or None (no memory was ever deleted for this person)."""
    def _q():
        return (get_supabase().table("companion_end_users").select("chat_read_after")
                .eq("tenant_id", tenant_id).eq("id", end_user_id).limit(1).execute().data)
    rows = await asyncio.to_thread(_q)
    return rows[0].get("chat_read_after") if rows else None


def after_cutoff(messages: list[dict], cutoff: str | None, *, roles: tuple[str, ...] = ("user", "assistant")
                 ) -> list[dict]:
    """`messages` without those of `roles` sent at or before `cutoff` (None = keep all)."""
    if not cutoff:
        return messages
    edge = _parse_ts(cutoff)
    return [m for m in messages if m["role"] not in roles or _parse_ts(m["created_at"]) > edge]


# --- pending turns (a reply paused while the client's app runs a tool) -------------------------

PENDING_TTL = timedelta(minutes=2)


def _sweep_expired(db) -> None:
    """Deletes every tenant's expired pending turns. Deliberately not tenant-filtered: it only
    removes rows past expires_at, so no paused prompt outlives its 2 minutes. No cron needed."""
    db.table("companion_pending_turns").delete().lt("expires_at", _now()).execute()


async def create_pending_turn(tenant_id: str, companion_id: str, conversation_id: str,
                              state: dict, tools: list[dict], round_no: int) -> str:
    """Saves the paused turn and returns its id (the turn_id given to the app).
    state holds the prompt so far plus what's needed to finish the reply later."""
    row = {
        "tenant_id": tenant_id, "companion_id": companion_id, "conversation_id": conversation_id,
        "messages": state, "tools": tools, "round": round_no,
        "expires_at": (datetime.now(timezone.utc) + PENDING_TTL).isoformat(),
    }

    def _q():
        db = get_supabase()
        _sweep_expired(db)
        return db.table("companion_pending_turns").insert(row).execute().data[0]["id"]
    return await asyncio.to_thread(_q)


async def take_pending_turn(tenant_id: str, turn_id: str) -> dict | None:
    """Consumes a live turn: deleted as it's read, so one turn_id can be continued only once.
    Unknown, expired or another tenant's turn → None."""
    def _q():
        db = get_supabase()
        _sweep_expired(db)
        return (
            db.table("companion_pending_turns").delete()
            .eq("tenant_id", tenant_id).eq("id", turn_id).gt("expires_at", _now()).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0] if rows else None


async def get_conversation(tenant_id: str, conversation_id: str) -> dict | None:
    def _q():
        return (
            get_supabase().table("companion_conversations").select("*")
            .eq("tenant_id", tenant_id).eq("id", conversation_id).limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0] if rows else None


# --- forget (business-wide: every character's chats with this person) ---------------------------

async def find_end_user(tenant_id: str, external_user_id: str) -> dict | None:
    def _q():
        return (
            get_supabase().table("companion_end_users").select("*")
            .eq("tenant_id", tenant_id).eq("external_user_id", external_user_id).limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0] if rows else None


PERSON_ROWS_PAGE = 500


async def find_person_rows(tenant_id: str, external_user_id: str) -> list[dict]:
    """The person row for this id plus, for a plain user id, every one of its profile rows
    ("u42" -> "u42", "u42~p7", "u42~p9"). "Forget me" uses it so no family chart is left behind.
    LIKE treats "_" in a user id as "any character", so the rows are re-checked here exactly."""
    from app.companion.keys import PROFILE_SEP
    def _q():
        db = get_supabase()
        exact = (db.table("companion_end_users").select("*")
                 .eq("tenant_id", tenant_id).eq("external_user_id", external_user_id).execute().data or [])
        if PROFILE_SEP in external_user_id:   # already one profile's row: just that one
            return exact
        profiles, start = [], 0
        while True:   # paged: PostgREST caps one answer (1,000 rows), and forget must not leave any behind
            page = (db.table("companion_end_users").select("*")
                    .eq("tenant_id", tenant_id).like("external_user_id", external_user_id + PROFILE_SEP + "%")
                    .order("id").range(start, start + PERSON_ROWS_PAGE - 1).execute().data or [])
            profiles += page
            if len(page) < PERSON_ROWS_PAGE:
                break
            start += PERSON_ROWS_PAGE
        return exact + [r for r in profiles if r["external_user_id"].startswith(external_user_id + PROFILE_SEP)]
    return await asyncio.to_thread(_q)


async def list_test_people(tenant_id: str, prefix: str) -> list[dict]:
    """One dashboard login's Playground test customers (external id starts with prefix, e.g.
    "owner-test:<login id>:"), oldest first. Deleted ones (forgotten_at set) are left out."""
    def _q():
        return (
            get_supabase().table("companion_end_users").select("id, external_user_id, display_name, profile_name")
            .eq("tenant_id", tenant_id).like("external_user_id", prefix + "%").is_("forgotten_at", "null")
            .order("first_seen_at").execute().data or [])
    # A test setup's own person is not one of the owner's Playground chips (nor counted in the 10).
    return [r for r in await asyncio.to_thread(_q) if not playground_ids.is_test_person(r["external_user_id"])]


async def list_setup_people(tenant_id: str, prefix: str) -> list[dict]:
    """The test people of Playground test setups whose external id starts with `prefix`, oldest first."""
    def _q():
        return (get_supabase().table("companion_end_users").select("*")
                .eq("tenant_id", tenant_id).like("external_user_id", prefix + "%").is_("forgotten_at", "null")
                .order("first_seen_at").execute().data or [])
    return [r for r in await asyncio.to_thread(_q) if playground_ids.is_test_person(r["external_user_id"])]


async def count_replies(tenant_id: str, companion_id: str, end_user_id: str) -> int:
    """How many messages of this person this character has answered (saved replies)."""
    def _q():
        return (get_supabase().table("companion_messages").select("id", count="exact")
                .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
                .eq("role", "assistant").limit(1).execute())
    res = await asyncio.to_thread(_q)
    return int(res.count or 0)


async def clear_test_chat(tenant_id: str, end_user_id: str) -> None:
    """A test setup's "New chat": that test person's conversations go, their memories stay. Refuses anyone
    who is not a test setup's person."""
    def _q():
        db = get_supabase()
        row = (db.table("companion_end_users").select("external_user_id").eq("tenant_id", tenant_id)
               .eq("id", end_user_id).limit(1).execute().data or [])
        if not row or not playground_ids.is_test_person(row[0]["external_user_id"]):
            raise ValueError("not a test setup's person")
        ids = [c["id"] for c in (db.table("companion_conversations").select("id").eq("tenant_id", tenant_id)
                                 .eq("end_user_id", end_user_id).execute().data or [])]
        if ids:
            (db.table("companion_pending_turns").delete().eq("tenant_id", tenant_id)
             .in_("conversation_id", ids).execute())
        db.table("companion_messages").delete().eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute()
        db.table("companion_conversations").delete().eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute()
    await asyncio.to_thread(_q)


async def set_test_app_data(tenant_id: str, end_user_id: str, app_data: str | None,
                            profile_name: str | None = None) -> None:
    """A Playground test person's sample app data (None clears it) and whose profile it is (e.g. "Karthik";
    None clears it). The DB check (migration 277) refuses app data for anyone who is not an "owner-test:" person."""
    profile = " ".join((profile_name or "").split())[:100] or None

    def _q():
        (get_supabase().table("companion_end_users").update({"test_app_data": app_data, "profile_name": profile})
         .eq("tenant_id", tenant_id).eq("id", end_user_id).execute())
    await asyncio.to_thread(_q)


async def revive_end_user(tenant_id: str, end_user_id: str, display_name: str | None,
                          profile_name: str | None = None) -> None:
    """A Playground "Start over": after forget_end_user, the same test customer is usable again
    (forgotten_at cleared, names put back), with no chats and no memories."""
    def _q():
        (get_supabase().table("companion_end_users")
         .update({"forgotten_at": None, "display_name": display_name, "profile_name": profile_name})
         .eq("tenant_id", tenant_id).eq("id", end_user_id).execute())
    await asyncio.to_thread(_q)


async def forget_end_user(tenant_id: str, end_user_id: str) -> None:
    """Hard-deletes the person's pending turns, messages and conversations with every character
    of this tenant, then blanks their name and stamps forgotten_at. The person row stays, so a
    later message starts fresh (empty history, default mood) under the same external id."""
    from app.companion.memory_v3 import mem0_host, pilot
    await pilot.forget_user(tenant_id, end_user_id)
    await asyncio.to_thread(mem0_host.forget, tenant_id, person=end_user_id)

    def _q():
        db = get_supabase()
        conv_ids = [c["id"] for c in (
            db.table("companion_conversations").select("id")
            .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute().data or [])]
        from app.companion import memory_lab
        if memory_lab.erasure_enabled():
            all_ids = []
            offset = 0
            while True:
                page = (db.table("companion_conversations").select("id")
                        .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id)
                        .order("id").range(offset, offset + 999).execute().data or [])
                all_ids.extend(row["id"] for row in page)
                if len(page) < 1000:
                    break
                offset += len(page)
            memory_lab.erase(tenant_id, conversations=all_ids)
        if conv_ids:
            (db.table("companion_pending_turns").delete()
             .eq("tenant_id", tenant_id).in_("conversation_id", conv_ids).execute())
        db.table("companion_messages").delete().eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute()
        try:   # the chips they were shown (migration 354, maybe not applied yet): must not stop the forget
            db.table("companion_chips").delete().eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute()
        except Exception as exc:
            logger.warning("companion forget: chips not deleted (%s)", type(exc).__name__)
        try:   # their saved verdicts (migration 366, maybe not applied yet): must not stop the forget
            db.table("companion_verdicts").delete().eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute()
        except Exception as exc:
            logger.warning("companion forget: verdicts not deleted (%s)", type(exc).__name__)
        (db.table("companion_conversations").delete()
         .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute())
        # chat_facts: the sticky note is learnt from the chat deleted above. crisis_until stays: a safety lock
        # runs out on its own and must not be lifted by a forget-me.
        (db.table("companion_end_users").update({"display_name": None, "profile_name": None, "chat_facts": {},
                                                 "forgotten_at": _now()})
         .eq("tenant_id", tenant_id).eq("id", end_user_id).execute())
    await asyncio.to_thread(_q)


TEST_PERSON_PATTERN = "owner-test:%"   # the dashboard Playground's person, not a customer


async def overview_counts(tenant_id: str) -> dict:
    """The Overview tiles. Example: 1 live character of 2, 2 people, 3 messages from people this
    week, 1 active key last used an hour ago. Forgotten people and Playground test chats are left
    out."""
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()

    def _q():
        db = get_supabase()
        chars = (db.table("companions").select("status").eq("tenant_id", tenant_id)
                 .is_("archived_at", "null").execute().data or [])
        testers = [r["id"] for r in (
            db.table("companion_end_users").select("id")
            .eq("tenant_id", tenant_id).like("external_user_id", TEST_PERSON_PATTERN).execute().data or [])]
        people = (
            db.table("companion_end_users").select("id", count="exact")
            .eq("tenant_id", tenant_id).is_("forgotten_at", "null")
            .not_.like("external_user_id", TEST_PERSON_PATTERN).limit(1).execute())
        msgs = (db.table("companion_messages").select("id", count="exact")
                .eq("tenant_id", tenant_id).eq("role", "user").gte("created_at", since))
        if testers:
            msgs = msgs.not_.in_("end_user_id", testers)
        msgs = msgs.limit(1).execute()
        keys = (
            db.table("companion_api_keys").select("last_used_at")
            .eq("tenant_id", tenant_id).eq("status", "active").execute().data or [])
        used = [k["last_used_at"] for k in keys if k.get("last_used_at")]
        return {
            "characters": len(chars),
            "live_characters": sum(1 for c in chars if c.get("status") == "live"),
            "people": people.count or 0,
            "messages_this_week": msgs.count or 0,
            "active_keys": len(keys),
            "key_last_used_at": max(used) if used else None,
        }
    return await asyncio.to_thread(_q)


PEOPLE_SCAN_LIMIT = 5000   # conversations read per character for the Memories list


async def list_people(tenant_id: str, companion_id: str, q: str = "", limit: int = 25,
                      offset: int = 0) -> tuple[list[dict], int]:
    """The people one character talked to, newest first, for the Memories page. Example: Karthik
    (48213), 4 active facts learned by this character, 46 messages over two conversations.
    Forgotten people are left out. q matches the external id or display name (case-insensitive).
    Returns (page, total)."""
    def _q():
        db = get_supabase()
        convs = (
            db.table("companion_conversations").select("end_user_id, message_count, last_message_at")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id)
            .order("last_message_at", desc=True).limit(PEOPLE_SCAN_LIMIT).execute().data or [])
        stats: dict[str, dict] = {}
        for c in convs:
            s = stats.setdefault(c["end_user_id"], {"message_count": 0, "last_seen_at": c["last_message_at"]})
            s["message_count"] += int(c.get("message_count") or 0)
            if c["last_message_at"] > s["last_seen_at"]:
                s["last_seen_at"] = c["last_message_at"]
        if not stats:
            return [], 0
        ids, users = list(stats), []
        for i in range(0, len(ids), 200):   # keeps each in.(...) filter well under URL limits
            users += (
                db.table("companion_end_users").select("id, external_user_id, display_name, profile_name, forgotten_at")
                .eq("tenant_id", tenant_id).in_("id", ids[i:i + 200]).execute().data or [])
        needle = q.strip().lower()
        people = [
            {"end_user_id": u["id"], "external_user_id": u["external_user_id"],
             "display_name": u.get("display_name"), "profile_name": u.get("profile_name"),
             "is_test": u["external_user_id"].startswith("owner-test:"),   # a Playground test customer
             **stats[u["id"]]}
            for u in users
            if not u.get("forgotten_at") and not playground_ids.is_test_person(u["external_user_id"]) and (
                not needle or needle in u["external_user_id"].lower()
                or needle in (u.get("display_name") or "").lower()
                or needle in (u.get("profile_name") or "").lower())
        ]
        people.sort(key=lambda p: p["last_seen_at"], reverse=True)
        page = people[offset:offset + limit]
        if page:
            facts = (
                db.table("companion_memory_facts").select("end_user_id")
                .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("status", "active")
                .in_("end_user_id", [p["end_user_id"] for p in page]).execute().data or [])
            counts: dict[str, int] = {}
            for f in facts:
                counts[f["end_user_id"]] = counts.get(f["end_user_id"], 0) + 1
            for p in page:
                p["fact_count"] = counts.get(p["end_user_id"], 0)
        return page, len(people)
    return await asyncio.to_thread(_q)


# --- public API request log (migration 252) -----------------------------------------------------

REQUEST_KINDS = ("chat", "chat_continue", "widget_session", "widget_chat", "widget_continue")
REQUEST_LOG_PAGE = 100       # newest rows shown in the Requests table
REQUEST_LOG_SCAN = 20000     # rows read for the daily counts (a busy month for one business)


def _missing_request_diagnostics(exc: Exception) -> bool:
    return getattr(exc, "code", None) in ("42703", "PGRST204") and "diagnostics" in str(exc)


async def log_request(row: dict) -> None:
    """One public API call: who, which character, how it went. Never message text."""
    def _q():
        table = get_supabase().table("companion_request_log")
        try:
            table.insert(row).execute()
        except Exception as exc:
            if "diagnostics" not in row or not _missing_request_diagnostics(exc):
                raise
            table.insert({k: v for k, v in row.items() if k != "diagnostics"}).execute()
    await asyncio.to_thread(_q)


async def last_answer_chips(tenant_id: str, companion_id: str, end_user_id: str) -> dict | None:
    """This person's newest real answer (reply_tag "counted") with this character: {"id", "chips"}, or None.
    A greeting, a hand-off or a question back is never it (AstroTamil 8 Dec: the Home AI card's FU1, FU2)."""
    def _q():
        rows = (get_supabase().table("companion_messages").select("id, chips")
                .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
                .eq("role", "assistant").eq("reply_tag", "counted")
                .order("created_at", desc=True).limit(1).execute().data)
        return rows[0] if rows else None
    return await asyncio.to_thread(_q)


async def save_reply_trace(row: dict) -> None:
    """One saved live reply: what went into it (trace.py). Numbers and fixed words only, never text."""
    def _q():
        get_supabase().table("companion_reply_trace").insert(row).execute()
    await asyncio.to_thread(_q)


async def save_app_data_log(row: dict) -> None:
    """The app data (birth details removed) one live reply was given (app_data_log.py, migration 351)."""
    def _q():
        get_supabase().table("companion_app_data_log").insert(row).execute()
    await asyncio.to_thread(_q)


async def prune_app_data_log(cutoff_iso: str) -> None:
    """Deletes the app data log rows created before cutoff_iso (all businesses: a 7-day keep rule)."""
    def _q():
        get_supabase().table("companion_app_data_log").delete().lt("created_at", cutoff_iso).execute()
    await asyncio.to_thread(_q)


async def shown_chips(tenant_id: str, companion_id: str, end_user_id: str, limit: int) -> list[str]:
    """The texts of this person's last `limit` shown chips from this character, newest first, each once
    (chip_pair.py, migration 354)."""
    def _q():
        return (get_supabase().table("companion_chips").select("text")
                .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
                .eq("source", "shown").order("created_at", desc=True).limit(limit).execute().data)
    rows = await asyncio.to_thread(_q) or []
    return list(dict.fromkeys(r["text"] for r in rows if r.get("text")))


async def seed_chips(tenant_id: str, companion_id: str, language: str) -> list[tuple[str, str]]:
    """The character's starter chips in one language, each with who it fits (chip_pair.py, migration 388):
    [("கல்யாணம் எப்போ?", "unmarried"), ("பணம் சேருமா?", "all")]."""
    def _q(columns: str):
        return (get_supabase().table("companion_chips").select(columns)
                .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("language", language)
                .eq("source", "seed").limit(200).execute().data)
    try:
        rows = await asyncio.to_thread(_q, "text, audience") or []
    except Exception as exc:   # before migration 388: every starter counts as "all", code reads the words
        logger.warning("seed chips: no audience column yet (%s)", type(exc).__name__)
        rows = await asyncio.to_thread(_q, "text") or []
    out: dict[str, str] = {}
    for r in rows:
        if r.get("text"):
            out.setdefault(r["text"], r.get("audience") or "all")
    return list(out.items())


async def save_chips(rows: list[dict]) -> None:
    def _q():
        get_supabase().table("companion_chips").insert(rows).execute()
    await asyncio.to_thread(_q)


async def earlier_verdict(tenant_id: str, companion_id: str, end_user_id: str, topic: str, kind: str,
                          period: str, after: str | None = None) -> dict | None:
    """The lines this character already gave this person for this topic, kind and dasa-bhukti (verdicts.py,
    migration 366): {"line": "இப்போ தெளிவான அறிகுறி இல்ல; next: சனி தசை - புதன் புத்தி, டிசம்பர் 2029",
    "remedy": "சனிக்கிழமை சனி பகவான் வழிபாடு" or None}; None = first time.
    `after` (companion_end_users.chat_read_after): a verdict saved at or before an owner delete is not returned."""
    def _q():
        q = (get_supabase().table("companion_verdicts").select("line,remedy")
             .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
             .eq("topic", topic).eq("kind", kind).eq("period", period))
        if after:
            q = q.gt("created_at", after)
        return q.limit(1).execute().data
    rows = await asyncio.to_thread(_q) or []
    return rows[0] if rows and rows[0].get("line") else None


async def person_verdicts(tenant_id: str, companion_id: str, end_user_id: str,
                          after: str | None = None) -> list[dict]:
    """Newest 5 saved verdicts ({topic, line}) for this person with this character, respecting chat_read_after.
    Fails soft ([]) if the companion_verdicts table does not exist yet or errors.
    Example: [{'topic': 'marriage', 'line': '...'}]."""
    def _q():
        q = (get_supabase().table("companion_verdicts").select("topic, line")
             .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id))
        if after:
            q = q.gt("created_at", after)
        return q.order("created_at", desc=True).limit(5).execute().data
    try:
        rows = await asyncio.to_thread(_q) or []
    except Exception:
        return []
    return [{"topic": r.get("topic"), "line": r.get("line")} for r in rows if r.get("topic") and r.get("line")]


async def withdraw_verdicts(tenant_id: str, companion_id: str, end_user_id: str, topics: list[str]) -> int:
    """Delete saved verdicts matching any topic in `topics` (exact or substring like 'job+marriage').
    Why: when a person corrects a life fact, earlier predictions built on the losing assumption must go.
    Example: withdraw_verdicts('t1', 'c1', 'u1', ['marriage']) -> 2."""
    if not topics:
        return 0

    def _q():
        db = get_supabase()
        deleted = 0
        for topic in topics:
            rows = (
                db.table("companion_verdicts").delete()
                .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
                .ilike("topic", f"%{topic}%").execute().data
            )
            deleted += len(rows or [])
        return deleted

    try:
        return await asyncio.to_thread(_q)
    except Exception:
        return 0


async def save_verdict(row: dict) -> None:
    """Keeps the FIRST line per person, topic, kind and period: a second save of the same key changes nothing."""
    def _q():
        (get_supabase().table("companion_verdicts")
         .upsert(row, on_conflict="companion_id,end_user_id,topic,kind,period", ignore_duplicates=True).execute())
    await asyncio.to_thread(_q)


async def set_verdict_remedy(companion_id: str, end_user_id: str, topic: str, kind: str, period: str,
                             remedy: str) -> None:
    """Fills the remedy of a saved verdict that has none (verdicts.remember); one that has a remedy is not changed."""
    def _q():
        (get_supabase().table("companion_verdicts").update({"remedy": remedy})
         .eq("companion_id", companion_id).eq("end_user_id", end_user_id).eq("topic", topic).eq("kind", kind)
         .eq("period", period).is_("remedy", "null").execute())
    await asyncio.to_thread(_q)


async def prune_shown_chips(cutoff_iso: str) -> None:
    """Deletes the shown chips created before cutoff_iso (all businesses). Starter sets stay."""
    def _q():
        (get_supabase().table("companion_chips").delete().eq("source", "shown")
         .lt("created_at", cutoff_iso).execute())
    await asyncio.to_thread(_q)


FEEDBACK_RATINGS = {"up": 1, "down": -1}
QUALITY_DOWN_PAGE = 50       # newest thumbs-down replies listed with their trace


async def find_reply_for_feedback(tenant_id: str, message_id: str, end_user_id: str) -> dict | None:
    """The reply a person may rate: an assistant message of this business, in THIS person's own chat.
    Anything else (a user message, another person's reply, another business's id) is None."""
    def _q():
        return (get_supabase().table("companion_messages").select("id, companion_id, end_user_id, role")
                .eq("tenant_id", tenant_id).eq("id", message_id).eq("end_user_id", end_user_id)
                .eq("role", "assistant").limit(1).execute().data)
    rows = await asyncio.to_thread(_q)
    return rows[0] if rows else None


async def set_reply_feedback(tenant_id: str, message: dict, rating: str) -> None:
    """Karthik taps thumbs-down on a reply -> one row (message, -1). Tapping again changes that row;
    "none" removes it. One row per reply, never any text."""
    def _q():
        db = get_supabase()
        if rating == "none":
            (db.table("companion_reply_feedback").delete()
             .eq("tenant_id", tenant_id).eq("message_id", message["id"]).execute())
            return
        db.table("companion_reply_feedback").upsert({
            "tenant_id": tenant_id, "companion_id": message["companion_id"], "message_id": message["id"],
            "end_user_id": message["end_user_id"], "rating": FEEDBACK_RATINGS[rating], "updated_at": _now(),
        }, on_conflict="message_id").execute()
    await asyncio.to_thread(_q)


async def reply_quality(tenant_id: str, companion_id: str, days: int = 7) -> dict:
    """One character's quality numbers for the last `days` days. No message text anywhere.
    Example -> {"days": 7, "replies": 240, "up": 31, "down": 9, "down_share": 0.225,
                "down_replies": [{"message_id": "...", "rated_at": "...", "basis": "own", "llm_ms": 1900,
                                  "total_ms": 2400, "model": "...", "detail": {"hits": 0, "passages": 3}}]}
    replies = live replies traced; down_share = down / (up + down), None when nobody rated.
    down_replies: the newest 50 thumbs-down, each with what went into that reply (None when not traced)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    def _q():
        db = get_supabase()
        traced = (db.table("companion_reply_trace").select("id", count="exact")
                  .eq("tenant_id", tenant_id).eq("companion_id", companion_id).gte("created_at", since)
                  .limit(1).execute())
        rated = (db.table("companion_reply_feedback").select("message_id, rating, updated_at")
                 .eq("tenant_id", tenant_id).eq("companion_id", companion_id).gte("updated_at", since)
                 .order("updated_at", desc=True).limit(REQUEST_LOG_SCAN).execute().data or [])
        down_ids = [r["message_id"] for r in rated if r["rating"] < 0][:QUALITY_DOWN_PAGE]
        traces = []
        if down_ids:
            traces = (db.table("companion_reply_trace")
                      .select("message_id, basis, model, llm_ms, total_ms, detail")
                      .eq("tenant_id", tenant_id).in_("message_id", down_ids).execute().data or [])
        return traced.count or 0, rated, traces
    replies, rated, traces = await asyncio.to_thread(_q)

    by_message = {t["message_id"]: t for t in traces}
    up = sum(r["rating"] > 0 for r in rated)
    down_rows = [r for r in rated if r["rating"] < 0]
    blank = {"basis": None, "model": None, "llm_ms": None, "total_ms": None, "detail": None}
    return {
        "days": days, "replies": replies, "up": up, "down": len(down_rows),
        "down_share": round(len(down_rows) / (up + len(down_rows)), 3) if rated else None,
        "down_replies": [{"message_id": r["message_id"], "rated_at": r["updated_at"],
                          **{k: by_message.get(r["message_id"], blank).get(k) for k in blank}}
                         for r in down_rows[:QUALITY_DOWN_PAGE]],
    }


AGENT_REPLY_METRIC = "agent_reply"   # tenant_usage_counters metric (migration 342)


async def count_agent_reply(tenant_id: str) -> None:
    """+1 agent reply on the business's monthly counter (Agents -> Usage). Never raises."""
    from app.services import entitlements
    await asyncio.to_thread(entitlements.add_usage, get_supabase(), tenant_id, AGENT_REPLY_METRIC)


REPLY_LOG_KINDS = ("chat", "chat_continue", "widget_chat", "widget_continue")


async def replies_by_day(tenant_id: str, since: str) -> dict:
    """Agents -> Usage chart: answered calls (status 200) per UTC day and character since `since`
    ("2026-11-05"). From the request log, so a tool pause shows as its own row there.
    -> {"daily": [{"date": "2026-11-23", "count": 2, "by_companion": {"<id>": 2}}], "capped": False}"""
    def _q():
        return (get_supabase().table("companion_request_log").select("companion_id, created_at")
                .eq("tenant_id", tenant_id).eq("status", 200).in_("kind", list(REPLY_LOG_KINDS))
                .gte("created_at", since).order("created_at", desc=True).limit(REQUEST_LOG_SCAN)
                .execute().data or [])
    rows = await asyncio.to_thread(_q)
    daily: dict[str, dict] = {}
    for r in rows:
        day = daily.setdefault(str(r["created_at"])[:10], {"count": 0, "by_companion": {}})
        day["count"] += 1
        cid = r.get("companion_id") or "unknown"
        day["by_companion"][cid] = day["by_companion"].get(cid, 0) + 1
    return {"daily": [{"date": d, **daily[d]} for d in sorted(daily)], "capped": len(rows) >= REQUEST_LOG_SCAN}


def _missing_feedback_table(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    text = str(exc)
    return (code in ("42P01", "PGRST205") or "Could not find the table" in text) and "companion_request_feedback" in text


def _percentile(sorted_vals: list[int], pct: float) -> int | None:
    if not sorted_vals:
        return None
    idx = min(len(sorted_vals) - 1, max(0, int(round((len(sorted_vals) - 1) * pct))))
    return sorted_vals[idx]


def _summarize_diagnostics(stats: list[dict]) -> dict:
    """Aggregate stage latencies, failure breakdowns, and reported token counts over full window."""
    stage_samples: dict[str, list[int]] = {}
    failure_codes: dict[str, int] = {}
    failed_stages: dict[str, int] = {}
    by_companion: dict[str, dict] = {}
    measured_count = 0
    calls_total = 0
    calls_with_usage = 0
    input_tokens = 0
    output_tokens = 0
    embedding_tokens = 0
    has_input = has_output = has_embed = False
    for r in stats:
        cid = str(r.get("companion_id") or "unknown")
        g = by_companion.setdefault(cid, {"requests": 0, "errors": 0, "measured": 0, "times": []})
        g["requests"] += 1
        status_code = int(r.get("status") or 0)
        is_err = status_code >= 400
        ms_val = int(r.get("ms") or 0)
        g["times"].append(ms_val)
        diag = request_diagnostics.sanitize(r.get("diagnostics"))
        if diag is not None:
            measured_count += 1
            g["measured"] += 1
            if diag.get("outcome") == "error":
                is_err = True
            code = diag.get("failure_code")
            if code:
                failure_codes[code] = failure_codes.get(code, 0) + 1
            for st in diag.get("failed_stages") or ():
                failed_stages[st] = failed_stages.get(st, 0) + 1
            for st, st_ms in (diag.get("stages_ms") or {}).items():
                stage_samples.setdefault(st, []).append(int(st_ms))
            usage = diag.get("usage")
            if usage:
                calls_total += int(usage.get("calls") or 0)
                calls_with_usage += int(usage.get("calls_with_usage") or 0)
                if "input_tokens" in usage:
                    input_tokens += int(usage["input_tokens"])
                    has_input = True
                if "output_tokens" in usage:
                    output_tokens += int(usage["output_tokens"])
                    has_output = True
                if "embedding_tokens" in usage:
                    embedding_tokens += int(usage["embedding_tokens"])
                    has_embed = True
        if is_err:
            g["errors"] += 1
    stage_latency = {}
    for st, vals in stage_samples.items():
        s = sorted(vals)
        stage_latency[st] = {
            "count": len(s),
            "mean_ms": round(sum(s) / len(s)),
            "median_ms": _percentile(s, 0.5),
            "p95_ms": _percentile(s, 0.95),
        }
    agents_out = {}
    for cid, g in by_companion.items():
        t = sorted(g["times"])
        agents_out[cid] = {
            "requests": g["requests"],
            "errors": g["errors"],
            "success_rate": round((g["requests"] - g["errors"]) / g["requests"], 4) if g["requests"] else None,
            "measured": g["measured"],
            "median_ms": _percentile(t, 0.5),
            "p95_ms": _percentile(t, 0.95),
        }
    return {
        "measured_requests": measured_count,
        "stage_latency": stage_latency,
        "failure_codes": failure_codes,
        "failed_stages": failed_stages,
        "by_companion": agents_out,
        "tokens": {
            "calls": calls_total,
            "calls_with_usage": calls_with_usage,
            "input_tokens": input_tokens if has_input else None,
            "output_tokens": output_tokens if has_output else None,
            "embedding_tokens": embedding_tokens if has_embed else None,
        },
    }


async def request_log(
    tenant_id: str,
    *,
    kind: str | None = None,
    status: str | None = None,
    days: int = 7,
    offset: int = 0,
    limit: int = REQUEST_LOG_PAGE,
    companion_id: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> dict:
    """The Requests and Analytics pages. status "ok" = below 400, "error" = 400 and up."""
    safe_limit = max(1, min(REQUEST_LOG_PAGE, int(limit)))
    safe_offset = max(0, int(offset))
    since = (
        f"{from_date}T00:00:00+00:00"
        if from_date
        else (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    )
    until = f"{to_date}T23:59:59.999999+00:00" if to_date else None

    def _base(columns: str):
        q = (get_supabase().table("companion_request_log").select(columns)
             .eq("tenant_id", tenant_id).gte("created_at", since))
        if until:
            q = q.lte("created_at", until)
        if companion_id:
            q = q.eq("companion_id", companion_id)
        if kind:
            q = q.eq("kind", kind)
        if status == "ok":
            q = q.lt("status", 400)
        elif status == "error":
            q = q.gte("status", 400)
        return q

    def _q():
        columns = "id, companion_id, kind, external_user_id, status, ms, created_at"
        has_diagnostics = True
        try:
            q = _base(f"{columns}, diagnostics").order("created_at", desc=True)
            rows = (q.range(safe_offset, safe_offset + safe_limit - 1).execute().data or []) if safe_offset else (
                q.limit(safe_limit).execute().data or [])
        except Exception as exc:
            if not _missing_request_diagnostics(exc):
                raise
            has_diagnostics = False
            q = _base(columns).order("created_at", desc=True)
            rows = (q.range(safe_offset, safe_offset + safe_limit - 1).execute().data or []) if safe_offset else (
                q.limit(safe_limit).execute().data or [])
        for row in rows:
            row["diagnostics"] = request_diagnostics.sanitize(row.get("diagnostics"))
        if has_diagnostics:
            stats = (_base("companion_id, status, ms, created_at, diagnostics").order("created_at", desc=True)
                     .limit(REQUEST_LOG_SCAN).execute().data or [])
        else:
            stats = (_base("companion_id, status, ms, created_at").order("created_at", desc=True)
                     .limit(REQUEST_LOG_SCAN).execute().data or [])
        return rows, stats
    rows, stats = await asyncio.to_thread(_q)

    daily: dict[str, dict] = {}
    for r in stats:
        day = daily.setdefault(str(r["created_at"])[:10], {"ok": 0, "error": 0})
        day["error" if int(r["status"]) >= 400 else "ok"] += 1
    times = sorted(int(r["ms"]) for r in stats)
    return {
        "requests": rows,
        "daily": [{"date": d, **daily[d]} for d in sorted(daily)],
        "total": len(stats),
        "errors": sum(1 for r in stats if int(r["status"]) >= 400),
        "median_ms": times[len(times) // 2] if times else None,
        "p95_ms": _percentile(times, 0.95),
        "offset": safe_offset,
        "limit": safe_limit,
        "has_more": safe_offset + len(rows) < len(stats),
        "capped": len(stats) >= REQUEST_LOG_SCAN,
        "diagnostics_summary": _summarize_diagnostics(stats),
    }


async def get_request_by_id(tenant_id: str, request_id: int) -> dict | None:
    """Single Connected API request row (tenant-scoped, sanitized, zero private text)."""
    def _q():
        columns = "id, companion_id, kind, external_user_id, status, ms, created_at"
        try:
            rows = (
                get_supabase().table("companion_request_log").select(f"{columns}, diagnostics")
                .eq("tenant_id", tenant_id).eq("id", request_id).limit(1).execute().data or []
            )
        except Exception as exc:
            if not _missing_request_diagnostics(exc):
                raise
            rows = (
                get_supabase().table("companion_request_log").select(columns)
                .eq("tenant_id", tenant_id).eq("id", request_id).limit(1).execute().data or []
            )
        if not rows:
            return None
        row = rows[0]
        row["diagnostics"] = request_diagnostics.sanitize(row.get("diagnostics"))
        return row
    return await asyncio.to_thread(_q)


async def get_request_feedback(tenant_id: str, request_ids: list[int]) -> dict:
    """Fetch persisted trace feedback for a list of request IDs. Returns storage_pending=True if unmigrated."""
    if not request_ids:
        return {"feedback": {}, "storage_pending": False}

    def _q():
        try:
            rows = (
                get_supabase().table("companion_request_feedback")
                .select("request_id, category, updated_at")
                .eq("tenant_id", tenant_id)
                .in_("request_id", request_ids[:200])
                .execute().data or []
            )
            return {
                "feedback": {
                    str(r["request_id"]): {"category": r["category"], "updated_at": r.get("updated_at")}
                    for r in rows
                },
                "storage_pending": False,
            }
        except Exception as exc:
            if _missing_feedback_table(exc):
                return {"feedback": {}, "storage_pending": True}
            raise
    return await asyncio.to_thread(_q)


async def save_request_feedback(tenant_id: str, request_id: int, category: str, actor_user_id: str | None) -> dict:
    """Upsert persisted trace feedback. Returns persisted=False, storage_pending=True if unmigrated."""
    row = {
        "tenant_id": tenant_id,
        "request_id": request_id,
        "category": category,
        "actor_user_id": actor_user_id,
        "updated_at": _now(),
    }

    def _q():
        try:
            data = (
                get_supabase().table("companion_request_feedback")
                .upsert(row, on_conflict="tenant_id,request_id")
                .execute().data or []
            )
            saved = data[0] if data else row
            return {"persisted": True, "storage_pending": False, "category": saved["category"],
                    "updated_at": saved.get("updated_at")}
        except Exception as exc:
            if _missing_feedback_table(exc):
                return {"persisted": False, "storage_pending": True, "category": category, "updated_at": None}
            raise
    return await asyncio.to_thread(_q)


FACT_SEARCH_SCAN = 2000   # newest facts read per character for the Playground memory search
_WORD = re.compile(r"\w+", re.UNICODE)


def search_words(q: str) -> list[str]:
    """Lowercase words to match, at most 8, single letters dropped. "Karthik's job?" → ["karthik", "job"]."""
    words: list[str] = []
    for w in _WORD.findall(q.lower()):
        if len(w) > 1 and w not in words:
            words.append(w)
    return words[:8]


async def search_facts(tenant_id: str, companion_id: str, q: str, limit: int = 10,
                       end_user_id: str | None = None) -> list[dict]:
    """Facts this character learned whose text contains any word of q, most words matched first,
    then newest. Plain word match, no meaning: q "Zoho job" finds "new job at Zoho" but not
    "works at Infosys". Only this character's own facts; forgotten people are left out."""
    words = search_words(q)
    if not words:
        return []

    def _q():
        db = get_supabase()
        query = (db.table("companion_memory_facts").select("end_user_id, section, text, status, created_at")
                 .eq("tenant_id", tenant_id).eq("companion_id", companion_id))
        if end_user_id:
            query = query.eq("end_user_id", end_user_id)
        facts = query.order("created_at", desc=True).limit(FACT_SEARCH_SCAN).execute().data or []
        scored = []
        for f in facts:
            text = (f.get("text") or "").lower()
            score = sum(1 for w in words if w in text)
            if score:
                scored.append((score, f))
        scored.sort(key=lambda sf: sf[0], reverse=True)   # stable: newest first within a score
        hits = [f for _, f in scored[: limit * 2]]   # spare rows in case some people were forgotten
        ids, users = list({f["end_user_id"] for f in hits}), {}
        for i in range(0, len(ids), 200):
            for u in (db.table("companion_end_users").select("id, external_user_id, display_name, forgotten_at")
                      .eq("tenant_id", tenant_id).in_("id", ids[i:i + 200]).execute().data or []):
                users[u["id"]] = u
        out = []
        for f in hits:
            u = users.get(f["end_user_id"])
            if not u or u.get("forgotten_at"):
                continue
            out.append({"text": f["text"], "section": f["section"], "status": f["status"],
                        "learned_at": f.get("created_at"), "external_user_id": u["external_user_id"],
                        "display_name": u.get("display_name")})
        return out[:limit]
    return await asyncio.to_thread(_q)


# --- Level 2 memory: facts, watermarks, tenant settings (migration 249) -------------------------

FACT_SECTIONS = ("profile", "people", "life", "preferences", "threads")
MAX_FACTS_PER_PAIR = 500   # a safety ceiling, not a working limit: nothing is evicted (see _has_room)
CLOSED_FACT_WINDOW = timedelta(days=90)


async def get_memory_scope(tenant_id: str) -> str:
    """'character' (default: each character keeps its own facts) or 'business' (shared)."""
    def _q():
        return (
            get_supabase().table("companion_tenant_settings").select("memory_scope")
            .eq("tenant_id", tenant_id).limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0]["memory_scope"] if rows else "character"


async def set_memory_scope(tenant_id: str, scope: str) -> str:
    if scope not in ("character", "business"):
        raise ValueError("memory_scope must be 'character' or 'business'")

    def _q():
        (
            get_supabase().table("companion_tenant_settings")
            .upsert({"tenant_id": tenant_id, "memory_scope": scope, "updated_at": _now()},
                    on_conflict="tenant_id").execute()
        )
    await asyncio.to_thread(_q)
    return scope


async def list_facts(tenant_id: str, end_user_id: str, companion_id: str | None = None,
                     *, include_closed: bool = True) -> list[dict]:
    """This person's active facts, plus facts closed in the last 90 days. companion_id=None reads
    every character's facts (business scope). Oldest first."""
    since = (datetime.now(timezone.utc) - CLOSED_FACT_WINDOW).isoformat()

    def _base():
        q = (get_supabase().table("companion_memory_facts").select("*")
             .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id))
        return q.eq("companion_id", companion_id) if companion_id is not None else q

    def _q():
        active = _base().eq("status", "active").order("created_at").execute().data or []
        closed = (_base().eq("status", "closed").gte("updated_at", since).order("created_at").execute().data
                  or []) if include_closed else []
        return active + closed
    return await asyncio.to_thread(_q)


async def get_fact(tenant_id: str, fact_id: str) -> dict | None:
    def _q():
        return (
            get_supabase().table("companion_memory_facts").select("*")
            .eq("tenant_id", tenant_id).eq("id", fact_id).limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0] if rows else None


def _has_room(db, tenant_id: str, companion_id: str, end_user_id: str) -> bool:
    """False once a (character, person) pair holds MAX_FACTS_PER_PAIR facts. Nothing is ever thrown
    away to make room (Prem, 2026-11-11): the card shows the newest that fit, search finds the rest,
    and a pair at the ceiling stops taking new facts until the owner deletes some (an alert is raised).
    Counted: active facts and facts closed in the last 90 days (what list_facts shows the owner). An
    old closed fact ("Lived in Madurai", closed last year) does not use up room."""
    def _count(status: str, room: int) -> int:
        q = (db.table("companion_memory_facts").select("id")
             .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
             .eq("status", status))
        if status == "closed":
            q = q.gte("updated_at", (datetime.now(timezone.utc) - CLOSED_FACT_WINDOW).isoformat())
        return len(q.limit(room).execute().data or [])
    active = _count("active", MAX_FACTS_PER_PAIR)
    return active < MAX_FACTS_PER_PAIR and active + _count("closed", MAX_FACTS_PER_PAIR - active) < MAX_FACTS_PER_PAIR


async def add_fact(tenant_id: str, companion_id: str, end_user_id: str, section: str, text: str,
                   valid_from: str | None = None, valid_to: str | None = None, *,
                   quote: str | None = None, source_message_id: str | None = None) -> dict | None:
    """Adds one active fact. None when the pair is at the ceiling (MAX_FACTS_PER_PAIR rows).
    quote / source_message_id (migration 261): the person's words the fact came from and the message
    they were found in. The memory sweep always sends them; hand-added facts have none."""
    if section not in FACT_SECTIONS:
        raise ValueError(f"unknown section {section!r}")
    now = _now()
    row = {
        "tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id,
        "section": section, "text": text.strip()[:300], "valid_from": valid_from, "valid_to": valid_to,
        "status": "active", "created_at": now, "updated_at": now,
    }
    if quote:
        row["quote"], row["source_message_id"] = quote.strip()[:300], source_message_id

    def _q():
        db = get_supabase()
        if not _has_room(db, tenant_id, companion_id, end_user_id):
            return None
        return db.table("companion_memory_facts").insert(row).execute().data[0]
    return await asyncio.to_thread(_q)


async def _update_fact(tenant_id: str, fact_id: str, payload: dict) -> bool:
    payload = {**payload, "updated_at": _now()}

    def _q():
        return (
            get_supabase().table("companion_memory_facts").update(payload)
            .eq("tenant_id", tenant_id).eq("id", fact_id).execute().data
        )
    return bool(await asyncio.to_thread(_q))


async def close_fact(tenant_id: str, fact_id: str, valid_to: str | None = None) -> bool:
    """Marks a fact as no longer true. It stays visible to the character for 90 days."""
    return await _update_fact(tenant_id, fact_id, {"status": "closed", "valid_to": valid_to})


async def update_fact_text(tenant_id: str, fact_id: str, text: str, *, quote: str | None = None,
                           source_message_id: str | None = None) -> bool:
    """New wording for a fact. With a quote, the fact's receipt is replaced too."""
    payload = {"text": text.strip()[:300]}
    if quote:
        payload["quote"], payload["source_message_id"] = quote.strip()[:300], source_message_id
    return await _update_fact(tenant_id, fact_id, payload)


async def delete_fact(tenant_id: str, fact_id: str) -> bool:
    def _q():
        q = (get_supabase().table("companion_memory_facts").delete()
             .eq("tenant_id", tenant_id).eq("id", fact_id))
        return q.execute().data
    return bool(await asyncio.to_thread(_q))


async def set_slot_fact(tenant_id: str, companion_id: str, end_user_id: str, slot: str, section: str,
                        text: str, valid_from: str | None, closed_on: str, *, quote: str | None = None,
                        source_message_id: str | None = None) -> tuple[dict | None, list[dict]]:
    """The one live fact of a slot (migration 262): closes this pair's active fact in `slot` on
    `closed_on` and adds the new one, in one transaction. Returns (new fact, the facts it closed);
    (None, []) when the pair is full. "Lives in Chennai" → closed, "Lives in Bengaluru" → active."""
    params = {"p_tenant": tenant_id, "p_companion": companion_id, "p_end_user": end_user_id, "p_slot": slot,
              "p_section": section, "p_text": text.strip()[:300], "p_valid_from": valid_from,
              "p_closed_on": closed_on, "p_quote": quote.strip()[:300] if quote else None,
              "p_source": source_message_id if quote else None}

    def _q():
        db = get_supabase()
        if not _has_room(db, tenant_id, companion_id, end_user_id):
            return None, []
        out = db.rpc("companion_set_slot_fact", params).execute().data or {}
        return out.get("fact"), out.get("closed") or []
    return await asyncio.to_thread(_q)


async def mark_threads_asked(tenant_id: str, fact_ids: list[str]) -> None:
    """The character was shown these threads as due: it asks once, then waits to hear."""
    if not fact_ids:
        return

    def _q():
        (get_supabase().table("companion_memory_facts").update({"asked_at": _now()})
         .eq("tenant_id", tenant_id).in_("id", fact_ids).eq("section", "threads").eq("status", "active")
         .is_("asked_at", "null").execute())
    await asyncio.to_thread(_q)


async def expire_threads(tenant_id: str, companion_id: str, end_user_id: str, *, dated_before: str,
                         undated_before: str) -> int:
    """Open threads nobody closed: a date before `dated_before` (a day), or no date and created before
    `undated_before` (a timestamp). They become closed + expired_at, and leave the card. Returns the count."""
    now = _now()
    payload = {"status": "closed", "expired_at": now, "updated_at": now}

    def _base():
        return (get_supabase().table("companion_memory_facts").update(payload)
                .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
                .eq("section", "threads").eq("status", "active"))

    def _q():
        dated = _base().lt("valid_from", dated_before).execute().data or []
        undated = _base().is_("valid_from", "null").lt("created_at", undated_before).execute().data or []
        return len(dated) + len(undated)
    return await asyncio.to_thread(_q)


async def get_watermark(tenant_id: str, companion_id: str, end_user_id: str) -> str | None:
    """created_at of the newest message already turned into memory, or None (never swept)."""
    def _q():
        return (
            get_supabase().table("companion_memory_state").select("last_message_at")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0].get("last_message_at") if rows else None


async def set_watermark(tenant_id: str, companion_id: str, end_user_id: str, last_message_at: str) -> None:
    """Moves the watermark and clears the failed-night count."""
    row = {"tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id,
           "last_message_at": last_message_at, "failures": 0, "updated_at": _now()}

    def _q():
        (get_supabase().table("companion_memory_state")
         .upsert(row, on_conflict="companion_id,end_user_id").execute())
    await asyncio.to_thread(_q)


async def record_failure(tenant_id: str, companion_id: str, end_user_id: str, failures: int) -> None:
    """Counts a failed night for this pair; the watermark stays where it is."""
    row = {"tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id,
           "failures": failures, "updated_at": _now()}

    def _q():
        (get_supabase().table("companion_memory_state")
         .upsert(row, on_conflict="companion_id,end_user_id").execute())
    await asyncio.to_thread(_q)


async def reset_watermarks(tenant_id: str, companion_id: str) -> None:
    """After an engine switch: the new engine relearns from each person's recent messages."""
    def _q():
        (get_supabase().table("companion_memory_state").delete()
         .eq("tenant_id", tenant_id).eq("companion_id", companion_id).execute())
    await asyncio.to_thread(_q)


async def forget_memory(tenant_id: str, end_user_id: str) -> None:
    """'Forget me' for the card engine: every fact, diary line, search piece and watermark (with its
    recap) of this person, all characters."""
    def _q():
        db = get_supabase()
        (db.table("companion_memory_facts").delete()
         .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute())
        (db.table("companion_memory_diary").delete()
         .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute())
        (db.table("companion_memory_state").delete()
         .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute())
        (db.table("companion_memory_chunks").delete()
         .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute())
    await asyncio.to_thread(_q)


# --- same-day recap and diary lines (migration 255) --------------------------------------------

async def get_recap(tenant_id: str, companion_id: str, end_user_id: str) -> dict | None:
    """{"text", "day", "through"} of this pair's "earlier today" note, or None when there is none."""
    def _q():
        return (
            get_supabase().table("companion_memory_state").select("today_recap, recap_day, recap_through")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    if not rows or not rows[0].get("today_recap"):
        return None
    row = rows[0]
    return {"text": row["today_recap"], "day": str(row.get("recap_day") or "")[:10] or None,
            "through": row.get("recap_through")}


async def set_recap(tenant_id: str, companion_id: str, end_user_id: str, text: str, day: str,
                    through: str) -> None:
    """Replaces the pair's recap. The watermark and failure count on the same row are left alone."""
    row = {"tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id,
           "today_recap": text, "recap_day": day, "recap_through": through, "updated_at": _now()}

    def _q():
        (get_supabase().table("companion_memory_state")
         .upsert(row, on_conflict="companion_id,end_user_id").execute())
    await asyncio.to_thread(_q)


async def clear_recap(tenant_id: str, companion_id: str, end_user_id: str) -> None:
    def _q():
        (get_supabase().table("companion_memory_state")
         .update({"today_recap": None, "recap_day": None, "recap_through": None, "updated_at": _now()})
         .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id).execute())
    await asyncio.to_thread(_q)


async def has_diary(tenant_id: str, companion_id: str, end_user_id: str, day: str) -> bool:
    def _q():
        return (
            get_supabase().table("companion_memory_diary").select("day")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .eq("day", day).limit(1).execute().data
        )
    return bool(await asyncio.to_thread(_q))


async def upsert_diary(tenant_id: str, companion_id: str, end_user_id: str, day: str, text: str) -> None:
    row = {"tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id,
           "day": day, "text": text, "updated_at": _now()}

    def _q():
        (get_supabase().table("companion_memory_diary")
         .upsert(row, on_conflict="companion_id,end_user_id,day").execute())
    await asyncio.to_thread(_q)


async def recent_diary(tenant_id: str, companion_id: str, end_user_id: str, before_day: str,
                       limit: int = 5) -> list[dict]:
    """This pair's diary lines from days before `before_day`, newest first."""
    def _q():
        return (
            get_supabase().table("companion_memory_diary").select("day, text")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .lt("day", before_day).order("day", desc=True).limit(limit).execute().data
        )
    return await asyncio.to_thread(_q) or []


async def prune_diary(tenant_id: str, companion_id: str, end_user_id: str, before_day: str) -> None:
    """Deletes this pair's diary lines older than `before_day` (the 90-day window)."""
    def _q():
        (get_supabase().table("companion_memory_diary").delete()
         .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
         .lt("day", before_day).execute())
    await asyncio.to_thread(_q)


async def messages_between(tenant_id: str, companion_id: str, end_user_id: str, start: str, end: str,
                           limit: int) -> list[dict]:
    """The latest `limit` messages of this pair with start < created_at < end, oldest first."""
    def _q():
        return (
            get_supabase().table("companion_messages").select("id, role, content, created_at")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .gt("created_at", start).lt("created_at", end)
            .order("created_at", desc=True).limit(limit).execute().data
        )
    return list(reversed(await asyncio.to_thread(_q) or []))


# --- the memory sweep (system job: reads across tenants, but every per-pair query filters tenant_id)

async def level2_companions() -> list[dict]:
    """Every character with Level 2 memory, all tenants. Only ids and settings, no content."""
    def _q():
        return (
            get_supabase().table("companions")
            .select("id, tenant_id, language, memory_level, memory_engine, timezone, history_messages, chart_guard, industry")
            .eq("memory_level", 2).order("created_at").execute().data
        )
    return await asyncio.to_thread(_q) or []


async def memory_states(tenant_id: str, companion_id: str) -> dict[str, tuple[str | None, int]]:
    """end_user_id → (watermark, failed nights) for every person this character has swept
    (paged past 1000 rows)."""
    rows = await fetch_all_rows(lambda: (
        get_supabase().table("companion_memory_state").select("end_user_id, last_message_at, failures")
        .eq("tenant_id", tenant_id).eq("companion_id", companion_id).order("end_user_id")))
    return {r["end_user_id"]: (r.get("last_message_at"), r.get("failures") or 0) for r in rows}


async def memory_states_full(tenant_id: str, companion_id: str) -> list[dict]:
    """Every state row of this character (paged past 1000 rows)."""
    return await fetch_all_rows(lambda: (
        get_supabase().table("companion_memory_state")
        .select("end_user_id, last_message_at, updated_at, search_backfilled_at")
        .eq("tenant_id", tenant_id).eq("companion_id", companion_id).order("end_user_id")))


async def active_conversations(tenant_id: str, companion_id: str, since: str) -> list[dict]:
    """This character's conversations with a message after `since`, oldest activity first
    (paged past 1000 rows)."""
    from app.companion.memory_v3 import mem0_host, pilot
    if mem0_host.owns_agent(tenant_id, companion_id):
        return []
    rows = await fetch_all_rows(lambda: (
        get_supabase().table("companion_conversations").select("end_user_id, last_message_at")
        .eq("tenant_id", tenant_id).eq("companion_id", companion_id).gt("last_message_at", since)
        .order("last_message_at")))
    return [row for row in rows if not pilot.owns_pair(tenant_id, companion_id, row["end_user_id"])]


async def message_exists(tenant_id: str, message_id: str) -> bool:
    """False once 'forget me' has deleted the message (the sweep checks before writing facts)."""
    def _q():
        return (
            get_supabase().table("companion_messages").select("id")
            .eq("tenant_id", tenant_id).eq("id", message_id).limit(1).execute().data
        )
    return bool(await asyncio.to_thread(_q))


async def messages_after(tenant_id: str, companion_id: str, end_user_id: str, after: str | None,
                         limit: int) -> list[dict]:
    """Messages of this (character, person) after the watermark, oldest first, at most `limit`.
    No watermark yet → the latest `limit` messages."""
    def _q():
        q = (get_supabase().table("companion_messages").select("id, role, content, created_at")
             .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id))
        if after:
            return q.gt("created_at", after).order("created_at").limit(limit).execute().data
        return list(reversed(q.order("created_at", desc=True).limit(limit).execute().data or []))
    return await asyncio.to_thread(_q) or []


# --- memory v2 (migration 256): pair state, claims, day context, search chunks ------------------

async def get_state(tenant_id: str, companion_id: str, end_user_id: str) -> dict:
    """The pair's companion_memory_state row ({} when there is none)."""
    def _q():
        return (
            get_supabase().table("companion_memory_state").select("*")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0] if rows else {}


async def update_state(tenant_id: str, companion_id: str, end_user_id: str, fields: dict) -> None:
    """Sets some columns of the pair's state row, creating the row when it is missing."""
    row = {"tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id,
           **fields, "updated_at": _now()}

    def _q():
        (get_supabase().table("companion_memory_state")
         .upsert(row, on_conflict="companion_id,end_user_id").execute())
    await asyncio.to_thread(_q)


async def claim_pair(tenant_id: str, companion_id: str, end_user_id: str, seconds: int) -> bool:
    """One memory run per pair at a time, across every server process (claim_memory_pair)."""
    def _q():
        return get_supabase().rpc("claim_memory_pair", {
            "p_tenant": tenant_id, "p_companion": companion_id, "p_end_user": end_user_id,
            "p_seconds": seconds}).execute().data
    return bool(await asyncio.to_thread(_q))


async def release_pair(tenant_id: str, companion_id: str, end_user_id: str) -> None:
    def _q():
        (get_supabase().table("companion_memory_state").update({"busy_until": None})
         .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id).execute())
    await asyncio.to_thread(_q)


async def day_context_rows(tenant_id: str, companion_id: str, end_user_id: str, before_day: str,
                           days: int) -> dict:
    """{"recap", "recap_day", "diary": [{"day", "text"}, newest first]} in one round trip."""
    def _q():
        return get_supabase().rpc("companion_day_context", {
            "p_tenant": tenant_id, "p_companion": companion_id, "p_end_user": end_user_id,
            "p_before_day": before_day, "p_days": days}).execute().data
    return await asyncio.to_thread(_q) or {}


async def person_timezone(tenant_id: str, end_user_id: str) -> str | None:
    """The zone the person's app last sent (companion_end_users.timezone), or None."""
    def _q():
        return (
            get_supabase().table("companion_end_users").select("timezone")
            .eq("tenant_id", tenant_id).eq("id", end_user_id).limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0].get("timezone") if rows else None


async def messages_page(tenant_id: str, companion_id: str, end_user_id: str, start: str, end: str,
                        limit: int) -> list[dict]:
    """The first `limit` messages of this pair with start < created_at < end, oldest first.
    Page on by passing the last message's created_at as the next `start`."""
    def _q():
        return (
            get_supabase().table("companion_messages").select("id, role, content, created_at")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .gt("created_at", start).lt("created_at", end).order("created_at").limit(limit).execute().data
        )
    return await asyncio.to_thread(_q) or []


async def messages_before(tenant_id: str, companion_id: str, end_user_id: str, before: str,
                          limit: int) -> list[dict]:
    """The `limit` messages just before `before`, oldest first (the overlap of a search window)."""
    def _q():
        return (
            get_supabase().table("companion_messages").select("id, role, content, created_at")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .lt("created_at", before).order("created_at", desc=True).limit(limit).execute().data
        )
    return list(reversed(await asyncio.to_thread(_q) or []))


async def diary_since(tenant_id: str, companion_id: str, end_user_id: str, since_day: str) -> list[dict]:
    """This pair's diary lines from `since_day` on, newest first."""
    def _q():
        return (
            get_supabase().table("companion_memory_diary").select("day, text")
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .gte("day", since_day).order("day", desc=True).execute().data
        )
    return await asyncio.to_thread(_q) or []


async def person_diary(tenant_id: str, end_user_id: str, since_day: str) -> list[dict]:
    """This person's diary lines with every character of the tenant from `since_day` on."""
    def _q():
        return (
            get_supabase().table("companion_memory_diary").select("companion_id, day, text")
            .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id)
            .gte("day", since_day).order("day").execute().data
        )
    return await asyncio.to_thread(_q) or []


async def person_recaps(tenant_id: str, end_user_id: str) -> list[dict]:
    """This person's "earlier today" recaps with every character of the tenant."""
    def _q():
        return (
            get_supabase().table("companion_memory_state").select("companion_id, today_recap, recap_day")
            .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id).execute().data
        )
    return [r for r in (await asyncio.to_thread(_q) or []) if r.get("today_recap")]


async def delete_diary(tenant_id: str, companion_id: str, end_user_id: str, day: str) -> bool:
    def _q():
        return (
            get_supabase().table("companion_memory_diary").delete()
            .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
            .eq("day", day).execute().data
        )
    return bool(await asyncio.to_thread(_q))


async def upsert_chunks(rows: list[dict]) -> None:
    """Search pieces; a row with the same (character, person, kind, source_key) is replaced."""
    if not rows:
        return

    def _q():
        (get_supabase().table("companion_memory_chunks")
         .upsert(rows, on_conflict="companion_id,end_user_id,kind,source_key").execute())
    await asyncio.to_thread(_q)


async def delete_chunks(tenant_id: str, end_user_id: str, *, companion_id: str | None = None,
                        kind: str | None = None, source_keys: list[str] | None = None,
                        ids: list[str] | None = None) -> None:
    def _q():
        q = (get_supabase().table("companion_memory_chunks").delete()
             .eq("tenant_id", tenant_id).eq("end_user_id", end_user_id))
        if companion_id:
            q = q.eq("companion_id", companion_id)
        if kind:
            q = q.eq("kind", kind)
        if source_keys is not None:
            q = q.in_("source_key", source_keys)
        if ids is not None:
            q = q.in_("id", ids)
        q.execute()
    if (source_keys is not None and not source_keys) or (ids is not None and not ids):
        return
    await asyncio.to_thread(_q)


async def match_chunks(tenant_id: str, companion_ids: list[str], end_user_id: str,
                       embedding: list[float] | None, query: str, count: int) -> list[dict]:
    """match_memory_chunks: rows tagged source 'vector' or 'trigram' with their score."""
    from app.services.embeddings import to_pgvector

    def _q():
        return get_supabase().rpc("match_memory_chunks", {
            "p_tenant": tenant_id, "p_companions": companion_ids, "p_end_user": end_user_id,
            "p_embedding": to_pgvector(embedding) if embedding else None, "p_query": query,
            "p_count": count}).execute().data
    return await asyncio.to_thread(_q) or []


async def chunks_missing_embedding(tenant_id: str, limit: int) -> list[dict]:
    """This business's search pieces whose embedding failed earlier, oldest first (the hourly job
    fills them in with the business's own key)."""
    def _q():
        return (
            get_supabase().table("companion_memory_chunks").select("id, tenant_id, text")
            .eq("tenant_id", tenant_id).is_("embedding", "null").order("created_at").limit(limit).execute().data
        )
    return await asyncio.to_thread(_q) or []


async def set_chunk_embedding(tenant_id: str, chunk_id: str, embedding: list[float]) -> None:
    from app.services.embeddings import to_pgvector

    def _q():
        (get_supabase().table("companion_memory_chunks").update({"embedding": to_pgvector(embedding)})
         .eq("tenant_id", tenant_id).eq("id", chunk_id).execute())
    await asyncio.to_thread(_q)


async def get_fact(tenant_id: str, fact_id: str) -> dict | None:
    def _q():
        return (
            get_supabase().table("companion_memory_facts").select("*")
            .eq("tenant_id", tenant_id).eq("id", fact_id).limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0] if rows else None


# --- chat API secret keys (migration 250). Only the SHA-256 of a key is ever stored. -------------

_KEY_FIELDS = ("id", "key_prefix", "status", "created_at", "revoked_at", "last_used_at")
_KEY_COLUMNS = ", ".join(_KEY_FIELDS)


async def create_api_key(tenant_id: str, key_prefix: str, key_hash: str, created_by: str | None) -> dict:
    row = {"tenant_id": tenant_id, "key_prefix": key_prefix, "key_hash": key_hash, "status": "active",
           "created_by": created_by}

    def _q():
        return get_supabase().table("companion_api_keys").insert(row).execute().data[0]
    created = await asyncio.to_thread(_q)
    return {k: created.get(k) for k in ("id", "key_prefix", "status", "created_at")}


async def list_api_keys(tenant_id: str) -> list[dict]:
    """Newest first: the active keys and the 10 most recent revoked ones. Never the hash."""
    def _q():
        return (
            get_supabase().table("companion_api_keys").select(_KEY_COLUMNS)
            .eq("tenant_id", tenant_id).order("created_at", desc=True).limit(20).execute().data
        )
    rows = [{k: r.get(k) for k in _KEY_FIELDS} for r in (await asyncio.to_thread(_q) or [])]
    active = [r for r in rows if r.get("status") == "active"]
    return active + [r for r in rows if r.get("status") != "active"][:10]


async def count_active_api_keys(tenant_id: str) -> int:
    def _q():
        return (
            get_supabase().table("companion_api_keys").select("id")
            .eq("tenant_id", tenant_id).eq("status", "active").execute().data
        )
    return len(await asyncio.to_thread(_q) or [])


async def revoke_api_key(tenant_id: str, key_id: str) -> bool:
    """False if the key isn't this tenant's or is already revoked."""
    def _q():
        return (
            get_supabase().table("companion_api_keys")
            .update({"status": "revoked", "revoked_at": _now()})
            .eq("tenant_id", tenant_id).eq("id", key_id).eq("status", "active").execute().data
        )
    return bool(await asyncio.to_thread(_q))


async def find_active_api_key(key_hash: str) -> dict | None:
    """The key itself names the tenant, so this one lookup has no tenant filter: the caller
    takes tenant_id FROM the row and every later query filters on it."""
    def _q():
        return (
            get_supabase().table("companion_api_keys").select("id, tenant_id")
            .eq("key_hash", key_hash).eq("status", "active").limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0] if rows else None


async def active_key_hashes(tenant_id: str) -> list[tuple[str, str]]:
    """(key id, key hash) of the tenant's active keys, for checking a widget's signed user id."""
    def _q():
        return (
            get_supabase().table("companion_api_keys").select("id, key_hash")
            .eq("tenant_id", tenant_id).eq("status", "active").execute().data
        )
    return [(r["id"], r["key_hash"]) for r in (await asyncio.to_thread(_q) or [])]


async def touch_api_key(tenant_id: str, key_id: str) -> None:
    def _q():
        get_supabase().table("companion_api_keys").update({"last_used_at": _now()}) \
            .eq("tenant_id", tenant_id).eq("id", key_id).execute()
    await asyncio.to_thread(_q)


async def companion_tenant(companion_id: str) -> str | None:
    """Which business owns this character. The widget sends only the character id and a signed
    user id, so the tenant must come from here; the signature is then checked against THAT
    tenant's keys, and every later query filters on it."""
    def _q():
        return (
            get_supabase().table("companions").select("tenant_id")
            .eq("id", companion_id).limit(1).execute().data
        )
    rows = await asyncio.to_thread(_q)
    return rows[0]["tenant_id"] if rows else None


# --- "forget that": compare-and-set rewrites and the retry queue (migration 256) -------------------

async def replace_diary_if(tenant_id: str, companion_id: str, end_user_id: str, day: str, old: str,
                           new: str | None) -> bool:
    """Rewrites (or deletes, new=None) one diary line only if it still reads `old`, so a line the
    diary job rewrote meanwhile is never overwritten with a stale copy. True if a row changed."""
    def _q():
        q = get_supabase().table("companion_memory_diary")
        q = q.update({"text": new, "updated_at": _now()}) if new else q.delete()
        return (q.eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
                .eq("day", day).eq("text", old).execute().data)
    return bool(await asyncio.to_thread(_q))


async def replace_recap_if(tenant_id: str, companion_id: str, end_user_id: str, old: str,
                           new: str | None) -> bool:
    """Rewrites (or clears, new=None) the "earlier today" note only if it still reads `old`."""
    fields = {"today_recap": new, "updated_at": _now()} if new else {
        "today_recap": None, "recap_day": None, "recap_through": None, "updated_at": _now()}

    def _q():
        return (get_supabase().table("companion_memory_state").update(fields)
                .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
                .eq("today_recap", old).execute().data)
    return bool(await asyncio.to_thread(_q))


async def queue_forget(tenant_id: str, companion_id: str, end_user_id: str, items: list[str],
                       tries: int) -> None:
    """A "forget that" cleanup that failed: the hourly job tries it again. The items are kept only
    until the cleanup succeeds; forget-me deletes the whole state row."""
    await update_state(tenant_id, companion_id, end_user_id,
                       {"forget_pending": {"items": items[:10], "tries": tries}})


async def pending_forgets(tenant_id: str) -> list[dict]:
    """This business's pairs with a "forget that" cleanup waiting."""
    def _q():
        return (get_supabase().table("companion_memory_state")
                .select("companion_id, end_user_id, forget_pending")
                .eq("tenant_id", tenant_id).not_.is_("forget_pending", "null").limit(200).execute().data)
    return await asyncio.to_thread(_q) or []


# --- skipped message ranges (migration 261): what the card could not read, kept on record ---------

async def messages_range(tenant_id: str, companion_id: str, end_user_id: str, after: str, through: str,
                         limit: int) -> list[dict]:
    """Messages of this pair with after < created_at <= through, oldest first, at most `limit`."""
    def _q():
        return (get_supabase().table("companion_messages").select("id, role, content, created_at")
                .eq("tenant_id", tenant_id).eq("companion_id", companion_id).eq("end_user_id", end_user_id)
                .gt("created_at", after).lte("created_at", through).order("created_at").limit(limit)
                .execute().data)
    return await asyncio.to_thread(_q) or []


async def park_messages(tenant_id: str, companion_id: str, end_user_id: str, *, after: str, through: str,
                        count: int, mark: str | None) -> None:
    """Writes down a range the card could not read and moves the watermark past it, in ONE write, so the
    messages are either still waiting behind the watermark or on record here, never neither.
    A range that starts where the last one ended (`mark` is its `through`) is joined to it.
    Call only while holding the pair's claim (read, then write)."""
    ranges = list((await get_state(tenant_id, companion_id, end_user_id)).get("skipped") or [])
    last = ranges[-1] if ranges else None
    if last and mark and last.get("through") == mark and not last.get("dead"):
        ranges[-1] = {**last, "through": through, "count": int(last.get("count") or 0) + count}
    else:
        ranges.append({"after": after, "through": through, "count": count, "tries": 0, "since": _now()})
    await update_state(tenant_id, companion_id, end_user_id,
                       {"skipped": ranges, "last_message_at": through, "failures": 0})


async def set_skipped(tenant_id: str, companion_id: str, end_user_id: str, ranges: list[dict]) -> None:
    await update_state(tenant_id, companion_id, end_user_id, {"skipped": ranges or None})


async def pairs_with_skipped(tenant_id: str) -> list[dict]:
    """This business's pairs that have skipped message ranges on record."""
    def _q():
        return (get_supabase().table("companion_memory_state")
                .select("companion_id, end_user_id, skipped")
                .eq("tenant_id", tenant_id).not_.is_("skipped", "null").limit(500).execute().data)
    return await asyncio.to_thread(_q) or []


# --- offline reply grading (migration 376): nightly sample + watchman flags ---------------------

async def chart_guard_companion_ids() -> list[str]:
    """Every character with chart_guard enabled (across tenants), ordered by created_at.
    Example: ['comp-1', 'comp-2']."""
    def _q():
        return (
            get_supabase().table("companions").select("id")
            .eq("chart_guard", True).order("created_at").execute().data
        )
    rows = await asyncio.to_thread(_q) or []
    return [r["id"] for r in rows if r.get("id")]


async def assistant_messages_on(day_start_utc: str, day_end_utc: str, companion_ids: list[str]) -> list[dict]:
    """Assistant replies across `companion_ids` with day_start_utc <= created_at < day_end_utc, oldest first.
    Selects code_note so the offline grader knows when code wrote or changed the reply on purpose."""
    if not companion_ids:
        return []
    return await fetch_all_rows(lambda: (
        get_supabase().table("companion_messages")
        .select("id, tenant_id, companion_id, end_user_id, content, code_note, created_at")
        .eq("role", "assistant")
        .in_("companion_id", companion_ids)
        .gte("created_at", day_start_utc)
        .lt("created_at", day_end_utc)
        .order("created_at")
        .order("id")
    ))


async def transcript_before(tenant_id: str, companion_id: str, end_user_id: str, before: str,
                            limit: int = 6) -> list[dict]:
    """Up to `limit` messages of this pair strictly before `before`, oldest first.
    Example: [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]."""
    def _q():
        return (
            get_supabase().table("companion_messages")
            .select("role, content, created_at")
            .eq("tenant_id", tenant_id)
            .eq("companion_id", companion_id)
            .eq("end_user_id", end_user_id)
            .lt("created_at", before)
            .order("created_at", desc=True)
            .limit(limit)
            .execute().data
        )
    return list(reversed(await asyncio.to_thread(_q) or []))


async def graded_message_ids(message_ids: list[str]) -> set[str]:
    """Subset of `message_ids` that already have a grade row in companion_reply_grades."""
    if not message_ids:
        return set()

    def _q():
        db = get_supabase()
        found: set[str] = set()
        for i in range(0, len(message_ids), 200):   # keeps each in.(...) filter well under URL limits
            rows = (
                db.table("companion_reply_grades").select("message_id")
                .in_("message_id", message_ids[i:i + 200]).execute().data or []
            )
            found.update(r["message_id"] for r in rows if r.get("message_id"))
        return found

    return await asyncio.to_thread(_q)


async def save_reply_grade(row: dict) -> None:
    """Store or update one offline reply grade, keyed by message_id."""
    payload = {**row}
    payload.setdefault("graded_at", _now())

    def _q():
        (get_supabase().table("companion_reply_grades")
         .upsert(payload, on_conflict="message_id").execute())
    await asyncio.to_thread(_q)
