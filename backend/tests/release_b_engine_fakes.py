"""Offline stand-ins for the paid edge only. Engines under test are real; only ProviderCalls is fake.

These answers are scripted, so tests built on them prove plumbing, contracts and lifecycle behaviour,
never language understanding or extraction quality.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Callable

from app.companion.release_b_engines.contract import ProviderCallBlocked, WriterReply


def embed_768(text: str) -> list[float]:
    """Deterministic 768-d vector; texts sharing words land near each other."""
    vec = [0.0] * 768
    tokens = [t.strip(".,!?;:'\"").lower() for t in text.split() if t.strip()]
    if not tokens:
        vec[0] = 1.0
        return vec
    for tok in tokens:
        h = hashlib.sha256(tok.encode("utf-8")).digest()
        for i in range(16):
            vec[(h[i] + i * 47) % 768] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class FakeProviderCalls:
    """Records every write/embed call exactly as an engine sent it.

    ``answer(messages, model_id, writer_role) -> str`` scripts the writer. ``block`` makes every call
    raise ProviderCallBlocked(code) before anything is "paid".
    """

    def __init__(self, answer: Callable[[list[dict], str, str], str] | None = None, *,
                 block: str | None = None, answered_model: Callable[[str], str] | None = None) -> None:
        self.answer = answer or (lambda messages, model_id, role: json.dumps({"memory": []}))
        self.block = block
        self.answered_model = answered_model or (lambda m: m)
        self.writes: list[dict] = []
        self.embeds: list[dict] = []
        self.keys: list[str] = []

    def write(self, messages, *, model_id, idempotency_key, max_output_tokens, json_mode=True,
              writer_role="single"):
        if self.block:
            raise ProviderCallBlocked(self.block)
        self.keys.append(idempotency_key)
        self.writes.append({"messages": messages, "model_id": model_id, "key": idempotency_key,
                            "max_output_tokens": max_output_tokens, "json_mode": json_mode, "role": writer_role})
        return WriterReply(text=self.answer(messages, model_id, writer_role),
                           model_id=self.answered_model(model_id), input_tokens=100, output_tokens=20)

    def embed(self, text, *, kind, idempotency_key):
        if self.block:
            raise ProviderCallBlocked(self.block)
        self.keys.append(idempotency_key)
        self.embeds.append({"text": text, "kind": kind, "key": idempotency_key})
        return embed_768(text)
