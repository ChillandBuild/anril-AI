"""Line splitting and whitespace-normalised comparison for Description text.

Lines are compared whitespace-normalised so a stray double space never counts as a change.
(The hunk diff and line-edit helpers of the retired Auto-Sort review screen are gone.)"""


def normalize(line: str | None) -> str:
    return " ".join((line or "").split())


def lines_of(text: str | None) -> list[str]:
    r"""\r\n and \r become \n, and one trailing newline is ignored."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text:
        return []
    parts = text.split("\n")
    if parts[-1] == "":
        parts.pop()
    return parts


def normalize_text(text: str | None) -> str:
    """Whole-text comparison key: blank lines and spacing don't count as changes."""
    return "\n".join(n for n in (normalize(line) for line in lines_of(text)) if n)
