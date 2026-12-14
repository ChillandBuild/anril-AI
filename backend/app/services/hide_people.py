"""Free text made safe for a developer, who sees no client data."""
import re

# What a note or an error can hold about a person. Order matters: whole copied rows first.
_PERSONAL = (
    (re.compile(r"Failing row contains.*", re.S), "Failing row contains (hidden)"),
    (re.compile(r"\)=\(.*\)"), ")=(hidden)"),
    (re.compile(r"input_value=.*?, input_type="), "input_value=(hidden), input_type="),  # pydantic repeats the input
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "(email hidden)"),
    # +country numbers, Indian mobiles in any grouping (98 7654 3210), and any long run of digits
    (re.compile(r"\+\d[\d\s-]{7,}\d|(?<!\d)(?:91[\s-]?)?[6-9](?:[\s-]?\d){9}(?!\d)|\d{7,}"), "(number hidden)"),
)


def hide_people(text: str | None, limit: int = 300) -> str | None:
    """Database and provider errors, and typed notes, can repeat a customer's phone number, email or a whole row."""
    if not text:
        return text
    text = text.replace("\x00", "")  # Postgres refuses this character, and the whole report with it
    for pattern, shown in _PERSONAL:
        text = pattern.sub(shown, text)
    return text[:limit]
