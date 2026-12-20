"""Ordering inside the WhatsApp chat (Part 2), for a business the Anril team moved to In chat
(shop_settings.order_mode == "chat"). Any kind of business that sells items: a bookshop, pharmacy, saree shop.

    View catalogue -> categories (more than 9 items) -> items, 9 a page + More -> size -> how many -> cart

Every tap id starts with "shop:" so routes/webhook.py hands it to shop_chat.handle, which sends it here:
    shop:p:<page>:<category>   a page of items ("" = all; shop:cat:<category> = its first page)
    shop:item:<item>           an item: its sizes, or how many
    shop:var:<item>:<variant>  a size: how many
    shop:qty:<item>:<variant|->:<n>   put n in the cart (0 takes the line out)
    shop:cart / shop:edit / shop:line:<item>:<variant|->   the cart, the lines to change, one line's how many
A typed message reaches here only while the customer is browsing (shop_carts.chat_state, 2 hours), and only an
item name is answered: anything else goes back to the normal reply, so no AI is spent on finding items.
Every item is read through the business's own tenant_id: another business's id is "not available"."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from app.services import meta_catalog, meta_cloud, shop_cart, shop_catalog, shop_cod
from app.services.deals import _rupees
from app.services.shop_settings import ShopError

logger = logging.getLogger(__name__)

PAGE = 9
STATE_TTL = timedelta(hours=2)
TITLE_MAX, DESC_MAX = 24, 72
NO_VARIANT = "-"


# ── what is in stock ─────────────────────────────────────────────────────────

def _in_stock(db, tenant_id: str) -> list[dict]:
    """Ready products a customer can buy now, A to Z: {id, name, price_paise, category}. One read of each table."""
    items = shop_catalog._ready_products(db, tenant_id)
    variants = shop_catalog.variants_of(db, tenant_id, [i["id"] for i in items])
    holds = shop_catalog._holds(db, tenant_id)
    live = shop_catalog.offers(db, tenant_id, [i["id"] for i in items])
    out = []
    for i in items:
        vs = variants.get(i["id"], [])
        _, sold_out = shop_catalog._stock_view(i, vs, holds)
        if sold_out:
            continue
        out.append({"id": i["id"], "name": str(i.get("name") or "Item"),
                    "price_paise": min(live.price(i, v).now_paise for v in vs or [None]),
                    "category": str((i.get("attributes") or {}).get("category") or "")})
    return sorted(out, key=lambda r: r["name"].lower())


def _sizes(db, tenant_id: str, item_id: str) -> list[dict]:
    """The item's sizes / colours that are not sold out."""
    out = []
    for v in shop_catalog.variants_of(db, tenant_id, [item_id]).get(item_id, []):
        left = shop_catalog.available(db, tenant_id, item_id, v["id"])
        if left is None or left > 0:
            out.append(v)
    return out


def _variant_label(v: dict | None) -> str:
    return " / ".join(p for p in ((v or {}).get("size"), (v or {}).get("colour")) if p) if v else ""


# ── where the customer is ────────────────────────────────────────────────────

def state(db, tenant_id: str, lead_id: str) -> dict:
    """The chat order's step, or {} when there is none, it is older than 2 hours, or it can't be read."""
    try:
        rows = (db.table("shop_carts").select("chat_state, chat_state_at").eq("tenant_id", tenant_id)
                .eq("lead_id", lead_id).limit(1).execute().data or [])
    except Exception as e:
        logger.warning("chat shop: state not read: %s", e)
        return {}
    if not rows or not isinstance(rows[0].get("chat_state"), dict):
        return {}
    try:
        at = datetime.fromisoformat(str(rows[0].get("chat_state_at")).replace("Z", "+00:00"))
    except ValueError:
        return {}
    return rows[0]["chat_state"] if datetime.now(timezone.utc) - at < STATE_TTL else {}


def set_state(db, tenant_id: str, lead_id: str, value: dict | None) -> None:
    db.table("shop_carts").upsert({"tenant_id": tenant_id, "lead_id": lead_id, "chat_state": value,
                                   "chat_state_at": datetime.now(timezone.utc).isoformat()},
                                  on_conflict="tenant_id,lead_id").execute()


# ── sending ──────────────────────────────────────────────────────────────────

