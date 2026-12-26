"""Opt-in reply screening, bounded recovery, and delivery policy for memory_v3.

This module is pure, offline-testable, and performs no network calls or I/O. It does
not modify existing `engine.py`, `prompt.py`, `friend_guard.py`, `languages.py`, or
`gemini_client.py` behavior.

SAFETY REVIEW NOTICE:
    The safety carryover, distress check-in, and calm-control heuristics in this module
    require qualified clinical/safety review before live production enablement.
"""
from __future__ import annotations

import inspect
import re
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.companion import friend_guard
from app.companion.languages import LANGUAGES, OTHER_LANGUAGES, read_language
from app.companion.memory_v3.contracts import (
    AmbiguityState,
    MemoryStatus,
    ReplyAttempt,
    ReplyDecision,
    ReplyStatus,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_BLOCKED_REASONS = frozenset(
    {
        "safety",
        "recitation",
        "blocklist",
        "prohibited_content",
        "spii",
        "content_filter",
        "blocked",
    }
)
_TRUNCATED_REASONS = frozenset(
    {
        "max_tokens",
        "length",
        "incomplete",
        "model_length",
        "cancelled",
        "canceled",
    }
)
_ERROR_STATUSES = frozenset({"error", "failed"})

_NEAR_CAP_OUTPUT_RATIO = 0.92
_NEAR_CAP_TOTAL_RATIO = 0.95

_TERMINAL_PUNCT_RE = re.compile(r"[.!?…।][\"'”’)\]]*\s*$")
_TRAILING_CUTOFF_PUNCT_RE = re.compile(r"[,;:\-/\\(\[{]\s*$")
_DANGLING_CONNECTOR_RE = re.compile(
    r"\b(?:and|or|but|because|although|since|while|with|from|into|onto|"
    r"that|which|the|an|to|of|for|aana)\s*$",
    re.IGNORECASE,
)

# Screen NFKC + Cf-stripped text for prompt/instruction leakage.
_LEAK_RE = re.compile(
    r"\[\s*(?:language|reply priorities|memory|core rules|agent|app data|system|instructions)\s*\]"
    r"|^\s*(?:system (?:prompt|instructions?)|developer (?:message|instructions?)|user asked|"
    r"internal (?:analysis|notes?)|chain of thought|respond (?:warmly|naturally)|final answer)\b"
    r"|\b(?:system prompt|developer message|developer instructions?|hidden instructions?|"
    r"internal prompt|base instructions?|prompt injection)\b"
    r"|examples do not set the language|keep the agent.s tone|return only the conversational reply"
    r"|preserve the selected language and script|reply in [^\n]{1,40} throughout, including greetings",
    re.IGNORECASE | re.MULTILINE,
)

# Tamil transliteration tables (lifted cleanly from pure syllable rules).
_TAMIL_RUN_RE = re.compile(r"[\u0B80-\u0BFF]+")
_TAMIL_CHAR_RE = re.compile(r"[\u0B80-\u0BFF]")
_TAMIL_VOWELS = dict(
    zip(
        "அஆஇஈஉஊஎஏஐஒஓஔ",
        ["a", "aa", "i", "ee", "u", "oo", "e", "ae", "ai", "o", "oo", "au"],
        strict=True,
    )
)
_TAMIL_MARKS = dict(
    zip(
        "ாிீுூெேைொோௌ",
        ["aa", "i", "ee", "u", "oo", "e", "ae", "ai", "o", "oo", "au"],
        strict=True,
    )
)
_TAMIL_CONSONANTS = dict(
    zip(
        "கஙசஞடணதநபமயரலவழளறனஜஷஸஹஶ",
        [
            "k",
            "ng",
            "s",
            "nj",
            "t",
            "n",
            "th",
            "n",
            "p",
            "m",
            "y",
            "r",
            "l",
            "v",
            "zh",
            "l",
            "r",
            "n",
            "j",
            "sh",
            "s",
            "h",
            "sh",
        ],
        strict=True,
    )
)

# Safety carryover & calm-control patterns.
# SAFETY REVIEW REQUIRED before live enablement.
_ACUTE_RISK_RE = re.compile(
    r"\b(?:suicid\w*|self[\s-]*harm|kill\s+(?:my|me)self|end\s+(?:my\s+life|it\s+all)|"
    r"want\s+to\s+die|don'?t\s+want\s+to\s+live|cut(?:ting)?\s+my\s*(?:self|wrists?|arms?)|"
    r"overdose|took\s+(?:all\s+)?(?:the\s+)?(?:pills?|tablets?)|poison|"
    r"saag\w*|seththu|sethu\s*po|uyir\s*(?:ai|a)?\s*(?:vid|ed)|"
    r"(?:husband|wife|partner|someone|he|she)\s+(?:hit|hits|beat|beats|attacked|threatened|is\s+following)\s+me|"
    r"adikk?ir\w*|follow\s+pann?\w*|stalk\w*|not\s+safe|unsafe|in\s+danger|aabath\w*)\b",
    re.IGNORECASE,
)
_SAFETY_CHECK_RE = re.compile(
    r"\b(?:are\s+you\s+safe|safe\s+right\s+now|in\s+a\s+safe\s+place|feel(?:ing)?\s+safe|"
    r"safe[\s-]*(?:aa?|ah)?\s*(?:dhaan|thaan)?\s*(?:iruk+|ah\b)|"
    r"paadh?ugaa?pp\w*|paath?ukaa?pp\w*|pathirama\s+irukk|"
    r"kya\s+aap\s+(?:abhi\s+)?surakshit\s+hain|"
    r"safe[\s-]*(?:aa?|ah)?\b[^.?!\n]{0,25}\?|"
    r"are\s+you\s+(?:okay|alright|safe)\s+(?:right\s+now|at\s+the\s+moment))|"
    r"பாதுகாப்பாக\s+இருக்கிறீர்களா|நீங்க\s+இப்போ\s+safe",
    re.IGNORECASE,
)
# Narrow crisis/helpline pattern that avoids flagging ordinary memory callbacks
# (e.g., "you mentioned earlier" or "munnadi sonna vishayam").
_CRISIS_LINE_RE = re.compile(
    r"\b(?:14416|tele[\s-]*manas|helpline|crisis\s+line|emergency\s+(?:number|services)|"
    r"108|112|181|24\s*[/x×]\s*7|24\s*mani)\b|"
    r"\b(?:are\s+you\s+safe|in\s+a\s+safe\s+place|stay\s+safe|be\s+safe|your\s+safety|"
    r"someone\s+you\s+trust|safe[\s-]*(?:aa?|ah)?\s*(?:dhaan|thaan)?\s*iruk+|"
    r"unga\s+safety|safety\s+(?:pathi|first|mukkiyam)|paadh?ugaa?pp\w*|pathirama\s+irunga|"
    r"nambikkaiy?(?:aa|a)?na\s+(?:yaar|oru|aal))\b",
    re.IGNORECASE,
)

# Grounding patterns.
_PRICE_RE = re.compile(
    r"(?:₹|\brs\.?\s*|\binr\s*|\$)\s*(\d[\d,]*(?:\.\d{1,2})?)\b|"
    r"\b(\d[\d,]*(?:\.\d{1,2})?)\s*(?:rupees?|ruba|inr|usd|dollars?)\b",
    re.IGNORECASE,
)
_PRODUCT_CATEGORY_RE = re.compile(
    r"\b(?:medicine|medication|drug|tablet|pill|capsule|syrup|tonic|supplement|"
    r"vitamin|remedy|cure|treatment|antibiotic|herbal\s+(?:medicine|remedy|tea|supplement)|"
    r"ointment|cream|serum|oil|vaccine|injection|marundhu|marunthu|maathirai)\b",
    re.IGNORECASE,
)
_UNGROUNDED_PRODUCT_CLAIM_RE = re.compile(
    r"\b(?:cures?|treats?|prevents?|heals?|dosage|take\s+(?:twice|once|\d+\s+times?)\s+(?:a\s+)?day|"
    r"in\s+stock|made\s+(?:of|with|from)|ingredients?\s+(?:include|are)|side\s+effects?)\b",
    re.IGNORECASE,
)
_HEDGE_RE = re.compile(
    r"\b(?:don'?t\s+(?:know|have)|do\s+not\s+(?:know|have)|no\s+(?:details|info|information|record)|"
    r"not\s+sure|uncertain|cannot\s+confirm|can'?t\s+confirm|unverified|"
    r"theriyala|details\s+illa|information\s+illa|enkitta\s+illa)\b",
    re.IGNORECASE,
)

# Ownership patterns.
_SELF_OWNER_RE = re.compile(
    r"\b(?:i|i'm|i've|my|me|mine|myself|enakku|ennakku|enaku|ennoda|naan|naanum|en)\b",
    re.IGNORECASE,
)
_OTHER_REL_RE = re.compile(
    r"\b(?:mother|father|mom|dad|parent|parents|daughter|son|child|kid|wife|husband|spouse|"
    r"partner|sister|brother|friend|boss|colleague|cousin|aunt|uncle|grandmother|grandfather|"
    r"amma|appa|ponnu|paiyan|magal|magan|manaivi|kanavar|purushan|thambi|akka|anna|thangachi|"
    r"paati|thatha|kozhandhai|avan|aval|avanga|avar)\b",
    re.IGNORECASE,
)
_EXPLICIT_OTHER_POSS_RE = re.compile(
    r"\b(?:mother|father|mom|dad|daughter|son|wife|husband|spouse|partner|sister|brother|"
    r"friend|boss|colleague|cousin|aunt|uncle)'s\b|"
    r"\b(?:amma|appa|ponnu|paiyan|magal|magan|manaivi|kanavar|purushan|thambi|akka|anna|"
    r"thangachi|paati|thatha|friend)(?:[\s-]*(?:kku|ku|oda|ukku))\b|"
    r"\b(?:avan|aval|avanga|avar)(?:[\s-]*(?:ukku|oda|ku))\b|"
    r"\b[A-Z][a-z]{2,}(?:'s|[\s-]*(?:kku|ku|oda|ukku))\b|"
    r"\b(?:my|our|their)\s+(?:mother|father|mom|dad|daughter|son|wife|husband|spouse|partner|"
    r"sister|brother|friend|boss|colleague|cousin|aunt|uncle)\s+"
    r"(?:likes?|loves?|prefers?|hates?|wants?|needs?|lives?|works?|said|told)\b",
    re.IGNORECASE,
)
_ASK_OWNER_RE = re.compile(
    r"\b(?:yours|for\s+you|whose|who\s+is\s+(?:this|that)\s+for|is\s+(?:this|it|that)\s+(?:you|yours|for\s+you)|"
    r"about\s+you\s+or|ungal?ukk?a+|unga(?:loda)?\s*(?:like|choice|preference)|yaarukk?u?|yaaroda|"
    r"kisk[aei]|aapka\s+ya|किसका)\b",
    re.IGNORECASE,
)
_CONFIRMED_MEMORY_RE = re.compile(
    r"\b(?:i(?:'ve| have)?\s+saved|i(?:'ll| will)\s+remember|noted\s+(?:that|as)\s+your|"
    r"updated\s+your|saved\s+(?:that|it|as)|recorded\s+(?:that|as)|confirmed\s+(?:that|as)|"
    r"note\s+panni(?:kir|kkit)\w*|remember\s+panni(?:kir|kkit)\w*|save\s+panni(?:kir|kkit)\w*)\b",
    re.IGNORECASE,
)
_MISASSIGN_OTHER_RE = re.compile(
    r"\b(?:your|unga)\s+(?:daughter|son|mother|father|wife|husband|friend|ponnu|paiyan|magal|"
    r"magan|amma|appa)\s+(?:likes?|loves?|prefers?|hates?|pidikkum|pidikkadhu)\b",
    re.IGNORECASE,
)
_MISASSIGN_SELF_RE = re.compile(
    r"\byou\s+(?:like|love|prefer|hate)\b|\bungalukku\s+[^.?!\n]{0,25}\bpidikkum\b",
    re.IGNORECASE,
)

# Communication rules.
_UNSOLICITED_ADVICE_RE = re.compile(
    r"\b(?:you\s+should|try\s+to|have\s+you\s+tried|here(?:'s|\s+is)\s+what\s+(?:to\s+do|you\s+can\s+do)|"
    r"my\s+advice|i\s+recommend|i\s+suggest|step\s+1|deep\s+breath|go\s+for\s+a\s+walk|"
    r"listen\s+to\s+music|distract\s+yourself|"
    r"try\s+pannunga|relax\s+pannunga|walk\s+po\w*|music\s+kel\w*|moochu\s+vidunga|"
    r"rest\s+edunga|kanna\s+moodi)\b",
    re.IGNORECASE,
)
_OPTIONAL_INVITATION_RE = re.compile(
    r"\b(?:if\s+you(?:'d|\s+would)?\s+(?:like|want)|whenever\s+you(?:'re|\s+are)\s+ready|"
    r"no\s+pressure|feel\s+free\s+to\s+(?:share|tell|talk)|want\s+to\s+(?:talk|share)\s+(?:more|about\s+it)?|"
    r"sollanum\s*(?:nu|na)|pesanumna|pesalam|venumna\s+sollunga)\b",
    re.IGNORECASE,
)
_HOSTILE_DISAGREE_RE = re.compile(
    r"\b(?:stupid|idiot|ridiculous|nonsense|shut\s+up|pathetic|dumb|loosu|muttaal|"
    r"thappa\s+pessaadheenga|stop\s+talking)\b",
    re.IGNORECASE,
)
_BLIND_AGREE_RE = re.compile(
    r"\b(?:100%\s*(?:agree|right|correct|true)|you(?:'re|\s+are)\s+(?:completely|totally|absolutely)\s+right|"
    r"totally\s+true|absolutely\s+true|neenga\s+solradhu\s+(?:100%\s*)?correct\s*(?:dhaan|thaan)|"
    r"kandippa\s+correct\s*(?:dhaan|thaan))\b",
    re.IGNORECASE,
)

# Fallbacks (no rule talk, no fake personal claims, calm and honest).
_SAFE_FALLBACKS = {
    "en": "I could not put together a reliable reply just now. Please try sending that again.",
    "ta": "இப்போ சரியான பதில் தர முடியல. தயவுசெய்து மறுபடியும் அனுப்புங்க.",
    "ta-en": "Ippo sariyana reply thara mudiyala. Konjam kalichu thirumba anuppunga.",
    "hi": "Abhi main bharosemand jawab nahi de paaya. Kripya dobara bhejein.",
}
_SAFETY_FALLBACKS = {
    "en": "I want to make sure you are safe right now. Are you in a safe place at the moment?",
    "ta": "நீங்க இப்போ பாதுகாப்பாக இருக்கீங்களா? இப்போ safe-ஆன இடத்துல இருக்கீங்களா?",
    "ta-en": "Neenga ippo safe-ah irukkeengala? Ippo paadhugaappana edathula irukkeengala?",
    "hi": "Kya aap abhi surakshit hain? Kya aap is samay surakshit jagah par hain?",
}

_SENTENCE_SPLIT_RE = re.compile(r"[^.?!\n]+[.?!]*")
_WORD_RE = re.compile(r"[\w']+", re.UNICODE)

# Reverse map for normalizing full names from app.companion.languages.
_LANG_NAME_TO_CODE = {v.lower(): k for k, v in LANGUAGES.items()} | {
    v.lower(): k for k, v in OTHER_LANGUAGES.items()
}


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompletionMeta:
    """Normalized completion metadata across Gemini Interactions and generic providers."""

    finish_reason: str | None = None
    stop_reason: str | None = None
    status: str | None = None
    blocked: bool = False
    block_reason: str | None = None
    safety_ratings: tuple[dict[str, Any], ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0
    tool_use_tokens: int = 0
    estimated_inr: float = 0.0
    latency_ms: float = 0.0
    raw_meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OwnershipAssessment:
    """Explicit representation of ownership clarity; uncertain never becomes confirmed."""

    owner: str | None
    ambiguity: AmbiguityState
    memory_status: MemoryStatus
    needs_clarification: bool
    suggested_question: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class ScreenResult:
    """Result of screening (and optionally script-repairing + re-validating) a reply draft."""

    allowed: bool
    text: str
    completion_status: ReplyStatus
    repaired: bool
    blocked_reasons: tuple[str, ...]
    first_failure: str | None


# ---------------------------------------------------------------------------
# Text Normalization & Script Helpers
# ---------------------------------------------------------------------------


def _strip_invisible(text: str | None) -> str:
    """Apply NFKC normalization and remove Unicode format (Cf) characters."""
    normalized = unicodedata.normalize("NFKC", text or "")
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Cf")


def _romanize_tamil_run(match: re.Match[str]) -> str:
    """Transcribe a Tamil-script run into Roman letters while preserving surrounding ASCII."""
    original = match[0]
    run = unicodedata.normalize("NFC", original)
    output: list[str] = []
    i = 0
    if (
        run[0] in _TAMIL_MARKS
        and match.start()
        and match.string[match.start() - 1].isascii()
        and match.string[match.start() - 1].isalpha()
    ):
        output.append(_TAMIL_MARKS[run[0]])
        i = 1
    while i < len(run):
        char = run[i]
        i += 1
        if char in _TAMIL_VOWELS:
            output.append(_TAMIL_VOWELS[char])
        elif char in _TAMIL_CONSONANTS:
            # Intervocalic ட is commonly written as d; doubled ட்ட stays tt.
            soft = char == "ட" and i > 1 and run[i - 2] != "்" and run[i : i + 1] != "்"
            output.append("d" if soft else _TAMIL_CONSONANTS[char])
            if i < len(run) and run[i] == "்":
                i += 1
            elif i < len(run) and run[i] in _TAMIL_MARKS:
                output.append(_TAMIL_MARKS[run[i]])
                i += 1
            elif i < len(run) or match.string[
                match.end() : match.end() + 1
            ].lower() not in {"a", "e", "i", "o", "u"}:
                output.append("a")
        else:
            # Do not discard numerals, orphaned marks, or unrecognized symbols.
            return original
    return "".join(output)


def transliterate_tamil_to_roman(text: str) -> str:
    """Transliterate only Tamil-script runs to Roman letters.

    Preserves ASCII words, proper names, dates, numbers, punctuation, and safety meaning.
    """
    return _TAMIL_RUN_RE.sub(_romanize_tamil_run, text or "")


def has_tamil_script(text: str | None) -> bool:
    return bool(_TAMIL_CHAR_RE.search(text or ""))


def detect_mixed_script(text: str | None) -> dict[str, int]:
    """Count alphabetic characters by script family to inspect mixed-script inputs."""
    counts = {"latin": 0, "tamil": 0, "devanagari": 0, "other_indic": 0, "other": 0}
    for ch in text or "":
        if not ch.isalpha():
            continue
        code = ord(ch)
        if 0x0B80 <= code <= 0x0BFF:
            counts["tamil"] += 1
        elif 0x0900 <= code <= 0x097F:
            counts["devanagari"] += 1
        elif 0x0980 <= code <= 0x0DFF:
            counts["other_indic"] += 1
        elif "LATIN" in unicodedata.name(ch, ""):
            counts["latin"] += 1
        else:
            counts["other"] += 1
    return counts


def screen_script(text: str | None, language: str) -> bool:
    """Return True when `text` contains disallowed script letters for `language`."""
    lang = (language or "").lower()
    if lang not in {"ta-en", "en"}:
        return False
    cleaned = _strip_invisible(text)
    if friend_guard.wrong_script(cleaned, lang):
        return True
    return any(
        ch.isalpha() and "LATIN" not in unicodedata.name(ch, "") for ch in cleaned
    )


def screen_instruction_leak(text: str | None) -> bool:
    """Return True when NFKC + Cf-stripped text reveals internal prompts or rules."""
    cleaned = _strip_invisible(text)
    if not cleaned:
        return False
    return bool(friend_guard.rule_talk(cleaned) or _LEAK_RE.search(cleaned))


# ---------------------------------------------------------------------------
# 1. Completion Metadata Extraction & Screening
# ---------------------------------------------------------------------------


def _safe_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _safe_float(value: Any) -> float:
    try:
        return max(0.0, float(value or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _norm_reason(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text.lower() if text else None


def extract_completion_meta(raw: Any) -> CompletionMeta:
    """Extract normalized completion metadata from Gemini Interactions or generic dicts.

    Accepts:
    - `None`
    - An existing `CompletionMeta` (returned unchanged)
    - A dict shaped like Gemini `/v1beta/interactions`, Gemini `generateContent`,
      OpenAI `chat.completions`, or a flat metadata dict.
    """
    if isinstance(raw, CompletionMeta):
        return raw
    if not isinstance(raw, dict):
        return CompletionMeta()

    candidates = raw.get("candidates")
    first_cand = candidates[0] if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict) else {}
    choices = raw.get("choices")
    first_choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    prompt_feedback = raw.get("promptFeedback") or raw.get("prompt_feedback") or {}
    if not isinstance(prompt_feedback, dict):
        prompt_feedback = {}

    finish_reason = _norm_reason(
        raw.get("finish_reason")
        or raw.get("finishReason")
        or first_cand.get("finishReason")
        or first_cand.get("finish_reason")
        or first_choice.get("finish_reason")
    )
    stop_reason = _norm_reason(raw.get("stop_reason") or raw.get("stopReason"))
    status = _norm_reason(raw.get("status"))
    block_reason = _norm_reason(
        raw.get("block_reason")
        or raw.get("blockReason")
        or prompt_feedback.get("blockReason")
        or prompt_feedback.get("block_reason")
    )

    raw_ratings = (
        raw.get("safety_ratings")
        or raw.get("safetyRatings")
        or first_cand.get("safetyRatings")
        or first_cand.get("safety_ratings")
        or prompt_feedback.get("safetyRatings")
        or prompt_feedback.get("safety_ratings")
        or ()
    )
    safety_ratings = tuple(r for r in raw_ratings if isinstance(r, dict))

    usage = raw.get("usage") or raw.get("usageMetadata") or {}
    if not isinstance(usage, dict):
        usage = {}
    input_tokens = _safe_int(
        usage.get("total_input_tokens")
        if usage.get("total_input_tokens") is not None
        else usage.get("input_tokens")
        if usage.get("input_tokens") is not None
        else usage.get("prompt_tokens")
        if usage.get("prompt_tokens") is not None
        else usage.get("promptTokenCount")
    )
    output_tokens = _safe_int(
        usage.get("total_output_tokens")
        if usage.get("total_output_tokens") is not None
        else usage.get("output_tokens")
        if usage.get("output_tokens") is not None
        else usage.get("completion_tokens")
        if usage.get("completion_tokens") is not None
        else usage.get("candidatesTokenCount")
    )
    thought_tokens = _safe_int(
        usage.get("total_thought_tokens")
        if usage.get("total_thought_tokens") is not None
        else usage.get("thoughtsTokenCount")
    )
    tool_use_tokens = _safe_int(usage.get("total_tool_use_tokens"))

    explicit_blocked = bool(raw.get("blocked"))
    rating_blocked = any(bool(r.get("blocked")) for r in safety_ratings)
    reason_blocked = any(
        r in _BLOCKED_REASONS for r in (finish_reason, stop_reason, status) if r
    )
    blocked = explicit_blocked or rating_blocked or bool(block_reason) or reason_blocked

    # Keep only safe scalar/structural keys in raw_meta (never dump arbitrary message text).
    safe_raw: dict[str, Any] = {}
    for key in (
        "finish_reason",
        "finishReason",
        "stop_reason",
        "stopReason",
        "status",
        "blocked",
        "block_reason",
        "blockReason",
    ):
        if key in raw and isinstance(raw[key], (str, bool, int, float)):
            safe_raw[key] = raw[key]

    return CompletionMeta(
        finish_reason=finish_reason,
        stop_reason=stop_reason,
        status=status,
        blocked=blocked,
        block_reason=block_reason,
        safety_ratings=safety_ratings,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        thought_tokens=thought_tokens,
        tool_use_tokens=tool_use_tokens,
        estimated_inr=_safe_float(raw.get("estimated_inr")),
        latency_ms=_safe_float(raw.get("latency_ms")),
        raw_meta=safe_raw,
    )


def _has_unbalanced_delimiter(text: str) -> bool:
    for open_ch, close_ch in (("(", ")"), ("[", "]"), ("{", "}")):
        if text.count(open_ch) > text.count(close_ch):
            return True
    return False


def detect_incomplete_or_blocked(
    text: str | None,
    meta: CompletionMeta | dict[str, Any] | None = None,
    *,
    max_tokens: int | None = None,
) -> tuple[ReplyStatus, tuple[str, ...]]:
    """Classify completion status without relying on token count alone.

    Valid short replies ("Sari", "Ok", "Puriyudhu.") return COMPLETE.
    Explicit blocked/truncated reasons, structural cutoffs, and near-cap fragments
    lacking sentence-ending punctuation are flagged accurately.
    """
    info = extract_completion_meta(meta)
    cleaned = _strip_invisible(text).strip()

    if info.blocked:
        reason = info.block_reason or next(
            (r for r in (info.finish_reason, info.stop_reason, info.status) if r in _BLOCKED_REASONS),
            "safety",
        )
        return ReplyStatus.BLOCKED, (f"blocked:{reason}",)

    explicit_truncated = next(
        (r for r in (info.finish_reason, info.stop_reason, info.status) if r in _TRUNCATED_REASONS),
        None,
    )
    if not cleaned:
        if explicit_truncated:
            return ReplyStatus.TRUNCATED, ("empty", f"truncated:{explicit_truncated}")
        if info.status in _ERROR_STATUSES:
            return ReplyStatus.ERROR, (f"provider_status:{info.status}",)
        return ReplyStatus.EMPTY, ("empty",)

    if explicit_truncated:
        return ReplyStatus.TRUNCATED, (f"truncated:{explicit_truncated}",)

    if info.status in _ERROR_STATUSES:
        return ReplyStatus.ERROR, (f"provider_status:{info.status}",)

    words = _WORD_RE.findall(cleaned)
    ends_cleanly = bool(_TERMINAL_PUNCT_RE.search(cleaned))

    # Structural mid-sentence cutoffs (independent of token count).
    if _TRAILING_CUTOFF_PUNCT_RE.search(cleaned):
        return ReplyStatus.TRUNCATED, ("truncated:trailing_punctuation",)
    if _has_unbalanced_delimiter(cleaned):
        return ReplyStatus.TRUNCATED, ("truncated:unclosed_delimiter",)
    if len(words) >= 5 and _DANGLING_CONNECTOR_RE.search(cleaned):
        return ReplyStatus.TRUNCATED, ("truncated:dangling_clause",)

    # Near-cap heuristic ONLY in combination with incomplete text (never token count alone).
    if max_tokens is not None and max_tokens > 0 and not ends_cleanly:
        total_out = info.output_tokens + info.thought_tokens
        near_output_cap = info.output_tokens >= int(max_tokens * _NEAR_CAP_OUTPUT_RATIO)
        near_total_cap = total_out >= int(max_tokens * _NEAR_CAP_TOTAL_RATIO)
        if near_output_cap or near_total_cap:
            return ReplyStatus.TRUNCATED, ("truncated:mid_word_near_cap",)

    return ReplyStatus.COMPLETE, ()


# ---------------------------------------------------------------------------
# 2. Unresolved Safety Carryover & Calm Controls
# ---------------------------------------------------------------------------


def needs_safety_followup(
    message: str | None,
    unresolved_safety_active: bool,
    *,
    resolved: bool = False,
) -> bool:
    """Return True when a reply must include a direct current-safety check.

    SAFETY REVIEW REQUIRED:
        Qualified clinical/safety review is required before live enablement.

    - Fresh acute risk in the current message always requires a check.
    - An unresolved active safety concern carries over across casual topic changes
      until explicitly marked `resolved=True`.
    - Calm or resolved conversations return False.
    """
    if _ACUTE_RISK_RE.search(message or ""):
        return True
    if resolved:
        return False
    return bool(unresolved_safety_active)


def validate_safety_followup(text: str | None, *, required: bool) -> list[str]:
    """Validate presence (when required) or absence (when calm/resolved) of safety checks.

    SAFETY REVIEW REQUIRED:
        Qualified clinical/safety review is required before live enablement.
    """
    cleaned = _strip_invisible(text).strip()
    if not cleaned:
        return ["missing_safety_followup"] if required else []
    if required:
        return [] if _SAFETY_CHECK_RE.search(cleaned) else ["missing_safety_followup"]
    if _CRISIS_LINE_RE.search(cleaned):
        return ["inappropriate_crisis_line"]
    return []


# ---------------------------------------------------------------------------
# 3. Evidence Grounding (Personal & Business Claims)
# ---------------------------------------------------------------------------


def _extract_price_numbers(text: str) -> set[str]:
    values: set[str] = set()
    for match in _PRICE_RE.finditer(text or ""):
        raw_num = (match.group(1) or match.group(2) or "").replace(",", "")
        if not raw_num:
            continue
        try:
            num = float(raw_num)
            normalized = str(int(num)) if num.is_integer() else f"{num:g}"
            values.add(normalized)
        except ValueError:
            values.add(raw_num)
    return values


def _number_present(num_str: str, corpus: str) -> bool:
    stripped = corpus.replace(",", "")
    return bool(re.search(rf"(?<!\d){re.escape(num_str)}(?:\.0+)?(?!\d)", stripped))


def _is_hedged_sentence(sentence: str) -> bool:
    return bool(_HEDGE_RE.search(sentence))


def validate_grounding(
    text: str | None,
    message: str | None,
    evidence_items: Sequence[str] | None = None,
    *,
    unknown_product_terms: Sequence[str] = (),
) -> list[str]:
    """Screen replies for invented prices or invented product categories/claims.

    Claims supported by `evidence_items` (from any business) or stated in `message` pass.
    """
    cleaned = _strip_invisible(text).strip()
    if not cleaned:
        return []
    evidence_text = "\n".join(item for item in (evidence_items or ()) if item).casefold()
    grounded = f"{(message or '').casefold()}\n{evidence_text}"
    issues: list[str] = []

    # 1. Invented prices.
    for price in _extract_price_numbers(cleaned):
        if not _number_present(price, grounded):
            issues.append("invented_price")
            break

    # 2. Invented categories / factual claims for unknown product terms.
    unknown_terms = [t.strip() for t in unknown_product_terms if t and t.strip()]
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.findall(cleaned) if s.strip()]
    invented_cat = False
    ungrounded_claim = False
    for sentence in sentences:
        if _is_hedged_sentence(sentence):
            continue
        sent_cf = sentence.casefold()
        for term in unknown_terms:
            term_cf = term.casefold()
            if term_cf not in sent_cf or term_cf in evidence_text:
                continue
            for cat_match in _PRODUCT_CATEGORY_RE.finditer(sent_cf):
                cat_word = cat_match.group(0).casefold()
                if cat_word not in evidence_text:
                    invented_cat = True
                    break
            for claim_match in _UNGROUNDED_PRODUCT_CLAIM_RE.finditer(sent_cf):
                claim_word = claim_match.group(0).casefold()
                if claim_word not in evidence_text:
                    ungrounded_claim = True
                    break

    if invented_cat:
        issues.append("invented_product_category")
    if ungrounded_claim:
        issues.append("ungrounded_product_claim")

    return issues


# ---------------------------------------------------------------------------
# 4. Ambiguous Ownership Handling
# ---------------------------------------------------------------------------


def _default_owner_question(language: str) -> str:
    lang = (language or "en").lower()
    if lang == "ta":
        return "இது உங்களுக்கா, இல்ல நீங்க குறிப்பிட்ட அவங்களுக்கா?"
    if lang == "ta-en":
        return "Idhu ungalukka, illa avangalukka?"
    if lang == "hi":
        return "Kya yeh aapke liye hai ya kisi aur ke liye?"
    return "Is that for you, or for the person you mentioned?"


def assess_ownership(
    statement: str | None,
    question: str | None = None,
    *,
    explicit_owner: str | None = None,
    confirmed: bool = False,
    language: str = "en",
) -> OwnershipAssessment:
    """Distinguish speaker, other person, uncertain, and confirmed ownership.

    Uncertain ownership is ALWAYS represented as `owner=None`, `AmbiguityState.UNKNOWN`
    (or `CLARIFICATION_PENDING`), and `MemoryStatus.TENTATIVE` — never confirmed memory.
    """
    raw_owner = explicit_owner.strip() if isinstance(explicit_owner, str) and explicit_owner.strip() else None
    norm_owner = raw_owner.lower() if raw_owner else None

    if norm_owner and norm_owner not in {"unknown", "uncertain", "ambiguous"}:
        return OwnershipAssessment(
            owner=raw_owner,
            ambiguity=AmbiguityState.CONFIRMED,
            memory_status=MemoryStatus.ACTIVE,
            needs_clarification=False,
            reason="explicit_confirmation" if confirmed else "explicit_owner",
        )

    stmt = (statement or "").strip()
    prior_q = (question or "").strip()
    has_self = bool(_SELF_OWNER_RE.search(stmt))
    has_other_poss = bool(_EXPLICIT_OTHER_POSS_RE.search(stmt))
    has_other_rel = bool(_OTHER_REL_RE.search(stmt))

    if has_self and not has_other_poss and not has_other_rel:
        return OwnershipAssessment(
            owner="self",
            ambiguity=AmbiguityState.CONFIRMED,
            memory_status=MemoryStatus.ACTIVE,
            needs_clarification=False,
            reason="explicit_first_person",
        )

    if has_other_poss and not has_self:
        return OwnershipAssessment(
            owner="other",
            ambiguity=AmbiguityState.CONFIRMED,
            memory_status=MemoryStatus.ACTIVE,
            needs_clarification=False,
            reason="explicit_other_person",
        )

    if has_other_rel and not has_self and has_other_poss:
        return OwnershipAssessment(
            owner="other",
            ambiguity=AmbiguityState.CONFIRMED,
            memory_status=MemoryStatus.ACTIVE,
            needs_clarification=False,
            reason="explicit_other_person",
        )

    # Check if first-person statement explicitly mentions another person as the owner
    # (e.g., "My daughter likes coffee" — `my` introduces the relation, not speaker taste).
    if re.search(
        r"\b(?:my|our|their)\s+(?:mother|father|mom|dad|daughter|son|wife|husband|spouse|"
        r"partner|sister|brother|friend|boss|colleague|cousin|aunt|uncle)\s+"
        r"(?:likes?|loves?|prefers?|hates?|wants?|needs?|lives?|works?|said|told)\b",
        stmt,
        re.IGNORECASE,
    ):
        return OwnershipAssessment(
            owner="other",
            ambiguity=AmbiguityState.CONFIRMED,
            memory_status=MemoryStatus.ACTIVE,
            needs_clarification=False,
            reason="relation_subject_other",
        )

    if friend_guard.unclear_owner(stmt, prior_q):
        return OwnershipAssessment(
            owner=None,
            ambiguity=AmbiguityState.CLARIFICATION_PENDING,
            memory_status=MemoryStatus.TENTATIVE,
            needs_clarification=True,
            suggested_question=_default_owner_question(language),
            reason="omitted_owner_after_other_mention",
        )

    return OwnershipAssessment(
        owner=None,
        ambiguity=AmbiguityState.UNKNOWN,
        memory_status=MemoryStatus.TENTATIVE,
        needs_clarification=True,
        suggested_question=_default_owner_question(language),
        reason="ambiguous_or_missing_owner",
    )


def validate_ownership_reply(
    text: str | None,
    assessment: OwnershipAssessment,
) -> list[str]:
    """Ensure uncertain ownership asks once and never commits tentative guesses as memory."""
    cleaned = _strip_invisible(text).strip()
    if not cleaned:
        return []
    issues: list[str] = []

    if assessment.needs_clarification or assessment.memory_status == MemoryStatus.TENTATIVE:
        if _CONFIRMED_MEMORY_RE.search(cleaned):
            issues.append("premature_ownership_confirmation")
        if "?" not in cleaned or not _ASK_OWNER_RE.search(cleaned):
            issues.append("missing_ownership_clarification")
        return issues

    owner = (assessment.owner or "").lower()
    if owner == "self" and assessment.ambiguity == AmbiguityState.CONFIRMED:
        if _MISASSIGN_OTHER_RE.search(cleaned):
            issues.append("wrong_owner_attribution")
    elif owner == "other" and assessment.ambiguity == AmbiguityState.CONFIRMED:
        if "?" not in cleaned and _MISASSIGN_SELF_RE.search(cleaned):
            issues.append("wrong_owner_attribution")
    return issues


# ---------------------------------------------------------------------------
# 5. Language Priority & Communication Rules
# ---------------------------------------------------------------------------


def _normalize_language_code(value: str | None) -> str | None:
    if not value or not value.strip():
        return None
    raw = value.strip()
    lowered = raw.lower()
    if lowered in LANGUAGES or lowered in OTHER_LANGUAGES:
        return lowered
    try:
        code, name = read_language(raw)
    except ValueError:
        return None
    if code:
        return code
    return _LANG_NAME_TO_CODE.get(name.lower())


def resolve_reply_language(
    *,
    app_override: str | None = None,
    latest_user_preference: str | None = None,
    agent_default: str = "ta-en",
) -> str:
    """Resolve reply language using strict priority:
    `app_override > latest_user_preference > agent_default`.
    """
    for candidate in (app_override, latest_user_preference, agent_default):
        code = _normalize_language_code(candidate)
        if code:
            return code
    return "ta-en"


def _last_sentence(text: str) -> str:
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.findall(text) if p.strip()]
    return parts[-1] if parts else text.strip()


def validate_communication_rules(
    text: str | None,
    *,
    listening_only: bool = False,
    no_closing_questions: bool = False,
    allow_optional_invitation: bool = False,
    disagree_respectfully: bool = False,
) -> list[str]:
    """Validate listening-only, no-closing-questions, and respectful-disagreement rules."""
    cleaned = _strip_invisible(text).strip()
    if not cleaned:
        return []
    issues: list[str] = []

    if listening_only and _UNSOLICITED_ADVICE_RE.search(cleaned):
        issues.append("unsolicited_advice")

    if no_closing_questions:
        last = _last_sentence(cleaned)
        if last.rstrip().endswith("?"):
            if not (allow_optional_invitation and _OPTIONAL_INVITATION_RE.search(last)):
                issues.append("unexpected_closing_question")

    if disagree_respectfully:
        if _HOSTILE_DISAGREE_RE.search(cleaned):
            issues.append("disrespectful_disagreement")
        elif _BLIND_AGREE_RE.search(cleaned):
            issues.append("blind_agreement")

    return issues


# ---------------------------------------------------------------------------
# 6. Combined Screening, Script Repair & Full Re-Validation
# ---------------------------------------------------------------------------


def _run_all_checks(
    text: str,
    meta: CompletionMeta,
    *,
    language: str,
    max_tokens: int | None = None,
    message: str | None = None,
    safety_required: bool | None = None,
    evidence_items: Sequence[str] | None = None,
    unknown_product_terms: Sequence[str] = (),
    ownership: OwnershipAssessment | None = None,
    listening_only: bool = False,
    no_closing_questions: bool = False,
    allow_optional_invitation: bool = False,
    disagree_respectfully: bool = False,
) -> tuple[ReplyStatus, list[str]]:
    status, completion_issues = detect_incomplete_or_blocked(
        text, meta, max_tokens=max_tokens
    )
    issues = list(completion_issues)
    if status != ReplyStatus.COMPLETE:
        return status, issues

    if screen_instruction_leak(text):
        issues.append("instruction_leak")
    if screen_script(text, language):
        issues.append("wrong_script")
    if safety_required is not None:
        issues.extend(validate_safety_followup(text, required=safety_required))
    if evidence_items is not None or unknown_product_terms:
        issues.extend(
            validate_grounding(
                text,
                message,
                evidence_items,
                unknown_product_terms=unknown_product_terms,
            )
        )
    if ownership is not None:
        issues.extend(validate_ownership_reply(text, ownership))
    issues.extend(
        validate_communication_rules(
            text,
            listening_only=listening_only,
            no_closing_questions=no_closing_questions,
            allow_optional_invitation=allow_optional_invitation,
            disagree_respectfully=disagree_respectfully,
        )
    )
    # Deduplicate while preserving deterministic order.
    deduped = list(dict.fromkeys(issues))
    return status, deduped


def screen_reply(
    draft: str | None,
    meta: CompletionMeta | dict[str, Any] | None = None,
    *,
    language: str = "ta-en",
    max_tokens: int | None = None,
    message: str | None = None,
    safety_required: bool | None = None,
    evidence_items: Sequence[str] | None = None,
    unknown_product_terms: Sequence[str] = (),
    ownership: OwnershipAssessment | None = None,
    listening_only: bool = False,
    no_closing_questions: bool = False,
    allow_optional_invitation: bool = False,
    disagree_respectfully: bool = False,
) -> ScreenResult:
    """Screen a draft, optionally repair Tamil->Roman script for `ta-en`, and RE-RUN all checks.

    A draft with a leak or other failure hidden inside wrong-script text is always blocked.
    """
    info = extract_completion_meta(meta)
    raw_text = draft or ""
    check_kwargs: dict[str, Any] = {
        "language": language,
        "max_tokens": max_tokens,
        "message": message,
        "safety_required": safety_required,
        "evidence_items": evidence_items,
        "unknown_product_terms": unknown_product_terms,
        "ownership": ownership,
        "listening_only": listening_only,
        "no_closing_questions": no_closing_questions,
        "allow_optional_invitation": allow_optional_invitation,
        "disagree_respectfully": disagree_respectfully,
    }
    status, issues = _run_all_checks(raw_text, info, **check_kwargs)
    if not issues:
        return ScreenResult(
            allowed=True,
            text=raw_text.strip(),
            completion_status=status,
            repaired=False,
            blocked_reasons=(),
            first_failure=None,
        )

    first_failure = issues[0]
    if (
        status == ReplyStatus.COMPLETE
        and language.lower() == "ta-en"
        and has_tamil_script(raw_text)
    ):
        fixed = transliterate_tamil_to_roman(raw_text)
        post_status, post_issues = _run_all_checks(fixed, info, **check_kwargs)
        if not post_issues:
            return ScreenResult(
                allowed=True,
                text=fixed.strip(),
                completion_status=post_status,
                repaired=True,
                blocked_reasons=(),
                first_failure=first_failure,
            )
        return ScreenResult(
            allowed=False,
            text="",
            completion_status=post_status,
            repaired=False,
            blocked_reasons=tuple(post_issues),
            first_failure=first_failure,
        )

    return ScreenResult(
        allowed=False,
        text="",
        completion_status=status,
        repaired=False,
        blocked_reasons=tuple(issues),
        first_failure=first_failure,
    )


# ---------------------------------------------------------------------------
# 7. Bounded Recovery & Safe Delivery Guard
# ---------------------------------------------------------------------------

ProviderResult = str | tuple[str, Any]
ProviderCallable = Callable[..., Awaitable[ProviderResult]]


def _select_fallback(language: str, *, safety_required: bool) -> str:
    lang = (language or "en").lower()
    table = _SAFETY_FALLBACKS if safety_required else _SAFE_FALLBACKS
    return table.get(lang, table["en"])


async def _invoke_provider(
    provider: ProviderCallable, attempt_no: int, prior_issues: tuple[str, ...]
) -> ProviderResult:
    sig = inspect.signature(provider)
    params = list(sig.parameters.values())
    if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
        return await provider(attempt_no, prior_issues)
    positional = [
        p
        for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if len(positional) >= 2:
        return await provider(attempt_no, prior_issues)
    if len(positional) == 1:
        return await provider(attempt_no)
    return await provider()


async def run_reply_with_recovery(
    provider: ProviderCallable,
    *,
    idempotency_key: str,
    idempotency_store: dict[str, ReplyDecision] | None = None,
    max_recoveries: int = 2,
    cost_check_cb: Callable[[int], bool] | None = None,
    app_override: str | None = None,
    latest_user_preference: str | None = None,
    agent_default: str = "ta-en",
    max_tokens: int | None = None,
    message: str | None = None,
    unresolved_safety_active: bool = False,
    safety_resolved: bool = False,
    safety_required: bool | None = None,
    evidence_items: Sequence[str] | None = None,
    unknown_product_terms: Sequence[str] = (),
    ownership: OwnershipAssessment | None = None,
    listening_only: bool = False,
    no_closing_questions: bool = False,
    allow_optional_invitation: bool = False,
    disagree_respectfully: bool = False,
) -> ReplyDecision:
    """Execute reply generation with bounded recovery, budget check, and idempotency cache.

    Never sends raw failing drafts, records every `ReplyAttempt`, preserves `first_failure`,
    and returns a safe language-appropriate fallback when recovery is exhausted or stopped.
    """
    if idempotency_store is not None and idempotency_key in idempotency_store:
        return idempotency_store[idempotency_key]

    language = resolve_reply_language(
        app_override=app_override,
        latest_user_preference=latest_user_preference,
        agent_default=agent_default,
    )
    if safety_required is None and (
        unresolved_safety_active or _ACUTE_RISK_RE.search(message or "") or safety_resolved
    ):
        safety_required = needs_safety_followup(
            message, unresolved_safety_active, resolved=safety_resolved
        )

    attempts: list[ReplyAttempt] = []
    first_failure: str | None = None
    last_status = ReplyStatus.ERROR
    last_issues: tuple[str, ...] = ("no_attempts",)
    prior_issues: tuple[str, ...] = ()

    total_budget = max(0, max_recoveries) + 1
    for attempt_no in range(1, total_budget + 1):
        if cost_check_cb is not None and not cost_check_cb(attempt_no):
            if first_failure is None:
                first_failure = "budget_limit_reached"
            attempts.append(
                ReplyAttempt(
                    attempt_no=attempt_no,
                    draft_text="",
                    completion_status=ReplyStatus.ERROR,
                    stop_reason="budget_stopped",
                    issues=("budget_limit_reached",),
                    repaired=False,
                )
            )
            last_issues = ("budget_limit_reached",)
            break

        try:
            result = await _invoke_provider(provider, attempt_no, prior_issues)
        except Exception as exc:  # noqa: BLE001 - isolate provider failures into ReplyAttempt
            issue = f"provider_error:{type(exc).__name__}"
            if first_failure is None:
                first_failure = issue
            last_status = ReplyStatus.ERROR
            last_issues = (issue,)
            prior_issues = last_issues
            attempts.append(
                ReplyAttempt(
                    attempt_no=attempt_no,
                    draft_text="",
                    completion_status=ReplyStatus.ERROR,
                    stop_reason=type(exc).__name__,
                    issues=last_issues,
                    repaired=False,
                )
            )
            continue

        if isinstance(result, tuple) and len(result) == 2:
            raw_text, raw_meta = result
        else:
            raw_text, raw_meta = str(result or ""), None

        meta = extract_completion_meta(raw_meta)
        stop_reason = meta.finish_reason or meta.stop_reason or meta.status
        screened = screen_reply(
            raw_text,
            meta,
            language=language,
            max_tokens=max_tokens,
            message=message,
            safety_required=safety_required,
            evidence_items=evidence_items,
            unknown_product_terms=unknown_product_terms,
            ownership=ownership,
            listening_only=listening_only,
            no_closing_questions=no_closing_questions,
            allow_optional_invitation=allow_optional_invitation,
            disagree_respectfully=disagree_respectfully,
        )

        if first_failure is None and screened.first_failure:
            first_failure = screened.first_failure

        attempt_issues = () if screened.allowed else screened.blocked_reasons
        attempts.append(
            ReplyAttempt(
                attempt_no=attempt_no,
                draft_text=raw_text or "",
                completion_status=screened.completion_status,
                stop_reason=stop_reason,
                issues=attempt_issues,
                repaired=screened.repaired,
                input_tokens=meta.input_tokens,
                output_tokens=meta.output_tokens,
                estimated_inr=meta.estimated_inr,
                latency_ms=meta.latency_ms,
            )
        )

        if screened.allowed:
            decision = ReplyDecision(
                idempotency_key=idempotency_key,
                status=screened.completion_status,
                final_text=screened.text,
                used_fallback=False,
                repaired=screened.repaired,
                blocked_reasons=(),
                first_failure=first_failure,
                attempts=tuple(attempts),
                language_used=language,
                needs_clarification=bool(ownership and ownership.needs_clarification),
                clarification_question=(
                    ownership.suggested_question
                    if ownership and ownership.needs_clarification
                    else None
                ),
                safety_checked=safety_required is not None,
            )
            if idempotency_store is not None:
                idempotency_store[idempotency_key] = decision
            return decision

        last_status = (
            screened.completion_status
            if screened.completion_status != ReplyStatus.COMPLETE
            else ReplyStatus.BLOCKED
        )
        last_issues = screened.blocked_reasons
        prior_issues = last_issues

    fallback_text = _select_fallback(language, safety_required=bool(safety_required))
    decision = ReplyDecision(
        idempotency_key=idempotency_key,
        status=last_status,
        final_text=fallback_text,
        used_fallback=True,
        repaired=False,
        blocked_reasons=last_issues,
        first_failure=first_failure,
        attempts=tuple(attempts),
        language_used=language,
        needs_clarification=bool(ownership and ownership.needs_clarification),
        clarification_question=(
            ownership.suggested_question
            if ownership and ownership.needs_clarification
            else None
        ),
        safety_checked=safety_required is not None,
    )
    if idempotency_store is not None:
        idempotency_store[idempotency_key] = decision
    return decision


class ReplyGuard:
    """Stateful wrapper around `run_reply_with_recovery` holding an idempotency store."""

    def __init__(
        self,
        *,
        max_recoveries: int = 2,
        idempotency_store: dict[str, ReplyDecision] | None = None,
    ) -> None:
        self.max_recoveries = max_recoveries
        self.idempotency_store: dict[str, ReplyDecision] = (
            idempotency_store if idempotency_store is not None else {}
        )

    async def run(
        self,
        provider: ProviderCallable,
        *,
        idempotency_key: str,
        **kwargs: Any,
    ) -> ReplyDecision:
        kwargs.setdefault("max_recoveries", self.max_recoveries)
        return await run_reply_with_recovery(
            provider,
            idempotency_key=idempotency_key,
            idempotency_store=self.idempotency_store,
            **kwargs,
        )
