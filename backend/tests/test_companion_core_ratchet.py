"""Ratchet keeping astrology words out of new/shared companion core modules (only down from 12)."""
import re
from pathlib import Path

ASTRO = re.compile(
    r"தசை|புத்தி|ஜாதக|லக்ன|ராசி|நட்சத்திர|பொருத்த|"
    r"\bdasa\b|\bdasha\b|\bbhukti\b|\blagna|\brasi\b|horoscope|porutham|nakshat",
    re.IGNORECASE,
)

COMPANION_DIR = Path(__file__).resolve().parents[1] / "app" / "companion"

ALLOWED = frozenset({
    "app_data_log.py",
    "birth_guard.py",
    "chart_check.py",
    "chip_repeats.py",
    "engine.py",
    "memory_card.py",
    "models.py",
    "name_once.py",
    "prompt.py",
    "reply_format.py",
    "store.py",
    "verdicts.py",
})


def test_no_new_astrology_modules():
    assert "crisis.py" not in ALLOWED
    matching = {
        path.name
        for path in COMPANION_DIR.iterdir()
        if path.is_file() and path.suffix == ".py" and ASTRO.search(path.read_text(encoding="utf-8"))
    }
    assert "crisis.py" not in matching
    extra = sorted(matching - ALLOWED)
    assert not extra, (
        f"New astrology terms found in shared companion module(s): {extra}. "
        "Move the astrology code into an astrology pack module; do not grow ALLOWED."
    )
