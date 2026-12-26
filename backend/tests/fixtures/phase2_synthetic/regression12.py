"""Made-up `long-luna-holdout-01` dataset: four invented chats and 12 probes, hash-manifested."""
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path

# conversation -> turn count. KT1 is present but not loaded by the regression12 cutoffs.
_TURNS = {"KT1": 2, "KT2": 24, "JT1": 24, "JT2": 48}
_TOPICS = ("kite", "teapot", "bicycle", "lantern", "garden", "puzzle", "violin", "kettle")


def _conversation(conv: str, count: int) -> dict:
    start = datetime(2026, 3, 1, 9, 0)
    turns = [
        {
            "id": f"{conv}-m{n:02d}",
            "role": "user",
            "content": f"{conv} note {n}: my {_TOPICS[n % len(_TOPICS)]} number {n} is ready.",
            "ts": (start + timedelta(hours=n)).isoformat(),
        }
        for n in range(1, count + 1)
    ]
    probes = [
        [f"{conv}-{i:02d}", count * i // 4, f"{conv} question {i}: which thing was ready?"]
        for i in range(1, 5)
    ]
    return {"language": "ta-en", "turns": turns, "probes": probes}


def write_regression12(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    files = {
        "inputs.json": [_conversation(conv, count) for conv, count in _TURNS.items()],
        "answer-key.json": {"synthetic": True},
        "rubric.json": {"synthetic": True},
    }
    manifest = {}
    for name, payload in files.items():
        raw = json.dumps(payload).encode()
        (directory / name).write_bytes(raw)
        manifest[name] = hashlib.sha256(raw).hexdigest()
    (directory / "manifest.json").write_text(json.dumps(manifest))
    return directory
