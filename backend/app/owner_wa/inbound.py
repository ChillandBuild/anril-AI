"""One WhatsApp message from an owner, start to finish.

claim() runs inside the webhook and only decides "is this ours?". handle() does the work afterwards.
Taps and one-word answers never use the AI. After "Reply", the owner's next message goes to the customer
word for word, so that doesn't either."""
import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import timedelta

from app.owner_wa import agent, alerts, cards, links, menus, send
from app.owner_wa.actions import ACTIONS, chats
from app.owner_wa.actions.base import Ask, Owner, plain, plain_error
from app.owner_wa.send import MESSAGES, SAVED_CHARS, Say
from app.services.wa_identity import lead_label, sender_from

logger = logging.getLogger(__name__)

TEXTS_A_DAY = 60
CODES_AN_HOUR = 5
AWAIT_MINUTES = 30
EARLIER_MESSAGES, EARLIER_MINUTES = 4, 30
_UUID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.IGNORECASE)

YES = {"yes", "y", "yes please", "aama", "aamam", "ama", "amam", "seri", "sari", "ok", "okay", "ஆம்", "ஆமா", "ஆமாம்", "சரி"}
NO = {"no", "n", "vendam", "venda", "illa", "illai", "cancel", "வேண்டாம்", "இல்லை"}
UNDO = {"undo", "undo that"}
HELP = {"help", "hi", "hello", "menu", "start", "vanakkam", "உதவி", "வணக்கம்"}
WAITING = {"waiting", "who is waiting", "show", "show me"}
# Also how people say "noted": a yes only straight after the question, never when an alert came in between.
SOFT_YES = {"ok", "okay", "seri", "sari", "சரி"}
THANKS = {"ok", "okay", "thanks", "thank you", "nandri", "நன்றி", "seri", "sari", "சரி"}
# A button that names its own change, and the argument its id fills.
GO = {"mark_done": "customer", "order_ready": "order"}
# Accept / Decline on a chat order waiting for the owner (services/shop_accept.py): the tap is the decision.
REQUEST_TAPS = {"accept_request": True, "decline_request": False}
REQUEST_SAID = {"accepted": "Accepted. The customer can pay now.", "declined": "Declined. The customer was told.",
                "too_late": "This order was already answered or its time ran out."}
REQUEST_UNTOLD = "Accepted, but the pay message didn't reach the customer on WhatsApp. Please call them to take payment."

CODE_BAD = "That code didn't work. Codes last 10 minutes and work once. Please get a new one in Anril: Settings › Anril in WhatsApp."
NOT_POSSIBLE = ("I can't do that from WhatsApp. I only help you run your business in Anril. "
                "Type *help* to see what I can do.")
TEXT_ONLY = "I can only read typed messages for now. Please type it."
NO_AI = "I couldn't read that just now. Please try again in a minute, or type *waiting* to see who needs a reply."


@dataclass(frozen=True)
class Incoming:
    wa_id: str
    kind: str       # text, tap, code, other
    value: str      # what they typed, or the id of what they tapped


def is_assistant_number(phone_number_id: str | None) -> bool:
    return bool(phone_number_id) and phone_number_id == links.assistant_number_id()


def _read(value: dict, msg: dict) -> Incoming | None:
    wa_id = links.digits(sender_from(value, msg).phone)
    if not wa_id:
        return None
    kind = msg.get("type")
    if kind == "text":
        text = ((msg.get("text") or {}).get("body") or "").strip()
        return Incoming(wa_id, "code" if links.CODE_RE.match(text) else "text", text)
    if kind == "button":                                # a tap on a template
        return Incoming(wa_id, "tap", str((msg.get("button") or {}).get("payload") or ""))
    if kind == "interactive":
        inter = msg.get("interactive") or {}
        return Incoming(wa_id, "tap", str((inter.get("button_reply") or inter.get("list_reply") or {}).get("id") or ""))
    return Incoming(wa_id, "other", str(kind or ""))