def _row(row_id: str, title: str, desc: str = "") -> dict:
    """A list row: a name too long for the 24-letter title goes whole into the second line."""
    title = " ".join(title.split()) or "Item"
    if len(title) > TITLE_MAX:
        desc = (title + (" · " + desc if desc else ""))
        title = title[:TITLE_MAX - 1].rstrip() + "…"
    row = {"id": row_id, "title": title}
    if desc:
        row["description"] = desc if len(desc) <= DESC_MAX else desc[:DESC_MAX - 1].rstrip() + "…"
    return row


async def _list(db, tenant_id: str, lead_id: str, phone: str, body: str, button: str, rows: list[dict]) -> bool:
    try:
        resp = await meta_cloud.send_list_message(phone, body[:1024], button, [{"title": "Choose", "rows": rows[:10]}],
                                                  tenant_id=tenant_id)
        shop_cod._log(db, tenant_id, lead_id, body, shop_cod._sid(resp))
    except Exception as e:
        logger.warning("chat shop: list not sent: %s", e)
    return True     # the tap was ours either way: it must never fall through to the AI


async def _buttons(db, tenant_id: str, lead_id: str, phone: str, body: str, buttons: list[tuple[str, str]],
                   *, strict: bool = False) -> bool:
    """strict: raise when WhatsApp refuses, for a send the owner (not a customer tap) made happen."""
    try:
        resp = await meta_cloud.send_interactive_buttons(phone, body[:1024], [{"id": i, "title": t} for i, t in buttons],
                                                         tenant_id=tenant_id)
        shop_cod._log(db, tenant_id, lead_id, body, shop_cod._sid(resp))
    except Exception as e:
        logger.warning("chat shop: buttons not sent: %s", e)
        if strict:
            raise
    return True


async def _say(db, tenant_id: str, lead_id: str, phone: str, body: str) -> bool:
    await shop_cod._send_text(db, tenant_id, lead_id, phone, body)
    return True


# ── screens ──────────────────────────────────────────────────────────────────

async def catalogue(db, tenant_id: str, lead_id: str, phone: str, settings: dict) -> bool:
    """View catalogue: WhatsApp's own catalogue when the business's WhatsApp catalogue is on (a failed send falls
    back to the lists); else the categories when there are more than 9 items and the owner made categories, else items."""
    set_state(db, tenant_id, lead_id, {"step": "browse"})
    if _whatsapp_catalogue_on(tenant_id):
        body = "Tap View catalog, add what you need to the cart and send it here. Or type an item's name."
        try:
            resp = await meta_cloud.send_catalog_link(phone, body, tenant_id=tenant_id)
            shop_cod._log(db, tenant_id, lead_id, body, shop_cod._sid(resp))
            return True
        except Exception as e:
            logger.warning("chat shop: WhatsApp catalogue not sent, showing the lists: %s", e)
    items = _in_stock(db, tenant_id)
    if not items:
        return await _say(db, tenant_id, lead_id, phone, "Sorry, nothing is available to order right now.")
    used = {i["category"] for i in items}
    cats = [c for c in (settings.get("categories") or []) if c in used]
    if len(items) <= PAGE or not cats:
        return await _page(db, tenant_id, lead_id, phone, items, "", 0)
    rows = [_row(f"shop:p:0:{c}", c) for c in cats[:PAGE]]
    if any(i["category"] not in cats[:PAGE] for i in items):
        rows.append(_row("shop:p:0:", "All items"))
    return await _list(db, tenant_id, lead_id, phone, "What would you like to see? Or type an item's name.",
                       "Categories", rows)


async def _page(db, tenant_id: str, lead_id: str, phone: str, items: list[dict], category: str, page: int) -> bool:
    shown = items[page * PAGE:(page + 1) * PAGE]
    if not shown:
        return await catalogue_again(db, tenant_id, lead_id, phone)
    rows = [_row(f"shop:item:{i['id']}", i["name"], _rupees(i["price_paise"])) for i in shown]
    if len(items) > (page + 1) * PAGE:
        rows.append(_row(f"shop:p:{page + 1}:{category}", "More", "The next items"))
    body = f"{category or 'Our items'}: tap one to add it. Or type an item's name."
    return await _list(db, tenant_id, lead_id, phone, body, "Items", rows)


async def catalogue_again(db, tenant_id: str, lead_id: str, phone: str) -> bool:
    from app.services.shop_settings import get_shop_settings
    return await catalogue(db, tenant_id, lead_id, phone, get_shop_settings(tenant_id))


