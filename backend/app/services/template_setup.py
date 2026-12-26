"""Set up templates (plan board 18 Dec 2026): every WhatsApp template Anril itself needs, in one list.

Each entry points at the spec its feature already sends with (ORDER_TEMPLATES, BOOKING_TEMPLATES, ...), so the
wording lives in one place and the sender and this page can never disagree. The page groups them by what the
message does (generic for any business), shows which ones each switched-on feature still needs (checklist), and
submits the chosen ones through the Templates page's own create path (routes/templates.create_template_record).

Edits from the page: the fixed words may change, the {{n}} blanks may not (each sender fills them by position),
and a body may not start or end on a blank (Meta). The header and footer follow Meta's limits."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

GROUPS = (
    ("pay", "Bills and payments", "bills, invoices, payment reminders, cash on delivery"),
    ("updates", "Updates on an order or booking", "confirmed, moved, cancelled, reminders, tickets"),
    ("owner", "Alerts to you", "a customer waiting, a new order, your evening summary"),
    ("follow", "Follow up", "ratings, lead welcomes, late replies, now available, missed you"),
    ("attendance", "Staff attendance", "welcome, leave, alerts and summaries to your team"),
    ("codes", "Login codes", "one-time codes for your app or website"),
)
HEADER_TYPES = ("NONE", "TEXT", "IMAGE", "DOCUMENT", "VIDEO")
FILE_SOURCES = ("fixed", "record", "anril")  # same file for all | each customer's own | Anril makes it
HEADER_TEXT_MAX = FOOTER_MAX = 60
_VAR = re.compile(r"\{\{(\d+)\}\}")
# Templates whose sender builds its header through services/template_header.py, so a header added here really
# goes out (a template approved with a header but sent without one is refused by Meta, #132012). Every other
# one stays text-only until its sender is moved over.
HEADER_READY = {"order_bill", "order_update", "payment_reminder", "order_quote", "booking_update",
                "booking_reminder", "site_visit_reminder", "booking_ticket"}


@dataclass(frozen=True)
class Entry:
    key: str                     # stable id the page and API use
    group: str                   # one of GROUPS
    title: str                   # what the owner sees
    purpose: str                 # one line: when it goes
    feature: str                 # FEATURES key that needs it
    spec: dict                   # the sender's own spec: name, body, examples, buttons?, header?, footer?
    labels: tuple[str, ...]      # what each {{n}} is, in order
    category: str = "UTILITY"
    file_sources: tuple[str, ...] = ("fixed", "record")
    new: bool = False            # a ready-made Anril adds now; its sender ships with it
    variant_of: str | None = None  # shown as a variant of another card (phase 6 merges)
    extra: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.spec["name"]


# ── Ready-made templates added by Set up templates (phase 6). Each one's sender is wired where noted. ──

TICKET_TEMPLATE = {  # booking_messages: a confirmed booking with its own file attached (phase 5)
    "name": "anril_booking_ticket",
    "body": "Hi {{1}}, here is your ticket for {{2}} on {{3}}. Booking code {{4}}. Please show it when you arrive.",
    "examples": ["Priya", "Music night", "Sat 21 Dec, 7:00 PM", "BK-0012"],
    "header": "DOCUMENT",
}
MISSED_YOU_TEMPLATE = {  # comeback_offer fills [first name, offer, code, ends on, business]
    "name": "anril_missed_you",
    "body": "Hi {{1}}, we have missed you! Here is an offer just for you: {{2}}. Use code {{3}} before {{4}}. "
            "Reply here to order from {{5}} again.",
    "examples": ["Priya", "15% off your next order", "WELCOME15", "31 Dec", "Sri Stores"],
}
LATE_REPLY_TEMPLATE = {  # picked by staff in a chat whose 24 hours have closed (any approved text template)
    "name": "anril_late_reply",
    "body": "Hi {{1}}, sorry for the slow reply from {{2}}. We have your message and can help you now. "
            "Reply here to carry on.",
    "examples": ["Priya", "Sri Stores"],
}
STAFF_ALERT_TEMPLATE = {  # whatsapp_notify escalation fills [name, phone, reason, chat link, source]
    "name": "anril_staff_handover",
    "body": "A customer needs a person in Anril.\nCustomer: {{1}} ({{2}})\nWhy: {{3}}\nOpen the chat: {{4}}\n"
            "Came from: {{5}}. Please reply soon.",
    "examples": ["Priya", "+919840012345", "Asked for a refund", "https://www.anrilaitech.com/c/abc123", "Organic lead"],
}


def _entries() -> tuple[Entry, ...]:
    """Built on first use: the specs live in their senders' modules, which import heavier things."""
    from app.owner_wa import templates as owner_templates
    from app.services import (booking_messages, courses, customer_feedback, evening_summary, fee_plans,
                              meta_lead_forms, orders, otp, property_visit_messages, purchases, stock_asks)
    from app.staff_attendance import templates as staff_templates
    o, b, sv = orders.ORDER_TEMPLATES, booking_messages.BOOKING_TEMPLATES, property_visit_messages.SITE_VISIT_TEMPLATES
    show_me = {"buttons": [owner_templates.BUTTON]}
    staff, short = staff_templates.SPECS, {"body_max": staff_templates.WORDS_MAX}
    who = ("Customer name",)
    return (
        # Bills and payments
        Entry("order_bill", "pay", "Bill", "When you send a bill for an order", "orders", o["bill"],
              who + ("Business name", "Bill number", "Amount", "Bill link")),
        Entry("bill_pdf", "pay", "Bill as a PDF", "A GST bill, with the invoice PDF on top", "orders", o["bill_pdf"],
              who + ("Invoice number", "Business name", "Amount"), file_sources=("anril",)),
        Entry("bill_picture", "pay", "Bill as a picture", "A simple bill, with the receipt picture on top", "orders",
              o["bill_picture"], who + ("Bill number", "Business name", "Amount"), file_sources=("anril",)),
        Entry("payment_reminder", "pay", "Payment reminder with pay link", "When an order still has money to pay",
              "balance_reminders", o["reminder"], who + ("Business name", "Amount due", "Order number", "Pay link")),
        Entry("payment_reminder_pay", "pay", "Payment reminder with Pay now button",
              "When an order still has money to pay: the link goes in a Pay now button", "balance_reminders",
              o["reminder_pay"], who + ("Business name", "Amount due", "Order number"), new=True,
              variant_of="payment_reminder"),
        Entry("fee_reminder", "pay", "Payment reminder: fees", "A fee part that is due", "fee_reminders",
              fee_plans.FEE_TEMPLATE, who + ("Business name", "Amount", "What it is for", "Due date"),
              variant_of="payment_reminder"),
        Entry("fee_reminder_link", "pay", "Payment reminder: fees with pay link", "A fee part that is due, with a link",
              "fee_reminders", fee_plans.FEE_LINK_TEMPLATE,
              who + ("Business name", "Amount", "What it is for", "Due date", "Pay link"), variant_of="payment_reminder"),
        Entry("fee_reminder_pay", "pay", "Payment reminder: fees with Pay now button",
              "A fee part that is due: the link goes in a Pay now button", "fee_reminders", fee_plans.FEE_PAY_TEMPLATE,
              who + ("Business name", "Amount", "What it is for", "Due date"), new=True, variant_of="payment_reminder"),
        Entry("cod_confirm", "pay", "Cash on delivery: confirm", "Asks the customer to confirm a cash on delivery order",
              "cod", o["cod_confirm"], who + ("Order number", "Amount")),
        # Updates on an order or booking
        Entry("order_update", "updates", "Order update", "Confirmed, ready, shipped, delivered or cancelled", "orders",
              o["update"], who + ("Order number", "Business name", "What changed", "Details link")),
        Entry("order_update_pay", "updates", "Order update with Pay now button",
              "Confirmed with an advance, or ready with a balance: the link goes in a Pay now button", "orders",
              o["update_pay"], who + ("Order number", "Business name", "What changed"), new=True,
              variant_of="order_update"),
        Entry("order_stage", "updates", "Order stage",
              "When an order moves to a stage you tell customers about", "orders", o["order_stage"],
              who + ("Order number", "Business name", "Stage"), new=True),
        Entry("order_cancelled", "updates", "Order cancelled: not paid",
              "When an order with nothing paid is cancelled on the day you set in Payments", "balance_reminders",
              o["order_cancelled"], who + ("Order number", "Business name"), new=True),
        Entry("order_quote", "updates", "Quote", "A quote the customer can accept with one tap", "orders", o["quote"],
              who + ("Quote number", "Business name", "Items", "Total")),
        Entry("booking_update", "updates", "Booking update", "Confirmed, moved or cancelled", "bookings", b["update"],
              who + ("Item or service", "When", "With whom", "Booking code")),
        Entry("booking_reminder", "updates", "Booking reminder", "Before the booking, with Yes and Cancel", "bookings",
              b["reminder"], who + ("Item or service", "When", "With whom")),
        Entry("advance_due", "pay", "Booking advance due", "Halfway to the time a booking's unpaid advance frees the slot",
              "bookings", b["advance_due"], who + ("Advance", "Pay by", "Booking time", "Pay link"), new=True),
        Entry("advance_due_pay", "pay", "Booking advance due with Pay now button",
              "The advance reminder with the link in a Pay now button", "bookings", b["advance_due_pay"],
              who + ("Advance", "Pay by", "Booking time"), new=True, variant_of="advance_due"),
        Entry("site_visit_reminder", "updates", "Booking reminder: visit", "Before a site visit", "property_visits",
              sv["site_visit_reminder"], who + ("Business name", "Place", "When", "Who to call"),
              variant_of="booking_reminder"),
        Entry("booking_ticket", "updates", "E-ticket", "A confirmed booking, with its own ticket file on top", "bookings",
              TICKET_TEMPLATE, who + ("Item or service", "When", "Booking code"), file_sources=("record",), new=True),
        Entry("purchase_order", "updates", "Purchase order to a supplier", "When you send a supplier an order",
              "purchases", purchases.TEMPLATE, ("Supplier name", "PO number", "Business name", "Items", "Need by")),
        # Alerts to you
        Entry("owner_customer_waiting", "owner", "A customer is waiting", "To you, when a customer waits for a reply",
              "owner_alerts", owner_templates.SPECS["customer"], ("Business name", "Customer"), extra=show_me),
        Entry("owner_new_order", "owner", "A new order", "To you, when an order needs you", "owner_alerts",
              owner_templates.SPECS["order"], ("Business name", "Details"), extra=show_me),
        Entry("owner_account_update", "owner", "News in your account", "To you, for other updates", "owner_alerts",
              owner_templates.SPECS["update"], ("Business name", "Details"), extra=show_me),
        Entry("staff_handover", "owner", "A customer needs a person", "To your team, when Anril hands a chat over",
              "escalation", STAFF_ALERT_TEMPLATE, who + ("Phone", "Why", "Chat link", "Came from"), new=True,
              extra={"required": True}),
        Entry("evening_summary", "owner", "Evening summary", "Your day in one message at 8 PM", "evening_summary",
              {"name": evening_summary.TEMPLATE_NAME, "body": evening_summary.TEMPLATE_BODY,
               "examples": evening_summary.TEMPLATE_EXAMPLES},
              ("Business name", "Chats", "New customers", "Orders", "Money line"), extra={"own_page": True}),
        # Follow up
        Entry("feedback_ask", "follow", "Rating ask", "After an order or visit, with 5 star buttons", "feedback",
              {"name": customer_feedback.TEMPLATE_NAME, "body": customer_feedback.TEMPLATE_BODY,
               "examples": customer_feedback.TEMPLATE_EXAMPLES, "buttons": customer_feedback.STAR_BUTTONS},
              who + ("Order or visit", "Business name"), category="MARKETING"),
        Entry("form_lead_hello", "follow", "Lead welcome", "To a new lead from your ad form", "lead_forms",
              meta_lead_forms.HELLO_TEMPLATE, who + ("What they asked about",)),
        Entry("back_in_stock", "follow", "Now available: back in stock", "To people who asked for a sold-out item",
              "back_in_stock", {"name": stock_asks.TEMPLATE_NAME, "body": stock_asks.STARTING_BODY["en"],
                                "examples": stock_asks.EXAMPLES},
              who + ("Business name", "Item", "Price"), category="MARKETING", variant_of="now_available",
              extra={"own_page": True}),
        Entry("seat_free", "follow", "Now available: a seat is free", "To the next person on a waiting list",
              "course_waitlist", courses.SEAT_TEMPLATE, who + ("Business name", "Batch"), variant_of="now_available"),
        Entry("loan_help_followup", "follow", "Loan help follow-up", "Two days after a site visit", "property_visits",
              sv["loan_help_followup"], who + ("Place", "Business name"), category="MARKETING"),
        Entry("missed_you", "follow", "Missed you", "Your come-back offer to customers who stopped buying", "comeback",
              MISSED_YOU_TEMPLATE, who + ("Offer", "Code", "Ends on", "Business name"), category="MARKETING", new=True),
        Entry("late_reply", "follow", "Late reply", "When you answer a chat after its 24 hours closed", "chats",
              LATE_REPLY_TEMPLATE, who + ("Business name",), new=True),
        # Staff attendance
        Entry("attendance_welcome", "attendance", "Staff welcome", "To someone you add to Staff Attendance, before they first check in",
              "staff_attendance", staff["staff_welcome"], ("Staff name", "Business name"),
              extra={"words_locked": True}),  # what staff agree to: time, location, selfie
        Entry("attendance_leave_request", "attendance", "Leave request", "To whoever approves leave and other requests",
              "staff_attendance", staff["leave_request"], ("Staff name", "Type", "Dates", "Reason", "Balance"), extra=short),
        Entry("attendance_leave_update", "attendance", "Leave update", "To staff, when their leave is approved or rejected",
              "staff_attendance", staff["leave_update"], ("What changed",), extra=short),
        Entry("attendance_alert", "attendance", "Attendance alert", "To you, when a check-in needs a look",
              "staff_attendance", staff["attendance_alert"], ("What happened",), extra=short),
        Entry("attendance_summary", "attendance", "Attendance summary", "Morning and evening, and the Monday patterns",
              "staff_attendance", staff["attendance_summary"], ("Business name", "Day", "Summary", "Link to the list"),
              extra=short),
        # Login codes: WhatsApp writes an authentication template's words, so they are shown, never edited
        Entry("otp_code", "codes", "Login code (OTP)", "Sends a one-time code when someone signs in to your app or website",
              "otp", {"name": otp.OTP_TEMPLATE, "body": otp.OTP_TEMPLATE_BODY, "examples": ["123456"],
                      "footer": "This code expires in 10 minutes.", "buttons": ["Copy code"]},
              ("Code",), category="AUTHENTICATION", extra={"fixed": True}),
    )


