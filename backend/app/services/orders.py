"""Commerce > Orders & payments: every sale, online and in the shop, as one order book.

An order is a deals row (services/deals.py keeps the stage, stock and payment rules). This
module adds what the Orders screens need on top:
  - the bill maths (discount spread over the lines, GST inside or on top, simple bill);
  - invoice numbers per financial year ("2026-27/0042") and the customer's bill link;
  - the list, its money cards and chips, and each row's next step;
  - New bill (shop counter): taken now or delivered later, advance, walk-in with no number;
  - delivery steps (working on it, ready, shipped with tracking, delivered);
  - WhatsApp updates to the customer: a normal message inside the 24-hour window, else the
    order's approved template, else a "Share on WhatsApp" link for the staff member's phone;
  - payment reminders on day 1, 3 and 7, stopped once paid.
"""
import logging
import os
import re
import secrets
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import quote

from app.db.supabase import get_supabase
from app.services import deals as deals_service
from app.services.bill_number_format import format_bill_number
from app.services.deals import DealError, balance_paise, order_code, _rupees

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
CARD_METHODS = ("cash", "upi", "card")
METHOD_LABELS = {"cash": "Cash", "upi": "UPI", "card": "Card", "razorpay": "Link", "bank_transfer": "Bank", "other": "Other"}
REMINDER_DAYS = (1, 3, 7)
REMINDER_HOURS_IST = (10, 19)  # only between 10 AM and 7 PM

# The three utility templates the owner submits once (Orders > Set up WhatsApp messages).
# {{n}} order is fixed here, so sending fills them without any mapping step.
ORDER_TEMPLATES = {
    "bill": {
        "name": "anril_order_bill",
        "body": "Hi {{1}}, thank you for shopping at {{2}}. Your bill {{3}} for {{4}} is here: {{5}}\n"
                "Reply here if you need help.",
        "examples": ["Priya", "Demo Silks", "2026-27/0042", "₹10,500", "https://www.anrilaitech.com/bill/abc123"],
    },
    "update": {
        "name": "anril_order_update",
        "body": "Hi {{1}}, an update on your order {{2}} from {{3}}: {{4}}. Details: {{5}}\n"
                "Reply here if you need help.",
        "examples": ["Priya", "D-1047", "Demo Silks", "it is ready for pickup, balance ₹7,500", "https://rzp.io/l/abc"],
    },
    "reminder": {
        "name": "anril_payment_reminder",
        "body": "Hi {{1}}, a gentle reminder from {{2}}: {{3}} is still to pay for order {{4}}. You can pay here: {{5}}\n"
                "Reply here if you need help.",
        "examples": ["Priya", "Demo Silks", "₹7,500", "D-1047", "https://rzp.io/l/abc"],
    },
    # The same two with the pay link in a Pay now button (Prem, 26 Dec), used once Meta approves them; the
    # link-in-the-words ones above go until then, and for any link that isn't Anril's own pay page.
    "reminder_pay": {
        "name": "anril_payment_reminder_pay",
        "body": "Hi {{1}}, a gentle reminder from {{2}}: {{3}} is still to pay for order {{4}}. Tap Pay now below to pay.\n"
                "Reply here if you need help.",
        "examples": ["Priya", "Demo Silks", "₹7,500", "D-1047"],
        "pay_button": True,
    },
    "update_pay": {
        "name": "anril_order_update_pay",
        "body": "Hi {{1}}, an update on your order {{2}} from {{3}}: {{4}}. Tap Pay now below to pay.\n"
                "Reply here if you need help.",
        "examples": ["Priya", "D-1047", "Demo Silks", "it is ready for pickup, balance ₹7,500"],
        "pay_button": True,
    },
    "quote": {
        "name": "anril_order_quote",
        "body": "Hi {{1}}, here is your quote {{2}} from {{3}}: {{4}}. Total {{5}}. Tap Accept quote to confirm it.",
        "examples": ["Suresh", "D-1052", "Demo Silks", "Cotton saree x 100, Silk-cotton saree x 40", "₹1,14,000"],
        "buttons": ["Accept quote", "Ask a question"],
    },
    # The bill itself on top of the message: a receipt picture for a simple bill, the tax
    # invoice PDF for a GST bill (services/bill_files.py). {{4}} carries any balance.
    "bill_picture": {
        "name": "anril_bill_picture",
        "header": "IMAGE",
        "body": "Thank you {{1}}! 🙏 Your bill {{2}} from {{3}} for {{4}} is above.",
        "examples": ["Kavitha", "2026-27/0045", "Demo Silks", "₹3,800"],
        "footer": "Thank you for shopping with us!",
        "view_bill": True,
    },
    "bill_pdf": {
        "name": "anril_bill_pdf",
        "header": "DOCUMENT",
        "body": "Hi {{1}} 🙏 Your GST invoice {{2}} from {{3}} for {{4}} is attached.",
        "examples": ["Kavitha", "2026-27/0045", "Demo Silks", "₹3,800"],
        "footer": "Thank you for shopping with us!",
        "view_bill": True,
    },
    # WhatsApp shop cash on delivery: the Confirm / Cancel ask when they haven't messaged in 24 hours
    # (shop_cod.ask_confirm). Listed and submitted only for a business with shop COD on.
    "cod_confirm": {
        "name": "anril_cod_confirm",
        "body": "Vanakkam {{1}}, please confirm your cash on delivery order {{2}} for {{3}}. "
                "Tap Confirm and we'll get it ready, or Cancel if you've changed your mind.",
        "examples": ["Priya", "D-1047", "₹1,099"],
        "buttons": ["Confirm", "Cancel"],
        "shop_cod": True,
    },
    # An order with nothing paid, cancelled on day N after its pay link (close_overdue_orders).
    "order_cancelled": {
        "name": "anril_order_cancelled",
        "body": "Hi {{1}}, order {{2}} from {{3}} was cancelled as it wasn't paid. Want it again? Reply here.",
        "examples": ["Priya", "D-1047", "Demo Silks"],
    },
    # A named stage with "Tell the customer" on (services/order_stages.py).
    "order_stage": {
        "name": "anril_order_stage",
        "body": "Hi {{1}}, your order {{2}} from {{3}} is now at: {{4}}. We'll update you at the next step.",
        "examples": ["Priya", "D-1047", "Demo Silks", "Stitching"],
    },
}
VIEW_BILL_EXAMPLE = "sample-bill-link"  # what Meta's reviewer sees after /bill/
TEMPLATE_FOR_KIND = {"bill": "bill", "confirmed": "update", "ready": "update", "shipped": "update",
                     "delivered": "update", "refund": "update", "pay_link": "reminder", "reminder": "reminder",
                     "quote": "quote", "quote_reminder": "quote",
                     # WhatsApp shop COD outcomes: outside the 24-hour window they go by the update template
                     "cancelled": "update", "cod_timeout": "update", "sold_out": "update",
                     "auto_cancelled": "order_cancelled", "stage": "order_stage"}
QUOTE_ACCEPT = "quote_accept:"
QUOTE_ASK = "quote_ask:"


class OrderError(ValueError):
    """Something staff can fix; routes turn it into a 400."""


SETTINGS_KEY = "orders_settings"
WORKING_LABELS = ("Working on it", "Stitching", "Packing", "Preparing", "Repairing", "Printing")
DEFAULT_SETTINGS = {"working_label": "Working on it", "google_review_link": ""}


def _read_settings(raw: str | None) -> dict:
    import json
    from app.services import order_stages
    try:
        saved = json.loads(raw) if raw else {}
    except ValueError:
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    out: dict = dict(DEFAULT_SETTINGS)
    for key in out:
        value = saved.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
    out["stages"] = order_stages.from_saved(saved.get("stages"), out["working_label"])
    out["working_label"] = out["stages"][0]["name"]
    return out


def order_settings(tenant_id: str) -> dict:
    """The shop's order settings: the work stages (working_label is the first one's name) and the review link."""
    from app.config_dynamic import get_setting
    out = _read_settings(get_setting(SETTINGS_KEY, fallback=None, tenant_id=tenant_id))
    out["order_number_prefix"] = deals_service.order_prefix(tenant_id)
    return out


def save_order_settings(db, tenant_id: str, data: dict) -> dict:
    import json
    from app.config_dynamic import invalidate_cache
    from app.services import order_stages
    link = str(data.get("google_review_link") or "").strip()[:300]
    if link and not re.match(r"^https://[^\s]+$", link):
        raise OrderError("The review link must start with https://")
    keep_prefix = data.get("order_number_prefix") is None
    try:
        prefix = (deals_service.order_prefix(tenant_id) if keep_prefix
                  else deals_service.clean_order_prefix(data.get("order_number_prefix")))
    except DealError as e:
        raise OrderError(str(e))
    # Read from the table, not the cache: a list half a minute old must not decide what is kept.
    rows = (db.table("app_settings").select("value").eq("tenant_id", tenant_id).eq("key", SETTINGS_KEY)
            .limit(1).execute().data or [])
    before = _read_settings(rows[0].get("value") if rows else None)["stages"]
    if data.get("stages") is None:  # a screen that only knows the label: it names the first stage
        label = " ".join(str(data.get("working_label") or "").split())[:30] or DEFAULT_SETTINGS["working_label"]
        stages = order_stages.clean([{**before[0], "name": label}, *before[1:]])
    else:
        stages = order_stages.clean(data["stages"])
    if stages[0]["name"] != before[0]["name"]:
        order_stages.keep_old_name(db, tenant_id, before[0]["name"])
    clean = {"working_label": stages[0]["name"], "google_review_link": link, "stages": stages}
    db.table("app_settings").upsert({
        "tenant_id": tenant_id, "key": SETTINGS_KEY, "value": json.dumps(clean), "is_secret": False,
        "updated_at": "now()",
    }, on_conflict="tenant_id,key").execute()
    if not keep_prefix:  # its own plain key: the database stamps each new order's number from it (migration 371)
        db.table("app_settings").upsert({
            "tenant_id": tenant_id, "key": deals_service.ORDER_PREFIX_KEY, "value": prefix, "is_secret": False,
            "updated_at": "now()",
        }, on_conflict="tenant_id,key").execute()
    invalidate_cache(SETTINGS_KEY)
    invalidate_cache(deals_service.ORDER_PREFIX_KEY)
    return {**clean, "order_number_prefix": prefix}


REMINDERS_KEY = "balance_reminders"  # app_settings: "off" = no automatic balance reminders; unset = on (as always)


def balance_reminders_on(db, tenant_id: str) -> bool:
    """Settings > Payments & advance: the shop's switch for the automatic balance reminders.
    ON unless the owner turned it off; a failed read never turns reminders off."""
    try:
        rows = (db.table("app_settings").select("value").eq("tenant_id", tenant_id).eq("key", REMINDERS_KEY)
                .limit(1).execute().data or [])
    except Exception as e:
        logger.warning(f"Balance reminder switch for {tenant_id} unreadable, treating as on: {e}")
        return True
    value = str((rows[0].get("value") if rows else "") or "").strip().lower()
    return value not in ("off", "false", "0", "no")


def save_balance_reminders(db, tenant_id: str, on: bool) -> bool:
    from app.config_dynamic import invalidate_cache
    db.table("app_settings").upsert({
        "tenant_id": tenant_id, "key": REMINDERS_KEY, "value": "on" if on else "off", "is_secret": False,
        "updated_at": "now()",
    }, on_conflict="tenant_id,key").execute()
    invalidate_cache(REMINDERS_KEY)
    return bool(on)


# Settings > Payments & advance: "Cancel unpaid orders after [N] days" (app_settings, "off" or a number).
CANCEL_DAYS_KEY = "unpaid_cancel_days"
CANCEL_DAYS_DEFAULT = 8
CANCEL_DAYS_RANGE = (3, 30)


def unpaid_cancel_days(db, tenant_id: str) -> int | None:
    """Days after the pay link when an order with nothing paid is cancelled; None = Off. Unset = 8.
    A failed read cancels nothing (unlike the reminder switch, the safe side here is to do nothing)."""
    try:
        rows = (db.table("app_settings").select("value").eq("tenant_id", tenant_id).eq("key", CANCEL_DAYS_KEY)
                .limit(1).execute().data or [])
    except Exception as e:
        logger.warning(f"Unpaid-order cancel setting for {tenant_id} unreadable, cancelling nothing: {e}")
        return None
    value = str((rows[0].get("value") if rows else "") or "").strip().lower()
    if not value:
        return CANCEL_DAYS_DEFAULT
    if value in ("off", "false", "0", "no"):
        return None
    try:
        days = int(value)
    except ValueError:
        return CANCEL_DAYS_DEFAULT
    return days if CANCEL_DAYS_RANGE[0] <= days <= CANCEL_DAYS_RANGE[1] else CANCEL_DAYS_DEFAULT


def save_unpaid_cancel_days(db, tenant_id: str, days: int | None) -> int | None:
    from app.config_dynamic import invalidate_cache
    low, high = CANCEL_DAYS_RANGE
    if days is not None and not low <= int(days) <= high:
        raise OrderError(f"Pick {low} to {high} days, or Off")
    db.table("app_settings").upsert({
        "tenant_id": tenant_id, "key": CANCEL_DAYS_KEY, "value": "off" if days is None else str(int(days)),
        "is_secret": False, "updated_at": "now()",
    }, on_conflict="tenant_id,key").execute()
    invalidate_cache(CANCEL_DAYS_KEY)
    return None if days is None else int(days)


# ─────────────────────────────────────────────────────────────── small helpers

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None


def fiscal_year(at: datetime) -> str:
    """Indian financial year, April to March: 19 Nov 2026 -> "2026-27"."""
    local = at.astimezone(IST)
    start = local.year if local.month >= 4 else local.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def order_label(deal: dict) -> str:
    return order_code(deal)


def bill_url(token: str | None) -> str | None:
    if not token:
        return None
    base = (os.environ.get("FRONTEND_URL") or "https://www.anrilaitech.com").rstrip("/")
    return f"{base}/bill/{token}"


_TITLES = frozenset({"mr", "mrs", "ms", "miss", "dr", "sri", "shri", "smt", "thiru", "tmt", "selvi", "prof", "adv", "capt"})