async def items(db, tenant_id: str, lead_id: str, phone: str, category: str, page: int) -> bool:
    set_state(db, tenant_id, lead_id, {"step": "browse"})
    found = [i for i in _in_stock(db, tenant_id) if not category or i["category"] == category]
    return await _page(db, tenant_id, lead_id, phone, found, category, max(page, 0))


async def item(db, tenant_id: str, lead_id: str, phone: str, item_id: str) -> bool:
    """An item: its sizes first if it has any, else how many."""
    found = shop_catalog.ready_item(db, tenant_id, item_id)
    if not found:
        return await _say(db, tenant_id, lead_id, phone, "Sorry, that item is not available right now.")
    if shop_catalog.variants_of(db, tenant_id, [item_id]).get(item_id):
        sizes = _sizes(db, tenant_id, item_id)
        if not sizes:
            return await _say(db, tenant_id, lead_id, phone, f"Sorry, {found['name']} is sold out.")
        live = shop_catalog.offers(db, tenant_id, [item_id])
        rows = [_row(f"shop:var:{item_id}:{v['id']}", _variant_label(v) or "Option",
                     _rupees(live.price(found, v).now_paise)) for v in sizes[:10]]
        return await _list(db, tenant_id, lead_id, phone, f"{found['name']}: which one?", "Choose", rows)
    return await how_many(db, tenant_id, lead_id, phone, found, None)


async def how_many(db, tenant_id: str, lead_id: str, phone: str, found: dict, variant: dict | None,
                   *, remove: bool = False) -> bool:
    vid = variant["id"] if variant else None
    left = shop_catalog.available(db, tenant_id, found["id"], vid)
    cap = shop_cart.MAX_QTY if left is None else min(shop_cart.MAX_QTY, left)
    if cap <= 0:
        return await _say(db, tenant_id, lead_id, phone, f"Sorry, {found['name']} is sold out.")
    key = f"shop:qty:{found['id']}:{vid or NO_VARIANT}"
    rows = ([_row(f"{key}:0", "Remove", "Take it out of the cart")] if remove else [])
    rows += [_row(f"{key}:{n}", str(n)) for n in range(1, cap + 1)][:10 - len(rows)]
    name = found["name"] + (f" ({_variant_label(variant)})" if variant else "")
    price = _rupees(shop_catalog.price(db, tenant_id, found, variant).now_paise)
    return await _list(db, tenant_id, lead_id, phone, f"{name}, {price} each. How many?", "How many", rows)


# ── the cart ─────────────────────────────────────────────────────────────────

def _variant(db, tenant_id: str, item_id: str, variant_id: str | None) -> dict | None:
    if not variant_id:
        return None
    return next((v for v in shop_catalog.variants_of(db, tenant_id, [item_id]).get(item_id, [])
                 if v["id"] == variant_id), None)


async def put(db, tenant_id: str, lead_id: str, phone: str, item_id: str, variant_id: str | None, qty: int,
              settings: dict) -> bool:
    """Set the line to qty (0 takes it out), then show what the cart now holds. shop_cart checks the item is this
    business's, Ready, the size is its own and the stock is there."""
    try:
        shop_cart.set_line(db, tenant_id, lead_id, item_id, variant_id, qty)
    except ShopError as e:
        return await _say(db, tenant_id, lead_id, phone, f"Sorry: {e}")
    set_state(db, tenant_id, lead_id, {"step": "browse"})
    if qty <= 0:
        return await cart(db, tenant_id, lead_id, phone, settings)
    found = shop_catalog.ready_item(db, tenant_id, item_id) or {"name": "Item"}
    variant = _variant(db, tenant_id, item_id, variant_id)
    name = found["name"] + (f" ({_variant_label(variant)})" if variant else "")
    price = _rupees(qty * shop_catalog.price(db, tenant_id, found, variant).now_paise) if found.get("id") else ""
    body = f"Added {qty} × {name}{' = ' + price if price else ''}.\n\n{_cart_text(db, tenant_id, lead_id, settings)}"
    return await _buttons(db, tenant_id, lead_id, phone, body,
                          [("shop:order", "Order"), ("shop:catalogue", "Add more"), ("shop:cart", "View cart")])


BODY_MAX = 1024     # WhatsApp's limit on a message body


