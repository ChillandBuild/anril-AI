"""One change on one card: shown with Yes / No, run once, and undone if it can be.

    open ──Yes──> running ──> done ──Undo──> undone
      └──No──> no   └──> failed        (a newer card, or 30 minutes, closes an open one)

The status moves in one conditional update, so two taps (or WhatsApp sending a tap twice) run it once."""
import asyncio
import logging
from datetime import timedelta

from app.owner_wa import links
from app.owner_wa.actions import check, runner
from app.owner_wa.actions.base import Done, Owner, Step, acting_user, plain_error
from app.owner_wa.send import Say

logger = logging.getLogger(__name__)

CARDS = "owner_wa_actions"
OPEN_MINUTES, UNDO_MINUTES = 30, 30
FAILED = "Something went wrong, so I can't be sure this was done. Please check it in Anril."


def _rows(result) -> list[dict]:
    return (result.data if result else None) or []


def _save(o: Owner, link_id: str, steps: list[tuple[str, Step]], status: str) -> dict:
    now = links.now_utc()
    (o.db.table(CARDS).update({"status": "replaced", "decided_at": now.isoformat()}).eq("link_id", link_id)
     .eq("status", "open").execute())
    return _rows(o.db.table(CARDS).insert({
        "tenant_id": o.tenant_id, "link_id": link_id, "user_id": o.user_id, "status": status,
        "steps": [{"name": name, "params": s.params, "line": s.line} for name, s in steps],
        "expires_at": (now + timedelta(minutes=OPEN_MINUTES)).isoformat(),
    }).execute())[0]


async def offer(o: Owner, link_id: str, steps: list[tuple[str, Step]]) -> Say:
    """Nothing has changed yet: this is the question."""
    card = await asyncio.to_thread(_save, o, link_id, steps, "open")
    lines = [s.line for _, s in steps]
    body = lines[0] if len(lines) == 1 else "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1))
    return Say(f"{body}\n\nShall I do {'this' if len(lines) == 1 else f'these {len(lines)}'}?",
               buttons=[(f"ow:y:{card['id']}", "Yes"), (f"ow:n:{card['id']}", "No")], kind="card")


async def run_now(o: Owner, link_id: str, name: str, step: Step) -> Say:
    """A button that says exactly what it does ("Mark ready") is its own yes."""
    return await _run(o, await asyncio.to_thread(_save, o, link_id, [(name, step)], "running"))


def latest(o: Owner, link_id: str, status: str) -> dict | None:
    rows = _rows(o.db.table(CARDS).select("*").eq("link_id", link_id).eq("status", status)
                 .order("created_at", desc=True).limit(1).execute())
    return rows[0] if rows else None


def _take(o: Owner, link_id: str, card_id: str, frm: str, to: str) -> dict | None:
    """Move one card on, only from the state it must be in and only for this phone's own business."""
    rows = _rows(o.db.table(CARDS).update({"status": to, "decided_at": links.now_utc().isoformat()})
                 .eq("id", card_id).eq("link_id", link_id).eq("tenant_id", o.tenant_id).eq("user_id", o.user_id)
                 .eq("status", frm).execute())
    return rows[0] if rows else None


def _state(o: Owner, link_id: str, card_id: str) -> str | None:
    rows = _rows(o.db.table(CARDS).select("status").eq("id", card_id).eq("link_id", link_id).limit(1).execute())
    return rows[0]["status"] if rows else None


_CLOSED = {"done": "That is already done.", "running": "I'm doing that now. If nothing comes back in a minute, please check it in Anril.", "no": "You said no to that one, so nothing was changed.",
           "replaced": "You sent something newer after that, so I left it. Please send it again if you still want it.",
           "undone": "That was already undone.", "failed": FAILED}


