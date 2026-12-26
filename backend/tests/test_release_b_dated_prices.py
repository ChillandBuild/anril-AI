"""Gemini 3.8 Flash and 3.6 Flash double on 1 January 2027 (Google's pricing page, checked 24 Dec 2026).

Reservations hold the higher price; bookings use the price in force when the call ran, and the changeover
counts from the first time zone to reach 1 January, so that day is never booked at the old price."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.companion import config_catalog as cat
from app.companion.gateway import transports
from app.companion.release_b_engines.provider_calls import reservation_bound_pico

FLASH = "google/gemini-3.8-flash"
USAGE = {"prompt_token_count": 1_000_000, "candidates_token_count": 1_000_000, "thoughts_tokens": 0}


def _at(y, mo, d, h=0):
    return datetime(y, mo, d, h, tzinfo=timezone.utc)


@pytest.mark.parametrize("when, rate", [
    (_at(2026, 12, 24), (0.75, 3.75)),
    (_at(2026, 12, 31, 9), (0.75, 3.75)),          # 23:00 in UTC+14: still 31 Dec everywhere
    (_at(2026, 12, 31, 10), (1.50, 7.50)),         # 1 Jan has begun in UTC+14
    (_at(2027, 3, 1), (1.50, 7.50)),
])
def test_the_price_in_force_follows_the_announced_date(when, rate):
    assert cat.price_at(cat.get_model(FLASH), when) == rate


def test_a_reservation_today_already_covers_the_doubled_price():
    assert cat.price_bound(cat.get_model(FLASH)) == (1.50, 7.50)
    pico = reservation_bound_pico(FLASH, role="reply", input_text="", max_output_tokens=1_000_000)
    assert Decimal(pico) >= Decimal("7.50") * 10**12


def test_a_booking_uses_the_price_of_the_day_the_call_ran(monkeypatch):
    real = cat.price_at
    monkeypatch.setattr(cat, "price_at", lambda e, at=None: real(e, _at(2026, 12, 24)))
    assert transports._gemini_cost(FLASH, USAGE) == pytest.approx(0.75 + 3.75)
    monkeypatch.setattr(cat, "price_at", lambda e, at=None: real(e, _at(2027, 1, 2)))
    assert transports._gemini_cost(FLASH, USAGE) == pytest.approx(1.50 + 7.50)


def test_every_google_model_now_carries_a_checked_price_and_the_lite_ones_do_not_change():
    for key, rate in {"gemini-3.1-flash-lite": (0.25, 1.50), "gemini-3.5-flash-lite": (0.30, 2.50)}.items():
        entry = next(m for m in cat.MODEL_CATALOG if m.key == key)
        assert cat.price_at(entry, _at(2027, 6, 1)) == rate and cat.price_bound(entry) == rate
    assert cat.get_model("google/gemini-3.6-flash").ref_price_changes == (("2027-01-01", 1.50, 7.50),)