_CACHE: tuple[Entry, ...] | None = None


def entries() -> tuple[Entry, ...]:
    global _CACHE
    if _CACHE is None:
        _CACHE = _entries()
    return _CACHE


def entry(key: str) -> Entry | None:
    return next((e for e in entries() if e.key == key), None)


# ── Which features are switched on (or in use, where a feature has no switch) ──

FEATURE_LABELS = {
    "orders": "Orders and bills", "balance_reminders": "Payment reminders", "cod": "Cash on delivery",
    "fee_reminders": "Fee reminders", "bookings": "Bookings", "property_visits": "Site visits",
    "purchases": "Purchase orders", "owner_alerts": "Anril in your WhatsApp", "escalation": "Handover alerts to your team",
    "evening_summary": "Evening summary", "feedback": "Ratings", "lead_forms": "Ad form leads",
    "back_in_stock": "Back in stock", "course_waitlist": "Batch waiting lists", "comeback": "Come-back offer",
    "chats": "Chats", "otp": "Login codes (OTP)", "staff_attendance": "Staff Attendance",
}
OPTIONAL_FEATURES = {"chats", "comeback"}  # useful, never required: comeback can only be on with an approved pick


def _safe(fn, default=False):
    try:
        return bool(fn())
    except Exception:
        logger.exception("template setup: a feature check failed")
        return default


