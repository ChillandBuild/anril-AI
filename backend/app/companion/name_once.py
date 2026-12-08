"""The person's name opens at most the first reply of their day (AstroTamil item 5, 30 Nov 2026).

The prompt already says "first reply only" (prompt.who_block), and flash-lite still opened 5 of Manjari's first
8 answers with "மஞ்சுரி, ...". So code takes it out: once the character has answered this person today (their
local day), a name at the start of a line is dropped, with a greeting word before it.

The app sends the name in English letters ("Manjari", "Vivek T") and the model writes it in Tamil ("மஞ்சுரி",
"விவேக் டி"), so names are compared by their consonant outline, not their spelling:
    skeleton("Manjari") == skeleton("மஞ்சுரி") == "MNCR";  skeleton("Vivek T") == skeleton("விவேக் டி") == "VKT"
"""
import re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

# One class per consonant sound, so an English spelling and its Tamil writing land on the same letters.
_TAMIL = {"க": "K", "ங": "N", "ச": "C", "ஞ": "N", "ட": "T", "ண": "N", "த": "T", "ந": "N", "ப": "P", "ம": "M",
          "ய": "Y", "ர": "R", "ல": "L", "வ": "V", "ழ": "L", "ள": "L", "ற": "R", "ன": "N", "ஜ": "C", "ஷ": "C",
          "ஸ": "C"}
_LATIN_PAIRS = (("ch", "C"), ("sh", "C"), ("th", "T"), ("dh", "T"), ("zh", "L"), ("kh", "K"), ("gh", "K"),
                ("ph", "P"), ("bh", "P"))
_LATIN = {"k": "K", "g": "K", "q": "K", "c": "C", "j": "C", "s": "C", "z": "C", "x": "C", "t": "T", "d": "T",
          "n": "N", "m": "M", "p": "P", "b": "P", "f": "P", "y": "Y", "r": "R", "l": "L", "v": "V", "w": "V"}
_GREETING = r"(?:வணக்கம்|vanakkam|vanakam|hi|hello|hey|dear)"
# A line that opens (after any [tag: ...] slots) with up to 2 words, after an optional greeting, and a comma, "!" or
# ".": "மஞ்சுரி, ...". Only spaces count as space here, so a match never runs into the next line.
_OPENING = re.compile(rf"^(?P<tags>(?:\[[^\]\n]*\][ \t]*)*)(?P<greet>{_GREETING}[ \t]*,?[ \t]*)?"
                      rf"(?P<name>[^\s,!.:?\[]+(?:[ \t][^\s,!.:?\[]+)?)[ \t]*[,!.][ \t]*(?P<next>\S?)",
                      re.IGNORECASE | re.MULTILINE)
# Everyday openings whose outline can equal a short name ("சரி" ~ "Sri", "ராசி" ~ "Raj"): never a name.
_NOT_NAMES = {"சரி", "சரிங்க", "sari", "sri", "ராசி", "rasi", "raasi", "குரு", "guru", "சனி", "sani", "சூரியன்",
              "ok", "okay", "சந்திரன்", "ராகு", "rahu", "கேது", "kethu", "ketu", "புதன்", "இப்போ", "ippo"}


def skeleton(text: str) -> str:
    """The consonant outline, doubles collapsed: "Manjari" -> "MNCR"; "மஞ்சுரி" -> "MNCR"."""
    out = []
    low = (text or "").casefold()
    i = 0
    while i < len(low):
        pair = next((cls for p, cls in _LATIN_PAIRS if low.startswith(p, i)), None)
        if pair:
            out.append(pair)
            i += 2
            continue
        cls = _TAMIL.get(low[i]) or _LATIN.get(low[i])
        if cls:
            out.append(cls)
        i += 1
    return "".join(c for k, c in enumerate(out) if k == 0 or c != out[k - 1])


def same_name(written: str, name: str) -> bool:
    """written as the model wrote it, name as the app sent it. The model also shortens or bends a name (replay
    30 Nov: "Manjari" came back as மஞ்சு and மஞ்சுளா), so with 3+ consonants on both sides the same first 3, or one
    outline starting the other, is the same name. Shorter outlines must be equal ("Ravi" ~ "ரவி"), and an
    everyday word is never a name: "சரி" has the outline of "Sri" (review 30 Nov)."""
    if " ".join((written or "").casefold().split()) in _NOT_NAMES:
        return False
    a, b = skeleton(written), skeleton(name)
    if len(a) < 2 or len(b) < 2:
        return False
    if len(a) < 3 or len(b) < 3:
        return a == b
    return a == b or a.startswith(b) or b.startswith(a) or a[:3] == b[:3]


def drop_name(text: str, names) -> str:
    """Each line that opens with one of names (a greeting before it goes too); the next word gets its capital.
    drop_name("மஞ்சுரி, உங்க 4-ம் இடம்...", ["Manjari"]) -> "உங்க 4-ம் இடம்..."; other openings stay:
    drop_name("சரிங்க, கேளுங்க.", ["Manjari"]) -> unchanged."""
    names = [n for n in (names or ()) if n and n.strip()]
    if not names or not text:
        return text

    def cut(m: re.Match) -> str:
        if not any(same_name(m.group("name"), n) for n in names):
            return m.group(0)
        return m.group("tags") + m.group("next").upper()   # "Manjari, unga..." -> "Unga..."
    out = _OPENING.sub(cut, text)
    return out if out.strip() else text


# A line that opens (after any [tag: ...] slots) with a greeting and a comma, "!" or ".", text following it on the
# line: "வணக்கம். தொழில் தொடங்குவது…". The greeting alone ("வணக்கம்!") is a whole reply and stays.
_GREETING_OPENING = re.compile(rf"^(?P<tags>(?:\[[^\]\n]*\][ \t]*)*){_GREETING}(?:ங்க)?[ \t]*[,!.]+[ \t]*(?P<next>\S)",
                               re.IGNORECASE | re.MULTILINE)


def drop_greeting(text: str) -> str:
    """The first line that opens with a greeting, without it (rule 8: greet only in the day's first reply; pre-push
    eval 8 Dec: the model copied its first reply's "வணக்கம்." into 10 of 12 later ones).
    drop_greeting("வணக்கம். தொழில் பத்தி…") -> "தொழில் பத்தி…"; drop_greeting("வணக்கம்!") -> unchanged."""
    if not text:
        return text
    return _GREETING_OPENING.sub(lambda m: m.group("tags") + m.group("next").upper(), text, count=1)


def is_greeting(message: str | None) -> bool:
    """The person greets ("Vanakkam", "Hi ji"): a greeting back is fine even later in the day."""
    return bool(re.match(rf"\s*{_GREETING}\b", message or "", re.IGNORECASE))


def answered_today(history: list[dict], zone: ZoneInfo, today: date) -> bool:
    """The character already replied to this person on their local day: [{"role": "assistant",
    "created_at": "2026-11-30T09:43:16+00:00"}] with India's zone and 30 Nov -> True."""
    for row in history or ():
        if row.get("role") != "assistant" or not row.get("created_at"):
            continue
        try:
            when = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        if when.tzinfo is None:   # Supabase always sends an offset; a bare time is UTC
            when = when.replace(tzinfo=timezone.utc)
        if when.astimezone(zone).date() == today:
            return True
    return False
