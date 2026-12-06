"""Business profile: one text box with eight headings inside.

Each section (about, how_to_buy, who, voice, job, never, hours_contact, handover) has a
heading, label, hint, and a soft per-section word target. The Description is stored in
app_settings as plain text: the whole Profile may be at most HARD_WORD_LIMIT words (a hard
cap), a section over its target is only a warning. parse() splits by headings, render()
reconstructs, missing_headings() says which headings the text lacks, blank_profile() is the
starter text. Anril never rewrites the owner's own text: there is no AI "convert" step.
"""

import re
from dataclasses import dataclass
from typing import Optional

from app.config_dynamic import get_setting

HARD_WORD_LIMIT = 1000


@dataclass(frozen=True)
class Section:
    key: str
    heading: str
    label: str
    hint: str
    word_limit: int


SECTIONS = [
    Section("about", "ABOUT US", "About us",
            "What you are and what you sell, in two or three lines.", 112),
    Section("how_to_buy", "HOW CUSTOMERS BUY", "How customers buy",
            "The steps to buy or book, where, and a one-line price summary. Prices live on the Services page.", 84),
    Section("who", "WHO WE TALK TO", "Who we talk to",
            "Who messages you and why.", 84),
    Section("voice", "HOW TO SOUND", "How to sound",
            "Tone, greeting and closing lines, words and spellings to use. Not which language: that is a setting.", 168),
    Section("job", "YOUR JOB IN EVERY CONVERSATION", "Your job in every conversation",
            "Rules specific to your business. General good behaviour is already built in.", 168),
    Section("never", "WHAT YOU MUST NEVER DO", "Never do",
            "Things specific to your business the assistant must never say or do.", 112),
    Section("hours_contact", "BUSINESS HOURS AND CONTACT", "Business hours and contact",
            "How customers can reach you. Your opening hours and phone number come from Settings (Open hours, Business details); don't repeat them here.", 84),
    Section("handover", "WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM", "What Anril says when it brings in your team",
            "The line Anril says when a person from your team takes over, in your own words.", 70),
]

HANDOVER_KEY = "handover"

HEADING_ALIASES = {
    # Descriptions saved before the Aira -> Anril rename carry the old heading.
    "WHAT AIRA SAYS WHEN IT BRINGS IN YOUR TEAM": "handover",
    "WHAT WE OFFER": "about",
    "GREETINGS AND CLOSINGS": "voice",
    "LANGUAGE": "voice",
}

_SECTION_BY_KEY = {s.key: s for s in SECTIONS}
_SECTION_BY_HEADING = {s.heading: s.key for s in SECTIONS}


def _normalize_heading(text: str) -> str:
    """Normalize heading for comparison (strip, uppercase, strip trailing colon)."""
    return text.strip().rstrip(":").upper()


_HEADING_RE = re.compile(r"^[A-Z][A-Z0-9 &/'()-]{2,}:?$")


def _looks_like_heading(line: str) -> bool:
    """An all-caps line with no bullet, e.g. "HAND OVER TO A PERSON WHEN"."""
    stripped = line.strip()
    return bool(stripped) and bool(_HEADING_RE.match(stripped))


looks_like_heading = _looks_like_heading


def section_key_for_heading(line: str) -> Optional[str]:
    """The section key when the line is a known heading (or alias), else None."""
    normalized = _normalize_heading(line)
    return _SECTION_BY_HEADING.get(normalized) or HEADING_ALIASES.get(normalized)


def heading_keys(text: str) -> set[str]:
    """Keys of every section whose heading appears in the text, even when the section
    under it is empty (parse() drops empty sections, so it cannot tell "no heading" from
    "heading with nothing under it")."""
    keys = {section_key_for_heading(line) for line in (text or "").split("\n")}
    return {key for key in keys if key}


@dataclass(frozen=True)
class ParsedProfile:
    sections: dict[str, str]  # key -> text
    other: str = ""


