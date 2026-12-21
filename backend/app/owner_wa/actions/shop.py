"""Items, stock, prices and orders. They go through the Catalogue and Orders pages' own functions, so the
stock history, the Activity log and the customer's message are the same as a change made in Anril."""
import asyncio
import logging

from app.owner_wa.actions.base import (Action, Ask, Done, Owner, Refused, Step, find, number_param, paise,
                                       rupees, text_param, whole)
from app.owner_wa.links import digits
from app.owner_wa.send import Say
from app.services.fee_plans import fetch_all
from app.services.wa_identity import LABEL_COLUMNS, lead_label

logger = logging.getLogger(__name__)

ITEM = "id, name, price_paise, stock_quantity, item_type, status"
NOT_SHOP = ("property", "course")        # they have their own actions (listings.py)


# ── finding the item, and its size or colour ──────────────────────────────────

def _items(o: Owner) -> list[dict]:
    rows = fetch_all(lambda: o.db.table("catalog_items").select(ITEM).eq("tenant_id", o.tenant_id).order("id"))
    return [r for r in rows if r.get("item_type") not in NOT_SHOP]


def _count(n) -> str:
    return "not counted" if n is None else str(n)


def find_item(o: Owner, wanted: str | None) -> dict:
    return find(_items(o), wanted, what="item", param="item", name=lambda r: r.get("name") or "",
                detail=lambda r: f"{rupees(r['price_paise'])} · stock {_count(r.get('stock_quantity'))}"
                if r.get("price_paise") else f"stock {_count(r.get('stock_quantity'))}")


def _size(v: dict) -> str:
    return " ".join(str(x) for x in (v.get("size"), v.get("colour")) if x) or "one size"


def _variants(o: Owner, item_id: str) -> list[dict]:
    return (o.db.table("catalog_item_variants").select("id, size, colour, stock_quantity, price_paise").eq("tenant_id", o.tenant_id)
            .eq("catalog_item_id", item_id).limit(500).execute().data or [])


def _targets(o: Owner, item: dict, args: dict, *, all_sizes: bool) -> list[dict]:
    """What the number belongs to: the item, one size or colour, or (sold out only) every size."""
    variants = _variants(o, item["id"])
    if not variants:
        return [{"variant_id": None, "label": item["name"], "have": item.get("stock_quantity")}]
    if not (args.get("size") or "").strip():
        if all_sizes:
            return [_target(item, v) for v in variants]
        raise Ask(f"Which size or colour of {item['name']}?",
                  [(f"id:{v['id']}", _size(v), f"stock {_count(v.get('stock_quantity'))}") for v in variants], "size")
    return [_target(item, find(variants, args["size"], what="size or colour", param="size", name=_size))]


def _target(item: dict, v: dict) -> dict:
    return {"variant_id": v["id"], "label": f"{item['name']} ({_size(v)})", "have": int(v.get("stock_quantity") or 0)}


def _have_now(o: Owner, item_id: str, variant_id: str | None) -> int | None:
    table, row_id = ("catalog_item_variants", variant_id) if variant_id else ("catalog_items", item_id)
    rows = (o.db.table(table).select("stock_quantity").eq("id", row_id).eq("tenant_id", o.tenant_id)
            .limit(1).execute().data or [])
    if not rows:
        raise Refused("That item is not in your catalogue any more.")
    return rows[0].get("stock_quantity")


# ── stock ─────────────────────────────────────────────────────────────────────

def _stock_step(item: dict, targets: list[dict], to: int | None, word: str = "") -> Step:
    changing = [t for t in targets if t["have"] != to]
    if not changing:
        raise Refused(f"{targets[0]['label'] if len(targets) == 1 else item['name']} is already {word or _count(to)}.")
    lines = [f"{t['label']}: stock {_count(t['have'])} → {word or _count(to)}" for t in changing]
    return Step({"item_id": item["id"], "set": [{**t, "to": to} for t in changing]}, "\n".join(lines))


def prepare_sold_out(o: Owner, args: dict) -> Step:
    item = find_item(o, args.get("item"))
    return _stock_step(item, _targets(o, item, args, all_sizes=True), 0, "sold out")


def _was_never_counted(o: Owner, item_id: str) -> bool:
    return not (o.db.table("stock_movements").select("id").eq("tenant_id", o.tenant_id)
                .eq("catalog_item_id", item_id).limit(1).execute().data)


