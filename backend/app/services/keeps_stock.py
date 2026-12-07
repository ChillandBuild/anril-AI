"""The "Do you keep stock of goods?" switch (Settings > Business details & bills).

Stored per business in app_settings key `keeps_stock` as the text 'true' or 'false'. A missing row
means false: migration 381 seeds 'true' for businesses that already have stock activity.
It hides the stock screens and stock wording in the app and the AI's out-of-stock tool. The stock
routes themselves stay reachable (UI gating, not a 403).
"""
from __future__ import annotations

SETTING_KEY = "keeps_stock"


def keeps_stock(tenant_id: str | None) -> bool:
    """Cached read (config_dynamic.get_setting, 60 s); only the literal 'true' is on."""
    from app.config_dynamic import get_setting
    return str(get_setting(SETTING_KEY, fallback="false", tenant_id=tenant_id) or "").strip().lower() == "true"


def keeps_stock_or_unknown(tenant_id: str | None) -> bool | None:
    """Like keeps_stock, but None when the database read failed. For callers that hide things: an
    outage must not look like "off" to a business that keeps stock (callers treat None as on)."""
    from app.config_dynamic import SettingReadError, get_setting_strict
    try:
        value = get_setting_strict(SETTING_KEY, fallback="false", tenant_id=tenant_id)
    except SettingReadError:
        return None
    return str(value or "").strip().lower() == "true"


def stock_features_on(tenant_id: str | None) -> bool:
    """Should things that only matter to a business with goods stay available? A failed read says yes."""
    return keeps_stock_or_unknown(tenant_id) is not False