def features_on(db, tenant_id: str) -> dict[str, bool]:
    """{feature: on}. Each reads the feature's own switch; a feature with no switch counts as on once it is in
    use (rows exist), the same rule the Automations list uses. A check that fails reads as off, never raises."""
    from app.owner_wa import links
    from app.services import (booking_setup, comeback_offer, customer_feedback, fee_plans, orders,
                              property_visit_messages, shop_settings, staff_attendance)
    from app.services.automation_list import _has_rows
    from app.services.automation_store import read_setting
    from app.services.notification_config import get_notification_config

    def rows(table):
        return _has_rows(db, tenant_id, table)

    shop = shop_settings.get_shop_settings(tenant_id)
    orders_used = _safe(lambda: shop.get("enabled") or rows("deals"))
    bookings_used = _safe(lambda: (rows("booking_settings") or rows("bookings"))
                          and booking_setup.get_settings(db, tenant_id).get("link_on"))

    def forms_need_hello():
        found = (db.table("meta_lead_forms").select("id").eq("tenant_id", tenant_id).is_("template_id", "null")
                 .eq("auto_hello", True).limit(1).execute()).data
        return bool(found)

    def waiting_stock():
        found = (db.table("stock_waitlist").select("id").eq("tenant_id", tenant_id).is_("closed_at", "null")
                 .limit(1).execute()).data
        return bool(found)

    return {
        "orders": orders_used,
        "balance_reminders": orders_used and _safe(lambda: orders.balance_reminders_on(db, tenant_id)),
        "cod": _safe(lambda: shop.get("cod_enabled")),
        "fee_reminders": _safe(lambda: fee_plans.reminders_on(tenant_id) and rows("fee_plans")),
        "bookings": bookings_used,
        "property_visits": _safe(lambda: property_visit_messages.is_property_business(db, tenant_id)),
        "purchases": _safe(lambda: rows("purchase_orders")),
        "owner_alerts": _safe(lambda: links.switched_on(db, tenant_id)),
        "escalation": _safe(lambda: (get_notification_config(tenant_id, db=db)
                                     .get("whatsapp_escalation_notifications") or {}).get("enabled")),
        "evening_summary": _safe(lambda: read_setting(db, tenant_id, "evening_summary").get("on")),
        "feedback": _safe(lambda: customer_feedback.is_on(tenant_id)),
        "lead_forms": _safe(forms_need_hello),
        "back_in_stock": _safe(waiting_stock),
        "course_waitlist": _safe(lambda: rows("batch_waitlist")),
        "comeback": _safe(lambda: comeback_offer.get_settings(db, tenant_id).get("on")),
        "otp": _safe(lambda: rows("otp_settings")),
        "staff_attendance": _safe(lambda: staff_attendance.get_config(tenant_id)["enabled"]),
        "chats": True,
    }