def prepare_back(o: Owner, args: dict) -> Step:
    item = find_item(o, args.get("item"))
    targets = _targets(o, item, args, all_sizes=False)
    if args.get("quantity") is not None:
        return _stock_step(item, targets, whole(args, "quantity", "the stock", low=1))
    target = targets[0]
    if target["have"] is None or target["have"] > 0:
        raise Refused(f"{target['label']} is already available (stock {_count(target['have'])}).")
    if target["variant_id"] is None and _was_never_counted(o, item["id"]):
        return _stock_step(item, targets, None, "available, not counted")   # food and services: it was never counted
    raise Ask(f"How many {target['label']} do you have now? For example: {item['name']} 20")


def prepare_set_stock(o: Owner, args: dict) -> Step:
    item = find_item(o, args.get("item"))
    to = whole(args, "quantity", "the stock")
    return _stock_step(item, _targets(o, item, args, all_sizes=False), to)


async def run_set(o: Owner, p: dict) -> Done:
    from app.routes.catalog import correct_stock, update_item
    now = {}
    for t in p["set"]:                                  # all of them first, so a refusal changes nothing
        have = now[t["variant_id"]] = await asyncio.to_thread(_have_now, o, p["item_id"], t["variant_id"])
        if have != t["have"] and t["to"] != 0:          # something sold meanwhile; "sold out" is right either way
            raise Refused(f"{t['label']} changed to {_count(have)} in the meantime. Please send it again.")
    done, undo = [], []
    for t in p["set"]:
        try:
            if t["to"] is None:
                await update_item(p["item_id"], {"stock_quantity": None}, o.tenant_id, o.ctx())
            else:
                body = {"to": t["to"], "why": p.get("why", "count_wrong"), **({"variant_id": t["variant_id"]} if t["variant_id"] else {})}
                await correct_stock(p["item_id"], body, o.tenant_id, o.ctx())
        except Exception as e:
            if not done:
                raise
            logger.warning("owner_wa: a size was not changed: %s", type(e).__name__)
            done.append(f"{t['label']}: NOT changed, please try that one again")
            continue
        done.append(f"{t['label']}: {'sold out' if t['to'] == 0 else 'available' if t['to'] is None else str(t['to']) + ' in stock'}")
        undo.append({**t, "have": t["to"], "to": now[t["variant_id"]]})
    return Done("\n".join(done), [{"name": "set_stock", "params": {"item_id": p["item_id"], "set": undo}}])


def prepare_restock(o: Owner, args: dict) -> Step:
    item = find_item(o, args.get("item"))
    add = whole(args, "quantity", "the new stock", low=1)
    target = _targets(o, item, args, all_sizes=False)[0]
    return Step({"item_id": item["id"], "variant_id": target["variant_id"], "label": target["label"], "add": add},
                f"{target['label']}: add {add} (stock {_count(target['have'])} → {int(target['have'] or 0) + add})")


async def run_restock(o: Owner, p: dict) -> Done:
    """Adds to whatever is there now, so a sale between the card and the Yes is never lost."""
    have = await asyncio.to_thread(_have_now, o, p["item_id"], p["variant_id"])
    to = int(have or 0) + p["add"]
    target = {"variant_id": p["variant_id"], "label": p["label"], "have": have, "to": to}
    return await run_set(o, {"item_id": p["item_id"], "set": [target], "why": "stock_in"})


# ── price ─────────────────────────────────────────────────────────────────────

def prepare_price(o: Owner, args: dict) -> Step:
    item = find_item(o, args.get("item"))
    to = paise(args, "rupees", "the price")
    if item.get("price_paise") == to:
        raise Refused(f"{item['name']} is already {rupees(to)}.")
    if any(v.get("price_paise") is not None for v in _variants(o, item["id"])):
        raise Refused(f"{item['name']} has its own price for some sizes. Please change it in Catalogue in Anril.")
    was = rupees(item["price_paise"]) if item.get("price_paise") is not None else "no price"
    return Step({"item_id": item["id"], "name": item["name"], "was": item.get("price_paise"), "to": to},
                f"{item['name']}: {was} → {rupees(to)}")


async def run_price(o: Owner, p: dict) -> Done:
    from app.routes.catalog import update_item
    rows = await asyncio.to_thread(lambda: o.db.table("catalog_items").select("price_paise").eq("id", p["item_id"])
                                   .eq("tenant_id", o.tenant_id).limit(1).execute().data or [])
    if not rows:
        raise Refused(f"{p['name']} is not in your catalogue any more.")
    if rows[0].get("price_paise") != p["was"]:
        raise Refused(f"The price of {p['name']} was changed in the meantime. Please send it again.")
    await update_item(p["item_id"], {"price_paise": p["to"]}, o.tenant_id, o.ctx())
    now = rupees(p["to"]) if p["to"] is not None else "without a price"
    return Done(f"{p['name']} is now {now}.", [{"name": "set_price", "params": {**p, "was": p["to"], "to": p["was"]}}])