def claim(db, value: dict, msg: dict) -> tuple[bool, Incoming | None]:
    """(is it ours, what to do). Not ours: a person who is not a connected owner, who stays a normal
    customer of the business that owns this number. Ours but None: WhatsApp sent it twice, or a reaction."""
    came = _read(value, msg)
    if not came:
        return False, None
    mine = links.active_for_phone(db, came.wa_id)
    if not mine and came.kind != "code":
        return False, None
    if came.kind == "other" and came.value in ("reaction", "system", "unsupported"):
        if came.value != "system":
            return True, None
        if (msg.get("system") or {}).get("type") == "user_changed_number":
            links.revoke_phone(db, came.wa_id)          # the old number may belong to someone else tomorrow
        return False, None                              # the webhook still moves the customer record
    try:
        db.table(MESSAGES).insert({
            "meta_message_id": msg.get("id") or None, "wa_id": came.wa_id, "link_id": mine[0]["id"] if mine else None,
            "direction": "in", "kind": came.kind, "body": "" if came.kind == "code" else came.value[:SAVED_CHARS],
        }).execute()
    except Exception as e:
        if "23505" not in str(e) and "duplicate" not in str(e).lower():
            logger.error("owner_wa: message not saved, so not acted on: %s", type(e).__name__)
        return True, None
    return True, came


async def handle(db, came: Incoming) -> None:
    """Never raises: it runs after the webhook has answered."""
    try:
        if came.kind == "code":
            return await _connect(db, came)
        mine = await asyncio.to_thread(_usable, db, came.wa_id)
        if not mine:
            await send.say(db, came.wa_id, Say("This phone is not connected to Anril any more. An owner can connect it "
                                               "again in Settings › Anril in WhatsApp."))
            return
        link, says = await _answer(db, came, mine)
        for what in says:
            if len(mine) > 1 and link:
                what.text = f"*{await asyncio.to_thread(business_name, db, link['tenant_id'])}*\n{what.text}"
            await send.say(db, came.wa_id, what, link_id=(link or mine[0])["id"])
    except Exception:
        logger.exception("owner_wa: a message was not handled")
        await send.say(db, came.wa_id, Say("Something went wrong on our side. Please try again."))


def _usable(db, wa_id: str) -> list[dict]:
    mine = [link for link in links.active_for_phone(db, wa_id) if links.still_allowed(db, link)]
    if mine:
        now = links.now_utc().isoformat()               # they wrote: WhatsApp's free 24 hours start again
        db.table(links.LINKS).update({"last_inbound_at": now}).in_("id", [link["id"] for link in mine]).execute()
        links.forget_cache()
        for link in mine:
            link["last_inbound_at"] = now
            alerts.reopen(db, link["id"])
    return mine


def business_name(db, tenant_id: str) -> str:
    rows = db.table("tenants").select("name").eq("id", tenant_id).limit(1).execute().data or []
    return ((rows[0].get("name") if rows else None) or "Your business").strip()


# ── connecting ────────────────────────────────────────────────────────────────

async def _connect(db, came: Incoming) -> None:
    def tries() -> int:
        since = (links.now_utc() - timedelta(hours=1)).isoformat()
        return len(db.table(MESSAGES).select("id").eq("wa_id", came.wa_id).eq("kind", "code")
                   .gte("created_at", since).limit(CODES_AN_HOUR + 1).execute().data or [])
    if await asyncio.to_thread(tries) > CODES_AN_HOUR:
        return                                          # guessing: say nothing at all
    link = await asyncio.to_thread(links.use_code, db, came.value, came.wa_id)
    if not link:
        await send.say(db, came.wa_id, Say(CODE_BAD))
        return
    name = await asyncio.to_thread(business_name, db, link["tenant_id"])
    await send.say(db, came.wa_id, Say(f"One more step to connect this phone to *{name}*. Go back to Anril and confirm the "
                                       f"number ending {came.wa_id[-4:]}. Nothing works here until you do."), link_id=link["id"])


def welcome(name: str, mode: str = "ai") -> Say:
    if mode == "menus":
        return Say(f"Connected to *{name}* ✅\n\nI'll message you here when a customer needs you. Type *menu* any time to "
                   "change stock, prices, orders and more with taps. I show you what I'll do and wait for your *Yes*.")
    return Say(f"Connected to *{name}* ✅\n\nI'll message you here when a customer needs you. You can also type what you want "
               "changed, in English, Tamil or Tanglish. I show you what I'll do and wait for your *Yes*.\n\nType *help* for examples.")