# ── Status of each template, and the checklist ──

DONE = ("APPROVED", "PENDING")  # approved, or waiting for Meta: nothing for the owner to do


def _rows_by_name(db, tenant_id: str) -> dict[str, dict]:
    from app.config_dynamic import get_setting
    waba_id = get_setting("meta_waba_id", tenant_id=tenant_id)
    names = [e.name for e in entries()]
    rows = (db.table("message_templates").select("id,name,status,language,body_text,header_media_type,header_text,"
                                                 "footer_text,rejection_reason,meta_waba_id,header_source")
            .eq("tenant_id", tenant_id).in_("name", names).execute()).data or []
    return {r["name"]: r for r in rows if not waba_id or r.get("meta_waba_id") == waba_id}


def _picked_elsewhere(db, tenant_id: str, e: Entry) -> str | None:
    """Two features send a template the owner picks on the feature's own page. When one is picked and approved,
    the ready-made one isn't needed: returns its name."""
    try:
        if e.key == "staff_handover":
            from app.services.notification_config import get_notification_config
            tid = (get_notification_config(tenant_id, db=db).get("whatsapp_escalation_notifications") or {}).get("template_id")
            if tid:
                row = (db.table("message_templates").select("name,status").eq("tenant_id", tenant_id).eq("id", tid)
                       .limit(1).execute()).data or []
                if row and (row[0].get("status") or "").upper() == "APPROVED":
                    return row[0]["name"]
        if e.key == "otp_code":  # picked on OTP settings, from approved authentication templates only
            from app.services import otp
            cfg = otp.get_settings(db, tenant_id)
            if cfg.get("wa_template_name") and cfg["wa_template_name"] != otp.OTP_TEMPLATE:
                return cfg["wa_template_name"]
        if e.key == "missed_you":
            from app.services import comeback_offer
            s = comeback_offer.get_settings(db, tenant_id)
            if s.get("template_name") and s.get("template_status") == "APPROVED":
                return s["template_name"]
    except Exception:
        logger.exception("template setup: reading the picked template failed")
    return None