# ── orders ────────────────────────────────────────────────────────────────────

ORDER = ("id, deal_number, order_code, stage, lead_id, total_paise, paid_paise, handover, delivery_status, "
         "shop_payment, cod_confirmed_at, created_at, work_stage, work_stage_pos")
OPEN_DELIVERY = (None, "none", "working", "ready", "shipped")
METHODS = {"cash": "cash", "upi": "UPI", "card": "card", "bank_transfer": "bank transfer"}


def _orders(o: Owner, limit: int = 300) -> list[dict]:
    """The latest orders that aren't cancelled, each with its customer."""
    rows = (o.db.table("deals").select(ORDER).eq("tenant_id", o.tenant_id).neq("stage", "lost")
            .order("created_at", desc=True).limit(limit).execute().data or [])
    ids = list({r["lead_id"] for r in rows if r.get("lead_id")})
    leads: dict[str, dict] = {}
    for i in range(0, len(ids), 100):
        for lead in (o.db.table("leads").select(f"id, {LABEL_COLUMNS}").eq("tenant_id", o.tenant_id)
                     .in_("id", ids[i:i + 100]).execute().data or []):
            leads[lead["id"]] = lead
    return [{**r, "who": lead_label(leads.get(r.get("lead_id")))} for r in rows]


def _label(order: dict) -> str:
    from app.services.deals import order_code
    return order_code(order)


def _owed(order: dict) -> int:
    from app.services.deals import balance_paise
    return balance_paise(order)


def _is_open(order: dict) -> bool:
    return _owed(order) > 0 or (order.get("delivery_status") in OPEN_DELIVERY and order.get("handover") != "taken")


def find_order(o: Owner, wanted: str | None) -> dict:
    """By order number ("1043", "AST-1043"), else by the customer's name among orders still open."""
    wanted = (wanted or "").strip()
    rows = _orders(o)
    number = digits(wanted)
    if number and not wanted.startswith("id:") and len(number) <= 7:
        hits = [r for r in rows if int(r.get("deal_number") or 0) == int(number)]
        if hits:
            return hits[0]
        if not any(c.isalpha() for c in wanted):        # "Ravi 2" is a customer, not order 2
            raise Ask(f"I can't find order {wanted[:30]}. Please check the number.")
    if not wanted.startswith("id:"):
        rows = [r for r in rows if _is_open(r)]
    return find(rows, wanted, what="order", param="order", name=lambda r: r["who"],
                detail=lambda r: f"{_label(r)} · {rupees(r.get('total_paise'))}")


def _told(message: dict | None, who: str) -> str:
    """What really happened to the customer's message, never just "they were told"."""
    if not message:
        return ""
    if message.get("sent"):
        return f" {who} has been told on WhatsApp."
    why = {"no_phone": "there is no phone number", "blocked": "they are blocked", "opted_out": "they asked for no messages",
           "whatsapp_not_connected": "WhatsApp is not connected"}.get(message.get("reason") or "", "WhatsApp didn't take the message")
    return f" {who} was NOT told: {why}."


MOVES = {"ready": "ready", "shipped": "sent by courier", "delivered": "delivered"}


def _prepare_move(to: str):
    def prepare(o: Owner, args: dict) -> Step:
        order = find_order(o, args.get("order"))
        have = order.get("delivery_status") or "none"
        if have == to or have == "delivered" or order.get("handover") == "taken":
            raise Refused(f"Order {_label(order)} is already {MOVES.get(have, 'with the customer')}.")
        courier, tracking = (args.get("courier") or "").strip()[:60], (args.get("tracking_id") or "").strip()[:80]
        if to == "shipped" and not courier:
            raise Ask(f"Which courier is taking order {_label(order)}? For example: {_label(order)} sent by DTDC 12345")
        by = f" with {courier}" + (f", tracking {tracking}" if tracking else "") if to == "shipped" else ""
        return Step({"order_id": order["id"], "label": _label(order), "who": order["who"], "have": have, "to": to,
                     "courier": courier or None, "tracking_id": tracking or None},
                    f"Order {_label(order)} ({order['who']}, {rupees(order.get('total_paise'))}): {MOVES[to]}{by}. "
                    f"{order['who']} gets a WhatsApp message.")
    return prepare


