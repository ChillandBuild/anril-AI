"""Period-date guard tests: the running period may be named freely; any other dasa or bhukti
must be in the chart's period list and carry a year inside its range (in text or earlier reply)."""
from datetime import date

import pytest

from app.companion import chart_check, engine
from app.companion.chart_check import Chart, Period, find_wrong
from app.companion.kb.types import KbResult


def _chart() -> Chart:
    return Chart(
        lagna="மகரம்",
        rasi="சிம்மம்",
        dasa=Period("செவ்வாய்", date(2020, 1, 1), date(2027, 12, 31)),
        next_dasa=Period("ராகு", date(2028, 1, 1), None),
        bhuktis=[
            Period("குரு", date(2025, 6, 1), date(2027, 6, 1)),
            Period("சனி", date(2027, 6, 1), date(2028, 7, 31)),
            Period("புதன்", date(2028, 8, 1), date(2029, 12, 31)),
        ],
    )


def test_formal_now_wrong_bhukti():
    wrong = find_wrong(_chart(), "தற்போது நடக்கும் செவ்வாய் தசை - சனி புத்தி காலம் நல்லது.")
    assert len(wrong) == 1 and "சனி" in wrong[0]


def test_running_named_freely():
    assert find_wrong(_chart(), "இப்போ நடக்குற செவ்வாய் தசை - குரு புத்தி உங்களுக்கு சாதகம்.") == []


def test_future_with_dates_ok():
    assert find_wrong(_chart(), "சனி புத்தி (ஜூன் 2027 – ஜூலை 2028) வரும்போது நல்லது.") == []


def test_future_wrong_year():
    assert find_wrong(_chart(), "சனி புத்தி 2031-ல் வரும்.")


def test_unknown_planet():
    wrong = find_wrong(_chart(), "ராகு புத்தி வரும்போது நல்லது.")
    assert len(wrong) == 1 and "not in this person's period list" in wrong[0]


def test_partial_chart_unlisted_bhukti_not_flagged():
    partial = Chart(
        lagna="மகரம்",
        rasi="சிம்மம்",
        dasa=Period("ராகு", date(2026, 6, 23), date(2044, 6, 1)),
        bhuktis=[Period("ராகு", date(2026, 6, 1), date(2029, 3, 1))],
    )
    assert find_wrong(partial, "next: ராகு தசை - குரு புத்தி, மார்ச் 2029") == []


def test_back_reference():
    assert find_wrong(
        _chart(),
        "அந்த சனி புத்தி நேரத்துல முயற்சி பண்ணுங்க.",
        earlier="சனி புத்தி, ஜூன் 2027",
    ) == []


def test_next_dasa_with_year():
    assert find_wrong(_chart(), "2028-ல் ராகு தசை தொடங்கும்.") == []


def test_next_dasa_without_year():
    assert find_wrong(_chart(), "ராகு தசை வரும்போது மாற்றம் வரும்.")


def test_latin_undated():
    assert find_wrong(_chart(), "Sani bhukti varumbodhu nalladhu")


def test_chart_guard_passes_earlier_assistant_reply(monkeypatch):
    import asyncio
    import json

    app_data = json.dumps({
        "overview": {"lagnam": "Magaram", "rasi": "Simmam"},
        "dasa": {
            "now": {"dasa": "Mars", "from": "2020-01-01", "to": "2027-12-31",
                    "bhukti": "Jupiter", "bhukti_from": "2025-06-01", "bhukti_to": "2027-06-01"},
            "next_bhukti": ["Saturn", "2027-06-01", "2028-07-31"],
            "all": [["Mars", "2020-01-01", "2027-12-31"], ["Rahu", "2028-01-01", "2046-01-01"]],
        },
    })
    calls = []

    async def fake_chat(*a, **kw):
        calls.append(a)
        return "[mood: calm] [used: none] சனி புத்தி (2027) நல்லது."

    monkeypatch.setattr(engine, "_chat", fake_chat)
    companion = {"id": "c1", "chart_guard": True}
    prompt = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "சனி புத்தி ஜூன் 2027-ல் தொடங்கும்."},
        {"role": "user", "content": "அப்போ?"},
    ]
    raw = "[mood: calm] [used: none] அந்த சனி புத்தி நேரத்துல முயற்சி பண்ணுங்க."
    out, failed = asyncio.run(engine._chart_guard(
        companion, "t1", prompt, raw, app_data, KbResult(), "calm", None, None))
    assert not failed and out == raw and calls == []