def _first_name(name: str | None) -> str:
    """The name a message greets the customer by. Many names here start with an initial
    ("R Karthik", "P. Sudha", "S P Anand"), so the first word alone would say "Vanakkam R".
    Skipped: initials, bits with no letters (zero-width marks, emoji), and a word in capitals
    before a normal-case name ("GK Vasanth", "TEST Priya"). A title stays: "Dr Anitha".
    Booking, feedback, fee and comeback messages use this too."""
    from app.services.booking_messages import clean_text  # drops zero-width and control characters
    words = [w for w in clean_text(name, 40).split() if any(c.isalpha() for c in w)]
    has_lower = any(not w.isupper() for w in words)
    title = ""
    for word in words:
        if not title and word.rstrip(".").lower() in _TITLES:
            title = word
            continue
        letters = sum(c.isalpha() for c in word)
        if letters == 1 or (letters <= 3 and "." in word) or (has_lower and word.isupper()):
            continue
        return f"{title} {word}" if title else word
    return "there"


def _one_line(text: str) -> str:
    return " ".join((text or "").split())


def _shop_name(db, tenant_id: str) -> str:
    from app.services.business_details import get_business_details
    details = get_business_details(tenant_id, db) or {}
    return (details.get("legal_name") or "").strip() or "our shop"


# ─────────────────────────────────────────────────────────────── bill maths

