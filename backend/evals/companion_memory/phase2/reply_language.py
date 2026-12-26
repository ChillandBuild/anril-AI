"""Resolve explicit language choices for the refined offline prompt."""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from itertools import chain

from app.companion.languages import read_language

# Only direct requests count. A named language in a story or a translation task isn't a switch.
_REQUEST = re.compile(
    r"(?:(?:please|from now on|can we|can you|could you|let's|enkitta)[, ]+){0,3}"
    r"(?:(?:speak|talk|reply|respond|chat|answer|switch)(?: to me)? (?:in |to )?|use |i prefer )?"
    r"(?P<language>[a-z]+?(?: in english letters)?)"
    r"(?:\s*(?:la|le|mein|me) (?:pesu|pesunga|pesalaam|pesalam|baat karo|bolo|reply pannu))?"
    r"(?:[, ]+(?:only|please|from now on|with me))?[.!?]*",
    re.IGNORECASE,
)
_SAVED = re.compile(
    r"(?:user|they) (?:previously )?(?:asked (?:to (?:talk|speak|chat) in|for(?: replies in)?)|"
    r"prefers?(?: replies in)?) ([a-z]+)[.!]?", re.IGNORECASE,
)
_NATIVE = {
    "தமிழில் பேசுங்கள்": "ta",
    "தமிழில் பேசு": "ta",
    "हिंदी में बात करो": "hi",
    "हिंदी में जवाब दो": "hi",
    "हिन्दी में बात करें": "hi",
}


def _request(text: str) -> str | None:
    text = " ".join(text.casefold().split()).rstrip(".!?।")
    if text in _NATIVE:
        return _NATIVE[text]
    match = _REQUEST.fullmatch(text)
    if not match or text == match["language"] or len(match["language"]) <= 2:
        return None
    return match["language"]


def _resolve(preferences: Iterable[str | None]) -> str | None:
    for value in preferences:
        if not value:
            continue
        try:
            return read_language(value)[1]
        except ValueError:
            continue
    return None


def language_instruction(*, override: str | None, default: str, mirror: bool, memory: str,
                         history: Sequence[dict], message: str) -> str:
    if override:
        target = read_language(override)[1]
    else:
        recent = (m["content"] for m in reversed(history) if m.get("role") == "user")
        target = _resolve(_request(text) for text in chain([message], recent))
        if not target:
            notes = (line.rsplit("·", 1)[-1].strip() for line in reversed(memory.splitlines()))
            target = _resolve(m[1] for note in notes if (m := _SAVED.fullmatch(note)))
    if not target and mirror:
        instruction = f"Match the user's latest language and script. If unclear, use {read_language(default)[1]}."
    else:
        instruction = f"Reply in {target or read_language(default)[1]} throughout, including greetings."
    return "[LANGUAGE]\n" + instruction + " Keep the agent's tone. Examples do not set the language."
