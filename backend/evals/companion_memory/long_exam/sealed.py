"""Reads the sealed exam. Refuses to run when a single byte of it changed."""
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path

SEAL_SHA256 = "4a4c0c68f7d9ae204c6435698c5ff749821afe238142352b8c7f15509a7dca50"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(exam, seal=SEAL_SHA256):
    """exam: the folder holding SEAL.sha256 and sealed/. Returns the cases in name order."""
    exam = Path(exam)
    if digest(exam / "SEAL.sha256") != seal:
        raise RuntimeError("The seal itself changed")
    listed = {}
    for line in (exam / "SEAL.sha256").read_text().splitlines():
        value, name = line.split(maxsplit=1)
        listed[Path(name.lstrip("*")).name] = value
    found = {p.name: digest(p) for p in (exam / "sealed").iterdir()}
    if found != listed:
        raise RuntimeError("The sealed exam changed")
    return [json.loads((exam / "sealed" / n).read_text()) for n in sorted(found) if n.endswith(".json")]


def when(text):
    at = datetime.fromisoformat(text)
    if at.tzinfo is None:
        raise ValueError("The exam uses a time without a zone")
    return at


def timeline(case):
    """Every scripted turn and forget action, oldest first. A forget request is the first message of a
    session and shares its time with the action: the action runs first, and the app's own rule (anything
    said at or before the forget moment goes) then drops that request too."""
    events = [(when(a["at"]), 0, i, "action", a, None) for i, a in enumerate(case["actions"])]
    n = 0
    for session in case["sessions"]:
        for turn in session["turns"]:
            n += 1
            events.append((when(session["start"]) + timedelta(minutes=turn["minute"]), 1, n, "turn", turn, session))
    return [(at, kind, item, session) for at, _, _, kind, item, session in sorted(events, key=lambda e: e[:3])]
