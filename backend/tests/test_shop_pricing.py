import pytest

from app.services.shop_pricing import delivery_line, quote
from app.services.shop_settings import DEFAULTS, ShopError


def _s(**kw):
    return {**DEFAULTS, **kw}


def _line(price, qty=1, gst=5):
    return {"unit_price_paise": price, "qty": qty, "gst_rate": gst}


def test_flat_delivery_charge():
    q = quote([_line(50000)], _s(delivery_charge_paise=6000, free_above_paise=99900), "online")
    assert q["delivery_paise"] == 6000
    assert q["total_paise"] == 56000


def test_free_at_threshold():
    q = quote([_line(99900)], _s(delivery_charge_paise=6000, free_above_paise=99900), "online")
    assert q["delivery_paise"] == 0


def test_cod_adds_charge():
    s = _s(cod_enabled=True, cod_charge_paise=4000)
    q = quote([_line(50000)], s, "cod")
    assert q["cod_paise"] == 4000
    assert q["total_paise"] == 54000
    assert q["cod_allowed"] is True


def test_cod_hidden_over_max():
    s = _s(cod_enabled=True, cod_charge_paise=4000, cod_max_paise=300000)
    goods = [_line(310000)]
    assert quote(goods, s, "online")["cod_allowed"] is False
    with pytest.raises(ShopError):
        quote(goods, s, "cod")


def test_cod_off_not_allowed():
    q = quote([_line(50000)], _s(cod_enabled=False), "online")
    assert q["cod_allowed"] is False
    with pytest.raises(ShopError):
        quote([_line(50000)], _s(cod_enabled=False), "cod")


def test_charge_gst_rate_follows_biggest_line():
    q = quote([_line(109900, 1, 5), _line(250000, 1, 12)], _s(), "online")
    assert q["charge_gst_rate"] == 12.0


def test_delivery_line_free_and_flat():
    assert delivery_line(_s(free_above_paise=99900)) == "Free delivery above ₹999 · arrives in 3–5 days"
    assert delivery_line(_s(delivery_charge_paise=6000)) == "Delivery ₹60 · arrives in 3–5 days"


def test_cod_limit_counts_cod_charge():
    s = _s(cod_enabled=True, cod_charge_paise=4000, cod_max_paise=292000)
    assert quote([_line(290000)], s, "online")["cod_allowed"] is False
