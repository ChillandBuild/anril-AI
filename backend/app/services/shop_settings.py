"""The shop's online-store settings: delivery, COD, banner, categories, return policy.
Stored as one JSON value in app_settings under SETTINGS_KEY (same pattern as orders.save_order_settings)."""
import json

SETTINGS_KEY = "online_shop"
MAX_CHARGE_PAISE = 1_000_000  # ₹10,000

DEFAULTS: dict = {
    "enabled": False,
    "banner_url": None,
    "categories": [],
    "return_policy": "",
    "delivery_charge_paise": 0,
    "free_above_paise": None,
    "arrives_min_days": 3,
    "arrives_max_days": 5,
    "cod_enabled": False,
    "cod_charge_paise": 0,
    "cod_max_paise": None,
    "welcome_on": "first_message",   # or "every_hi": a plain greeting from any customer gets the menu
    "pickup_enabled": False,         # customers may pick the order up instead of delivery
    "pickup_address": "",
    "accept_first": False,           # the business accepts each order before the customer pays
    "accept_wait_minutes": 120,      # no answer in this long: the order is cancelled
}
WELCOME_ON = ("first_message", "every_hi")
WAIT_MINUTES = (15, 720)   # 15 minutes to 12 hours: every reply stays inside WhatsApp's 24-hour window

# How customers order: "web" (today's shop link) or "chat" (inside WhatsApp). Only the Anril team sets it.
ORDER_MODE_KEY = "shop_order_mode"
ORDER_MODES = ("web", "chat")


def order_mode(tenant_id: str) -> str:
    """web unless the Anril team set chat: missing, unknown or unreadable keeps today's shop link."""
    from app.config_dynamic import get_setting
    try:
        value = str(get_setting(ORDER_MODE_KEY, fallback=None, tenant_id=tenant_id) or "").strip().lower()
    except Exception:
        return "web"
    return value if value in ORDER_MODES else "web"


class ShopError(ValueError):
    """Something the owner can fix; routes turn it into a 400. Always a plain sentence."""


def get_shop_settings(tenant_id: str) -> dict:
    from app.config_dynamic import get_setting
    raw = get_setting(SETTINGS_KEY, fallback=None, tenant_id=tenant_id)
    try:
        saved = json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    out = {**DEFAULTS, "categories": []}
    for key in DEFAULTS:
        if key in saved:
            out[key] = saved[key]
    return out


def _paise(data: dict, key: str, label: str, *, nullable: bool = False, capped: bool = True):
    value = data.get(key, DEFAULTS[key])
    if value is None or value == "":
        if nullable:
            return None
        value = 0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise ShopError(f"{label} must be a whole number of paise.")
    value = int(value)
    if value < 0:
        raise ShopError(f"{label} cannot be negative.")
    if capped and value > MAX_CHARGE_PAISE:
        raise ShopError(f"{label} cannot be more than ₹10,000.")
    return value


def _days(data: dict, key: str, label: str) -> int:
    value = data.get(key, DEFAULTS[key])
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise ShopError(f"{label} must be a whole number of days.")
    value = int(value)
    if not 1 <= value <= 30:
        raise ShopError(f"{label} must be between 1 and 30 days.")
    return value


def _wait_minutes(data: dict) -> int:
    value = data.get("accept_wait_minutes", DEFAULTS["accept_wait_minutes"])
    lo, hi = WAIT_MINUTES
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) or not lo <= value <= hi:
        raise ShopError("The wait for accepting an order must be between 15 minutes and 12 hours.")
    return int(value)


def save_shop_settings(db, tenant_id: str, data: dict) -> dict:
    from app.config_dynamic import invalidate_cache
    data = data or {}
    banner = data.get("banner_url")
    banner = str(banner).strip() if banner else None
    if banner and not (banner.startswith("https://") and " " not in banner):
        raise ShopError("The banner link must start with https://")
    cats_in = data.get("categories") or []
    if not isinstance(cats_in, list):
        raise ShopError("Categories must be a list.")
    cats = [" ".join(str(c).split()) for c in cats_in]
    cats = [c for c in cats if c]
    if len(cats) > 12:
        raise ShopError("You can have at most 12 categories.")
    if any(len(c) > 30 for c in cats):
        raise ShopError("Each category name can be at most 30 letters.")
    lo = _days(data, "arrives_min_days", "Earliest arrival")
    hi = _days(data, "arrives_max_days", "Latest arrival")
    if lo > hi:
        raise ShopError("Earliest arrival days cannot be more than the latest arrival days.")
    welcome_on = data.get("welcome_on") or DEFAULTS["welcome_on"]
    if welcome_on not in WELCOME_ON:
        raise ShopError("Choose when the welcome menu is sent.")
    pickup_on = bool(data.get("pickup_enabled", DEFAULTS["pickup_enabled"]))
    pickup_address = " ".join(str(data.get("pickup_address") or "").split())[:200]
    if pickup_on and not pickup_address:
        raise ShopError("Add the pickup address customers should come to.")
    clean = {
        "enabled": bool(data.get("enabled", DEFAULTS["enabled"])),
        "banner_url": banner,
        "categories": cats,
        "return_policy": str(data.get("return_policy") or "").strip()[:300],
        "delivery_charge_paise": _paise(data, "delivery_charge_paise", "Delivery charge"),
        "free_above_paise": _paise(data, "free_above_paise", "Free delivery amount", nullable=True, capped=False),
        "arrives_min_days": lo,
        "arrives_max_days": hi,
        "cod_enabled": bool(data.get("cod_enabled", DEFAULTS["cod_enabled"])),
        "cod_charge_paise": _paise(data, "cod_charge_paise", "Cash on delivery charge"),
        "cod_max_paise": _paise(data, "cod_max_paise", "Cash on delivery maximum amount", nullable=True, capped=False),
        "welcome_on": welcome_on,
        "pickup_enabled": pickup_on,
        "pickup_address": pickup_address,
        "accept_first": bool(data.get("accept_first", DEFAULTS["accept_first"])),
        "accept_wait_minutes": _wait_minutes(data),
    }
    if clean["enabled"] and not clean["cod_enabled"]:
        from app.services.payment_razorpay import online_ready
        if not online_ready(tenant_id):
            raise ShopError("Customers need a way to pay: turn on cash on delivery or connect Razorpay "
                            "(Settings › Payments) before opening the shop.")
    db.table("app_settings").upsert({
        "tenant_id": tenant_id, "key": SETTINGS_KEY, "value": json.dumps(clean), "is_secret": False,
        "updated_at": "now()",
    }, on_conflict="tenant_id,key").execute()
    invalidate_cache(SETTINGS_KEY)
    return clean