def _status(row: dict | None) -> str:
    return (row.get("status") or "PENDING").upper() if row else "MISSING"


def overview(db, tenant_id: str) -> dict:
    """Everything the Set up page shows: the checklist (switched-on features and what each still needs), then the
    groups with every template's status and wording."""
    on = features_on(db, tenant_id)
    rows = _rows_by_name(db, tenant_id)
    items = []
    for e in entries():
        row = rows.get(e.name)
        picked = None if row and _status(row) in DONE else _picked_elsewhere(db, tenant_id, e)
        status = "APPROVED" if picked else _status(row)
        needed = (on.get(e.feature, False) and e.feature not in OPTIONAL_FEATURES
                  and (not e.new or e.extra.get("required", False)))
        items.append({
            "key": e.key, "group": e.group, "title": e.title, "purpose": e.purpose, "feature": e.feature,
            "name": e.name, "category": e.category, "status": status, "needed": needed, "new": e.new,
            "variant_of": e.variant_of, "picked": picked, "own_page": bool(e.extra.get("own_page")),
            "fixed": bool(e.extra.get("fixed")), "words_locked": bool(e.extra.get("words_locked")),
            "rejection_reason": (row or {}).get("rejection_reason"),
            "body": (row or {}).get("body_text") or e.spec["body"], "examples": e.spec["examples"],
            "labels": list(e.labels), "buttons": _button_texts(e),
            "header": _header_view(e, row), "footer": (row or {}).get("footer_text") or e.spec.get("footer") or "",
            "file_sources": list(e.file_sources), "headers_allowed": bool(e.spec.get("header")) or e.key in HEADER_READY,
        })
    checklist = []
    for feature, label in FEATURE_LABELS.items():
        if feature in OPTIONAL_FEATURES or not on.get(feature):
            continue
        mine = [i for i in items if i["feature"] == feature]
        checklist.append({"feature": feature, "label": label,
                          "templates": [{"key": i["key"], "title": i["title"], "status": i["status"]} for i in mine]})
    off = [FEATURE_LABELS[f] for f, v in on.items() if not v and f not in OPTIONAL_FEATURES]
    todo = sum(1 for i in items if i["needed"] and i["status"] not in DONE)
    groups = [{"key": k, "title": t, "hint": h} for k, t, h in GROUPS]
    from app.config_dynamic import get_setting
    return {"connected": bool(get_setting("meta_waba_id", tenant_id=tenant_id)), "todo": todo,
            "checklist": checklist, "off": off, "groups": groups, "templates": items}


