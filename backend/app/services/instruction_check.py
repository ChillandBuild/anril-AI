"""No-AI check: does this text read like instructions TO the assistant?

Counts lines that contain an instruction word ("Never say any price", "Always reply
in Tamil", "❌ Don't share the number"). A file is never blocked on this: the result only
sets a flag so the client can be warned that the upload looks like rules, not facts.

Matching is deliberately simple and Tamil-safe:
- English words need a non-word character (or line edge) on both sides. Python's \\w
  covers every English letter, so this is the usual word boundary for them.
- Tamil script, Tanglish stems and the emoji are plain substring matches on the
  lowercased line. Python's \\w / \\b do NOT treat Tamil vowel signs (Mc/Mn) as word
  characters, so a boundary around a Tamil word cuts it in the wrong places.
"""
import re
from dataclasses import dataclass

# English instruction words/phrases (matched on word boundaries).
ENGLISH_WORDS = (
    "never",
    "always",
    "don't",
    "do not",
    "must not",
    "you are",
    "reply in",
    "respond in",
    "should not",
    "avoid",
)
# Tamil script, Tanglish stems and the don't-emoji (matched as substrings).
# The check mark is NOT a marker: clients use it as a bullet in fact lists ("✅ Free delivery"),
# and it made a facts-only text look like a rulebook (measured, see evals/instruction_check).
SUBSTRING_WORDS = (
    "❌",
    "கூடாது",
    "வேண்டாம்",
    "சொல்லாதீர்கள்",
    "எப்போதும்",
    "sollatheenga",
    "kandippa",
    "eppavum",
    "koodathu",
    "koodadhu",
)

# A file looks like instructions when BOTH hold (values chosen in evals/instruction_check).
MIN_LINES = 5
MIN_RATIO = 0.10

_BULLET = re.compile(r"^[\s\-\*•●▪–—>#\d.)(]+")


def _word(w: str) -> str:
    # "don't" must also match the curly apostrophe; spaces match any run of whitespace.
    return re.escape(w).replace("'", "['’]").replace(r"\ ", r"\s+")


_PATTERN = re.compile(
    r"(?<!\w)(?:" + "|".join(_word(w) for w in ENGLISH_WORDS) + r")(?!\w)"
    r"|" + "|".join(re.escape(w) for w in SUBSTRING_WORDS),
    re.IGNORECASE,
)


@dataclass
class InstructionScore:
    lines_flagged: int
    lines_total: int
    looks_like_instructions: bool


def score(text: str) -> InstructionScore:
    lines_total = 0
    lines_flagged = 0
    for raw in (text or "").splitlines():
        line = _BULLET.sub("", raw).strip()
        if not line:
            continue
        lines_total += 1
        if _PATTERN.search(line):
            lines_flagged += 1
    looks = (
        lines_total > 0
        and lines_flagged >= MIN_LINES
        and lines_flagged / lines_total >= MIN_RATIO
    )
    return InstructionScore(lines_flagged, lines_total, looks)