def help_text(o: Owner) -> Say:
    from app.owner_wa.actions import parts_in_use
    parts = parts_in_use(o)
    lines = ["*waiting* – who needs a reply", "*reply to Meena: your parcel goes today*"]
    lines += ["*chicken biryani over* or *parotta now 25*"] if "stock" in parts else []
    lines += ["*open orders* or *order 1043 ready*"] if "orders" in parts else []
    lines += ["*bookings tomorrow* or *move Ravi to 5 pm*"] if "bookings" in parts else []
    lines += ["*Lake View 12 units left*"] if "property" in parts else []
    lines += ["*Saturday batch full*"] if "courses" in parts else []
    lines += ["*how many leads this week?*"]
    return Say("You can type things like:\n• " + "\n• ".join(lines) + "\n\nI wait for your *Yes* before I do anything you "
               "type. Broadcasts, refunds and your team stay in Anril.")


# ── deciding what a message means ─────────────────────────────────────────────

async def _answer(db, came: Incoming, mine: list[dict]) -> tuple[dict | None, list[Say]]:
    """(the business this was about, what to say back)."""
    if came.kind == "tap":
        return await _tap(db, came.value, mine)
    link = mine[0]                                      # the business this phone last picked
    o = Owner(db, link["tenant_id"], link["user_id"])
    if came.kind != "text" or not came.value:
        return link, [Say(TEXT_ONLY)]
    waiting_for = _awaiting(link)
    word = plain(came.value)
    if waiting_for and waiting_for["kind"] == "reply":
        await asyncio.to_thread(links.set_awaiting, db, link["id"], None)
        if word == "cancel":
            return link, [Say("Okay, nothing was sent.")]
        return link, await _change(o, link, [("reply_to_customer", {"customer": f"id:{waiting_for['lead_id']}", "message": came.value})])
    menu_at = menus.state(link)
    if menu_at:                                         # part way through a menu: a number, words or a name
        known = word in YES | NO | UNDO | HELP | WAITING | THANKS | {"switch", "business", "change business"}
        says = await menus.typed(o, link, menu_at, came.value, _change, known_word=known, stop_word=word in YES | NO)
        if says is not None:
            return link, says
    if word in YES | NO:
        card = await asyncio.to_thread(cards.latest, o, link["id"], "open")
        if card and word in SOFT_YES and await asyncio.to_thread(_last_kind, db, link["id"]) != "card":
            lines = "\n".join(s.get("line") or "" for s in card["steps"])
            return link, [Say(f"This is still waiting for your yes:\n{lines}\n\nShall I do it?", kind="card",
                              buttons=[(f"ow:y:{card['id']}", "Yes"), (f"ow:n:{card['id']}", "No")])]
        if card:
            return link, [await (cards.yes if word in YES else cards.no)(o, link["id"], card["id"])]
        return link, [] if word in THANKS else [Say("There is nothing waiting for a yes or no.")]
    if word in THANKS:
        return link, []
    if word in UNDO:
        card = await asyncio.to_thread(cards.latest, o, link["id"], "done")
        return link, [await cards.undo(o, link["id"], card["id"]) if card else Say("There is nothing to undo.")]
    on_menus = await asyncio.to_thread(links.mode, db, link["tenant_id"]) == "menus"
    if word in HELP:
        return link, [await asyncio.to_thread(menus.main_menu if on_menus else help_text, o)]
    if word in WAITING:
        return link, [await chats.who_is_waiting(o, {})]
    if word in ("switch", "business", "change business"):
        return None, [await asyncio.to_thread(_businesses, db, mine)]
    if on_menus:                                        # the Anril admin chose taps only: no AI for this business
        return link, [await asyncio.to_thread(menus.main_menu, o, "I work with taps. Choose what you need:")]
    return link, await _typed(o, link, came)


def _last_kind(db, link_id: str) -> str | None:
    rows = (db.table(MESSAGES).select("kind").eq("link_id", link_id).eq("direction", "out")
            .order("created_at", desc=True).limit(1).execute().data or [])
    return rows[0]["kind"] if rows else None


def _awaiting(link: dict) -> dict | None:
    waiting = link.get("awaiting")
    until = links.parse(waiting.get("until")) if isinstance(waiting, dict) else None
    return waiting if until and until > links.now_utc() else None


def _wait(db, link_id: str, what: dict) -> None:
    links.set_awaiting(db, link_id, {**what, "until": (links.now_utc() + timedelta(minutes=AWAIT_MINUTES)).isoformat()})