async def run_move(o: Owner, p: dict) -> Done:
    from app.services import orders
    from app.services.actor import sender_fields
    now = await asyncio.to_thread(orders._load, o.db, o.tenant_id, p["order_id"])
    if (now.get("delivery_status") or "none") != p["have"]:
        raise Refused(f"Order {p['label']} was moved on in the meantime. Nothing was changed or sent.")
    out = await orders.move_delivery(o.db, o.tenant_id, p["order_id"], p["to"], courier=p["courier"],
                                     tracking_id=p["tracking_id"], user_id=o.user_id, sender=sender_fields(o.db, o.ctx()))
    return Done(f"Order {p['label']} is {MOVES[p['to']]}." + _told(out.get("message"), p["who"]))


def _stages(o: Owner) -> list[dict]:
    from app.services import orders
    return orders.order_settings(o.tenant_id)["stages"]


def prepare_stage(o: Owner, args: dict) -> Step:
    """To the named stage (Order settings), else the next one."""
    from app.services import order_stages
    order, stages = find_order(o, args.get("order")), _stages(o)
    have = order.get("delivery_status") or "none"
    if have not in ("none", "working") or order.get("handover") == "taken":
        raise Refused(f"Order {_label(order)} is already {MOVES.get(have, 'with the customer')}.")
    now = order_stages.current(order, stages)
    wanted = (args.get("stage") or "").strip() or (now["next"] if now else stages[0]["name"])
    if not wanted:
        raise Refused(f"Order {_label(order)} is at its last stage, {now['name']}. Mark it ready next.")
    stage = next((s for s in stages if order_stages.key_of(s["name"]) == order_stages.key_of(wanted)), None)
    if not stage:
        raise Ask(f"Which stage is order {_label(order)} at? {', '.join(s['name'] for s in stages)}.")
    if now and now["name"] == stage["name"]:
        raise Refused(f"Order {_label(order)} is already at {stage['name']}.")
    move = f"{now['name']} → {stage['name']}" if now else stage["name"]
    told = f" {order['who']} gets a WhatsApp message." if stage["tell_customer"] else ""
    return Step({"order_id": order["id"], "label": _label(order), "who": order["who"],
                 "have": now["name"] if now else None, "to": stage["name"]},
                f"Order {_label(order)} ({order['who']}): {move}.{told}")


async def run_stage(o: Owner, p: dict) -> Done:
    from app.services import order_stages, orders
    from app.services.actor import sender_fields
    row = await asyncio.to_thread(orders._load, o.db, o.tenant_id, p["order_id"])
    now = order_stages.current(row, await asyncio.to_thread(_stages, o))
    if (row.get("delivery_status") or "none") not in ("none", "working") or (now["name"] if now else None) != p["have"]:
        raise Refused(f"Order {p['label']} was moved on in the meantime. Nothing was changed or sent.")
    out = await orders.move_delivery(o.db, o.tenant_id, p["order_id"], "working", stage=p["to"], user_id=o.user_id,
                                     sender=sender_fields(o.db, o.ctx()))
    return Done(f"Order {p['label']} is now at {p['to']}." + _told(out.get("message"), p["who"]))


def prepare_paid(o: Owner, args: dict) -> Step:
    order = find_order(o, args.get("order"))
    owed = _owed(order)
    if owed <= 0:
        raise Refused(f"Order {_label(order)} is already paid.")
    amount = paise(args, "rupees", "the payment") if args.get("rupees") is not None else owed
    if amount > owed:
        raise Refused(f"Only {rupees(owed)} is left to pay on order {_label(order)}.")
    method = args.get("method") if args.get("method") in METHODS else "cash"
    left = f", {rupees(owed - amount)} still to pay" if amount < owed else ", fully paid"
    return Step({"order_id": order["id"], "label": _label(order), "owed": owed, "amount": amount, "method": method},
                f"Order {_label(order)} ({order['who']}): {rupees(amount)} received by {METHODS[method]}{left}")


async def run_paid(o: Owner, p: dict) -> Done:
    from app.services import orders
    now = await asyncio.to_thread(orders._load, o.db, o.tenant_id, p["order_id"])
    if _owed(now) != p["owed"]:
        raise Refused(f"Someone else recorded a payment on order {p['label']} in the meantime. Please check it first.")
    await orders.take_payment(o.db, o.tenant_id, p["order_id"], p["amount"], p["method"], user_id=o.user_id)
    return Done(f"{rupees(p['amount'])} recorded on order {p['label']}.")


def _prepare_ask_money(kind: str):
    def prepare(o: Owner, args: dict) -> Step:
        order = find_order(o, args.get("order"))
        if _owed(order) <= 0:
            raise Refused(f"Order {_label(order)} is already paid.")
        word = "a payment reminder" if kind == "reminder" else "a payment link"
        return Step({"order_id": order["id"], "label": _label(order), "who": order["who"], "kind": kind},
                    f"Send {order['who']} {word} for {rupees(_owed(order))} (order {_label(order)})")
    return prepare


