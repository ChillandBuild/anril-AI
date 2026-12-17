"""Customers and chats: the part every business has."""
import asyncio
from datetime import datetime, timedelta, timezone

from app.owner_wa.actions.base import Action, Ask, Done, Owner, Refused, Step, find, plain, text_param
from app.owner_wa.links import digits, now_utc, parse
from app.owner_wa.send import Say, cut
from app.services.wa_identity import lead_label

LEAD = "id, name, phone, wa_username, wa_user_id, source, ai_enabled, last_inbound_at, blocked_at, opted_out"
REPLY_WINDOW = timedelta(hours=24)
MAX_REPLY = 3000
WAITING_SHOWN = 10


def ago(value) -> str:
    at = parse(value) if value else None
    if not at:
        return ""
    minutes = max(int((now_utc() - at).total_seconds() // 60), 0)
    if minutes < 60:
        return f"{minutes} min ago"
    return f"{minutes // 60} h ago" if minutes < 48 * 60 else f"{minutes // 1440} days ago"


def get_lead(o: Owner, lead_id: str) -> dict:
    rows = (o.scoped(o.db.table("leads").select(LEAD).eq("id", lead_id).eq("tenant_id", o.tenant_id))
            .is_("deleted_at", "null").limit(1).execute().data or [])
    if not rows:
        raise Refused("I can't find that customer any more.")
    return rows[0]


def find_customer(o: Owner, wanted: str | None) -> dict:
    """By name, or by 4 or more digits of their number. The search runs in the database, over every customer."""
    wanted = (wanted or "").strip()
    if wanted.startswith("id:"):
        return get_lead(o, wanted[3:])
    if not wanted:
        raise Ask("Which customer?")

    def leads():
        return o.scoped(o.db.table("leads").select(LEAD).eq("tenant_id", o.tenant_id).is_("deleted_at", "null"))
    number = digits(wanted)
    if len(number) >= 4 and len(number) >= len(wanted.replace(" ", "")) - 3:
        rows = leads().like("phone", f"%{number[-10:]}%").order("last_inbound_at", desc=True, nullsfirst=False).limit(11).execute().data or []
        if len(rows) == 1:
            return rows[0]
        if not rows:
            raise Ask(f"I can't find a customer with the number {number}.")
        raise Ask(f"Which customer with {number}?", _choices(rows), "customer")
    q = leads()
    for word in plain(wanted).split()[:4]:
        q = q.ilike("name", f"%{word}%")
    rows = q.order("last_inbound_at", desc=True, nullsfirst=False).limit(50).execute().data or []
    if not rows:                                        # a spelling slip: look among the latest customers
        rows = leads().order("last_inbound_at", desc=True, nullsfirst=False).limit(300).execute().data or []
    return find(rows, wanted, what="customer", param="customer", name=lead_label, detail=_detail)


def _detail(lead: dict) -> str:
    tail = digits(lead.get("phone"))[-4:]
    return " · ".join(p for p in (f"ends {tail}" if tail else "", ago(lead.get("last_inbound_at"))) if p)


def _choices(rows: list[dict]) -> list[tuple[str, str, str]]:
    return [(f"id:{r['id']}", lead_label(r), _detail(r)) for r in rows]


def pending(o: Owner, lead_id: str | None = None) -> list[dict]:
    q = o.scoped(o.db.table("chat_handovers").select("id, lead_id, reason, opened_at").eq("tenant_id", o.tenant_id)
                 .eq("status", "pending"))
    if lead_id:
        q = q.eq("lead_id", lead_id)
    return q.order("opened_at", desc=True).limit(1000).execute().data or []


def last_words(o: Owner, lead_id: str, limit: int = 300) -> str:
    """The customer's latest message, as they wrote it."""
    rows = (o.db.table("messages").select("content").eq("tenant_id", o.tenant_id).eq("lead_id", lead_id)
            .eq("direction", "inbound").order("created_at", desc=True).limit(1).execute().data or [])
    return cut(rows[0].get("content") or "", limit) if rows else ""


# ── reply ─────────────────────────────────────────────────────────────────────

def check_can_reply(lead: dict) -> None:
    if lead.get("blocked_at"):
        raise Refused(f"{lead_label(lead)} is blocked. Unblock them in Anril to reply.")
    last = parse(lead.get("last_inbound_at")) if lead.get("last_inbound_at") else None
    if not last or datetime.now(timezone.utc) - last >= REPLY_WINDOW:
        raise Refused(f"{lead_label(lead)} last wrote more than 24 hours ago, so WhatsApp only allows an "
                      "approved template now. You can send one from Chats in Anril.")


def prepare_reply(o: Owner, args: dict) -> Step:
    lead = find_customer(o, args.get("customer"))
    check_can_reply(lead)
    message = (args.get("message") or "").strip()
    if not message:
        raise Ask(f"What should I send to {lead_label(lead)}?")
    if len(message) > MAX_REPLY:
        raise Refused(f"That reply is too long. Please keep it under {MAX_REPLY} characters.")
    return Step({"lead_id": lead["id"], "message": message}, f"Send to {lead_label(lead)}:\n“{message}”")


async def run_reply(o: Owner, p: dict) -> Done:
    from app.routes.leads import HumanMessage, send_human_message
    lead = await asyncio.to_thread(get_lead, o, p["lead_id"])
    check_can_reply(lead)                               # the window may have closed since the card was shown
    await send_human_message(p["lead_id"], HumanMessage(content=p["message"]), o.ctx())
    return Done(f"Sent to {lead_label(lead)}.")


# ── the waiting list ──────────────────────────────────────────────────────────

async def who_is_waiting(o: Owner, _args: dict) -> Say:
    def read() -> Say:
        by_lead: dict[str, dict] = {}
        for h in pending(o):
            by_lead.setdefault(h["lead_id"], h)
        n = len(by_lead)
        if not n:
            return Say("Nobody is waiting for you. 👍")
        latest = list(by_lead)[:WAITING_SHOWN * 2]          # a few spare, in case some were deleted
        leads = {r["id"]: r for r in (o.scoped(o.db.table("leads").select(LEAD).eq("tenant_id", o.tenant_id))
                                      .in_("id", latest).is_("deleted_at", "null").execute().data or [])}
        rows = [(f"ow:chat:{i}", lead_label(leads[i]), ago(h.get("opened_at")) + (f" · {h['reason']}" if h.get("reason") else ""))
                for i, h in by_lead.items() if i in leads]
        more = f" Here are the latest {WAITING_SHOWN}." if n > WAITING_SHOWN else ""
        return Say(f"{n} customer{'s are' if n != 1 else ' is'} waiting for a person.{more}",
                   rows=rows[:WAITING_SHOWN], rows_button="See who")
    return await asyncio.to_thread(read)


def chat_card(o: Owner, lead_id: str) -> Say:
    """One waiting customer: what they said, and what the owner can tap."""
    lead = get_lead(o, lead_id)
    words = last_words(o, lead_id)
    text = f"{lead_label(lead)} · {ago(lead.get('last_inbound_at')) or 'no message yet'}" + (f"\n“{words}”" if words else "")
    can_reply = o.can("conversations.reply")           # someone who may only look gets the words, no buttons
    buttons = [(f"ow:reply:{lead_id}", "Reply")] if can_reply else []
    if can_reply and pending(o, lead_id):
        buttons.append((f"ow:go:mark_done:{lead_id}", "Mark done"))
    return Say(text, buttons=buttons, kind="chat")


def prepare_done(o: Owner, args: dict) -> Step:
    lead = find_customer(o, args.get("customer"))
    if not pending(o, lead["id"]):
        raise Refused(f"{lead_label(lead)} isn't waiting for anyone.")
    return Step({"lead_id": lead["id"]}, f"Mark {lead_label(lead)} as done")


async def run_done(o: Owner, p: dict) -> Done:
    from app.routes.chat_handovers import resolve_handover
    lead = await asyncio.to_thread(get_lead, o, p["lead_id"])
    ids = [h["id"] for h in await asyncio.to_thread(pending, o, p["lead_id"])]
    if not ids:
        return Done(f"{lead_label(lead)} was already marked done.")
    for i in ids:
        await asyncio.to_thread(resolve_handover, i, o.ctx())
    return Done(f"{lead_label(lead)} is marked done.", [{"name": "reopen", "params": {"handover_ids": ids}}])


async def run_reopen(o: Owner, p: dict) -> Done:
    from app.routes.chat_handovers import reopen_handover
    for i in p["handover_ids"]:
        await asyncio.to_thread(reopen_handover, i, o.ctx())
    return Done("They are back in the waiting list.")


# ── the AI for one customer, notes, teaching ──────────────────────────────────

def prepare_ai(o: Owner, args: dict) -> Step:
    lead = find_customer(o, args.get("customer"))
    on = bool(args.get("on"))
    if bool(lead.get("ai_enabled", True)) == on:
        raise Refused(f"AI replies are already {'on' if on else 'off'} for {lead_label(lead)}.")
    return Step({"lead_id": lead["id"], "on": on}, f"AI replies for {lead_label(lead)}: {'off → on' if on else 'on → off'}")


async def run_ai(o: Owner, p: dict) -> Done:
    from app.routes.leads import AiToggle, toggle_ai
    lead = await asyncio.to_thread(get_lead, o, p["lead_id"])
    await toggle_ai(p["lead_id"], AiToggle(enabled=p["on"]), o.tenant_id)
    return Done(f"AI replies are {'on' if p['on'] else 'off'} for {lead_label(lead)}.",
                [{"name": "ai_for_customer", "params": {"lead_id": p["lead_id"], "on": not p["on"]}}])


def prepare_note(o: Owner, args: dict) -> Step:
    lead = find_customer(o, args.get("customer"))
    note = (args.get("note") or "").strip()[:1000]
    if not note:
        raise Ask(f"What should the note on {lead_label(lead)} say?")
    return Step({"lead_id": lead["id"], "note": note}, f"Note on {lead_label(lead)}: “{note}”")


async def run_note(o: Owner, p: dict) -> Done:
    from app.routes.lead_notes import CreateNote, create_lead_note
    made = await create_lead_note(p["lead_id"], CreateNote(content=p["note"]), o.ctx())
    note_id = (made or {}).get("id") if isinstance(made, dict) else None
    return Done("Note saved.", [{"name": "remove_note", "params": {"note_id": str(note_id)}}] if note_id else None)


async def run_remove_note(o: Owner, p: dict) -> Done:
    from app.routes.lead_notes import delete_lead_note
    await delete_lead_note(p["note_id"], o.tenant_id)
    return Done("The note is removed.")


def prepare_teach(o: Owner, args: dict) -> Step:
    question, answer = (args.get("question") or "").strip(), (args.get("answer") or "").strip()
    if not question or not answer:
        raise Ask("Tell me the question customers ask, and the answer. For example: when they ask about parking, "
                  "say we have free parking behind the shop.")
    return Step({"question": question[:300], "answer": answer[:1000]},
                f"Teach Anril AI\nWhen asked: “{question[:300]}”\nIt says: “{answer[:1000]}”")


async def run_teach(o: Owner, p: dict) -> Done:
    from app.services import ai_teach

    def save() -> Done:
        before = {r["id"] for r in ai_teach.list_items(o.db, o.tenant_id, "answer")}
        row = ai_teach.save_item(o.db, o.tenant_id, "answer", p["question"], p["answer"], user_id=o.user_id)
        # An answer it already had was replaced: removing it would not bring the old one back.
        return Done("Saved. Anril AI will answer that way from now on.",
                    None if row["id"] in before else [{"name": "forget_answer", "params": {"item_id": row["id"]}}])
    return await asyncio.to_thread(save)


async def run_forget(o: Owner, p: dict) -> Done:
    from app.services import ai_teach
    await asyncio.to_thread(ai_teach.delete_item, o.db, o.tenant_id, p["item_id"])
    return Done("Anril AI has forgotten that answer.")


CUSTOMER = text_param("The customer's name or phone number, exactly as the owner wrote it")

ACTIONS = [
    Action("who_is_waiting", "List the customers waiting for a person to reply.", who_is_waiting),
    Action("reply_to_customer", "Send a WhatsApp message to one customer, in the owner's own words.", run_reply, prepare_reply,
           {"customer": CUSTOMER, "message": text_param("The message, word for word as the owner wrote it. Never reword or translate it.")},
           ("customer", "message")),
    Action("mark_done", "Take a customer off the waiting list because they have been helped.", run_done, prepare_done,
           {"customer": CUSTOMER}, ("customer",)),
    Action("ai_for_customer", "Stop or restart the AI's automatic replies to one customer.", run_ai, prepare_ai,
           {"customer": CUSTOMER, "on": {"type": "boolean", "description": "true to restart, false to stop"}}, ("customer", "on")),
    Action("add_note", "Save a private note about a customer.", run_note, prepare_note,
           {"customer": CUSTOMER, "note": text_param("The note, as the owner wrote it")}, ("customer", "note")),
    Action("teach_answer", "Teach the AI how to answer a question that customers ask.", run_teach, prepare_teach,
           {"question": text_param("The customers' question"), "answer": text_param("The answer, as the owner wrote it")},
           ("question", "answer")),
]
UNDOS = {"reopen": run_reopen, "remove_note": run_remove_note, "forget_answer": run_forget}