async def yes(o: Owner, link_id: str, card_id: str) -> Say:
    card = await asyncio.to_thread(_take, o, link_id, card_id, "open", "running")
    if not card:
        return Say(_CLOSED.get(await asyncio.to_thread(_state, o, link_id, card_id) or "", "That is too old now. Please send it again."))
    expires = links.parse(card["expires_at"])
    if not expires or expires < links.now_utc():
        await asyncio.to_thread(_finish, o, card, "expired", "", None)
        return Say("That was more than 30 minutes ago, so I didn't do it. Please send it again.")
    return await _run(o, card)


async def no(o: Owner, link_id: str, card_id: str) -> Say:
    card = await asyncio.to_thread(_take, o, link_id, card_id, "open", "no")
    if card:
        return Say("Okay, nothing was changed.")
    return Say(_CLOSED.get(await asyncio.to_thread(_state, o, link_id, card_id) or "", "Okay, nothing was changed."))


def _finish(o: Owner, card: dict, status: str, result: str, undo: list[dict] | None) -> None:
    (o.db.table(CARDS).update({"status": status, "result": result[:2000], "undo": undo})
     .eq("id", card["id"]).eq("tenant_id", o.tenant_id).execute())


async def _step(o: Owner, step: dict) -> tuple[bool, Done]:
    run = runner(step["name"])
    if not run:
        return False, Done("I can't do that any more.")
    try:
        check(o, step["name"])                          # the role may have changed since the card was shown
        return True, await run(o, step["params"])
    except Exception as e:
        words = plain_error(e)
        if words is None:
            logger.exception("owner_wa: %s failed for tenant %s", step["name"], o.tenant_id)
        return False, Done(words or FAILED)


async def _run(o: Owner, card: dict) -> Say:
    """Every step is tried, and each one's own outcome is reported."""
    token = acting_user.set(o.user_id)
    try:
        results = [await _step(o, s) for s in card["steps"]]
    finally:
        acting_user.reset(token)
    many = len(results) > 1
    text = "\n".join((("✅ " if ok else "❌ ") if many or ok else "") + d.text for ok, d in results)
    done = [d for ok, d in results if ok]
    # Undo only when all that was done can be put back; the last change is put back first.
    undo = [u for d in reversed(done) for u in d.undo or []] if done and all(d.undo for d in done) else None
    await asyncio.to_thread(_finish, o, card, "done" if done else "failed", text, undo)
    await asyncio.to_thread(_audit, o, "owner_wa.change" if done else "owner_wa.failed",
                            {"actions": [s["name"] for s in card["steps"]], "result": text[:500]})
    return Say(text, buttons=[(f"ow:u:{card['id']}", "Undo")] if undo else [])


async def undo(o: Owner, link_id: str, card_id: str) -> Say:
    card = await asyncio.to_thread(_take, o, link_id, card_id, "done", "undone")
    if not card:
        return Say(_CLOSED["undone"] if await asyncio.to_thread(_state, o, link_id, card_id) == "undone" else "There is nothing to undo.")
    made = links.parse(card["created_at"])
    late = not made or links.now_utc() - made > timedelta(minutes=OPEN_MINUTES + UNDO_MINUTES)
    if late or not card.get("undo"):
        await asyncio.to_thread(_finish, o, card, "done", card.get("result") or "", card.get("undo"))
        return Say("That is too old to undo. Please send the change you want." if late else "That one can't be undone.")
    token = acting_user.set(o.user_id)
    try:
        results = [await _step(o, s) for s in card["undo"]]
    finally:
        acting_user.reset(token)
    text = "\n".join(("↩️ " if ok else "❌ ") + d.text for ok, d in results)
    await asyncio.to_thread(_finish, o, card, "undone" if any(ok for ok, _ in results) else "done", text, None)
    await asyncio.to_thread(_audit, o, "owner_wa.undo", {"result": text[:500]})
    return Say(text)


def _audit(o: Owner, action: str, metadata: dict) -> None:
    from app.services.audit_log import record_audit_event
    record_audit_event(o.db, tenant_id=o.tenant_id, actor_user_id=o.user_id, actor_role=o.ctx()["role"], action=action,
                       target_type="owner_whatsapp", target_id=None, metadata=metadata)