def _cart_text(db, tenant_id: str, lead_id: str, settings: dict, room: int = BODY_MAX, view: dict | None = None) -> str:
    """The cart, at most `room` characters: lines that don't fit become "…and N more items", so a long cart never
    pushes the total or the question after it past WhatsApp's limit."""
    view = view or shop_cart.view(db, tenant_id, lead_id, settings)
    if not view["lines"]:
        return "Your cart is empty."
    lines = [f"{ln['qty']} × {ln['name']}{' (' + ln['label'] + ')' if ln['label'] else ''} · "
             f"{_rupees(ln['qty'] * ln['unit_price_paise'])}" for ln in view["lines"]]
    head, tail = "Your cart:", f"Items: {_rupees(view.get('items_paise') or 0)}"
    shown = list(lines)
    while shown and len("\n".join([head, *shown, "…and 99 more items", tail])) > room:
        shown.pop()
    if len(shown) < len(lines):
        more = len(lines) - len(shown)
        shown.append(f"…and {more} more {'item' if more == 1 else 'items'}")
    return "\n".join([head, *shown, tail])


async def cart(db, tenant_id: str, lead_id: str, phone: str, settings: dict) -> bool:
    if not shop_cart.get_lines(db, tenant_id, lead_id):
        return await _buttons(db, tenant_id, lead_id, phone, "Your cart is empty.", [("shop:catalogue", "View catalogue")])
    return await _buttons(db, tenant_id, lead_id, phone, _cart_text(db, tenant_id, lead_id, settings),
                          [("shop:order", "Order"), ("shop:catalogue", "Add more"), ("shop:edit", "Change cart")])


async def edit(db, tenant_id: str, lead_id: str, phone: str, settings: dict) -> bool:
    """The cart's lines as a list: tap one to change how many or remove it."""
    view = shop_cart.view(db, tenant_id, lead_id, settings)
    if not view["lines"]:
        return await cart(db, tenant_id, lead_id, phone, settings)
    rows = [_row(f"shop:line:{ln['item_id']}:{ln.get('variant_id') or NO_VARIANT}", ln["name"],
                 f"{ln['label'] + ' · ' if ln['label'] else ''}{ln['qty']} in cart") for ln in view["lines"]][:10]
    return await _list(db, tenant_id, lead_id, phone, "Which one do you want to change?", "Change", rows)


async def line(db, tenant_id: str, lead_id: str, phone: str, item_id: str, variant_id: str | None) -> bool:
    found = shop_catalog.ready_item(db, tenant_id, item_id)
    if not found:
        return await _say(db, tenant_id, lead_id, phone, "Sorry, that item is not available right now.")
    return await how_many(db, tenant_id, lead_id, phone, found, _variant(db, tenant_id, item_id, variant_id),
                          remove=True)


# ── a typed item name ────────────────────────────────────────────────────────

SEARCH_MAX_WORDS = 4
SEARCH_MIN_CHARS = 3


def _matches(words: list[str], name: str) -> bool:
    """Every typed word starts a word of the name: "geometry" finds "Geometry box", "note 0" finds "Notebook 01".
    A fragment inside a word does not count, so "ok" never finds "Notebook"."""
    parts = name.lower().replace("-", " ").split()
    return all(any(p.startswith(w) for p in parts) for w in words)


async def typed(db, tenant_id: str, lead_id: str, phone: str, text: str) -> bool:
    """While browsing, a short typed message that matches item names opens them. No match (or a question,
    a long sentence) = False, and the normal reply answers it."""
    flat = " ".join((text or "").lower().split())
    if len(flat) < SEARCH_MIN_CHARS or "?" in flat or len(flat.split()) > SEARCH_MAX_WORDS:
        return False
    found = [i for i in _in_stock(db, tenant_id) if _matches(flat.split(), i["name"])]
    if not found:
        return False
    if len(found) == 1:
        return await item(db, tenant_id, lead_id, phone, found[0]["id"])
    return await _page(db, tenant_id, lead_id, phone, found, "", 0)


# ── WhatsApp's own cart ──────────────────────────────────────────────────────

ORDER_LINES_MAX = 30


def _whatsapp_catalogue_on(tenant_id: str) -> bool:
    """The business connected its Meta catalogue and switched "Show on WhatsApp" on."""
    try:
        return meta_catalog.connection(tenant_id) is not None
    except Exception:
        return False