def _button_texts(e: Entry) -> list[str]:
    texts = list(e.spec.get("buttons") or e.extra.get("buttons") or [])
    if e.spec.get("view_bill"):
        texts.append("View bill")
    if e.spec.get("pay_button"):
        texts.append("Pay now")
    return texts


def _header_view(e: Entry, row: dict | None) -> dict:
    fixed = e.spec.get("header")
    kind = ((row or {}).get("header_media_type") or fixed or ("TEXT" if (row or {}).get("header_text") else "NONE")).upper()
    return {"type": kind, "locked": bool(fixed), "text": (row or {}).get("header_text") or "",
            "source": (row or {}).get("header_source") or (e.file_sources[0] if fixed and e.file_sources else "fixed")}


# ── Checking the owner's edits, then sending to Meta ──

class SetupError(ValueError):
    """A plain sentence the page shows next to that template."""


def check_edits(e: Entry, body: str | None, header: dict | None, footer: str | None) -> dict:
    """The owner's wording, header and footer, checked. Returns the cleaned values; raises SetupError."""
    from app.services.template_rules import body_problems
    body = (body if body is not None else e.spec["body"]).strip()
    if sorted(set(_VAR.findall(body)), key=int) != sorted(set(_VAR.findall(e.spec["body"])), key=int):
        raise SetupError("Keep every coloured blank, and add no new ones: Anril fills each one for every customer.")
    if e.extra.get("words_locked") and body.split() != e.spec["body"].split():
        raise SetupError("This message tells people what is recorded before they agree, so its words can't be changed.")
    problems = body_problems(body)
    if problems:
        raise SetupError(problems[0])
    most = e.extra.get("body_max", 1024)  # less where long details fill the blanks: 1,024 is WhatsApp's limit for it all
    if len(body) > most:
        raise SetupError(f"Keep the message under {most:,} letters.")

    fixed = e.spec.get("header")
    header = dict(header or {})
    kind = (fixed or header.get("type") or "NONE").upper()
    if kind not in HEADER_TYPES:
        raise SetupError("Pick a header: none, text, picture, PDF or video.")
    if kind != "NONE" and not fixed and e.key not in HEADER_READY:
        raise SetupError("This message can't carry a header yet.")
    text = (header.get("text") or "").strip()
    source = header.get("source") or (e.file_sources[0] if fixed and e.file_sources else "fixed")
    handle = header.get("sample_handle")
    if kind == "TEXT":
        if not text or len(text) > HEADER_TEXT_MAX:
            raise SetupError(f"Write the header in 1 to {HEADER_TEXT_MAX} letters.")
        if "{{" in text:
            raise SetupError("The header is the same for every customer, so it can't have a blank.")
    if kind in ("IMAGE", "DOCUMENT", "VIDEO"):
        if source not in e.file_sources:
            raise SetupError("That file choice isn't available for this message.")
        if source != "anril" and not handle and not fixed:  # a locked header gets a sample Anril makes
            raise SetupError("Upload a sample file first: WhatsApp checks the layout with it.")
    footer = (footer if footer is not None else e.spec.get("footer") or "").strip()
    if len(footer) > FOOTER_MAX:
        raise SetupError(f"Keep the bottom line under {FOOTER_MAX} letters.")
    if "{{" in footer:
        raise SetupError("The bottom line is the same for every customer, so it can't have a blank.")
    return {"body": body, "header_type": None if kind == "NONE" else kind, "header_text": text if kind == "TEXT" else None,
            "source": source if kind in ("IMAGE", "DOCUMENT", "VIDEO") else "fixed", "handle": handle,
            "footer": footer or None}