def parse(text: str) -> ParsedProfile:
    """Split text by section headings into ParsedProfile.
    
    A heading is a line that, stripped and uppercased, matches a known heading or alias.
    Text before any heading, or under an unknown heading, goes to 'other'.
    Multiple blocks for one key are joined with newline.
    """
    if not text:
        return ParsedProfile(sections={}, other="")
    
    sections: dict[str, str] = {}
    other_parts: list[str] = []
    current_key: Optional[str] = None
    lines = text.split("\n")
    has_handover_heading = False
    
    for line in lines:
        found_key = section_key_for_heading(line)
        
        if found_key:
            current_key = found_key
            has_handover_heading = has_handover_heading or found_key == HANDOVER_KEY
        elif _looks_like_heading(line):
            # An unknown heading ends the current section: its block goes to "other"
            # (heading kept) instead of being glued onto the section above it.
            current_key = None
            other_parts.append(line)
        else:
            # Not a heading; append to current section or other
            if current_key:
                sections[current_key] = (sections.get(current_key, "") + "\n" + line).lstrip("\n")
            else:
                other_parts.append(line)
    
    # Clean up: strip trailing whitespace from each section and join other
    clean_sections = {k: v.strip() for k, v in sections.items() if v.strip()}
    if has_handover_heading:
        # An empty handover heading is the owner's choice ("use Anril's default wording"),
        # not a missing section, so it must survive a parse/render round trip.
        clean_sections.setdefault(HANDOVER_KEY, "")
    clean_other = "\n".join(other_parts).strip()
    
    return ParsedProfile(sections=clean_sections, other=clean_other)


def render(sections: dict[str, str], other: str = "") -> str:
    """Reconstruct text from sections dict and optional other.
    
    Renders sections in SECTIONS order, each section on one line with heading,
    followed by blank line. Then other text last (if any). Empty sections are dropped,
    except handover: a handover key set to "" keeps its heading with an empty body, so
    get_handover_line returns "" and the legacy handover_line setting does not come back.
    """
    parts: list[str] = []
    
    for section in SECTIONS:
        text = sections.get(section.key, "").strip()
        if text:
            parts.append(f"{section.heading}\n{text}")
        elif section.key == HANDOVER_KEY and HANDOVER_KEY in sections:
            parts.append(section.heading)
    
    if other.strip():
        parts.append(other.strip())
    
    return "\n\n".join(parts)


def word_count(text: str) -> int:
    """Count words by splitting on whitespace."""
    return len(text.split())


def is_structured(text: str) -> bool:
    """Return True if text has at least one section and no 'other' content."""
    parsed = parse(text)
    return any(parsed.sections.values()) and not parsed.other.strip()


def validate(sections: dict[str, str], other: str = "") -> list[str]:
    """Validate sections and other.
    
    Returns list of error strings:
    - unknown keys in sections
    - total word count exceeds HARD_WORD_LIMIT
    """
    errors: list[str] = []
    
    # Check for unknown keys
    for key in sections.keys():
        if key not in _SECTION_BY_KEY:
            errors.append(f"Unknown section: {key}")
    
    # Check total word count
    total = sum(word_count(text) for text in sections.values()) + word_count(other)
    if total > HARD_WORD_LIMIT:
        errors.append(f"Total is {total} words; the limit is {HARD_WORD_LIMIT}.")
    
    return errors


def warnings(sections: dict[str, str]) -> list[dict]:
    """Return list of per-section word limit warnings.
    
    Each item: {"key": str, "words": int, "limit": int}
    """
    result: list[dict] = []
    for section in SECTIONS:
        text = sections.get(section.key, "").strip()
        if text:
            words = word_count(text)
            if words > section.word_limit:
                result.append({
                    "key": section.key,
                    "words": words,
                    "limit": section.word_limit,
                })
    return result


def missing_headings(text: str) -> list[str]:
    """Labels of the sections whose heading is absent from the text, in SECTIONS order.

    A heading with nothing under it counts as present (the owner has started the section),
    and an old alias heading counts as the section it maps to."""
    present = heading_keys(text)
    return [s.label for s in SECTIONS if s.key not in present]


def blank_profile() -> str:
    """The starter text: the eight headings, each on its own line with an empty line after."""
    return "".join(f"{s.heading}\n\n" for s in SECTIONS)


def get_handover_line(tenant_id: Optional[str]) -> str:
    """What Anril says when it brings in the team: the 8th Description section.

    The one reader every consumer uses (the reply prompt, the Knowledge readiness
    route, the conflict check). The old handover_line setting is consulted only while
    the Description has no 8th heading at all. A heading with nothing under it is the
    owner's choice: empty here, so Anril uses its default wording, and the legacy line
    never comes back. (scripts/migrate_handover_to_description.py copies each legacy
    line into the section and blanks the old setting.)"""
    description = get_setting("business_description", tenant_id=tenant_id) or ""
    if HANDOVER_KEY in heading_keys(description):
        return parse(description).sections.get(HANDOVER_KEY, "").strip()
    return (get_setting("handover_line", tenant_id=tenant_id) or "").strip()