def _from_retailer_id(db, tenant_id: str, rid: str) -> tuple[dict, dict | None] | None:
    """Meta's product id is Anril's own (meta_catalog.meta_products): the item's id, or the size's id for an item
    with sizes. Both are read through this business's tenant_id, so another business's id is None."""
    if not rid:
        return None
    try:
        item = shop_catalog.ready_item(db, tenant_id, rid)
        if item:
            return None if shop_catalog.variants_of(db, tenant_id, [rid]).get(rid) else (item, None)
        rows = (db.table("catalog_item_variants").select("id, catalog_item_id, size, colour, price_paise")
                .eq("id", rid).eq("tenant_id", tenant_id).limit(1).execute().data or [])
    except Exception:
        return None     # an id that isn't one of ours at all (not even a uuid) fails the read
    item = shop_catalog.ready_item(db, tenant_id, rows[0]["catalog_item_id"]) if rows else None
    return (item, rows[0]) if item else None


async def take_order(db, tenant_id: str, lead_id: str, phone: str, order: dict, settings: dict) -> bool:
    """The cart a customer sent from WhatsApp's catalogue goes into the same cart the lists fill, at Anril's prices
    and stock (Meta's item_price is never read). Setting a line, not adding to it, so a repeat changes nothing."""
    linked = None
    try:
        linked = meta_catalog.linked_catalog(tenant_id)
    except Exception:
        pass
    if not linked or str(order.get("catalog_id") or "") != linked[0]:
        return await _say(db, tenant_id, lead_id, phone, "Sorry, those items are not available right now.")
    added, skipped, notes = 0, 0, []
    for p in (order.get("product_items") or [])[:ORDER_LINES_MAX]:
        target = _from_retailer_id(db, tenant_id, str((p or {}).get("product_retailer_id") or ""))
        try:
            qty = int((p or {}).get("quantity") or 0)
        except (TypeError, ValueError):
            qty = 0
        if not target or qty <= 0:
            skipped += 1
            continue
        found, variant = target
        vid = variant["id"] if variant else None
        try:
            lines = shop_cart.set_line(db, tenant_id, lead_id, found["id"], vid, qty)
        except ShopError:
            skipped += 1
            continue
        added += 1
        got = next((int(ln["qty"]) for ln in lines if ln["item_id"] == found["id"]
                    and (ln.get("variant_id") or None) == vid), qty)
        if got < qty:
            name = found["name"] + (f" ({_variant_label(variant)})" if variant else "")
            notes.append(f"{name}: only {got} left, so {got} {'is' if got == 1 else 'are'} in your cart.")
    if not added:
        return await _say(db, tenant_id, lead_id, phone, "Sorry, those items are not available right now.")
    if skipped:
        notes.append(f"{skipped} {'item is' if skipped == 1 else 'items are'} not available right now and "
                     f"{'was' if skipped == 1 else 'were'} left out.")
    set_state(db, tenant_id, lead_id, {"step": "browse"})
    body = "Got your cart." + ("\n" + "\n".join(notes) if notes else "") + "\n\n" + _cart_text(db, tenant_id, lead_id, settings)
    return await _buttons(db, tenant_id, lead_id, phone, body,
                          [("shop:order", "Order"), ("shop:catalogue", "Add more"), ("shop:cart", "View cart")])


async def to_catalogue(db, tenant_id: str, lead_id: str, phone: str, body: str) -> bool:
    """For an In chat business, the View catalogue button where the web shop's Open shop link used to go."""
    return await _buttons(db, tenant_id, lead_id, phone, body, [("shop:catalogue", "View catalogue")])


async def not_open(db, tenant_id: str, lead_id: str, phone: str) -> bool:
    """A cart came in while this business doesn't take orders in the chat: answered, never sent to the AI."""
    return await _say(db, tenant_id, lead_id, phone,
                      "Sorry, we can't take orders in this chat right now. Please message us what you need.")


# ── routing ──────────────────────────────────────────────────────────────────

def _vid(part: str) -> str | None:
    return None if part in ("", NO_VARIANT) else part