def _buttons(e: Entry) -> list:
    from app.routes.templates import Button
    out = [Button(type="QUICK_REPLY", text=t) for t in (e.spec.get("buttons") or e.extra.get("buttons") or [])]
    if e.spec.get("view_bill"):
        from app.services import orders
        out.append(Button(type="URL", text="View bill", url=orders.bill_url("{{1}}"), url_example=orders.VIEW_BILL_EXAMPLE))
    if e.spec.get("pay_button"):
        from app.services.pay_page import pay_button
        out.append(pay_button())
    return out


async def _own_page_submit(db, tenant_id: str, e: Entry) -> None:
    """Templates whose wording the owner writes on the feature's own page: sent exactly as saved there."""
    from app.routes.templates import CreateTemplate, create_template_record
    if e.key == "evening_summary":
        from app.services import evening_summary
        await evening_summary.submit_template(db, tenant_id)
        return
    if e.key == "back_in_stock":
        from app.services import stock_asks
        saved = stock_asks.message_settings(db, tenant_id)
        problems = stock_asks.body_problems(saved["body"])
        if problems:
            raise SetupError(problems[0])
        await create_template_record(CreateTemplate(
            name=stock_asks.TEMPLATE_NAME, category="MARKETING", language=stock_asks.META_LANGUAGE[saved["language"]],
            body_text=saved["body"], body_examples=stock_asks.EXAMPLES), tenant_id)
        return
    raise SetupError("This one is set up on its own page.")


