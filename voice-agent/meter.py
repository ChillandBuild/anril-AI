"""Collects what the backend wants to know about one conversation: reply speed, interruptions, tokens,
transcript. Pure logic with an injectable clock, so tests need no phone and no network.

Example: Ravi stops talking at t=10.0, the AI starts speaking at t=10.9 -> one reply of 900 ms.
If Ravi starts talking at t=12 while the AI is still speaking -> one interruption."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

MAX_TURNS = 200
MAX_TURN_CHARS = 500
MAX_SUMMARY_CHARS = 1000
MAX_REASON_CHARS = 200


@dataclass
class Meter:
    keep_text: bool = True                 # False when the client chose transcript "none": no text is kept at all
    clock: object = time.monotonic
    started_at: float = field(init=False)
    input_tokens: int = 0
    output_tokens: int = 0
    replies: int = 0
    interruptions: int = 0
    cut_off: bool = False
    failed: bool = False
    failure_reason: str = ""
    verdict: str = ""                      # what set_result said, used for the summary
    transcript: list = field(default_factory=list)
    _reply_ms: list = field(default_factory=list)
    _stopped_at: float | None = None       # when the person last stopped talking (waiting for the AI's reply)
    _ai_speaking: bool = False
    _burst_counted: bool = False           # this AI utterance was already counted as interrupted

    def __post_init__(self):
        self.started_at = self.clock()

    @property
    def ai_speaking(self) -> bool:
        return self._ai_speaking

    # speech events ------------------------------------------------------------------------------
    def user_started(self) -> None:
        """The person began to talk. Over the AI's voice -> one interruption (counted once per AI utterance)."""
        self._stopped_at = None
        if self._ai_speaking:
            self.interrupted()

    def interrupted(self) -> None:
        """Gemini or the VAD says the person talked over the AI. Both may fire; only the first counts."""
        if self._ai_speaking and not self._burst_counted:
            self._burst_counted = True
            self.interruptions += 1

    def user_stopped(self) -> None:
        self._stopped_at = self.clock()

    def ai_started(self) -> None:
        """The AI began to speak. If the person had just stopped, that gap is the reply time."""
        if self._ai_speaking:
            return
        self._ai_speaking, self._burst_counted = True, False
        self.replies += 1
        if self._stopped_at is not None:
            self._reply_ms.append(max(0, round((self.clock() - self._stopped_at) * 1000)))
            self._stopped_at = None

    def ai_stopped(self) -> None:
        self._ai_speaking = False

    def person_left(self) -> None:
        """The person hung up. If the AI was mid-sentence, the call was cut off."""
        if self._ai_speaking:
            self.cut_off = True

    # tokens, failure, text ----------------------------------------------------------------------
    def add_usage(self, prompt: int, completion: int) -> None:
        self.input_tokens += max(0, int(prompt or 0))
        self.output_tokens += max(0, int(completion or 0))

    def fail(self, reason: str) -> None:
        if not self.failed:
            self.failed, self.failure_reason = True, " ".join(str(reason).split())[:MAX_REASON_CHARS]

    def add_text(self, role: str, text: str) -> None:
        """Add words to the transcript. Same speaker twice in a row joins one turn (the AI speaks in pieces).
        Example: ("ai", "Vanakkam"), ("ai", " Ravi") -> one turn "Vanakkam Ravi"."""
        text = " ".join((text or "").split())
        if not self.keep_text or not text:
            return
        if self.transcript and self.transcript[-1]["role"] == role:
            self.transcript[-1]["text"] = f'{self.transcript[-1]["text"]} {text}'[:MAX_TURN_CHARS]
        elif len(self.transcript) < MAX_TURNS:
            self.transcript.append({"role": role, "text": text[:MAX_TURN_CHARS]})

    # the report ---------------------------------------------------------------------------------
    def summary(self) -> str:
        """One line. The AI's own verdict first; else the first thing the person said.
        Example: "Interested: wants it for his son"."""
        if self.verdict:
            return self.verdict[:MAX_SUMMARY_CHARS]
        first = next((t["text"] for t in self.transcript if t["role"] == "person"), "")
        return (f"Person said: {first}" if first else "")[:MAX_SUMMARY_CHARS]

    def report(self, mode: str, model: str) -> dict:
        """The body of POST /usage/{row}. Transcript only for mode "full"; summary for "full" or "summary"."""
        ms = self._reply_ms
        return {
            "seconds": max(0, round(self.clock() - self.started_at)),
            "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
            "replies": self.replies,
            "reply_ms_avg": round(sum(ms) / len(ms)) if ms else None,
            "reply_ms_max": max(ms) if ms else None,
            "interruptions": self.interruptions, "cut_off": self.cut_off,
            "failed": self.failed, "failure_reason": self.failure_reason if self.failed else None,
            "model": model,
            "transcript": list(self.transcript) if mode == "full" else None,
            "summary": self.summary() if mode in ("full", "summary") else None,
        }
