"""Gate replays from real live-chat failures, plus a file-count ratchet so cases never disappear."""
import json
from pathlib import Path

import pytest

from app.companion import chart_check, engine

GATE_DIR = Path(__file__).resolve().parents[1] / "evals" / "replays" / "gate"
GATE_FILES = sorted(GATE_DIR.glob("*.json")) if GATE_DIR.exists() else []
GATE_CASES = [json.loads(path.read_text(encoding="utf-8")) for path in GATE_FILES]
MIN_GATE_REPLAYS = 3


@pytest.mark.parametrize("case", [pytest.param(c, id=c["id"]) for c in GATE_CASES])
def test_gate_replays(case):
    chart = chart_check.parse_app_data(case["app_data"])
    wrong = chart_check.find_wrong(chart, engine._visible(case["reply"]), case.get("earlier"))
    assert bool(wrong) == (case["expect"] == "reject"), f"{case['id']}: {wrong}"


def test_gate_replays_never_shrink():
    assert len(GATE_FILES) >= MIN_GATE_REPLAYS