async def run_ask_money(o: Owner, p: dict) -> Done:
    from app.services import orders
    from app.services.actor import sender_fields
    out = await orders.send_pay_link(o.db, o.tenant_id, p["order_id"], kind=p["kind"], user_id=o.user_id,
                                     sender=sender_fields(o.db, o.ctx()))
    what = "Reminder" if p["kind"] == "reminder" else "Payment link"
    return Done(f"{what} for order {p['label']}." + _told(out, p["who"]))


async def open_orders(o: Owner, _args: dict) -> Say:
    """Orders a person still has to pack, send or collect money for."""
    def read() -> Say:
        rows = [r for r in _orders(o) if _is_open(r) and r.get("stage") in ("won", "awaiting_payment")]
        if not rows:
            return Say("No open orders. 👍")
        from app.services import order_stages
        lines, stages = [], _stages(o)
        for r in rows[:10]:
            state = {"ready": "ready", "shipped": "on the way", "delivered": "delivered"}.get(
                r.get("delivery_status"), order_stages.for_customer(r, stages) or "to pack")
            lines.append(f"{_label(r)} · {r['who']} · {rupees(r.get('total_paise'))} · {state}"
                         + (f" · {rupees(_owed(r))} to collect" if _owed(r) else " · paid"))
        more = f"\n…and {len(rows) - 10} more in Orders." if len(rows) > 10 else ""
        return Say(f"{len(rows)} open order{'s' if len(rows) != 1 else ''}:\n" + "\n".join(lines) + more)
    return await asyncio.to_thread(read)


THE_ITEM = text_param("The item's name, exactly as the owner wrote it, in English letters")
THE_SIZE = text_param("Size or colour, only if the owner said one")
THE_ORDER = text_param("The order number, or the customer's name")

ACTIONS = [
    Action("mark_sold_out", "An item is finished, over or sold out.", run_set, prepare_sold_out,
           {"item": THE_ITEM, "size": THE_SIZE}, ("item",), "stock"),
    Action("back_in_stock", "A sold-out item is available again.", run_set, prepare_back,
           {"item": THE_ITEM, "size": THE_SIZE, "quantity": number_param("How many, only if the owner said a number")},
           ("item",), "stock"),
    Action("set_stock", "The exact number of an item in stock now.", run_set, prepare_set_stock,
           {"item": THE_ITEM, "size": THE_SIZE, "quantity": number_param("How many there are now")}, ("item", "quantity"), "stock"),
    Action("add_stock", "New stock arrived: add this many to what is there.", run_restock, prepare_restock,
           {"item": THE_ITEM, "size": THE_SIZE, "quantity": number_param("How many arrived")}, ("item", "quantity"), "stock"),
    Action("set_price", "Change an item's price.", run_price, prepare_price,
           {"item": THE_ITEM, "rupees": number_param("The new price in rupees")}, ("item", "rupees"), "stock"),
    Action("open_orders", "List orders still to pack, send or collect money for.", open_orders, part="orders"),
    Action("order_ready", "An order is packed or ready. The customer is told.", run_move, _prepare_move("ready"),
           {"order": THE_ORDER}, ("order",), "orders"),
    Action("order_shipped", "An order was given to a courier. The customer is told.", run_move, _prepare_move("shipped"),
           {"order": THE_ORDER, "courier": text_param("The courier's name"), "tracking_id": text_param("Tracking number, if given")},
           ("order",), "orders"),
    Action("order_delivered", "An order reached the customer. The customer is told.", run_move, _prepare_move("delivered"),
           {"order": THE_ORDER}, ("order",), "orders"),
    Action("order_stage", "An order moved to its next work stage, or to the stage the owner names.", run_stage, prepare_stage,
           {"order": THE_ORDER, "stage": text_param("The stage's name, only if the owner said one")}, ("order",), "stages"),
    Action("payment_received", "The customer paid the shop directly for an order.", run_paid, prepare_paid,
           {"order": THE_ORDER, "rupees": number_param("Only if the owner said an amount"),
            "method": {"type": "string", "enum": list(METHODS), "description": "How they paid. cash if not said."}},
           ("order",), "orders"),
    Action("send_pay_link", "Send the customer a link to pay for an order.", run_ask_money, _prepare_ask_money("pay_link"),
           {"order": THE_ORDER}, ("order",), "orders"),
    Action("payment_reminder", "Remind the customer to pay for an order.", run_ask_money, _prepare_ask_money("reminder"),
           {"order": THE_ORDER}, ("order",), "orders"),
]
