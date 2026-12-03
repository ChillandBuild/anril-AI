"""Delivery / COD charge maths for the online shop. Pure functions, no DB."""
from app.services.deals import _rupees
from app.services.shop_settings import ShopError


def quote(goods: list[dict], settings: dict, payment: str) -> dict:
    items = sum(int(g["unit_price_paise"]) * int(g["qty"]) for g in goods)
    charge = int(settings.get("delivery_charge_paise") or 0)
    free_above = settings.get("free_above_paise")
    delivery = 0 if (free_above is not None and items >= free_above) else charge
    cod_max = settings.get("cod_max_paise")
    cod_charge = int(settings.get("cod_charge_paise") or 0)
    cod_allowed = bool(settings.get("cod_enabled")) and (cod_max is None or items + delivery + cod_charge <= cod_max)
    if payment == "cod" and not cod_allowed:
        raise ShopError("Cash on delivery is not available for this order.")
    cod = cod_charge if payment == "cod" else 0
    biggest = max(goods, key=lambda g: int(g["unit_price_paise"]) * int(g["qty"]), default=None)
    rate = float(biggest.get("gst_rate") or 0) if biggest else 0.0
    return {"items_paise": items, "delivery_paise": delivery, "cod_paise": cod,
            "total_paise": items + delivery + cod, "cod_allowed": cod_allowed, "charge_gst_rate": rate}


def delivery_line(settings: dict) -> str:
    arrives = f"arrives in {settings['arrives_min_days']}–{settings['arrives_max_days']} days"
    free_above = settings.get("free_above_paise")
    if free_above is not None:
        return f"Free delivery above {_rupees(free_above)} · {arrives}"
    charge = int(settings.get("delivery_charge_paise") or 0)
    head = f"Delivery {_rupees(charge)}" if charge else "Free delivery"
    return f"{head} · {arrives}"