async def handle_tap(db, tenant_id: str, lead_id: str, phone: str, payload: str, settings: dict) -> bool | None:
    """A shop: tap for the in-chat order. None = not one of these (shop_chat goes on with its own)."""
    parts = payload.split(":")
    kind = parts[1] if len(parts) > 1 else ""
    if payload == "shop:catalogue":
        return await catalogue(db, tenant_id, lead_id, phone, settings)
    if kind == "cat" and len(parts) >= 3:
        return await items(db, tenant_id, lead_id, phone, ":".join(parts[2:]), 0)
    if kind == "p" and len(parts) >= 4 and parts[2].isdigit():
        return await items(db, tenant_id, lead_id, phone, ":".join(parts[3:]), int(parts[2]))
    if kind == "item" and len(parts) == 3:
        return await item(db, tenant_id, lead_id, phone, parts[2])
    if kind == "var" and len(parts) == 4:
        found = shop_catalog.ready_item(db, tenant_id, parts[2])
        variant = _variant(db, tenant_id, parts[2], parts[3])
        if not found or not variant:
            return await _say(db, tenant_id, lead_id, phone, "Sorry, that is not available right now.")
        return await how_many(db, tenant_id, lead_id, phone, found, variant)
    if kind == "qty" and len(parts) == 5 and parts[4].isdigit():
        return await put(db, tenant_id, lead_id, phone, parts[2], _vid(parts[3]), int(parts[4]), settings)
    if payload == "shop:cart":
        return await cart(db, tenant_id, lead_id, phone, settings)
    if payload == "shop:edit":
        return await edit(db, tenant_id, lead_id, phone, settings)
    if kind == "line" and len(parts) == 4:
        return await line(db, tenant_id, lead_id, phone, parts[2], _vid(parts[3]))
    if payload == "shop:order":
        return await checkout(db, tenant_id, lead_id, phone, settings)
    if payload == "shop:ship:delivery":
        return await delivery(db, tenant_id, lead_id, phone, settings)
    if payload == "shop:ship:pickup":
        return await pay_options(db, tenant_id, lead_id, phone, settings, {"ship": "pickup"})
    if kind == "addr" and len(parts) == 3:
        return await saved_address(db, tenant_id, lead_id, phone, parts[2], settings)
    if kind == "pay" and len(parts) == 4 and parts[3] in ("online", "cod"):
        return await pay(db, tenant_id, lead_id, phone, parts[2], parts[3], settings)
    if kind == "send" and len(parts) == 3:
        from app.services import shop_accept
        return await shop_accept.send(db, tenant_id, lead_id, phone, parts[2], settings)
    return None


# ── checkout ─────────────────────────────────────────────────────────────────
# Order -> Delivery / Pick up -> address (saved, or typed with the pincode) -> how to pay -> placed.
# The pay buttons carry a fresh checkout id (ref). It is the order's client_ref, so a second tap of the same
# button finds the order the first one made instead of making another.

_PINCODE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
STILL_WAITING = "Your order is still waiting for the shop to accept it. We'll message you here."


def _who(db, tenant_id: str, lead_id: str, phone: str) -> dict:
    rows = (db.table("leads").select("id, name, phone").eq("id", lead_id).eq("tenant_id", tenant_id)
            .limit(1).execute().data or [{}])
    return {"tenant_id": tenant_id, "lead_id": lead_id, "name": rows[0].get("name"),
            "phone": rows[0].get("phone") or phone}


async def checkout(db, tenant_id: str, lead_id: str, phone: str, settings: dict) -> bool:
    """The Order button."""
    from app.services import shop_accept, shop_orders
    if settings.get("accept_first") and shop_accept.waiting(db, tenant_id, lead_id):
        return await _say(db, tenant_id, lead_id, phone, STILL_WAITING)
    try:
        shop_orders._goods(db, tenant_id, lead_id)       # empty cart, gone product, too few left: said now
    except ShopError as e:
        return await _buttons(db, tenant_id, lead_id, phone, str(e),
                              [("shop:edit", "Change cart"), ("shop:catalogue", "Add more")])
    if settings.get("pickup_enabled"):
        set_state(db, tenant_id, lead_id, {"step": "ship"})
        body = (f"How would you like to get your order?\n\nPick up at: {settings.get('pickup_address')} "
                "(no delivery charge)")
        return await _buttons(db, tenant_id, lead_id, phone, body,
                              [("shop:ship:delivery", "Delivery"), ("shop:ship:pickup", "Pick up")])
    return await delivery(db, tenant_id, lead_id, phone, settings)


async def delivery(db, tenant_id: str, lead_id: str, phone: str, settings: dict) -> bool:
    saved = shop_cart.saved_addresses(db, tenant_id, lead_id)
    if not saved:
        return await ask_address(db, tenant_id, lead_id, phone)
    set_state(db, tenant_id, lead_id, {"step": "ship"})
    rows = [_row(f"shop:addr:{a['id']}", a.get("name") or "Saved address",
                 ", ".join(p for p in (a.get("city"), a.get("pincode")) if p)) for a in saved[:9]]
    rows.append(_row("shop:addr:new", "New address", "Type a different address"))
    return await _list(db, tenant_id, lead_id, phone, "Where should we deliver?", "Address", rows)