def _businesses(db, mine: list[dict]) -> Say:
    if len(mine) == 1:
        return Say(f"This phone runs one business: *{business_name(db, mine[0]['tenant_id'])}*.")
    return Say("Which business?", rows=[(f"ow:biz:{link['id']}", business_name(db, link["tenant_id"]), "") for link in mine])


# ── taps ──────────────────────────────────────────────────────────────────────

async def _tap(db, value: str, mine: list[dict]) -> tuple[dict | None, list[Say]]:
    old = Say("That button is too old. Type *waiting* to see who needs a reply.")
    if not value.startswith("ow:"):
        return mine[0], [old]
    _, verb, *rest = value.split(":", 2)
    rest = rest[0] if rest else ""
    if verb == "show":
        says = []
        for link in mine:                               # each business's own name goes on its own alerts
            name = await asyncio.to_thread(business_name, db, link["tenant_id"]) if len(mine) > 1 else ""
            says += await alerts.show_now(db, link, name)
        o = Owner(db, mine[0]["tenant_id"], mine[0]["user_id"])
        return (None, says) if says else (mine[0], [await chats.who_is_waiting(o, {})])
    if verb == "biz":
        link = next((m for m in mine if m["id"] == rest), None)
        if not link:
            return None, [old]
        await asyncio.to_thread(links.pick, db, rest)
        return link, [Say("Okay, I'm working on this business now. Type *switch* to change.")]
    if verb == "pick":
        link = mine[0]
        return link, await _picked(Owner(db, link["tenant_id"], link["user_id"]), link, rest)
    if verb == "m":                                     # menus: taps work whichever mode the business is on
        link = mine[0]
        return link, await menus.tap(Owner(db, link["tenant_id"], link["user_id"]), link, rest, _change)
    name, _, row_id = rest.partition(":") if verb == "go" else ("", "", rest)
    if not _UUID.match(row_id):
        return mine[0], [old]
    if verb in ("y", "n", "u"):
        link = await asyncio.to_thread(_link_of, db, cards.CARDS, "link_id", row_id, mine, "id")
        if not link:
            return mine[0], [old]
        act = {"y": cards.yes, "n": cards.no, "u": cards.undo}[verb]
        return link, [await act(Owner(db, link["tenant_id"], link["user_id"]), link["id"], row_id)]
    table = "deals" if name == "order_ready" else "shop_order_requests" if name in REQUEST_TAPS else "leads"
    link = await asyncio.to_thread(_link_of, db, table, "tenant_id", row_id, mine, "tenant_id")
    if not link:
        return mine[0], [old]
    o = Owner(db, link["tenant_id"], link["user_id"])
    if link is not mine[0]:                             # what they type next is about this business
        await asyncio.to_thread(links.pick, db, link["id"])
    try:
        if verb == "chat":
            return link, [await asyncio.to_thread(chats.chat_card, o, row_id)]
        if verb == "reply":
            lead = await asyncio.to_thread(chats.get_lead, o, row_id)
            chats.check_can_reply(lead)
            await asyncio.to_thread(_wait, db, link["id"], {"kind": "reply", "lead_id": row_id})
            return link, [Say(f"Type your reply to {lead_label(lead)}. I'll show it to you before it goes. "
                              "Type *cancel* to stop.")]
        if verb == "go" and name in REQUEST_TAPS:
            from app.services import shop_accept
            out = await shop_accept.decide(db, link["tenant_id"], row_id, REQUEST_TAPS[name])
            if out["status"] == "accepted" and not out.get("told"):
                return link, [Say(REQUEST_UNTOLD)]
            return link, [Say(REQUEST_SAID.get(out["status"]) or old.text)]
        if verb == "go" and name in GO:
            step = await asyncio.to_thread(ACTIONS[name].prepare, o, {GO[name]: f"id:{row_id}"})
            return link, [await cards.run_now(o, link["id"], name, step)]
    except Exception as e:
        return link, [Say(_words(e))]
    return link, [old]


def _link_of(db, table: str, column: str, row_id: str, mine: list[dict], key: str) -> dict | None:
    """Which of this phone's own links the tapped thing belongs to. Someone else's is simply not found."""
    rows = db.table(table).select(column).eq("id", row_id).limit(1).execute().data or []
    return next((m for m in mine if rows and m[key] == rows[0][column]), None)


