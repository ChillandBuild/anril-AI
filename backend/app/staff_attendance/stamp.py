"""Prints the date, time and office into the bottom-right corner of a selfie, with OUR time, so the photo itself shows when
and where it was taken even when it is looked at outside Anril."""
import io
import re

from PIL import Image, ImageDraw, ImageFont

MAX_PIXELS = 16_000_000  # a phone's selfie from our page is under 1 million; anything huge is not from it


def printable(text: str | None) -> str:
    """The built-in font has no Tamil letters: those are left out."""
    return re.sub(r"\s+", " ", re.sub(r"[^ -~]", " ", text or "")).strip()


def stamp_jpeg(photo: bytes, lines: list[str]) -> bytes:
    """JPEG in, JPEG out. Raises when the photo cannot be read."""
    with Image.open(io.BytesIO(photo), formats=["JPEG"]) as opened:
        if opened.width * opened.height > MAX_PIXELS:
            raise ValueError("photo too large")
        image = opened.convert("RGB")
    lines = [t for t in map(printable, lines) if t]
    if lines:
        size = max(10, round(image.width / 26))
        font, pad = ImageFont.load_default(size), size // 2
        while max(font.getlength(t) for t in lines) > image.width - 4 * pad and size > 8:
            size -= 1
            font = ImageFont.load_default(size)
        line_height = round(size * 1.3)
        right, bottom = image.width - pad, image.height - pad
        left = right - 2 * pad - round(max(font.getlength(t) for t in lines))
        top = bottom - pad - line_height * len(lines)
        dark = Image.new("RGB", image.size)
        box = Image.new("L", image.size)
        ImageDraw.Draw(box).rectangle((left, top, right, bottom), fill=178)
        image.paste(dark, mask=box)
        draw = ImageDraw.Draw(image)
        for i, text in enumerate(lines):
            draw.text((right - pad, top + pad // 2 + i * line_height), text, font=font, fill="white", anchor="ra")
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()