async def ask_address(db, tenant_id: str, lead_id: str, phone: str) -> bool:
    set_state(db, tenant_id, lead_id, {"step": "address"})
    return await _say(db, tenant_id, lead_id, phone, "Please type your delivery address in one message: house "
                      "and street, area, city and the 6-digit pincode.")


async def typed_address(db, tenant_id: str, lead_id: str, phone: str, text: str, settings: dict) -> bool:
    """The address typed while Anril waits for it. No pincode: asked again, unless it is a question (the normal
    reply answers that and the wait stays). Name and phone come from the chat."""
    import asyncio
    from app.services import shop_orders
    flat = " ".join((text or "").split())
    pins = _PINCODE.findall(flat)
    if not pins:
        # Only something shaped like an address is asked again; "ok", "wait", a question go to the normal reply.
        if "?" in flat or len(flat.split()) < 3 or not ("," in flat or any(ch.isdigit() for ch in flat)):
            return False
        return await _say(db, tenant_id, lead_id, phone, "Please add the 6-digit pincode to your address.")
    pin = pins[-1]
    line = " ".join(flat.replace(pin, " ").split()).strip(" ,.-")[:200]
    who = _who(db, tenant_id, lead_id, phone)
    raw = {"name": str(who.get("name") or "Customer")[:120], "phone": who["phone"], "line1": line, "line2": "",
           "city": "", "state": "", "pincode": pin}
    try:
        await asyncio.to_thread(shop_orders._clean_address, db, tenant_id, who, raw)
    except ShopError as e:
        return await _say(db, tenant_id, lead_id, phone, f"{e} Please type the whole address again.")
    return await pay_options(db, tenant_id, lead_id, phone, settings, {"ship": "delivery", "address": raw})


async def saved_address(db, tenant_id: str, lead_id: str, phone: str, address_id: str, settings: dict) -> bool:
    if address_id == "new":
        return await ask_address(db, tenant_id, lead_id, phone)
    rows = (db.table("customer_addresses").select("id, line1, pincode").eq("id", address_id)
            .eq("tenant_id", tenant_id).eq("lead_id", lead_id).limit(1).execute().data or [])
    if not rows:
        return await _say(db, tenant_id, lead_id, phone, "That saved address is gone. Please type your address.")
    return await pay_options(db, tenant_id, lead_id, phone, settings, {"ship": "delivery", "saved_id": rows[0]["id"],
                                                                       "where": f"{rows[0].get('line1') or ''}, {rows[0].get('pincode') or ''}"})


async def pay_options(db, tenant_id: str, lead_id: str, phone: str, settings: dict, ship: dict,
                      request_id: str | None = None) -> bool:
    """The total and the ways this business takes money for this order. With Accept orders first on, the customer
    first gets Send order (shop_accept.send); request_id = the accepted request, whose pay buttons these are."""
    import uuid
    from app.services import shop_orders
    pickup = ship["ship"] == "pickup"
    if pickup and not settings.get("pickup_enabled"):
        return await _say(db, tenant_id, lead_id, phone, "Sorry, pick up is not available right now.")
    rules = shop_orders.pickup_settings(settings) if pickup else settings
    try:
        online = shop_orders.payable(db, tenant_id, lead_id, rules, "online")
        view = shop_cart.view(db, tenant_id, lead_id, rules)
    except ShopError as e:
        return await _say(db, tenant_id, lead_id, phone, str(e))
    ref = uuid.uuid4().hex
    options = []
    if online.get("online_allowed"):
        options.append((f"shop:pay:{ref}:online", "Pay online"))
    if online.get("cod_allowed"):
        options.append((f"shop:pay:{ref}:cod", "Pay at the shop" if pickup else "Cash on delivery"))
    if not options:
        return await _say(db, tenant_id, lead_id, phone,
                          "Sorry, we can't take payment in this chat right now. Please message us to order.")
    waits = bool(settings.get("accept_first")) and not request_id
    set_state(db, tenant_id, lead_id, {"step": "send" if waits else "pay", "ref": ref, **ship,
                                       **({"request": request_id} if request_id else {})})
    if pickup:
        where, charge = f"Pick up at: {settings.get('pickup_address')}", "No delivery charge"
    else:
        address = ship.get("address") or {}
        where = "Deliver to: " + (ship.get("where") or f"{address.get('line1', '')}, {address.get('pincode', '')}")
        charge = f"Delivery: {_rupees(view['delivery_paise'])}" if view.get("delivery_paise") else "Free delivery"
    lines = [charge, f"Total: {_rupees(online['total_paise'])}"]
    cod_extra = int(rules.get("cod_charge_paise") or 0)
    if online.get("cod_allowed") and cod_extra:
        lines.append(f"Cash on delivery adds {_rupees(cod_extra)}.")
    if waits:
        lines += [where, "The shop accepts each order first. Tap Send order: you pay once they accept."]
    else:
        lines += [where, ("The shop accepted your order. " if request_id else "") + "How would you like to pay?"]
    rest = "\n".join(lines)
    body = _cart_text(db, tenant_id, lead_id, rules, room=BODY_MAX - len(rest) - 1, view=view) + "\n" + rest
    if waits:
        return await _buttons(db, tenant_id, lead_id, phone, body, [(f"shop:send:{ref}", "Send order")])
    return await _buttons(db, tenant_id, lead_id, phone, body, options, strict=bool(request_id))