async def submit(db, tenant_id: str, items: list[dict]) -> dict:
    """Send each chosen template to Meta. One template's problem never stops the others: each comes back as
    {key, ok, problem?}. Already approved or waiting: left as it is. Rejected: re-sent with the new wording."""
    from fastapi import HTTPException
    from pydantic import ValidationError
    from app.routes.templates import CreateTemplate, UpdateTemplate, create_template_record, update_template_record
    from app.services.meta_cloud import TemplateContentExistsError
    from app.services.otp import OtpError
    rows = _rows_by_name(db, tenant_id)
    results = []
    for item in items:
        e = entry(str(item.get("key") or ""))
        if not e:
            results.append({"key": item.get("key"), "ok": False, "problem": "Unknown message."})
            continue
        row = rows.get(e.name)
        status = _status(row)
        try:
            if status in DONE:
                results.append({"key": e.key, "ok": True, "status": status})
                continue
            if status not in ("MISSING", "REJECTED"):
                raise SetupError("WhatsApp paused or turned off this message. Open it on the Templates page to fix it.")
            if e.extra.get("fixed"):  # the login code: WhatsApp writes its words, so edits are ignored
                from app.services import otp
                await otp.submit_auth_template(db, tenant_id)
            elif e.extra.get("own_page"):
                await _own_page_submit(db, tenant_id, e)
            else:
                v = check_edits(e, item.get("body"), item.get("header"), item.get("footer"))
                handle = v["handle"]
                if v["source"] == "anril":
                    from app.routes.orders import _sample_header_handle
                    handle = await _sample_header_handle(db, tenant_id, e.spec)
                elif v["header_type"] and not handle:
                    handle = await _made_up_sample(db, tenant_id, e)
                fields = dict(body_text=v["body"], body_examples=e.spec["examples"], footer_text=v["footer"],
                              header_text=v["header_text"], header_media_type=v["header_type"],
                              header_media_url=handle if v["header_type"] else None, buttons=_buttons(e) or None)
                if row:  # rejected: the same name, edited (Meta keeps one template per name)
                    # Saved first: once WhatsApp approves the edit, the right file must already be set.
                    _save_header_source(db, tenant_id, e.name, v["source"])
                    await update_template_record(row["id"], UpdateTemplate(**fields), tenant_id)
                else:  # the source goes in with the row, so it can't be left on "fixed" by a later failure
                    await create_template_record(CreateTemplate(name=e.name, category=e.category, language="en",
                                                                **fields), tenant_id, header_source=v["source"])
            results.append({"key": e.key, "ok": True, "status": "PENDING"})
        except (SetupError, OtpError) as exc:  # OtpError: WhatsApp's own words about the login code
            results.append({"key": e.key, "ok": False, "problem": str(exc)})
        except TemplateContentExistsError:  # made outside this page: a sync brings it in with its status
            results.append({"key": e.key, "ok": False, "problem": "WhatsApp already has this template. Press Sync on the "
                                                                  "Templates page to show it here."})
        except HTTPException as exc:
            results.append({"key": e.key, "ok": False, "problem": str(exc.detail)})
        except ValidationError as exc:
            results.append({"key": e.key, "ok": False,
                            "problem": "; ".join(err["msg"].removeprefix("Value error, ") for err in exc.errors())})
        except Exception:
            logger.exception("template setup: %s failed for %s", e.name, tenant_id)
            results.append({"key": e.key, "ok": False, "problem": "Something went wrong. Try again in a minute."})
    await _tell_attendance(tenant_id, results)
    return {"results": results, **overview(db, tenant_id)}


async def _tell_attendance(tenant_id: str, results: list[dict]) -> None:
    """Attendance > Settings lists its templates too. A failure there never undoes what WhatsApp already took."""
    import asyncio
    from app.services import staff_attendance
    names = [e.name for r in results if r["ok"] and r["status"] == "PENDING"
             and (e := entry(r["key"])) and e.feature == "staff_attendance"]
    if names:
        try:
            await asyncio.to_thread(staff_attendance.templates_sent, tenant_id, names)
        except Exception:
            logger.exception("template setup: attendance not told about %s for %s", names, tenant_id)


async def _made_up_sample(db, tenant_id: str, e: Entry) -> str:
    """WhatsApp reviews a PDF-header template with an example file. For a locked one (the e-ticket) Anril makes
    a plain sample, so the owner uploads nothing and no real customer's file is ever the example."""
    import asyncio
    from fpdf import FPDF
    from app.routes.templates import _meta_app_id
    from app.services import template_media
    from app.services.meta_cloud import upload_media_for_template
    if e.spec.get("header") != "DOCUMENT":
        raise SetupError("Upload a sample file first: WhatsApp checks the layout with it.")
    app_id = _meta_app_id(tenant_id)
    if not app_id:
        raise SetupError("File uploads aren't set up on the server yet. Please contact Anril support.")

    def make() -> bytes:
        pdf = FPDF(format="A5", unit="mm")
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 18)
        pdf.cell(0, 12, f"Sample {e.title}", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 11)
        pdf.multi_cell(0, 6, "Each customer gets their own file here.")
        return bytes(pdf.output())

    data = await asyncio.to_thread(make)
    handle = await upload_media_for_template(file_bytes=data, file_type="application/pdf", file_length=len(data),
                                             app_id=app_id, tenant_id=tenant_id)
    template_media.save_upload(db, tenant_id, handle, data, "application/pdf")
    return handle


def _save_header_source(db, tenant_id: str, name: str, source: str) -> None:
    """Which file each customer gets (phase 5). Kept on the template row; senders read it there."""
    db.table("message_templates").update({"header_source": source}).eq("tenant_id", tenant_id).eq("name", name).execute()