def _words(e: Exception) -> str:
    words = e.text if isinstance(e, Ask) else plain_error(e)
    if words is None:
        logger.error("owner_wa: failed while preparing a change", exc_info=e)
    return words or "Something went wrong. Nothing was changed. Please try again."


async def _picked(o: Owner, link: dict, value: str) -> list[Say]:
    """They tapped which item or customer they meant: the same request again, now with the exact one."""
    waiting = _awaiting(link)
    if not waiting or waiting["kind"] != "pick":
        return [Say("That list is too old. Please type it again.")]
    await asyncio.to_thread(links.set_awaiting, o.db, link["id"], None)
    calls = [(c["name"], dict(c["args"])) for c in waiting["calls"]]
    calls[waiting["at"]][1][waiting["param"]] = value
    return await _change(o, link, calls)


# ── typed requests ────────────────────────────────────────────────────────────

def _today_and_earlier(o: Owner, link: dict, came: Incoming) -> tuple[int, list[tuple[str, str]]]:
    from app.services.reports_common import IST, today_ist
    from datetime import datetime, time
    midnight = datetime.combine(today_ist(), time(0), tzinfo=IST).isoformat()
    sent = len(o.db.table(MESSAGES).select("id").eq("wa_id", came.wa_id).eq("kind", "text").eq("direction", "in")
               .gte("created_at", midnight).limit(TEXTS_A_DAY + 2).execute().data or [])
    since = (links.now_utc() - timedelta(minutes=EARLIER_MINUTES)).isoformat()
    rows = (o.db.table(MESSAGES).select("direction, kind, body").eq("link_id", link["id"]).in_("kind", ["text", "reply", "card"])
            .gte("created_at", since).order("created_at", desc=True).limit(EARLIER_MESSAGES + 1).execute().data or [])
    if rows and rows[0]["direction"] == "in":
        rows = rows[1:]                                 # the message being answered now
    return sent, [(r["direction"], send.cut(r.get("body") or "", 300)) for r in reversed(rows[:EARLIER_MESSAGES])]


async def _typed(o: Owner, link: dict, came: Incoming) -> list[Say]:
    sent, earlier = await asyncio.to_thread(_today_and_earlier, o, link, came)
    if sent > TEXTS_A_DAY:
        return [Say(f"That is {TEXTS_A_DAY} messages today, so I'll stop reading new ones until tomorrow. The buttons still "
                    "work, and everything is in Anril.")] if sent == TEXTS_A_DAY + 1 else []
    try:
        picked = await agent.pick(o, came.value[:1000], earlier)
    except agent.NoAi:
        return [Say(NO_AI)]
    says: list[Say] = []
    looks = [(n, a) for n, a in picked.actions if not ACTIONS[n].prepare]
    changes = [(n, a) for n, a in picked.actions if ACTIONS[n].prepare]
    for name, args in looks[:2]:
        try:
            says.append(await ACTIONS[name].run(o, args))
        except Exception as e:
            says.append(Say(_words(e)))
    if picked.report:
        try:
            says.append(Say(await agent.answer(o, came.value[:500], picked.report)))
        except Exception:
            logger.exception("owner_wa: a question was not answered")
            says.append(Say("I couldn't get that number just now. Please try again in a minute."))
    if changes:
        says += await _change(o, link, changes)
    if picked.question and not changes:
        says.append(Say(picked.question))
    return says or [Say(NOT_POSSIBLE)]


async def _change(o: Owner, link: dict, calls: list[tuple[str, dict]]) -> list[Say]:
    """Everything asked for in one message goes on one card. What can't be done is said, never dropped."""
    steps, problems = [], []
    for at, (name, args) in enumerate(calls):
        try:
            steps.append((name, await asyncio.to_thread(ACTIONS[name].prepare, o, args)))
        except Ask as ask:
            if ask.choices:
                await asyncio.to_thread(_wait, o.db, link["id"], {
                    "kind": "pick", "at": at, "param": ask.param, "calls": [{"name": n, "args": a} for n, a in calls]})
                return [Say(ask.text, rows=[(f"ow:pick:{v}", title, small) for v, title, small in ask.choices])]
            problems.append(ask.text)
        except Exception as e:
            problems.append(_words(e))
    says = [Say("\n".join(problems))] if problems else []
    return says + ([await cards.offer(o, link["id"], steps)] if steps else [])