async def pay(db, tenant_id: str, lead_id: str, phone: str, ref: str, payment: str, settings: dict) -> bool:
    from app.services import orders, shop_accept, shop_orders
    from app.services.deals import order_code
    try:
        earlier = shop_orders._earlier_order(db, tenant_id, lead_id, ref)
    except ShopError as e:
        return await _say(db, tenant_id, lead_id, phone, str(e))
    st = state(db, tenant_id, lead_id)
    if not earlier and (st.get("step") != "pay" or st.get("ref") != ref):
        return await _buttons(db, tenant_id, lead_id, phone, "This checkout has ended. Tap Order to start again.",
                              [("shop:order", "Order"), ("shop:cart", "View cart")])
    if settings.get("accept_first") and not earlier:
        problem = shop_accept.ready_to_pay(db, tenant_id, lead_id, st.get("request"))
        if problem:
            return await _buttons(db, tenant_id, lead_id, phone, problem, [("shop:order", "Order"), ("shop:cart", "View cart")])
    who = _who(db, tenant_id, lead_id, phone)
    address_raw = {"saved_id": st["saved_id"]} if st.get("saved_id") else st.get("address")
    try:
        out = await shop_orders.place_in_chat(db, tenant_id, who, ref, payment, pickup=st.get("ship") == "pickup",
                                              address_raw=address_raw)
    except ShopError as e:
        return await _say(db, tenant_id, lead_id, phone, str(e))
    if not out["again"]:
        set_state(db, tenant_id, lead_id, None)
        if st.get("request"):
            shop_accept.mark_placed(db, tenant_id, st["request"])
    deal = out["deal"]
    number, total = order_code(deal), _rupees(int(deal.get("total_paise") or 0))
    pickup = deal.get("handover") == "pickup"
    if deal.get("shop_payment") == "online":
        if not deal.get("payment_link"):
            return await _say(db, tenant_id, lead_id, phone, shop_orders.IN_PROGRESS)
        return await shop_cod._send_url(db, tenant_id, lead_id, phone, f"Order {number}: {total}. Tap below to pay.",
                                        "Pay now", deal["payment_link"])
    if out["again"]:
        return await _say(db, tenant_id, lead_id, phone, f"Order {number} is already placed.")
    if out["cod"] == "short":
        await shop_cod.sold_out(db, tenant_id, deal, who, out["short"])
        return True
    if out["cod"] != "confirmed":
        from app.services import alert_events
        alert_events.shop_order_alert(
            db, tenant_id, deal_id=str(deal["id"]), title=f"COD order {number} needs confirming",
            text=f"Anril couldn't confirm {who.get('name') or 'the customer'}'s order on its own. Call them, then tap "
                 "Mark COD confirmed on the order.")
        return await _say(db, tenant_id, lead_id, phone,
                          f"Order {number} is placed: {total}. The shop will confirm it with you here.")
    how = ("Pay at the shop when you pick it up. We'll message you when it's ready." if pickup
           else "Cash on delivery. We'll send it soon.")
    body = f"Order {number} is confirmed: {total}. {how}"
    url = orders.bill_url(deal.get("bill_token"))
    if url:
        return await shop_cod._send_url(db, tenant_id, lead_id, phone, body, "View order", url)
    return await _say(db, tenant_id, lead_id, phone, body)
