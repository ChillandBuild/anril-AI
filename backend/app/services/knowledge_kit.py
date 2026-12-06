"""Anril Business Kit helpers -- spec: docs/superpowers/specs/2026-09-24-aira-business-kit-design.md

The Kit is the one document shape every client is steered toward (8 headings). Clients
get it from a Word template or by pasting our prompt into their own AI, so an upload can
carry two kinds of text that must never reach replies:

- the template's invented example business, below a "delete before uploading" marker
  (strip_example) -- a client who uploads the whole file would otherwise publish fake
  prices as their own;
- placeholders: "[OWNER TO CHECK]" (what the AI prompt writes instead of guessing) and
  unfilled "[WRITE ...]" template hints (scrub_placeholders) -- otherwise a lead could be
  told "price: [OWNER TO CHECK]".

readiness() is the no-AI check behind the readiness line on the Documents tab.

No I/O here: everything is deterministic and unit-tested directly."""
import re

_EXAMPLE_MARKER_RE = re.compile(r"^.*\bexample\b.*\bdelete\b.*$", re.IGNORECASE | re.MULTILINE)
_PLACEHOLDER_RE = re.compile(r"\[(OWNER TO CHECK|WRITE\b[^\]]*)\]", re.IGNORECASE)
_HINT_RE = re.compile(r"\[WRITE\b[^\]]*\]", re.IGNORECASE)
_BARE_LABEL_RE = re.compile(r"^\s*(?:[-*\u2022]|[QA]\s*[:.)])?\s*$", re.IGNORECASE)
_QUESTION_RE = re.compile(r"^\s*Q\s*[:.)]\s*", re.IGNORECASE)
_ANSWER_RE = re.compile(r"^\s*A\s*[:.)]\s*$", re.IGNORECASE)

_PRICE_RE = re.compile(
    r"₹\s?\d|\bRs\.?\s?\d|\bINR\s?\d|\$\s?\d|\d\s?/-|\d\s?%|\d\s?(?:rupees|lakhs?|crores?)\b",
    re.IGNORECASE,
)
_QUESTIONS_RE = re.compile(
    r"^\s*Q\s*[:.)]|\b(?:refund|cancel\w*|return|warranty|guarantee|delivery|shipping|payment|instal\w*|emi)\b",
    re.IGNORECASE | re.MULTILINE,
)

# (key, label, level) in display order: must-haves first.
_ITEMS = [
    ("about", "About your business", "must"),
    ("how_to_buy", "How a customer buys", "must"),
    ("prices", "Products and prices", "must"),
    ("handover", "When to hand over to a person", "must"),
    ("who", "Who your customers are", "nice"),
    ("never", "What Anril must never say", "nice"),
    ("questions", "Customer questions and policies", "nice"),
    ("voice", "How Anril should sound", "optional"),
]
_DESCRIPTION_KEYS = {"about", "how_to_buy", "who", "never", "voice"}


def strip_example(text: str) -> str:
    """Cut the template's example business: everything from the marker line on."""
    match = _EXAMPLE_MARKER_RE.search(text or "")
    return (text or "")[: match.start()].rstrip() if match else (text or "")


def _gap_text(line: str) -> str:
    rest = _PLACEHOLDER_RE.sub("", line).strip()
    if not _BARE_LABEL_RE.match(rest):
        return rest
    hint = re.sub(r"^WRITE\s+", "", _PLACEHOLDER_RE.search(line).group(1).strip(), flags=re.IGNORECASE)
    return hint[:1].upper() + hint[1:]


def scrub_placeholders(text: str) -> tuple[str, list[str]]:
    """Drop every line holding a placeholder and return (clean text, gaps). An answer
    line left as a placeholder also drops its question, reported as the gap. A [WRITE]
    hint with text beside it is removed on its own and the text kept."""
    kept: list[str] = []
    gaps: list[str] = []
    for line in (text or "").split("\n"):
        if not _PLACEHOLDER_RE.search(line):
            kept.append(line)
            continue
        # A client who typed the answer beside a hint instead of over it keeps the answer.
        answered = _HINT_RE.sub("", line).strip()
        if not _BARE_LABEL_RE.match(answered) and not _PLACEHOLDER_RE.search(answered):
            kept.append(answered)
            continue
        if _ANSWER_RE.match(_PLACEHOLDER_RE.sub("", line)) and kept and _QUESTION_RE.match(kept[-1]):
            gaps.append(_QUESTION_RE.sub("", kept.pop()).strip())
        else:
            gaps.append(_gap_text(line))
    clean = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return clean, gaps


def readiness(*, description: str, handover_line: str, facts: list[str]) -> list[dict]:
    """The 8 Kit headings, each with whether Anril already has it."""
    # Imported here so importing this module does not load business_profile (and its model client).
    from app.services import business_profile

    sections = business_profile.parse(description or "").sections
    facts_text = "\n\n".join(f for f in facts if f)
    found = {key: bool(sections.get(key, "").strip()) for key in _DESCRIPTION_KEYS}
    found["prices"] = bool(_PRICE_RE.search(facts_text))
    found["questions"] = bool(_QUESTIONS_RE.search(facts_text))
    # The 8th Description section is where the handover wording lives now. handover_line
    # is the resolved value from business_profile.get_handover_line (it still honours the
    # legacy setting for a Description with no 8th heading).
    found["handover"] = bool(sections.get(business_profile.HANDOVER_KEY, "").strip() or (handover_line or "").strip())
    return [{"key": key, "label": label, "level": level, "ok": found[key]} for key, label, level in _ITEMS]