def compute_bill(lines: list[dict], *, discount_paise: int, include_gst: bool, bill_type: str) -> dict:
    """Totals for a bill. lines are resolved deal lines (unit_price_paise, qty, gst_rate).
    The discount is spread over the lines by value (the last line takes the rounding), so
    each line's GST is on what was really charged. A simple bill shows and adds no GST."""
    gross = [int(li["unit_price_paise"]) * int(li["qty"]) for li in lines]
    subtotal = sum(gross)
    discount = max(0, min(int(discount_paise or 0), subtotal))
    shares, given = [], 0
    for i, g in enumerate(gross):
        share = discount - given if i == len(gross) - 1 else (discount * g // subtotal if subtotal else 0)
        shares.append(share)
        given += share
    out_lines, gst_total, total = [], 0, 0
    for li, g, share in zip(lines, gross, shares):
        charged = g - share
        rate = float(li.get("gst_rate") or 0) if bill_type == "gst" else 0.0
        if rate and include_gst:
            gst = round(charged * rate / (100 + rate))
            line_total = charged
        elif rate:
            gst = round(charged * rate / 100)
            line_total = charged + gst
        else:
            gst, line_total = 0, charged
        gst_total += gst
        total += line_total
        out_lines.append({**li, "discount_paise": share, "gst_paise": gst, "taxable_paise": line_total - gst,
                          "charged_paise": line_total})
    return {"subtotal_paise": subtotal, "discount_paise": discount, "gst_paise": gst_total,
            "total_paise": total, "lines": out_lines}


def gst_split(seller_gstin: str | None, buyer_gstin: str | None, gst_paise: int) -> dict:
    """CGST + SGST inside the state; IGST when the buyer's GSTIN is from another state."""
    seller_state = (seller_gstin or "")[:2]
    buyer_state = (buyer_gstin or "")[:2]
    if gst_paise and seller_state and buyer_state and seller_state != buyer_state:
        return {"igst_paise": gst_paise, "cgst_paise": 0, "sgst_paise": 0}
    half = gst_paise // 2
    return {"igst_paise": 0, "cgst_paise": gst_paise - half, "sgst_paise": half}


# ─────────────────────────────────────────────────────────────── invoice

def _rpc_int(data) -> int | None:
    if isinstance(data, list):
        data = data[0] if data else None
    if isinstance(data, dict):
        data = next(iter(data.values()), None)
    return int(data) if data is not None else None


def ensure_invoice(db, tenant_id: str, deal_id: str) -> str | None:
    """Give a paid (or part-paid) order its invoice number and bill link, once. Online and
    shop orders share the numbering. Never raises: a missing number must not lose a sale."""
    try:
        row = (
            db.table("deals").select("id, invoice_number, bill_token, created_at")
            .eq("id", deal_id).eq("tenant_id", tenant_id).maybe_single().execute()
        )
        deal = (row.data if row else None) or {}
        if not deal or deal.get("invoice_number"):
            return deal.get("invoice_number")
        fy = fiscal_year(_now())
        n = _rpc_int(db.rpc("next_invoice_number", {"p_tenant_id": tenant_id, "p_fy": fy}).execute().data)
        if n is None:
            return None
        number = format_bill_number(db, tenant_id, fy, n)
        patch = {"invoice_number": number, "invoice_issued_at": _now().isoformat()}
        if not deal.get("bill_token"):
            patch["bill_token"] = secrets.token_urlsafe(16)
        db.table("deals").update(patch).eq("id", deal_id).eq("tenant_id", tenant_id).is_("invoice_number", "null").execute()
        return number
    except Exception as e:
        logger.warning(f"Invoice number for deal {deal_id} failed: {e}")
        return None


# ─────────────────────────────────────────────────────────────── states shown on screen

def payment_state(deal: dict) -> str:
    """paid | advance | waiting | quote | cancelled"""
    stage = deal.get("stage")
    if stage == "won":
        return "paid"
    if stage == "lost":
        return "cancelled"
    if int(deal.get("paid_paise") or 0) > 0:
        return "advance"
    if stage == "awaiting_payment":
        return "waiting"
    return "quote"


def delivery_state(deal: dict) -> str:
    """taken | none | working | ready | shipped | delivered (how it reaches the customer)."""
    if deal.get("handover") == "taken":
        return "taken"
    return deal.get("delivery_status") or "none"


def has_product(deal: dict) -> bool:
    """A line that is a product (a consultation or other service has nothing to pack)."""
    for item in deal.get("deal_items") or []:
        catalog = item.get("catalog_items")
        if isinstance(catalog, list):
            catalog = catalog[0] if catalog else None
        if (catalog or {}).get("item_type") == "product":
            return True
    return False


def is_cod(deal: dict) -> bool:
    """A WhatsApp shop order the customer pays in cash when it arrives."""
    return deal.get("shop_payment") == "cod"


def needs_packing(deal: dict) -> bool:
    """To pack or ship: someone paid something (or confirmed a cash-on-delivery order), and it hasn't left
    the shop yet. An online order made before delivery steps existed counts only when it has a product in it."""
    if deal.get("stage") == "lost" or deal.get("handover") == "taken":
        return False
    confirmed_cod = is_cod(deal) and bool(deal.get("cod_confirmed_at"))
    if payment_state(deal) not in ("paid", "advance") and not confirmed_cod:
        return False
    if not deal.get("handover") and not has_product(deal):
        return False
    if deal.get("handover") == "courier":
        return delivery_state(deal) not in ("shipped", "delivered")
    return delivery_state(deal) not in ("ready", "delivered")


def next_action(deal: dict) -> str:
    """The row's button: remind | collect | tracking | ready | open."""
    state = payment_state(deal)
    if is_cod(deal) and state in ("waiting", "advance"):
        # cash on delivery: the money comes at the door, so the row never nudges them to pay
        if needs_packing(deal):
            return "tracking" if deal.get("handover") == "courier" else "ready"
        return "open"
    if state == "waiting":
        return "remind"
    if state == "advance":
        return "collect"
    if state == "paid" and needs_packing(deal):
        return "tracking" if deal.get("handover") == "courier" else "ready"
    return "open"


CHIPS = ("all", "waiting", "advance", "paid", "pack", "quote", "cancelled")


def chip_of(deal: dict) -> set[str]:
    chips = {"all", payment_state(deal)}
    if needs_packing(deal):
        chips.add("pack")
    return chips


# ─────────────────────────────────────────────────────────────── list + cards

ORDER_SELECT = (
    "id, deal_number, stage, source, channel, handover, delivery_status, total_paise, paid_paise, gst_paise, "
    "bill_type, payment_link, link_expires_at, lost_reason, created_at, won_at, courier, tracking_id, "
    "customer_name, lead_id, reminders_from, reminders_sent, invoice_number, refunded_paise, quote_valid_until, "
    # the WhatsApp shop: cash on delivery rows go to To pack once confirmed and never offer Remind
    "shop_payment, cod_confirmed_at, cod_confirm_by, "
    "work_stage, work_stage_pos, "
    "leads(id, name, phone, wa_username, wa_user_id, source, ad_name, ad_campaign_id), "
    "deal_items(name, qty, variant_label, catalog_items(item_type)), deal_payments(amount_paise, method, paid_at)"
)

SOURCE_LABELS = {"whatsapp": "WhatsApp", "instagram": "Instagram", "facebook": "Facebook", "telegram": "Telegram",
                 "store": "Store", "manual": "Added by hand", "upload": "Imported", "website": "Website",
                 "indiamart": "IndiaMART", "justdial": "JustDial", "meta_form": "Instant form", "api": "API"}


def _since(days: int | None) -> datetime | None:
    if not days:
        return None
    today = _now().astimezone(IST).date()
    return datetime.combine(today - timedelta(days=days - 1), time.min, IST)


def _came_from(deal: dict, lead: dict) -> str:
    if deal.get("channel") == "store" and not lead:
        return "Walk-in"
    if lead.get("ad_campaign_id") or lead.get("ad_name"):
        return f"Ad · {lead['ad_name']}" if lead.get("ad_name") else "From an ad"
    if deal.get("channel") == "store":
        return "Store"
    return SOURCE_LABELS.get(lead.get("source") or "", (lead.get("source") or "").title() or "—")


def _items_text(items: list[dict]) -> str:
    parts = []
    for it in items:
        name = it.get("name") or "Item"
        if it.get("variant_label"):
            name += f" ({it['variant_label']})"
        parts.append(f"{name} × {it['qty']}" if int(it.get("qty") or 1) > 1 else name)
    return ", ".join(parts)


def _payment_note(deal: dict, payments: list[dict], now: datetime) -> str:
    state = payment_state(deal)
    refunded = int(deal.get("refunded_paise") or 0)
    if state == "cancelled" and refunded:
        return f"Refunded {_rupees(refunded)}"
    if refunded and state in ("paid", "advance"):
        return f"{_rupees(refunded)} refunded"
    methods = sorted({METHOD_LABELS.get(p.get("method"), "Other") for p in payments}, key=list(METHOD_LABELS.values()).index)
    if state == "paid":
        return "Paid by link" if methods == ["Link"] else " + ".join(methods) or "Paid"
    if state == "advance":
        paid = sum(int(p["amount_paise"]) for p in payments)
        return f"{' + '.join(methods)} {_rupees(paid)} · {_rupees(balance_paise(deal))} left"
    if state == "waiting":
        sent = _parse(deal.get("reminders_from"))
        if deal.get("payment_link") and sent:
            return f"Link sent {_ago(sent, now)}"
        return "Not paid yet"
    if state == "cancelled":
        return deal.get("lost_reason") or "Cancelled"
    if deal.get("quote_valid_until"):
        return f"Valid till {_day(deal['quote_valid_until'])}"
    return "Price sent"


def _day(iso: str) -> str:
    try:
        d = date.fromisoformat(str(iso)[:10])
    except ValueError:
        return str(iso)
    return f"{d.day} {d.strftime('%b')}"


def _ago(at: datetime, now: datetime) -> str:
    mins = int((now - at).total_seconds() // 60)
    if mins < 60:
        return f"{max(mins, 1)}m ago"
    if mins < 60 * 24:
        return f"{mins // 60}h ago"
    return f"{mins // (60 * 24)}d ago"


def order_row(deal: dict, now: datetime | None = None, *, stages: list[dict] | None = None) -> dict:
    """stages (order_settings()["stages"]) adds the work stage the order is at."""
    from app.services import order_stages
    now = now or _now()
    lead = deal.get("leads") or {}
    items = deal.get("deal_items") or []
    payments = deal.get("deal_payments") or []
    return {
        "id": deal["id"],
        "label": order_label(deal),
        "created_at": deal.get("created_at"),
        "channel": deal.get("channel") or "online",
        "customer": {
            "lead_id": deal.get("lead_id"),
            "name": (lead.get("name") or deal.get("customer_name") or "").strip() or None,
            "phone": lead.get("phone"),
            "wa_username": lead.get("wa_username"), "wa_user_id": lead.get("wa_user_id"),
            "came_from": _came_from(deal, lead),
        },
        "items": _items_text(items),
        "total_paise": int(deal.get("total_paise") or 0),
        "paid_paise": int(deal.get("paid_paise") or 0),
        "refunded_paise": int(deal.get("refunded_paise") or 0),
        "balance_paise": balance_paise(deal) if deal.get("stage") != "lost" else 0,
        "payment": payment_state(deal),
        "payment_note": _payment_note(deal, payments, now),
        "handover": deal.get("handover"),
        "delivery": delivery_state(deal),
        "work_stage": order_stages.current(deal, stages) if stages else None,
        "courier": deal.get("courier"),
        "tracking_id": deal.get("tracking_id"),
        "needs_packing": needs_packing(deal),
        "next_action": next_action(deal),
        "invoice_number": deal.get("invoice_number"),
    }


def _match_search(row: dict, q: str) -> bool:
    q = q.lower().strip()
    hay = " ".join(str(v or "") for v in (row["label"], row["customer"]["name"], row["customer"]["phone"],
                                            row["customer"]["wa_username"], row["items"], row["invoice_number"])).lower()
    digits = re.sub(r"\D", "", q)
    return q in hay or bool(digits and digits in re.sub(r"\D", "", hay))


def list_orders(db, tenant_id: str, *, chip: str = "all", channel: str | None = None, days: int | None = 30,
                q: str | None = None, limit: int = 1000) -> dict:
    """Orders in the period (created in the last `days`), the chip counts and the money cards.
    Every number follows the same channel + period filter as the table."""
    since = _since(days)
    query = db.table("deals").select(ORDER_SELECT).eq("tenant_id", tenant_id)
    if channel in ("online", "store"):
        query = query.eq("channel", channel)
    if since:
        query = query.gte("created_at", since.isoformat())
    deals = query.order("created_at", desc=True).limit(limit).execute().data or []
    now = _now()
    stages = order_settings(tenant_id)["stages"]
    rows = [order_row(d, now, stages=stages) for d in deals]
    if q and q.strip():
        keep = {r["id"] for r in rows if _match_search(r, q)}
        deals = [d for d in deals if d["id"] in keep]
        rows = [r for r in rows if r["id"] in keep]
    counts = {c: 0 for c in CHIPS}
    for d in deals:
        for c in chip_of(d):
            counts[c] += 1
    wanted = chip if chip in CHIPS else "all"
    shown = [r for d, r in zip(deals, rows) if wanted in chip_of(d)]
    return {"data": shown, "counts": counts, "cards": _cards(db, tenant_id, deals, since, channel, now)}


def _cards(db, tenant_id: str, deals: list[dict], since: datetime | None, channel: str | None, now: datetime) -> dict:
    # Money in: payments received in the period, less refunds given in the period.
    pq = db.table("deal_payments").select("amount_paise, paid_at, deal_id, deals!inner(channel)").eq("tenant_id", tenant_id)
    rq = (
        db.table("deal_refunds").select("amount_paise, created_at, deals!inner(channel)")
        .eq("tenant_id", tenant_id).neq("status", "failed")
    )
    if since:
        pq = pq.gte("paid_at", since.isoformat())
        rq = rq.gte("created_at", since.isoformat())
    if channel in ("online", "store"):
        pq = pq.eq("deals.channel", channel)
        rq = rq.eq("deals.channel", channel)
    payments = pq.limit(10000).execute().data or []
    refunds = rq.limit(10000).execute().data or []
    money_in = sum(int(p.get("amount_paise") or 0) for p in payments) - sum(int(r.get("amount_paise") or 0) for r in refunds)
    paid_orders = len({p.get("deal_id") for p in payments})

    open_deals = [d for d in deals if payment_state(d) in ("waiting", "advance")]
    reminded = sum(1 for d in open_deals if d.get("reminders_from") and int(d.get("reminders_sent") or 0) < len(REMINDER_DAYS))
    pack = [d for d in deals if needs_packing(d)]
    late = sum(1 for d in pack if (_parse(d.get("created_at")) or now) < now - timedelta(days=2))
    gst_bills = [d for d in deals if d.get("stage") == "won" and d.get("bill_type", "gst") == "gst" and int(d.get("gst_paise") or 0) > 0]
    return {
        "money_in": {"paise": money_in, "orders": paid_orders,
                     "refunded_paise": sum(int(r.get("amount_paise") or 0) for r in refunds)},
        "to_collect": {"paise": sum(balance_paise(d) for d in open_deals), "orders": len(open_deals), "reminders_on": reminded},
        "to_pack": {"orders": len(pack), "over_2_days": late},
        "gst": {"paise": sum(int(d.get("gst_paise") or 0) for d in gst_bills), "bills": len(gst_bills)},
    }


# ─────────────────────────────────────────────────────────────── one order

def _load(db, tenant_id: str, deal_id: str) -> dict:
    res = db.table("deals").select("*").eq("id", deal_id).eq("tenant_id", tenant_id).maybe_single().execute()
    if not res or not res.data:
        raise OrderError("Order not found")
    return res.data


def order_detail(db, tenant_id: str, deal_id: str) -> dict:
    deal = _load(db, tenant_id, deal_id)
    items = (
        db.table("deal_items").select("id, catalog_item_id, variant_id, variant_label, name, qty, unit_price_paise, gst_rate, line_total_paise, catalog_items(item_type)")
        .eq("deal_id", deal_id).eq("tenant_id", tenant_id).order("created_at").execute()
    ).data or []
    payments = (
        db.table("deal_payments").select("id, amount_paise, method, kind, paid_at, received_by_caller, note")
        .eq("deal_id", deal_id).eq("tenant_id", tenant_id).order("paid_at").execute()
    ).data or []
    messages = (
        db.table("deal_messages").select("id, kind, sent_via, body, created_at, message_id")
        .eq("deal_id", deal_id).eq("tenant_id", tenant_id).order("created_at").execute()
    ).data or []
    ticks: dict[str, str] = {}
    ids = [m["message_id"] for m in messages if m.get("message_id")]
    if ids:
        rows = db.table("messages").select("id, delivery_status").eq("tenant_id", tenant_id).in_("id", ids).execute().data or []
        ticks = {r["id"]: r.get("delivery_status") or "sent" for r in rows}
    lead = {}
    order_count = 0
    if deal.get("lead_id"):
        res = (
            db.table("leads").select("id, name, phone, wa_username, wa_user_id, source, segment, ad_name, ad_campaign_id, last_inbound_at")
            .eq("id", deal["lead_id"]).eq("tenant_id", tenant_id).maybe_single().execute()
        )
        lead = (res.data if res else None) or {}
        earlier = (
            db.table("deals").select("id").eq("tenant_id", tenant_id).eq("lead_id", deal["lead_id"])
            .neq("stage", "lost").lte("created_at", deal["created_at"]).execute()
        ).data or []
        order_count = len(earlier)
    caller_ids = sorted({c for c in [deal.get("sold_by"), *(p.get("received_by_caller") for p in payments)] if c})
    names = {}
    if caller_ids:
        rows = db.table("callers").select("id, name").eq("tenant_id", tenant_id).in_("id", caller_ids).execute().data or []
        names = {r["id"]: r.get("name") for r in rows}
    refunds = (
        db.table("deal_refunds").select("id, amount_paise, method, reason, status, credit_note_number, created_at")
        .eq("deal_id", deal_id).eq("tenant_id", tenant_id).order("created_at").execute()
    ).data or []
    from app.services import order_stages
    from app.services.business_details import get_business_details
    business = get_business_details(tenant_id, db) or {}
    settings = order_settings(tenant_id)
    ready_preview = None
    if deal.get("stage") != "lost" and deal.get("handover") not in ("taken",) and deal.get("delivery_status") not in ("ready", "shipped", "delivered"):
        ready_preview = compose(db, tenant_id, {**deal, "payment_link": deal.get("payment_link") or "(pay link)"}, "ready")[0] \
            if balance_paise(deal) > 0 else compose(db, tenant_id, deal, "ready")[0]
    return {
        **order_row({**deal, "leads": lead, "deal_items": items, "deal_payments": payments}, stages=settings["stages"]),
        "refunds": [{**r, "method_label": METHOD_LABELS.get(r["method"], "Other")} for r in refunds],
        "refundable_paise": max(int(deal.get("paid_paise") or 0) - int(deal.get("refunded_paise") or 0), 0),
        "razorpay_refundable_paise": _razorpay_refundable(db, tenant_id, deal_id),
        "quote": {
            "valid_until": deal.get("quote_valid_until"), "sent_at": deal.get("quote_sent_at"),
            "accepted_at": deal.get("accepted_at"), "advance_paise": int(deal.get("advance_paise") or 0),
            "ready_in_days": deal.get("ready_in_days"),
        },
        "ready_preview": ready_preview,
        "advance_note": deal.get("advance_note"),
        "advance_changes": advance_changes(db, tenant_id, deal_id),
        "returnable": _returnable(db, tenant_id, deal_id),
        "settings": {"working_label": settings["working_label"],
                     "stages": [{k: s[k] for k in ("name", "tell_customer")} for s in settings["stages"]]},
        "stage_moves": order_stages.moves(db, tenant_id, deal_id),
        "stage": deal.get("stage"),
        "source": deal.get("source"),
        # WhatsApp shop orders: where to ship and the cash-on-delivery state (None for staff orders).
        "shop": ({"payment": deal.get("shop_payment"), "ship_to": deal.get("ship_to"),
                  "cod_confirm_by": deal.get("cod_confirm_by"), "cod_confirmed_at": deal.get("cod_confirmed_at")}
                 if deal.get("shop_payment") else None),
        "items_full": items,
        "discount_paise": int(deal.get("discount_paise") or 0),
        "gst_paise": int(deal.get("gst_paise") or 0),
        "bill_type": deal.get("bill_type") or "gst",
        "buyer_gstin": deal.get("buyer_gstin"),
        "buyer_business": deal.get("buyer_business"),
        "prices_include_gst": bool(business.get("prices_include_gst", True)),
        "notes": deal.get("notes"),
        "ready_by": deal.get("ready_by"),
        "ready_at": deal.get("ready_at"),
        "shipped_at": deal.get("shipped_at"),
        "delivered_at": deal.get("delivered_at"),
        "won_at": deal.get("won_at"),
        "lost_reason": deal.get("lost_reason"),
        "payment_link": deal.get("payment_link"),
        "invoice_issued_at": deal.get("invoice_issued_at"),
        "bill_url": bill_url(deal.get("bill_token")),
        # The picture / PDF WhatsApp carries; a quote has none.
        "bill_file_url": bill_file_url(deal["bill_token"], (deal.get("bill_type") or "gst") == "gst")
        if deal.get("bill_token") and deal.get("stage") != "quoted" else None,
        "sold_by": {"name": names.get(deal.get("sold_by")) if deal.get("sold_by") else None, "ai": bool(deal.get("sold_by_ai"))},
        "payments": [
            {**p, "received_by_name": names.get(p.get("received_by_caller")), "method_label": METHOD_LABELS.get(p["method"], "Other")}
            for p in payments
        ],
        "messages": [
            {**m, "ticks": ticks.get(m.get("message_id") or "", "shared" if m["sent_via"] == "share" else "sent")}
            for m in messages
        ],
        "upcoming": _upcoming(deal),
        "customer_full": {
            "lead_id": lead.get("id"), "name": lead.get("name") or deal.get("customer_name"), "phone": lead.get("phone"),
            "wa_username": lead.get("wa_username"), "wa_user_id": lead.get("wa_user_id"),
            "segment": lead.get("segment"), "came_from": _came_from(deal, lead), "order_count": order_count,
        },
        "reminders": {"sent": int(deal.get("reminders_sent") or 0), "from": deal.get("reminders_from"),
                      "last_at": deal.get("last_reminder_at")},
    }


def _returnable(db, tenant_id: str, deal_id: str) -> dict[str, int]:
    try:
        from app.services.order_refunds import returnable_items
        return returnable_items(db, tenant_id, deal_id)
    except Exception as e:
        logger.warning(f"Returnable items for {deal_id} failed: {e}")
        return {}


def _razorpay_refundable(db, tenant_id: str, deal_id: str) -> int:
    """How much of this order was paid by Razorpay and not yet refunded through it."""
    paid = (
        db.table("deal_payments").select("amount_paise").eq("tenant_id", tenant_id).eq("deal_id", deal_id)
        .eq("method", "razorpay").not_.is_("razorpay_payment_id", "null").execute()
    ).data or []
    back = (
        db.table("deal_refunds").select("amount_paise").eq("tenant_id", tenant_id).eq("deal_id", deal_id)
        .eq("method", "razorpay").neq("status", "failed").execute()
    ).data or []
    return max(sum(int(p["amount_paise"]) for p in paid) - sum(int(r["amount_paise"]) for r in back), 0)


def _upcoming(deal: dict) -> list[dict]:
    """What goes out next, for the order page: messages tied to a step (no time, "when you
    tap Ready") and the reminders that go by themselves (with a time)."""
    out = []
    if deal.get("stage") == "lost":
        return out
    if deal.get("stage") != "quoted" and deal.get("handover") != "taken" and deal.get("delivery_status") != "delivered":
        courier = deal.get("handover") == "courier"
        if deal.get("delivery_status") not in ("ready", "shipped"):
            out.append({"kind": "ready", "at": None, "note": "when you tap Packed" if courier else "when you tap Ready"})
        if courier and deal.get("delivery_status") != "shipped":
            out.append({"kind": "shipped", "at": None, "note": "when you add the tracking ID"})
        out.append({"kind": "delivered", "at": None, "note": "after it's delivered" if courier else "after they pick it up"})
    if deal.get("stage") == "won":
        return out
    if deal.get("stage") == "quoted" and deal.get("quote_sent_at"):
        sent = _parse(deal["quote_sent_at"])
        if sent and not deal.get("quote_reminded_at"):
            out.append({"kind": "quote_reminder", "at": (sent + timedelta(days=2)).isoformat(), "note": "only if no reply"})
        if deal.get("quote_valid_until"):
            out.append({"kind": "quote_expiry", "at": f"{deal['quote_valid_until']}T23:59:00+05:30", "note": "marked Quote expired if not accepted"})
        return out
    start = _parse(deal.get("reminders_from"))
    sent = int(deal.get("reminders_sent") or 0)
    # shop orders get no automatic reminders (send_due_reminders skips them): never promise one
    if start and sent < len(REMINDER_DAYS) and balance_paise(deal) > 0 and not deal.get("shop_payment"):
        when = (start + timedelta(days=REMINDER_DAYS[sent])).astimezone(IST)
        if when.hour < REMINDER_HOURS_IST[0]:
            when = when.replace(hour=REMINDER_HOURS_IST[0], minute=0)
        out.append({"kind": "reminder", "at": when.isoformat(), "note": "only if not paid"})
    return out


# ─────────────────────────────────────────────────────────────── WhatsApp to the customer

# Staff pick a cancel reason for their own records; only these are worded for the customer. Any other
# reason (or a note typed under "Other") never reaches them.
CANCEL_REASON_FOR_CUSTOMER = {"Out of stock": " as it is out of stock", "Customer changed mind": " as you asked"}


def _pickup_address(tenant_id: str) -> str:
    """Where to collect an order: the online shop's pickup address, one line (a template value can't hold a
    line break). Empty when none is saved or it can't be read, so the message simply says "ready for pickup"."""
    try:
        from app.services.shop_settings import get_shop_settings
        return " ".join(str(get_shop_settings(tenant_id).get("pickup_address") or "").split())
    except Exception:
        return ""


def compose(db, tenant_id: str, deal: dict, kind: str, *, pay_link: str | None = None) -> tuple[str, list[str]]:
    """(the message as the customer sees it, the 5 values for that kind's template)."""
    lead = {}
    if deal.get("lead_id"):
        res = db.table("leads").select("name").eq("id", deal["lead_id"]).eq("tenant_id", tenant_id).maybe_single().execute()
        lead = (res.data if res else None) or {}
    first = _first_name(lead.get("name") or deal.get("customer_name"))
    shop = _shop_name(db, tenant_id)
    number = order_label(deal)
    due = balance_paise(deal)
    link = pay_link or deal.get("payment_link") or ""
    if kind in ("quote", "quote_reminder"):
        url = bill_url(deal.get("bill_token")) or ""
        items = (
            db.table("deal_items").select("name, qty").eq("deal_id", deal["id"]).eq("tenant_id", tenant_id).execute()
        ).data or []
        summary = ", ".join(f"{i['name']} x {i['qty']}" for i in items)[:300] or "your order"
        total = _rupees(int(deal["total_paise"]))
        if kind == "quote_reminder":
            text = f"Vanakkam {first}, a gentle reminder about quote {number} from {shop} ({total})."
        else:
            text = f"Quote {number} from {shop}\nVanakkam {first} 🙏\n" + "\n".join(
                f"• {i['name']} × {i['qty']}" for i in items[:12]) + f"\nTotal {total}"
            if deal.get("discount_paise"):
                text += f" (after {_rupees(int(deal['discount_paise']))} discount)"
        advance = int(deal.get("advance_paise") or 0)
        extra = []
        if advance:
            extra.append(f"Advance {_rupees(advance)} to confirm")
        if deal.get("ready_in_days"):
            extra.append(f"ready in {deal['ready_in_days']} days")
        if extra:
            text += "\n" + " · ".join(extra)
        if deal.get("quote_valid_until"):
            text += f"\nValid till {_day(deal['quote_valid_until'])}"
        if url:
            text += f"\nSee or download it: {url}"
        return text, [first, number, shop, summary, total]
    if kind == "confirmed":
        advance = min(int(deal.get("advance_paise") or 0), due)
        text = f"Nandri {first}! 🎉 Order {number} from {shop} is confirmed."
        if advance and link:
            text += f" Pay the {_rupees(advance)} advance here to start: {link}"
        elif advance:
            text += f" Advance to start: {_rupees(advance)}."
        update = f"it is confirmed{f', advance {_rupees(advance)}' if advance else ''}"
        return text, [first, number, shop, update, link or bill_url(deal.get("bill_token")) or number]
    if kind == "refund":
        refund = deal.get("_refund") or {}
        amount = _rupees(int(refund.get("amount_paise") or 0))
        if refund.get("method") == "razorpay":
            text = f"Vanakkam {first}, the refund of {amount} for order {number} from {shop} has started. It reaches your account in 5-7 working days."
            update = f"refund of {amount} started, 5-7 working days"
        else:
            how = METHOD_LABELS.get(refund.get("method"), "")
            text = f"Vanakkam {first}, {shop} has given back {amount} for order {number}{f' by {how}' if how else ''}."
            update = f"{amount} refunded{f' by {how}' if how else ''}"
        return text, [first, number, shop, update, bill_url(deal.get("bill_token")) or number]
    if kind == "bill":
        url = bill_url(deal.get("bill_token")) or ""
        bill_no = deal.get("invoice_number") or number
        text = f"Vanakkam {first} 🙏 Thank you for shopping at {shop}.\nYour bill {bill_no} for {_rupees(int(deal['total_paise']))}"
        if 0 < due < int(deal["total_paise"]):
            text += f" (paid {_rupees(int(deal.get('paid_paise') or 0))}, balance {_rupees(due)})"
        text += f": {url}" if url else "."
        previous = deal.get("previous_balance")  # P77: an older order's balance paid with this bill
        if previous:
            text += f"\nPrevious balance, order {previous['order_label']}: {_rupees(int(previous['paise']))} paid"
        return text, [first, shop, bill_no, _rupees(int(deal["total_paise"])), url or number]
    if kind in ("cancelled", "cod_timeout", "sold_out"):
        url = bill_url(deal.get("bill_token")) or number
        if kind == "sold_out":
            items = ", ".join(deal.get("_short") or []) or "an item"
            text = f"Sorry, {items} just sold out, so we can't confirm order {number}. We'll call you."
            return text, [first, number, shop, f"{items} sold out, so it can't be confirmed. We'll call you", url]
        if kind == "cod_timeout":
            text = f"Vanakkam {first}, we didn't hear back, so order {number} from {shop} is cancelled. Message us here to order again."
            return text, [first, number, shop, "it is cancelled as we didn't hear back", url]
        why = CANCEL_REASON_FOR_CUSTOMER.get(deal.get("_reason") or "", "")
        text = f"Vanakkam {first}, order {number} from {shop} is cancelled{why}. Sorry about that. Message us here to order again."
        return text, [first, number, shop, f"it is cancelled{why}", url]
    if kind == "auto_cancelled":
        return (f"Order {number} was cancelled as it wasn't paid. Want it again? Reply here.",
                [first, number, shop])
    if kind == "stage":
        from app.services import order_stages
        stage = deal.get("_stage") or order_stages.one(deal.get("work_stage") or DEFAULT_SETTINGS["working_label"])
        return order_stages.words(stage, number), [first, number, shop, stage["name"]]
    cod = deal.get("shop_payment") == "cod"
    if kind == "ready":
        pickup = deal.get("handover") != "courier"
        address = _pickup_address(tenant_id) if pickup else ""
        where = f" at {address}" if address else ""
        update = f"it is ready for pickup{where}" if pickup else "it is packed and ready to send"
        if due:
            update += f", {_rupees(due)} to pay in cash when it arrives" if cod else f", balance {_rupees(due)}"
        text = f"Vanakkam {first} 🎉 Your order {number} from {shop} is ready" + (f" for pickup{where}." if pickup else ".")
        if due and cod:
            text += f"\nPlease keep {_rupees(due)} ready to pay in cash when it arrives."
        elif due:
            text += f"\nBalance {_rupees(due)}" + (f". Pay here: {link}" if link else ". You can pay at the shop.")
        return text, [first, number, shop, update, link or bill_url(deal.get("bill_token")) or number]
    if kind == "shipped":
        courier = deal.get("courier") or "the courier"
        track = deal.get("tracking_id") or ""
        update = f"it is on the way with {courier}" + (f", tracking ID {track}" if track else "")
        text = f"Vanakkam {first} 🚚 Your order {number} from {shop} is on the way with {courier}."
        if track:
            text += f"\nTracking ID: {track}"
        if cod and due:
            text += f"\nPlease keep {_rupees(due)} ready to pay in cash when it arrives."
            update += f", {_rupees(due)} to pay in cash when it arrives"
        return text, [first, number, shop, update, bill_url(deal.get("bill_token")) or number]
    if kind == "delivered":
        done = "delivered" if deal.get("handover") == "courier" else "picked up"
        review = order_settings(tenant_id).get("google_review_link") or ""
        text = f"Vanakkam {first} 🙏 Thank you for choosing {shop}! Your order {number} is {done}."
        if review:
            text += f"\nIf you liked it, a quick Google review helps us a lot: {review}"
        update = f"it is {done}, thank you" + (" - a Google review helps us a lot" if review else "")
        return text, [first, number, shop, update, review or bill_url(deal.get("bill_token")) or number]
    # reminder / pay_link
    text = (f"Vanakkam {first}, a gentle reminder from {shop}: {_rupees(due)} is still to pay for order {number}."
            if kind == "reminder" else f"Vanakkam {first}, here is the payment link for order {number} from {shop}: {_rupees(due)}.")
    if link:
        text += f"\nPay here: {link}"
    return text, [first, shop, _rupees(due), number, link or number]


def share_url(phone: str | None, text: str) -> str | None:
    digits = re.sub(r"\D", "", phone or "")
    if not digits:
        return None
    return f"https://wa.me/{digits}?text={quote(text)}"


def _approved_order_template(db, tenant_id: str, kind: str, *, key: str | None = None) -> dict | None:
    from app.services.call_details_share import _approved_templates
    wanted = ORDER_TEMPLATES[key or TEMPLATE_FOR_KIND[kind]]["name"]
    return next((t for t in _approved_templates(db, tenant_id, with_media=True, own_files=True)
                 if t.get("name") == wanted), None)


def _pay_now_template(db, tenant_id: str, kind: str, values: list[str]) -> tuple[dict, list[str], str] | None:
    """(the approved Pay now version, its 4 values, the button's pay token) when this message's link ({{5}}) is
    Anril's own pay page and that version is approved; else None and the old template goes."""
    from app.services.pay_page import pay_suffix
    key = f"{TEMPLATE_FOR_KIND[kind]}_pay"
    suffix = pay_suffix(values[4]) if key in ORDER_TEMPLATES and len(values) == 5 else None
    template = _approved_order_template(db, tenant_id, kind, key=key) if suffix else None
    return (template, values[:4], suffix) if template else None


def _approved_media_template(db, tenant_id: str, name: str) -> dict | None:
    """An approved template with a picture/document header (the text-only lookup skips those)."""
    from app.config_dynamic import get_setting
    waba_id = get_setting("meta_waba_id", tenant_id=tenant_id)
    if not waba_id:
        return None
    rows = (
        db.table("message_templates").select("*").eq("tenant_id", tenant_id).eq("name", name).execute()
    ).data or []
    return next((r for r in rows if (r.get("status") or "").upper() == "APPROVED" and r.get("meta_waba_id") == waba_id), None)


def public_api_base() -> str:
    from app.config import settings as env_settings
    return (env_settings.public_base_url or "https://aira-ai-5tfr.onrender.com").rstrip("/")


def bill_file_url(token: str, is_pdf: bool) -> str:
    return f"{public_api_base()}/api/v1/public/bills/{token}/{'invoice.pdf' if is_pdf else 'picture.png'}"


def bill_file(db, token: str) -> tuple[bytes, str, str] | None:
    """(bytes, content type, file name) of the bill as WhatsApp carries it: the tax invoice
    PDF for a GST bill, a receipt picture otherwise. None when the link is wrong."""
    from app.services import bill_files
    bill = public_bill(db, token)
    if not bill:
        return None
    if bill["bill_type"] == "gst":
        return bill_files.invoice_pdf(bill), "application/pdf", bill_files.pdf_filename(bill)
    return bill_files.bill_png(bill), "image/png", f"Bill {bill_files.bill_number(bill).replace('/', '-')}.png"


def _bill_amount_text(deal: dict) -> str:
    total, due = int(deal.get("total_paise") or 0), balance_paise(deal)
    text = _rupees(total)
    if 0 < due < total:
        text += f" (paid {_rupees(int(deal.get('paid_paise') or 0))}, balance {_rupees(due)})"
    return text


async def _send_bill_file(db, tenant_id: str, deal: dict, phone: str, caption: str, first: str,
                          window: bool) -> tuple[str, str, str, dict] | None:
    """The bill with the file on top: inside 24 hours as a picture/PDF with the caption,
    outside as the approved anril_bill_picture / anril_bill_pdf template. Returns
    (Meta message id, via, the text as the customer sees it, media fields for messages),
    or None so the caller falls back to the plain-text bill."""
    import asyncio
    from app.services.meta_cloud import open_window_number, send_media_message, send_template_message, upload_media_to_meta
    token = deal.get("bill_token")
    if not token:
        return None
    is_gst = (deal.get("bill_type") or "gst") == "gst"
    spec = ORDER_TEMPLATES["bill_pdf" if is_gst else "bill_picture"]
    template = None if window else _approved_media_template(db, tenant_id, spec["name"])
    if not window and not template:
        return None
    made = await asyncio.to_thread(bill_file, db, token)
    if not made:
        return None
    data, content_type, filename = made
    # Inside the window the file must go from the number the customer wrote to, and be uploaded under it too.
    from_number = await open_window_number(phone, tenant_id) if window else None
    media_id = await upload_media_to_meta(data, content_type, filename, tenant_id=tenant_id, phone_number_id=from_number)
    wa_type = "document" if is_gst else "image"
    media = {"media_type": wa_type, "media_url": bill_file_url(token, is_gst)}
    if window:
        resp = await send_media_message(phone, media_id=media_id, wa_type=wa_type, caption=caption[:1024],
                                        filename=filename if is_gst else None, tenant_id=tenant_id,
                                        phone_number_id=from_number)
        sid = ((resp or {}).get("messages") or [{}])[0].get("id")
        return (sid, "text", caption, media) if sid else None
    values = [first, deal.get("invoice_number") or order_label(deal), _shop_name(db, tenant_id), _bill_amount_text(deal)]
    values = [_one_line(v) for v in values]
    header = {"id": media_id, **({"filename": filename} if is_gst else {})}
    components = [
        {"type": "header", "parameters": [{"type": wa_type, wa_type: header}]},
        {"type": "body", "parameters": [{"type": "text", "text": v} for v in values]},
        {"type": "button", "sub_type": "url", "index": "0", "parameters": [{"type": "text", "text": token}]},
    ]
    resp = await send_template_message(phone, template["name"], template.get("language") or "en",
                                       components=components, tenant_id=tenant_id)
    sid = ((resp or {}).get("messages") or [{}])[0].get("id")
    body = spec["body"]
    for n, v in enumerate(values, start=1):
        body = body.replace(f"{{{{{n}}}}}", v)
    from app.services.template_log import template_fields_by_name
    media = {**media, **template_fields_by_name(db, tenant_id, template["name"], values=values)}
    return (sid, "template", f"{body}\n{spec['footer']}", media) if sid else None


async def _send_order_template(db, tenant_id: str, phone: str, template: dict, values: list[str],
                               payloads: list[str] | None, *, lead_id: str | None = None, deal_id: str | None = None,
                               lead_name: str | None = None, url_suffix: str | None = None) -> tuple[str | None, str]:
    """An approved order template, with quick-reply payloads on its buttons (the quote's
    Accept / Ask), and its header (services/template_header.py). Returns (Meta message id, the text as the
    customer sees it). Raises record_files.NoFile when it needs this customer's own file and there is none."""
    from fastapi import HTTPException
    from app.services import template_header
    from app.services.call_details_share import prepare_template
    from app.services.meta_cloud import send_template_message
    template, vals, content = prepare_template(db, tenant_id, template["id"], [_one_line(v) for v in values],
                                               own_files=True)
    header = await template_header.components(db, tenant_id, template, lead_id=lead_id, deal_id=deal_id,
                                              lead_name=lead_name)
    components = header + ([{"type": "body", "parameters": [{"type": "text", "text": v} for v in vals]}] if vals else [])
    for index, payload in enumerate(payloads or []):
        components.append({"type": "button", "sub_type": "quick_reply", "index": str(index),
                           "parameters": [{"type": "payload", "payload": payload}]})
    if url_suffix:  # a Pay now template: the pay page's token fills the button's link
        from app.services.pay_page import pay_button_component
        components.append(pay_button_component(url_suffix, len(payloads or [])))
    try:
        resp = await send_template_message(phone, template["name"], template.get("language") or "en",
                                           components=components, tenant_id=tenant_id)
    except HTTPException as e:
        raise OrderError(f"WhatsApp didn't send it: {str(e.detail)[:200]}")
    return ((resp or {}).get("messages") or [{}])[0].get("id"), content


async def notify(db, tenant_id: str, deal_id: str, kind: str, *, user_id: str | None = None,
                 pay_link: str | None = None, sender: dict | None = None, buttons: list[dict] | None = None,
                 extra: dict | None = None) -> dict:
    """Send the customer one update about their order. Returns
    {"sent": bool, "via": "text"|"template"|None, "share_url": str|None, "text": str, "reason": str|None}.
    Never raises: the order change it follows has already happened."""
    deal = {**_load(db, tenant_id, deal_id), **(extra or {})}
    text, values = compose(db, tenant_id, deal, kind, pay_link=pay_link)
    result = {"sent": False, "via": None, "share_url": None, "text": text, "reason": None}
    lead = {}
    if deal.get("lead_id"):
        res = (
            db.table("leads").select("id, phone, opted_out, last_inbound_at, blocked_at")
            .eq("id", deal["lead_id"]).eq("tenant_id", tenant_id).maybe_single().execute()
        )
        lead = (res.data if res else None) or {}
    phone = lead.get("phone")
    if not phone:
        result["reason"] = "no_phone"
        return result
    if lead.get("blocked_at"):
        # Full block (services/blocked_guard.py): no message and no "share it yourself" link.
        logger.info(f"Order {deal_id}: {kind} message not sent, the person is blocked")
        result["reason"] = "blocked"
        return result
    result["share_url"] = share_url(phone, text)
    # Said stop does not stop this (Prem, 2026-12-18): STOP is about offers, this is their own order.
    try:
        from app.config_dynamic import get_setting
        if not (get_setting("meta_phone_number_id", tenant_id=tenant_id) and get_setting("meta_access_token", tenant_id=tenant_id)):
            result["reason"] = "whatsapp_not_connected"
            return result
        from app.services.call_details_share import window_open
        sid, via, content, media = None, None, text, {}
        tpl_log: dict = {}
        window = window_open(lead.get("last_inbound_at"), _now())
        if kind == "bill":
            try:
                sent = await _send_bill_file(db, tenant_id, deal, phone, text, values[0], window)
            except Exception as e:  # the plain-text bill below still goes
                logger.warning(f"Order {deal_id}: bill file didn't go, sending text: {e}")
                sent = None
            if sent:
                sid, via, content, media = sent
        if not sid and window:
            if buttons:
                from app.services.meta_cloud import send_interactive_buttons
                resp = await send_interactive_buttons(phone, text[:1024], buttons, tenant_id=tenant_id)
                sid = ((resp or {}).get("messages") or [{}])[0].get("id")
            else:  # a pay link in it goes as a Pay button
                from app.services.deal_turn import send_text_with_pay_button
                sid, content = await send_text_with_pay_button(phone, text, tenant_id=tenant_id)
            via = "text" if sid else None
        if not sid:
            # Pay now only when money is still owed online: never for a paid order or cash on delivery.
            owed_online = balance_paise(deal) > 0 and deal.get("shop_payment") != "cod"
            pay_now = _pay_now_template(db, tenant_id, kind, values) if owed_online else None
            template, url_suffix = (pay_now[0], pay_now[2]) if pay_now else (_approved_order_template(db, tenant_id, kind), None)
            if pay_now:
                values = pay_now[1]
            if template:
                from app.services.record_files import NoFile
                try:
                    sid, content = await _send_order_template(
                        db, tenant_id, phone, template, values, [b["id"] for b in buttons] if buttons else None,
                        lead_id=deal.get("lead_id"), deal_id=deal_id, lead_name=lead.get("name"), url_suffix=url_suffix)
                except NoFile:
                    result["reason"] = "no_file"
                    return result
                via = "template" if sid else None
                if sid:
                    from app.services.template_log import template_fields
                    tpl_log = template_fields(template, words=content)
        if not sid:
            result["reason"] = "outside_24h_no_template"
            return result
        msg = db.table("messages").insert({
            "lead_id": lead["id"], "tenant_id": tenant_id, "direction": "outbound", "channel": "whatsapp",
            "content": content, "is_ai_generated": False, "meta_message_id": sid, **media, **tpl_log, **(sender or {}),
        }).execute().data or []
        db.table("deal_messages").insert({
            "tenant_id": tenant_id, "deal_id": deal_id, "kind": kind, "sent_via": via, "body": content,
            "message_id": msg[0]["id"] if msg else None, "created_by": user_id,
        }).execute()
        result.update({"sent": True, "via": via, "text": content})
    except Exception as e:
        logger.warning(f"Order {deal_id}: {kind} WhatsApp failed: {e}")
        result["reason"] = "send_failed"
    return result


def log_shared(db, tenant_id: str, deal_id: str, kind: str, text: str, user_id: str | None) -> None:
    """Staff sent it from their own phone with Share on WhatsApp."""
    deal = _load(db, tenant_id, deal_id)
    if kind == "stage" and deal.get("work_stage"):  # told by hand: Anril doesn't tell them again
        from app.services import order_stages
        order_stages.claim(db, tenant_id, deal_id, deal["work_stage"])
    db.table("deal_messages").insert({
        "tenant_id": tenant_id, "deal_id": deal_id, "kind": kind, "sent_via": "share",
        "body": (text or "")[:2000], "created_by": user_id,
    }).execute()


async def _balance_link(db, tenant_id: str, deal: dict) -> str | None:
    """A Razorpay link for what is left, or None when Razorpay isn't set up."""
    if balance_paise(deal) <= 0:
        return None
    if deal.get("payment_link") and not deal.get("paid_paise"):
        return deal["payment_link"]
    try:
        link = await deals_service.send_payment_link(tenant_id, deal["id"], send_whatsapp_message=False, db=db)
        return link["payment_link"]
    except Exception as e:
        logger.info(f"Order {deal['id']}: no balance link ({e})")
        return None


# ─────────────────────────────────────────────────────────────── payments + delivery

async def take_payment(db, tenant_id: str, deal_id: str, amount_paise: int, method: str, *,
                       user_id: str | None = None, caller_id: str | None = None, note: str | None = None) -> dict:
    if method not in CARD_METHODS + ("bank_transfer", "other"):
        raise OrderError("Pick how they paid")
    try:
        out = deals_service.record_payment(tenant_id, deal_id, amount_paise, method, received_by=user_id,
                                           received_by_caller=caller_id, note=note, db=db)
    except DealError as e:
        raise OrderError(str(e))
    if out["status"] == "over":
        raise OrderError("That is more than what is left to pay")
    if out["status"] == "closed":
        raise OrderError("This order is cancelled")
    ensure_invoice(db, tenant_id, deal_id)
    if out.get("stale_link"):
        await deals_service.cancel_stale_link(out["stale_link"])
    from app.services import booking_messages
    await booking_messages.confirm_paid_booking(db, tenant_id, deal_id)  # a booking's advance taken in cash; never raises
    return out


async def send_pay_link(db, tenant_id: str, deal_id: str, *, user_id: str | None = None, kind: str = "pay_link",
                        sender: dict | None = None) -> dict:
    deal = _load(db, tenant_id, deal_id)
    if deal["stage"] in ("won", "lost") or balance_paise(deal) <= 0:
        raise OrderError("Nothing is left to pay on this order")
    if kind == "reminder" and is_cod(deal):
        # staff can still send a pay link on purpose (kind="pay_link"); never a "please pay" reminder
        raise OrderError("This is a cash on delivery order: they pay when it arrives. Send a pay link only if they ask.")
    link = await _balance_link(db, tenant_id, deal)
    if not link:
        raise OrderError("Payment links need Razorpay. Connect it in Settings › Payments, or record the payment by hand.")
    if kind == "reminder":
        _mark_reminded(db, tenant_id, deal)
    sent = await notify(db, tenant_id, deal_id, kind, user_id=user_id, pay_link=link, sender=sender)
    return {**sent, "payment_link": link}


REMIND_ALL_CAP = 20          # one tap sends at most this many (each may make a Razorpay link)
REMIND_ALL_GAP = timedelta(hours=24)


async def remind_all(db, tenant_id: str, *, channel: str | None = None, days: int | None = 30, state: str = "all",
                     user_id: str | None = None, sender: dict | None = None, dry_run: bool = False) -> dict:
    """v9.2 screen 127: "Remind all" on Still to collect. Same channel + period as the table.
    Skips anyone reminded in the last 24 hours, blocked or without a phone (Said stop is reminded); at most 20 a tap
    (tap again for the next 20, the ones just sent are then skipped as reminded)."""
    since = _since(days)

    def query():
        q = (db.table("deals").select("id, stage, total_paise, paid_paise, refunded_paise, last_reminder_at, "
                                      "shop_payment, leads(phone, blocked_at)")
             .eq("tenant_id", tenant_id).not_.in_("stage", ["won", "lost"]))
        if channel in ("online", "store"):
            q = q.eq("channel", channel)
        if since:
            q = q.gte("created_at", since.isoformat())
        return q

    from app.services.reports_common import paged
    deals = paged(query, order_by="id")
    now = _now()
    ready, recent, cant = [], 0, 0
    for d in deals:
        wanted = (state,) if state in ("waiting", "advance") else ("waiting", "advance")  # the chip on screen
        if payment_state(d) not in wanted or balance_paise(d) <= 0 or is_cod(d):   # COD pays at the door
            continue
        lead = d.get("leads") or {}
        if not lead.get("phone") or lead.get("blocked_at"):  # Said stop still gets it: their own order
            cant += 1
            continue
        last = d.get("last_reminder_at")
        if last and now - datetime.fromisoformat(str(last).replace("Z", "+00:00")) < REMIND_ALL_GAP:
            recent += 1
            continue
        ready.append(d["id"])
    out = {"ready": len(ready), "will_send": min(len(ready), REMIND_ALL_CAP), "skipped_recent": recent,
           "skipped_cant": cant, "sent": 0, "share_only": 0, "failed": 0, "left": max(0, len(ready) - REMIND_ALL_CAP)}
    if dry_run:
        return out
    for deal_id in ready[:REMIND_ALL_CAP]:
        try:
            res = await send_pay_link(db, tenant_id, deal_id, user_id=user_id, kind="reminder", sender=sender)
        except OrderError:
            out["failed"] += 1
            continue
        if res.get("sent"):
            out["sent"] += 1
        else:
            out["share_only"] += 1
    return out


def _mark_reminded(db, tenant_id: str, deal: dict) -> None:
    db.table("deals").update({
        "reminders_sent": int(deal.get("reminders_sent") or 0) + 1, "last_reminder_at": _now().isoformat(),
        "reminders_from": deal.get("reminders_from") or _now().isoformat(),
    }).eq("id", deal["id"]).eq("tenant_id", tenant_id).execute()


DELIVERY_ACTIONS = ("working", "ready", "shipped", "delivered")


async def move_delivery(db, tenant_id: str, deal_id: str, action: str, *, handover: str | None = None,
                        courier: str | None = None, tracking_id: str | None = None, tell_customer: bool = True,
                        user_id: str | None = None, sender: dict | None = None, stage: str | None = None) -> dict:
    """stage: with "working", the named stage to move to (Order settings); without it, the plain working step."""
    from app.services import order_stages
    if action not in DELIVERY_ACTIONS or (stage is not None and action != "working"):
        raise OrderError("Unknown step")
    deal = _load(db, tenant_id, deal_id)
    if deal["stage"] == "lost":
        raise OrderError("This order is cancelled")
    if deal.get("handover") == "taken":
        raise OrderError("The customer already took this order")
    move = order_stages.plan(tenant_id, deal, stage) if action == "working" else None
    if action == "working" and move is None:
        return {"message": None}  # already at that stage
    if is_cod(deal) and deal["stage"] == "awaiting_payment" and not deal.get("cod_confirmed_at"):
        # Staff packing a COD order nobody confirmed yet: they have spoken to the customer. It is confirmed
        # in the same locked step as the customer's own tap, so the last piece is never promised twice.
        from app.services import shop_cod
        out = shop_cod.confirm(db, tenant_id, deal_id)
        if out["status"] == "short":
            raise OrderError(f"Can't pack: {', '.join(out['short'])} sold out. Call the customer.")
        if out["status"] != "confirmed":
            raise OrderError("This order can't be confirmed now: it timed out or was cancelled.")
    now = _now().isoformat()
    patch: dict = {"delivery_status": action, **(move["patch"] if move else {})}
    if handover in ("pickup", "courier"):
        patch["handover"] = handover
    elif not deal.get("handover"):
        patch["handover"] = "courier" if action == "shipped" else "pickup"
    if action == "ready":
        patch["ready_at"] = now
        if balance_paise(deal) > 0:
            patch.update({"reminders_from": now, "reminders_sent": 0})
    if action == "shipped":
        name = (courier or "").strip()[:60]
        if not name:
            raise OrderError("Add the courier's name")
        patch.update({"shipped_at": now, "courier": name, "tracking_id": (tracking_id or "").strip()[:80] or None,
                      "handover": "courier"})
    if action == "delivered":
        patch["delivered_at"] = now
    query = db.table("deals").update(patch).eq("id", deal_id).eq("tenant_id", tenant_id)
    if move and move["stage"]:
        # Only while it is still being worked on: another person may have marked it ready, sent it or cancelled it.
        if not (query.neq("stage", "lost").in_("delivery_status", ["none", "working"])
                .or_("handover.is.null,handover.neq.taken").execute().data):
            raise OrderError("This order was moved on or cancelled a moment ago. Refresh and look again.")
        _audit(db, tenant_id, user_id, order_stages.STAGE_MOVED, deal_id, {
            "from": move["was"], "to": move["stage"]["name"], "by_name": _actor_name(db, tenant_id, user_id)})
        return {"message": await order_stages.tell(db, tenant_id, deal_id, move["stage"], user_id=user_id, sender=sender)
                if tell_customer else None}
    query.execute()
    message = None
    if tell_customer and action in ("ready", "shipped", "delivered"):
        # cash on delivery: the ready message asks them to keep the cash ready, never a pay link
        link = await _balance_link(db, tenant_id, {**deal, **patch}) if action == "ready" and not is_cod(deal) else None
        message = await notify(db, tenant_id, deal_id, action, user_id=user_id, pay_link=link, sender=sender)
    if action == "delivered":
        from app.services import journey_starts
        from app.services.auto_archive import archive_after_delivery
        archive_after_delivery(db, tenant_id, deal.get("lead_id"), deal_id)
        journey_starts.on_delivered(db, tenant_id, {**deal, **patch})   # never raises
    return {"message": message}


def change_ready_by(db, tenant_id: str, deal_id: str, ready_by: str) -> dict:
    """Staff move the promised date. Moved later (and there was a date) -> journeys "An order's date is moved
    later", once per new date: the delay message is always a person's decision, never automatic."""
    deal = _load(db, tenant_id, deal_id)
    if deal["stage"] == "lost":
        raise OrderError("This order is cancelled")
    if deal.get("delivery_status") == "delivered" or deal.get("handover") == "taken":
        raise OrderError("This order is already delivered")
    try:
        new = date.fromisoformat(str(ready_by))
    except ValueError:
        raise OrderError("Pick a date")
    if new < _now().astimezone(IST).date():
        raise OrderError("Pick today or a later date")
    old = deal.get("ready_by")
    db.table("deals").update({"ready_by": new.isoformat()}).eq("id", deal_id).eq("tenant_id", tenant_id).execute()
    if old and new > date.fromisoformat(str(old)[:10]):
        from app.services import journey_starts
        journey_starts.on_date_moved(db, tenant_id, deal, new)   # never raises
    return {"ready_by": new.isoformat()}


# ─────────────────────────────────────────────────────────────── New bill

def _find_or_make_customer(db, tenant_id: str, phone: str | None, name: str | None) -> str | None:
    if not (phone or "").strip():
        return None
    from app.services.inbound_lead import create_inbound_lead
    lead_id = create_inbound_lead(tenant_id, phone.strip(), "store", name=(name or "").strip() or None,
                                  opt_in_source="manual", db=db)
    if not lead_id:
        raise OrderError("That phone number doesn't look right")
    if (name or "").strip():
        db.table("leads").update({"name": name.strip()[:120]}).eq("id", lead_id).eq("tenant_id", tenant_id).is_("name", "null").execute()
    return lead_id


def _check_stock(db, tenant_id: str, lines: list[dict]) -> list[dict]:
    """Lines asking for more than is on the shelf (not blocking: the bill shows a warning)."""
    short = []
    variant_ids = [li["variant_id"] for li in lines if li.get("variant_id")]
    item_ids = [li["catalog_item_id"] for li in lines if li.get("catalog_item_id") and not li.get("variant_id")]
    stock: dict[str, int | None] = {}
    if variant_ids:
        for r in db.table("catalog_item_variants").select("id, stock_quantity").eq("tenant_id", tenant_id).in_("id", variant_ids).execute().data or []:
            stock[r["id"]] = r.get("stock_quantity")
    if item_ids:
        for r in db.table("catalog_items").select("id, stock_quantity").eq("tenant_id", tenant_id).in_("id", item_ids).execute().data or []:
            stock[r["id"]] = r.get("stock_quantity")
    for li in lines:
        key = li.get("variant_id") or li.get("catalog_item_id")
        have = stock.get(key) if key else None
        if have is not None and int(li["qty"]) > int(have):
            short.append({"name": li["name"] + (f" ({li['variant_label']})" if li.get("variant_label") else ""), "available": have})
    return short


def _staff_place(db, tenant_id: str, user_id: str | None) -> str | None:
    """The place a teammate works at (Team: staff tied to a place, migration 314); None = the bill place."""
    if not user_id:
        return None
    try:
        rows = (db.table("tenant_users").select("place_id, role").eq("tenant_id", tenant_id).eq("user_id", user_id)
                .limit(1).execute().data or [])
    except Exception:
        return None
    if rows and rows[0].get("role") == "owner":  # owners are never tied to a place
        return None
    place = rows[0].get("place_id") if rows else None
    return place if isinstance(place, str) else None


LINK_NOT_SET_UP = "Payment links need Razorpay. Connect it in Settings › Payments, or pick Cash / UPI / Card."
LINK_KEYS_REJECTED = ("Razorpay turned down this shop's keys, so no link was made. "
                      "Check them in Settings › Payments, or pick Cash / UPI / Card.")
LINK_FAILED = "Couldn't make a payment link. Check Razorpay in Settings › Payments, or pick Cash / UPI / Card."
BILL_IN_PROGRESS = "This bill is still being saved from your last press. Wait a few seconds, then press again."


def _link_problem(e: Exception) -> str:
    """What staff read on New bill when the pay link couldn't be made."""
    from app.services.payment_razorpay import RazorpayKeysRejected, RazorpayNotSetUp
    if isinstance(e, RazorpayNotSetUp):
        return LINK_NOT_SET_UP
    if isinstance(e, RazorpayKeysRejected):
        return LINK_KEYS_REJECTED
    return LINK_FAILED


def _drop_unsent_bill(db, tenant_id: str, deal_id: str) -> None:
    """Take back a bill whose pay link failed (its items go too). Never raises: the link error is what staff see."""
    try:
        db.table("coupon_uses").delete().eq("deal_id", deal_id).eq("tenant_id", tenant_id).execute()
        db.table("deal_items").delete().eq("deal_id", deal_id).eq("tenant_id", tenant_id).execute()
        db.table("deals").delete().eq("id", deal_id).eq("tenant_id", tenant_id).execute()
    except Exception as e:
        logger.warning(f"Bill {deal_id}: couldn't take back the unsent order: {e}")


async def create_bill(db, tenant_id: str, data: dict, *, user_id: str | None = None, sender: dict | None = None,
                      may_change_advance: bool = True) -> dict:
    """The shop counter. data:
       mode "now" (customer takes it) | "later" (pickup or courier, maybe an advance)
       phone, name                   -- optional; no phone = walk-in, nothing is sent
       items [{catalog_item_id, variant_id?, qty, unit_price_paise?, name?}]
       discount_paise, bill_type "gst"|"simple", gstin, business (B2B)
       sold_by (caller id) | sold_by_ai
       method "cash"|"upi"|"card"|"link", advance_paise (later only), handover, ready_by, notes
       WhatsApp shop only (all optional, defaults keep every staff caller unchanged):
       lead_id (trusted caller's customer), source "walk_in"|"whatsapp", channel "store"|"online",
       ship_to (address dict), shop_payment "online"|"cod", return_url_base (the pay link sends the
       browser to f"{return_url_base}/order/{bill_token}"), send_invoice_on_paid, send_message (False:
       the customer is on the shop page, so no bill/pay-link WhatsApp message)"""
    from app.services.business_details import prices_include_gst
    mode = data.get("mode")
    if mode not in ("now", "later"):
        raise OrderError("Pick Taking it now or Deliver later")
    method = data.get("method")
    if method not in CARD_METHODS + ("link",):
        raise OrderError("Pick how they pay")
    settle_id, settle_paise = data.get("settle_order_id") or None, data.get("settle_paise") or None
    if bool(settle_id) != bool(settle_paise):
        raise OrderError("Send the old order and its balance together")
    if settle_id and (mode != "now" or method not in CARD_METHODS):
        raise OrderError(PREVIOUS_ONLY_NOW)
    bill_type = data.get("bill_type") or "gst"
    from app.services.business_details import charges_gst
    if bill_type == "gst" and not charges_gst(tenant_id, db):
        # composition / not registered / no GSTIN yet: no tax added, so the bill's lines add up to its total.
        # Never fails here (the WhatsApp shop bills through this too); the staff route refuses a chosen GST bill.
        bill_type = "simple"
    if bill_type not in ("gst", "simple"):
        raise OrderError("Pick GST bill or Simple bill")
    gstin = (data.get("gstin") or "").strip().upper() or None
    if gstin and not re.match(r"^[0-9]{2}[A-Z0-9]{13}$", gstin):
        raise OrderError("That GSTIN doesn't look right (15 letters and numbers)")
    if data.get("sold_by"):
        caller = db.table("callers").select("id").eq("id", data["sold_by"]).eq("tenant_id", tenant_id).limit(1).execute().data
        if not caller:
            raise OrderError("That teammate isn't on your team")
    source, channel = data.get("source") or "walk_in", data.get("channel") or "store"
    if source not in ("walk_in", "whatsapp") or channel not in ("store", "online"):
        raise OrderError("Unknown order source")
    shop_payment = data.get("shop_payment") or None
    if shop_payment not in (None, "online", "cod"):
        raise OrderError("Unknown shop payment")
    lead_id = data.get("lead_id") or _find_or_make_customer(db, tenant_id, data.get("phone"), data.get("name"))
    if method == "link" and not lead_id:
        raise OrderError("A payment link needs the customer's phone number")
    try:
        lines = deals_service._resolve_lines(tenant_id, data.get("items") or [], db)
    except DealError as e:
        raise OrderError(str(e))
    bill = compute_bill(lines, discount_paise=int(data.get("discount_paise") or 0),
                        include_gst=prices_include_gst(tenant_id, db), bill_type=bill_type)
    total = bill["total_paise"]
    if total <= 0:
        raise OrderError("The bill total must be more than zero")
    advance = int(data.get("advance_paise") or 0) if mode == "later" else total
    if advance < 0 or advance > total:
        raise OrderError("The advance can't be more than the total")
    advance_note = None
    if mode == "later":
        from app.services.order_quotes import advance_rule, order_advance, rule_text
        rule = advance_rule(tenant_id)
        asked = order_advance(db, tenant_id, lines, total)  # each item's own rule, else the shop's (315)
        if (rule["kind"] != "none" or asked) and advance != asked and not shop_payment:  # shop: paid in full or COD
            if not may_change_advance:
                from app.services.order_quotes import LOCKED_ADVANCE
                raise OrderError(LOCKED_ADVANCE)
            advance_note = (f"Advance rule {rule_text(rule)} ({_rupees(asked)}). "
                            f"Staff changed it to {_rupees(advance)} for this order.")
    ready_by = None
    if data.get("ready_by"):
        try:
            ready_by = date.fromisoformat(str(data["ready_by"])).isoformat()
        except ValueError:
            raise OrderError("Pick a ready date")
    handover = "taken" if mode == "now" else (data.get("handover") if data.get("handover") in ("pickup", "courier") else "pickup")
    client_ref = (data.get("client_ref") or "").strip() or None
    if client_ref and (again := _bill_by_ref(db, tenant_id, client_ref)):
        return await _again_with_previous(db, tenant_id, again, data, user_id=user_id)
    old, skipped = None, None  # P77: the old order is checked before anything is written
    if settle_id:
        try:
            old = check_previous_balance(db, tenant_id, lead_id, settle_id, int(settle_paise))
        except OrderError as e:
            if not data.get("queued"):
                raise  # a live save: staff fix it on screen
            # An offline bill sent later: the sale happened, so it is saved; the old balance is left out and said so.
            skipped = _skipped_previous(settle_id, int(settle_paise), e)
    from app.services import order_stages
    first_stage = order_stages.first(tenant_id)
    now = _now().isoformat()
    row = {
        "tenant_id": tenant_id, "lead_id": lead_id, "deal_number": deals_service._next_deal_number(db, tenant_id),
        "stage": "quoted", "source": source, "channel": channel, "handover": handover,
        "delivery_status": "delivered" if mode == "now" else "working",
        "delivered_at": now if mode == "now" else None,
        **({} if mode == "now" else first_stage),
        "total_paise": total, "discount_paise": bill["discount_paise"], "gst_paise": bill["gst_paise"],
        "bill_type": bill_type, "buyer_gstin": gstin, "buyer_business": (data.get("business") or "").strip()[:120] or None,
        "customer_name": (data.get("name") or "").strip()[:120] or None,
        "sold_by": data.get("sold_by") or None, "sold_by_ai": bool(data.get("sold_by_ai")) and not data.get("sold_by"),
        "created_by": user_id, "ready_by": ready_by, "notes": (data.get("notes") or "").strip()[:2000] or None,
        **({"place_id": staff_place} if (staff_place := _staff_place(db, tenant_id, user_id)) else {}),
        "bill_token": secrets.token_urlsafe(16), "advance_note": advance_note,
        **({"client_ref": client_ref} if client_ref else {}),
        **({"ship_to": data["ship_to"]} if data.get("ship_to") else {}),
        **({"shop_payment": shop_payment} if shop_payment else {}),
        **({"cod_confirm_by": data["cod_confirm_by"]} if shop_payment == "cod" and data.get("cod_confirm_by") else {}),
        **({"send_invoice_on_paid": True} if data.get("send_invoice_on_paid") else {}),
        **({"coupon_id": data["coupon_id"]} if data.get("coupon_id") else {}),
    }
    try:
        deal = db.table("deals").insert(row).execute().data[0]
    except Exception as e:
        if client_ref and _is_duplicate_ref(e) and (again := _bill_by_ref(db, tenant_id, client_ref)):
            # the same bill arrived twice at once: the other one made it
            return await _again_with_previous(db, tenant_id, again, data, user_id=user_id)
        if client_ref and "client_ref" in str(e):
            # Migration 337 not applied yet: make the bill without the key (as before #74).
            logger.warning("bill: client_ref column missing, saving without it")
            row.pop("client_ref", None)
            deal = db.table("deals").insert(row).execute().data[0]
        else:
            raise
    deals_service._insert_items(tenant_id, deal["id"], lines, db)
    if data.get("coupon_id"):  # Offers: one locked use of the code, before any link or payment
        from app.services import coupons
        problem = coupons.redeem(db, tenant_id, data["coupon_id"], lead_id, deal["id"], bill["discount_paise"])
        if problem:  # the last use went to another order a moment ago: take this one back
            _drop_unsent_bill(db, tenant_id, deal["id"])
            raise OrderError(problem)
    stock_short = _check_stock(db, tenant_id, lines) if mode == "now" else []

    outcome, link, warnings = None, None, []
    caller_id = data.get("sold_by") or None
    if method == "link":
        # No advance typed on a later order: the link is for the whole bill.
        try:
            back = data.get("return_url_base")
            made = await deals_service.send_payment_link(
                tenant_id, deal["id"], send_whatsapp_message=False, amount_paise=advance or total, db=db,
                callback_url=f"{back}/order/{deal['bill_token']}" if back else None)
            link = made["payment_link"]
        except Exception as e:
            logger.warning(f"Bill {deal['id']}: payment link failed: {e}")
            # Nothing is paid and no stock has moved yet: take the order back off, so a second press
            # (same send-once key) starts fresh instead of finding a half-made quote.
            _drop_unsent_bill(db, tenant_id, deal["id"])
            raise OrderError(_link_problem(e))
    elif advance > 0:
        outcome = await take_payment(db, tenant_id, deal["id"], advance, method, user_id=user_id, caller_id=caller_id)
        warnings = outcome.get("stock_warnings") or []
    else:
        db.table("deals").update({"stage": "awaiting_payment"}).eq("id", deal["id"]).eq("tenant_id", tenant_id).execute()
    # Logged once the bill stands, so a link that failed leaves no Activity log rows for an order that is gone.
    if advance_note:
        log_advance_change(db, tenant_id, user_id, deal["id"], advance_note, from_paise=asked, to_paise=advance)
    log_discount(db, tenant_id, user_id, deal["id"], discount_paise=bill.get("discount_paise") or 0,
                 subtotal_paise=bill.get("subtotal_paise") or 0, kind="bill")

    previous = skipped
    if old:
        # The second write. If it fails, the bill above stands (its own money is recorded), the old
        # order is left as it was, and the answer says so (status "failed" + reason); the bill
        # message then leaves the old balance out. The same bill sent again (same client_ref)
        # finishes it through _again_with_previous.
        previous = await _settle_for_bill(db, tenant_id, old, int(settle_paise), method, bill=deal,
                                          user_id=user_id, caller_id=caller_id)

    message = None
    if lead_id and data.get("send_message", True):
        kind = "pay_link" if method == "link" else "bill"
        paid_too = ({"extra": {"previous_balance": {"order_label": previous["order_label"], "paise": previous["paise"]}}}
                    if previous and previous["status"] == "settled" else {})
        message = await notify(db, tenant_id, deal["id"], kind, user_id=user_id, pay_link=link, sender=sender, **paid_too)
    return {"order": order_detail(db, tenant_id, deal["id"]), "message": message, "payment_link": link,
            "stock_short": stock_short, "stock_warnings": warnings,
            **({"previous_balance": previous} if previous else {})}


# ─────────────────────────────────────────────────────────────── P77: previous balance on New bill

PREVIOUS_ONLY_NOW = "Add the old balance only when they pay now."


class PreviousBalanceError(OrderError):
    """The customer's old order can't be paid with this bill. give_back: it can no longer take the
    amount taken for it (paid some other way, cancelled, a quote, or less is left now), so that money
    goes back; `why` is the first sentence staff read. Otherwise (more is left now) it is recorded by hand."""

    def __init__(self, message: str, *, label: str, give_back: bool = False, why: str | None = None):
        super().__init__(message)
        self.label, self.give_back, self.why = label, give_back, why


def _previous_note(bill_label: str) -> str:
    """The note on the old order's payment, and its "send once" mark: one place, so every check reads the same."""
    return f"Paid with bill {bill_label}"


def _previous_reason(label: str, paise: int, *, give_back: bool, why: str | None = None) -> str:
    """What staff read when the old balance was not recorded with a saved bill."""
    if give_back:
        return f"{why or f'{label} was already paid.'} You took {_rupees(paise)} for it on this bill: give it back."
    return (f"The bill is saved, but the balance of {label} wasn't recorded. "
            f"Open {label} and record the {_rupees(paise)} you took.")


def _changed_balance(label: str, due: int, expected: int, message: str) -> PreviousBalanceError:
    """Less left than was taken: give it back. More left: record what was taken by hand."""
    return PreviousBalanceError(message, label=label, give_back=due < expected,
                                why=f"The balance of {label} is now {_rupees(due)}.")


def _paid_with(db, tenant_id: str, order_id: str, note: str) -> bool:
    """This bill's balance payment is already on the old order (its note is the "send once" mark)."""
    return bool((
        db.table("deal_payments").select("id").eq("tenant_id", tenant_id).eq("deal_id", order_id)
        .eq("note", note).limit(1).execute()
    ).data)


def _deal_row(db, tenant_id: str, order_id: str) -> dict | None:
    return (db.table("deals").select("*").eq("id", order_id).eq("tenant_id", tenant_id).limit(1).execute().data
            or [None])[0]


def _customer_order(db, tenant_id: str, lead_id: str | None, order_id: str) -> dict:
    row = _deal_row(db, tenant_id, order_id)
    if not row or not lead_id or row.get("lead_id") != lead_id:
        raise OrderError("That order isn't this customer's.")
    return row


def check_previous_balance(db, tenant_id: str, lead_id: str | None, order_id: str, expected_paise: int) -> dict:
    """The older order a bill pays off: this tenant's, this customer's, still open, and its balance
    exactly what the screen showed (full balance only). Returns that order."""
    old = _customer_order(db, tenant_id, lead_id, order_id)
    label = order_label(old)
    if old.get("stage") == "lost":
        raise PreviousBalanceError(f"{label} is cancelled. Take it off this bill.", label=label, give_back=True,
                                   why=f"{label} is cancelled.")
    if old.get("stage") == "won" or balance_paise(old) <= 0:
        raise PreviousBalanceError(f"{label} is already paid. Take it off this bill.", label=label, give_back=True)
    due = balance_paise(old)
    if due != int(expected_paise):
        raise _changed_balance(label, due, int(expected_paise),
                               f"The balance of {label} is now {_rupees(due)}. Add it again to use the new amount.")
    if payment_state(old) not in ("waiting", "advance"):
        raise PreviousBalanceError(f"{label} is still a quote. Confirm it on the order first.", label=label,
                                   give_back=True, why=f"{label} is still a quote.")
    return old


async def settle_previous_balance(db, tenant_id: str, order_id: str, amount_paise: int, method: str, *,
                                  bill_label: str, user_id: str | None, caller_id: str | None) -> dict:
    """Pay the whole balance of an older order with a New bill: one take_payment on the OLD order,
    noted "Paid with bill D-1041". {"status": "settled"}, or {"status": "already"} when this bill's
    payment is already there (a retried or doubled save). Never part of the balance, never the old
    order's sold_by, nothing on the new bill (items, total, GST, stock). Raises PreviousBalanceError
    when the order was paid some other way (give_back) or its balance changed."""
    note = _previous_note(bill_label)
    if _paid_with(db, tenant_id, order_id, note):
        return {"status": "already"}
    old = _deal_row(db, tenant_id, order_id)
    if not old:
        raise OrderError("That order isn't this customer's.")
    label = order_label(old)
    if old.get("stage") == "won":
        raise PreviousBalanceError(f"{label} is already paid.", label=label, give_back=True)
    if old.get("stage") == "lost":
        raise PreviousBalanceError(f"{label} is cancelled.", label=label, give_back=True, why=f"{label} is cancelled.")
    if balance_paise(old) != int(amount_paise):
        raise _changed_balance(label, balance_paise(old), int(amount_paise),
                               f"The balance of {label} is now {_rupees(balance_paise(old))}.")
    try:
        out = await take_payment(db, tenant_id, order_id, int(amount_paise), method, user_id=user_id,
                                 caller_id=caller_id, note=note)
    except OrderError as e:
        if _paid_with(db, tenant_id, order_id, note):  # the same bill, saved twice at once, got there first
            return {"status": "already"}
        now = _deal_row(db, tenant_id, order_id) or {}
        if now.get("stage") == "won":  # "more than what is left": another payment finished it first
            raise PreviousBalanceError(f"{label} is already paid.", label=label, give_back=True) from e
        raise
    if not out.get("won"):  # can't happen with the full balance; never let it look settled
        raise PreviousBalanceError(f"{label} isn't fully paid.", label=label)
    return {"status": "settled"}


async def _settle_for_bill(db, tenant_id: str, old: dict, amount_paise: int, method: str, *, bill: dict,
                           user_id: str | None, caller_id: str | None) -> dict:
    """settle_previous_balance for a bill that is already saved. Never raises: a failure comes back
    in the answer (status "failed" + reason) instead of hiding the bill that was made."""
    label = order_label(old)
    out = {"order_id": old["id"], "order_label": label, "paise": int(amount_paise)}
    try:
        done = await settle_previous_balance(db, tenant_id, old["id"], int(amount_paise), method,
                                             bill_label=order_label(bill), user_id=user_id, caller_id=caller_id)
        return {**out, "status": done["status"]}
    except Exception as e:
        logger.error(f"Bill {bill.get('id')}: previous balance of order {old['id']} not recorded: {e}")
        if not isinstance(e, OrderError):
            # It broke part-way: the payment may have landed before the error. Look before saying no.
            try:
                now = _deal_row(db, tenant_id, old["id"]) or {}
                if now.get("stage") == "won" and _paid_with(db, tenant_id, old["id"], _previous_note(order_label(bill))):
                    return {**out, "status": "settled"}
            except Exception:
                pass
        return {**out, "status": "failed",
                "reason": _previous_reason(label, int(amount_paise), give_back=getattr(e, "give_back", False),
                                           why=getattr(e, "why", None))}


def _skipped_previous(order_id: str, amount_paise: int, e: OrderError) -> dict:
    """A queued (offline) bill whose old balance can't be paid any more: the bill is saved without it."""
    if isinstance(e, PreviousBalanceError):
        reason = _previous_reason(e.label, amount_paise, give_back=e.give_back, why=e.why)
        label = e.label
    else:  # not this customer's order: its number is not shown
        reason = f"{e} The bill is saved without it. You took {_rupees(amount_paise)} for it on this bill: give it back."
        label = None
    return {"order_id": order_id, "order_label": label, "paise": int(amount_paise), "status": "failed", "reason": reason}


async def _again_with_previous(db, tenant_id: str, again: dict, data: dict, *, user_id: str | None) -> dict:
    """A bill sent again with the same client_ref: nothing new is made or sent, but a previous
    balance the first try didn't get to is finished now (or found already paid by this bill)."""
    settle_id, settle_paise = data.get("settle_order_id"), data.get("settle_paise")
    if not (settle_id and settle_paise):
        return again
    bill = _load(db, tenant_id, again["order"]["id"])
    try:
        old = _customer_order(db, tenant_id, bill.get("lead_id"), settle_id)
        if _paid_with(db, tenant_id, settle_id, _previous_note(order_label(bill))):
            return {**again, "previous_balance": {"order_id": settle_id, "order_label": order_label(old),
                                                  "paise": int(settle_paise), "status": "already"}}
        old = check_previous_balance(db, tenant_id, bill.get("lead_id"), settle_id, int(settle_paise))
    except OrderError as e:
        return {**again, "previous_balance": _skipped_previous(settle_id, int(settle_paise), e)}
    previous = await _settle_for_bill(db, tenant_id, old, int(settle_paise), data.get("method"), bill=bill,
                                      user_id=user_id, caller_id=data.get("sold_by") or None)
    return {**again, "previous_balance": previous}


def _is_duplicate_ref(e: Exception) -> bool:
    text = str(e)
    return "23505" in text or "duplicate key" in text.lower()


def _bill_by_ref(db, tenant_id: str, client_ref: str) -> dict | None:
    """The bill already made with this "send once" key, shaped like a fresh create_bill answer (nothing re-sent)."""
    try:
        rows = (db.table("deals").select("id, payment_link").eq("tenant_id", tenant_id).eq("client_ref", client_ref)
                .limit(1).execute().data or [])
    except Exception as e:  # migration 337 not applied yet
        logger.info("bill by client_ref unavailable: %s", type(e).__name__)
        return None
    if not rows:
        return None
    order = order_detail(db, tenant_id, rows[0]["id"])
    if order["payment"] == "quote":
        # A saved bill is never left a quote: this is a press still making its pay link (staff may have
        # switched to Cash meanwhile), which may yet take it back. Never answer "Bill saved" for it.
        raise OrderError(BILL_IN_PROGRESS)
    return {"order": order, "message": None,
            "payment_link": rows[0].get("payment_link"), "stock_short": [], "stock_warnings": [], "repeated": True}


def _audit(db, tenant_id: str, user_id: str | None, action: str, target_id: str, metadata: dict) -> None:
    """Activity log row; never stops the order change it follows."""
    try:
        from app.services.audit_log import record_audit_event
        record_audit_event(db, tenant_id=tenant_id, actor_user_id=user_id, actor_role=None, action=action,
                           target_type="order", target_id=target_id, metadata=metadata)
    except Exception as e:
        logger.warning(f"Audit {action} for {target_id} failed: {e}")


def _actor_name(db, tenant_id: str, user_id: str | None) -> str | None:
    """Who a signed-in user is, in the shop's words: their teammate name, else "Owner"."""
    if not user_id:
        return None
    try:
        rows = db.table("callers").select("name").eq("tenant_id", tenant_id).eq("user_id", user_id).limit(1).execute().data or []
        if rows and rows[0].get("name"):
            return str(rows[0]["name"])
        users = db.table("tenant_users").select("role").eq("tenant_id", tenant_id).eq("user_id", user_id).limit(1).execute().data or []
        return "Owner" if users and users[0].get("role") == "owner" else None
    except Exception:
        return None


def log_advance_change(db, tenant_id: str, user_id: str | None, deal_id: str, note: str, *,
                       from_paise: int, to_paise: int) -> None:
    """Staff changed the advance the rule asked for: log {from, to, by, at} (the activity log keeps the time)."""
    _audit(db, tenant_id, user_id, "order.advance_changed", deal_id, {
        "note": note, "from_paise": int(from_paise), "to_paise": int(to_paise),
        "by_name": _actor_name(db, tenant_id, user_id),
    })


def log_discount(db, tenant_id: str, user_id: str | None, deal_id: str, *, discount_paise: int, subtotal_paise: int,
                 kind: str = "bill") -> None:
    """A discount given on a bill or quote goes in the Activity log (a bill without a discount writes nothing).
    Never raises: it runs while an order is being made."""
    try:
        if int(discount_paise or 0) <= 0:
            return
        _audit(db, tenant_id, user_id, "order.discount", deal_id, {
            "discount_paise": int(discount_paise), "subtotal_paise": int(subtotal_paise or 0), "kind": kind,
            "by_name": _actor_name(db, tenant_id, user_id),
        })
    except Exception as e:
        logger.warning(f"Discount log for {deal_id} failed: {e}")


def advance_changes(db, tenant_id: str, deal_id: str) -> list[dict]:
    """"Advance changed ₹500 → ₹300 by Ravi, 23 Nov", oldest first. Older rows without the two
    amounts are left out (the order still shows their written note)."""
    try:
        rows = (db.table("app_audit_logs").select("metadata, created_at").eq("tenant_id", tenant_id)
                .eq("action", "order.advance_changed").eq("target_id", deal_id).order("created_at")
                .limit(20).execute().data or [])
    except Exception:
        return []
    out = []
    for r in rows:
        meta = r.get("metadata") or {}
        if meta.get("from_paise") is None or meta.get("to_paise") is None:
            continue
        out.append({"from_paise": int(meta["from_paise"]), "to_paise": int(meta["to_paise"]),
                    "by": meta.get("by_name"), "at": r.get("created_at")})
    return out


# ─────────────────────────────────────────────────────────────── payment reminders (scheduler)

OVERDUE_MAX_PAGES = 20
CANCEL_GAP = timedelta(hours=20)  # never cancel within this long of the last reminder


def _reminders_before(days: int) -> int:
    """How many reminders fall before the cancel day (5 -> days 1 and 3): those must have gone first."""
    return sum(1 for d in REMINDER_DAYS if d < days)


def _booking_orders(db, deal_ids: list[str]) -> set[str]:
    """Orders that carry a booking's advance: the booking's own hold frees them (booking_messages.release_holds)."""
    if not deal_ids:
        return set()
    rows = db.table("bookings").select("deal_id").in_("deal_id", deal_ids).execute().data or []
    return {str(r["deal_id"]) for r in rows if r.get("deal_id")}


def _finished(deal: dict) -> bool:
    """Work done, handed over, or past its first stage: never cancelled for want of payment."""
    return bool(deal.get("ready_at") or deal.get("work_started_at")) or deal.get("delivery_status") in ("ready", "shipped", "delivered") \
        or deal.get("handover") == "taken"


async def close_overdue_orders(db, now: datetime, limit: int = 200) -> int:
    """Day N after the pay link (Settings > Payments, default 8, or Off), once the reminders due before it went: an order
    with nothing paid, not shop, not started-to-hand-over, is cancelled by the system and the customer is told.
    Any other order still owing (part-paid, ready, shipped, delivered) rings "Balance still due" for staff
    instead. Either way once per order: deals.overdue_done_at is claimed first. Returns how many it cancelled."""
    days_for: dict[str, int | None] = {}
    cancelled, after = 0, None
    for _ in range(OVERDUE_MAX_PAGES):  # paged by id: rows skipped every run (cancel Off, not due yet) never starve the rest
        query = (db.table("deals").select("*").eq("stage", "awaiting_payment").not_.is_("reminders_from", "null")
                 .is_("shop_payment", "null").is_("overdue_done_at", "null").gte("reminders_sent", _reminders_before(CANCEL_DAYS_RANGE[0])))
        if after is not None:
            query = query.gt("id", after)
        rows = query.order("id").limit(limit).execute().data or []
        if not rows:
            break
        after = rows[-1]["id"]
        cancelled += await _close_overdue_page(db, now, rows, days_for)
        if len(rows) < limit:
            break
    return cancelled


async def _close_overdue_page(db, now: datetime, rows: list[dict], days_for: dict[str, int | None]) -> int:
    booked = _booking_orders(db, [str(d["id"]) for d in rows])
    cancelled = 0
    for deal in rows:
        try:
            tenant = deal["tenant_id"]
            if tenant not in days_for:
                days_for[tenant] = unpaid_cancel_days(db, tenant)
            days, start = days_for[tenant], _parse(deal.get("reminders_from"))
            if days is None or not start or str(deal["id"]) in booked or balance_paise(deal) <= 0:
                continue
            if int(deal.get("reminders_sent") or 0) < _reminders_before(days):
                continue
            last = _parse(deal.get("last_reminder_at"))
            if now < start + timedelta(days=days) or (last and now < last + CANCEL_GAP):
                continue
            claimed = (db.table("deals").update({"overdue_done_at": now.isoformat()}).eq("id", deal["id"])
                       .eq("tenant_id", tenant).is_("overdue_done_at", "null").execute()).data
            if not claimed:
                continue  # another run took it
            if int(deal.get("paid_paise") or 0) == 0 and not _finished(deal):
                lost = deals_service.mark_lost(tenant, deal["id"], f"Not paid in {days} days",
                                               only_from=("awaiting_payment",), only_unpaid=True, only_unstarted=True, db=db)
                if lost:
                    cancelled += 1
                    await notify(db, tenant, deal["id"], "auto_cancelled")
                    continue
                deal = _load(db, tenant, deal["id"])  # paid, or work moved on, a moment ago: staff hear about it below
                if deal.get("stage") != "awaiting_payment" or balance_paise(deal) <= 0:
                    continue
            from app.services import alert_events
            alert_events.order_balance_due(db, tenant, deal_id=deal["id"], label=order_label(deal),
                                           balance_paise=balance_paise(deal), days=days)
        except Exception as e:
            logger.warning(f"Overdue order {deal.get('id')}: {e}")
    return cancelled


async def send_due_reminders(db=None, now: datetime | None = None, limit: int = 200) -> int:
    """Day 1, 3 and 7 after a payment link or Mark ready, between 10 AM and 7 PM IST, while
    something is left to pay. Each reminder makes a fresh link for what is left."""
    db = db or get_supabase()
    now = now or _now()
    hour = now.astimezone(IST).hour
    if not (REMINDER_HOURS_IST[0] <= hour < REMINDER_HOURS_IST[1]):
        return 0
    try:
        from app.services.order_quotes import sweep_quotes
        await sweep_quotes(db, now)
    except Exception as e:
        logger.warning(f"Quote reminders/expiry failed: {e}")
    try:
        from app.services.purchases import remind_short, sweep_unanswered
        sweep_unanswered(db, now)  # purchase orders a supplier hasn't answered in 2 days
        await remind_short(db, now)  # pieces still to come, on the expected date
    except Exception as e:
        logger.warning(f"Purchase order reminders failed: {e}")
    try:  # before the reminders, so an order reminded in this run is never cancelled in the same run
        await close_overdue_orders(db, now)
    except Exception as e:
        logger.warning(f"Unpaid-order cancels failed: {e}")
    rows = (
        db.table("deals").select("*").eq("stage", "awaiting_payment").not_.is_("reminders_from", "null")
        .is_("shop_payment", "null")  # shop orders: an abandoned online one is cancelled at link expiry, COD is paid at the door
        .lt("reminders_sent", len(REMINDER_DAYS)).not_.is_("lead_id", "null").limit(limit).execute()
    ).data or []
    sent = 0
    switch: dict[str, bool] = {}  # tenant -> balance reminders on?
    for deal in rows:
        start = _parse(deal.get("reminders_from"))
        step = int(deal.get("reminders_sent") or 0)
        if not start or step >= len(REMINDER_DAYS) or balance_paise(deal) <= 0:
            continue
        if now < start + timedelta(days=REMINDER_DAYS[step]):
            continue
        tenant = deal["tenant_id"]
        if tenant not in switch:
            switch[tenant] = balance_reminders_on(db, tenant)
        if not switch[tenant]:  # the owner turned balance reminders off: not counted, so switching on resumes them
            continue
        # Counted even if WhatsApp refuses it, so a closed window can't make it retry every hour.
        _mark_reminded(db, deal["tenant_id"], deal)
        try:
            link = await _balance_link(db, deal["tenant_id"], deal)
            out = await notify(db, deal["tenant_id"], deal["id"], "reminder", pay_link=link)
            sent += 1 if out.get("sent") else 0
        except Exception as e:
            logger.warning(f"Reminder for order {deal['id']} failed: {e}")
    return sent


# ─────────────────────────────────────────────────────────────── New bill: what to show

def bill_options(db, tenant_id: str) -> dict:
    """Items with their sizes/colours and what is free to sell (stock minus unpaid holds),
    the team for Handled by, and the GST setup."""
    from app.services.business_details import get_business_details
    items = (
        db.table("catalog_items").select("id, name, item_type, price_paise, gst_rate, stock_quantity, attributes, status, tracks_batches, advance_rule")
        .eq("tenant_id", tenant_id).eq("status", "ready").order("name").limit(1000).execute()
    ).data or []
    variants = (
        db.table("catalog_item_variants").select("id, catalog_item_id, size, colour, stock_quantity, price_paise, sort_order")
        .eq("tenant_id", tenant_id).order("sort_order").limit(5000).execute()
    ).data or []
    by_item: dict[str, list[dict]] = {}
    for v in variants:
        by_item.setdefault(v["catalog_item_id"], []).append(v)
    team = (
        db.table("callers").select("id, name, active").eq("tenant_id", tenant_id).order("name").execute()
    ).data or []
    details = get_business_details(tenant_id, db) or {}
    out_items = []
    for it in items:
        attrs = it.get("attributes") if isinstance(it.get("attributes"), dict) else {}
        out_items.append({
            "id": it["id"], "name": it["name"], "kind": it.get("item_type") or "product",
            "group": (attrs.get("category") or attrs.get("group") or "").strip() or None,
            "price_paise": it.get("price_paise"), "gst_rate": it.get("gst_rate"),
            "stock": it.get("stock_quantity"),
            "tracks_batches": it.get("tracks_batches") is True,
            "advance_rule": it.get("advance_rule") if isinstance(it.get("advance_rule"), dict) else None,
            "variants": [
                {"id": v["id"], "size": v.get("size"), "colour": v.get("colour"), "stock": v["stock_quantity"],
                 "price_paise": v.get("price_paise"), "label": deals_service.variant_label(v)}
                for v in by_item.get(it["id"], [])
            ],
        })
    return {
        "items": out_items,
        "team": [{"id": c["id"], "name": c["name"]} for c in team if c.get("active") is not False],
        "prices_include_gst": bool(details.get("prices_include_gst", True)),
        "gstin_set": bool((details.get("gstin") or "").strip()),
        # Only a regular shop can make GST bills; composition / not registered make Simple bills only.
        "gst_type": details.get("gst_type") or "regular",
    }


def add_waitlist(db, tenant_id: str, *, item_id: str, variant_id: str | None, phone: str | None,
                 name: str | None, user_id: str | None) -> dict:
    from app.services import stock_asks

    item = db.table("catalog_items").select("id").eq("id", item_id).eq("tenant_id", tenant_id).limit(1).execute().data
    if not item:
        raise OrderError("Product not found")
    if variant_id:
        v = db.table("catalog_item_variants").select("id").eq("id", variant_id).eq("catalog_item_id", item_id).eq("tenant_id", tenant_id).limit(1).execute().data
        if not v:
            raise OrderError("That size or colour isn't on this product")
    lead_id = _find_or_make_customer(db, tenant_id, phone, name)
    if not lead_id:
        raise OrderError("Add their phone number so they can be told")
    # One open request per customer per item / size (migration 305): asking again updates it.
    try:
        return stock_asks.record_ask(db, tenant_id, lead_id=lead_id, item_id=item_id, variant_id=variant_id,
                                     wants_message=True, source="staff", name=name, user_id=user_id)
    except stock_asks.StockAskError as exc:
        raise OrderError(str(exc))


# ─────────────────────────────────────────────────────────────── customer's bill page

def public_bill(db, token: str) -> dict | None:
    """The customer's bill from its secret link. Only what is printed on the bill."""
    if not token or not re.match(r"^[A-Za-z0-9_-]{16,64}$", token):
        return None
    rows = db.table("deals").select("*").eq("bill_token", token).limit(1).execute().data or []
    if not rows:
        return None
    deal = rows[0]
    tenant_id = deal["tenant_id"]
    from app.services.business_details import get_business_details
    business = get_business_details(tenant_id, db) or {}
    items = (
        db.table("deal_items").select("id, name, variant_label, qty, unit_price_paise, gst_rate")
        .eq("deal_id", deal["id"]).eq("tenant_id", tenant_id).order("created_at").execute()
    ).data or []
    try:  # batch no. + expiry under the line (Batches & expiry), on the page, PDF and image alike
        from app.services.stock_batches import bill_line_batches
        batches = bill_line_batches(db, tenant_id, [i["id"] for i in items if i.get("id")])
    except Exception:
        logger.warning("Couldn't read batches for bill %s", deal["id"])
        batches = {}
    for i in items:
        if batches.get(i.get("id")):
            i["variant_label"] = " · ".join(x for x in (i.get("variant_label"), batches[i["id"]]) if x)
    lead = {}
    if deal.get("lead_id"):
        res = db.table("leads").select("name, phone").eq("id", deal["lead_id"]).eq("tenant_id", tenant_id).maybe_single().execute()
        lead = (res.data if res else None) or {}
    bill = compute_bill(
        [{"unit_price_paise": i["unit_price_paise"], "qty": i["qty"], "gst_rate": i.get("gst_rate"), "name": i["name"],
          "variant_label": i.get("variant_label")} for i in items],
        discount_paise=int(deal.get("discount_paise") or 0), include_gst=bool(business.get("prices_include_gst", True)),
        bill_type=deal.get("bill_type") or "gst",
    )
    gst = int(deal.get("gst_paise") or bill["gst_paise"])
    paid_by = (
        db.table("deal_payments").select("method").eq("deal_id", deal["id"]).eq("tenant_id", tenant_id).execute()
    ).data or []
    methods = list(dict.fromkeys(METHOD_LABELS.get(p.get("method"), "") for p in paid_by if p.get("method")))
    from app.services.next_visit import bill_text as next_visit_text
    from app.services.bill_brand import decorate  # logo, signature, PAN, UPI, bank, terms; "Bill of supply" for composition
    return decorate({
        "methods": [m for m in methods if m],
        "business": {k: business.get(k) or "" for k in ("legal_name", "address", "city", "state", "pincode", "gstin", "phone", "email")},
        "bill_type": deal.get("bill_type") or "gst",
        "invoice_number": deal.get("invoice_number"),
        "invoice_date": deal.get("invoice_issued_at") or deal.get("created_at"),
        "order_label": order_label(deal),
        "customer": {"name": lead.get("name") or deal.get("customer_name"), "phone": _mask(lead.get("phone")),
                     "business": deal.get("buyer_business"), "gstin": deal.get("buyer_gstin")},
        "lines": [
            {"name": li["name"], "variant": li.get("variant_label"), "qty": li["qty"], "unit_price_paise": li["unit_price_paise"],
             "gst_rate": li.get("gst_rate") if (deal.get("bill_type") or "gst") == "gst" else None,
             "amount_paise": li["unit_price_paise"] * li["qty"]}
            for li in bill["lines"]
        ],
        "subtotal_paise": bill["subtotal_paise"],
        "discount_paise": int(deal.get("discount_paise") or 0),
        "gst_paise": gst,
        **gst_split(business.get("gstin"), deal.get("buyer_gstin"), gst),
        "prices_include_gst": bool(business.get("prices_include_gst", True)),
        "total_paise": int(deal.get("total_paise") or 0),
        "paid_paise": int(deal.get("paid_paise") or 0),
        "balance_paise": balance_paise(deal) if deal.get("stage") != "lost" else 0,
        "cancelled": deal.get("stage") == "lost",
        "refunded_paise": int(deal.get("refunded_paise") or 0),
        "pay_link": deal.get("payment_link") if deal.get("stage") == "awaiting_payment" else None,
        "quote": _public_quote(deal),
        "next_visit": next_visit_text(db, tenant_id, deal),     # "Tue 12 Jan, 11:00 AM", or null
    }, db, tenant_id, business)


def _public_quote(deal: dict) -> dict | None:
    """Quote details while it is open, so the page can show Accept."""
    if deal.get("stage") != "quoted" or not deal.get("quote_sent_at"):
        return None
    valid = deal.get("quote_valid_until")
    expired = bool(valid and str(valid)[:10] < _now().astimezone(IST).date().isoformat())
    return {"valid_until": valid, "expired": expired, "advance_paise": int(deal.get("advance_paise") or 0),
            "ready_in_days": deal.get("ready_in_days")}


def _mask(phone: str | None) -> str | None:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) < 6:
        return None
    return f"{digits[-10:-8]}•• ••{digits[-3:]}"
