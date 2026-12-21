"""Rotating office QR (optional, on/off PER OFFICE, off by default; for offices that have a screen).
The office screen opens a private link that shows a QR + a 6-digit code. The code changes every 30 seconds and works for
about 2 minutes, only for that office. Scanning the QR opens WhatsApp with "CODE 482913" typed in; sending it gets a
check-in (or, when they are checked in, a check-out) link marked "office QR scanned". Without it the mark is still made,
only flagged for review: never refused. Field staff never need it."""
import base64
import hashlib
import hmac
import re

import segno

from app.staff_attendance import clock, db, links, location, tokens

STEP = 30        # a new code every 30 seconds
VALID_STEPS = 4  # the code on screen now + the 3 before it = about 2 minutes


def _sign(secret: str, what: str) -> bytes:
    return hmac.digest(secret.encode(), what.encode(), hashlib.sha256)


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def _secret_of(company: dict, branch: dict) -> str:
    if not branch["qr_secret"]:
        branch["qr_secret"] = tokens.new_bytes(32).hex()
        db.set_branch(company["id"], branch["id"], {"qr_secret": branch["qr_secret"]})
    return branch["qr_secret"]


def code_at(secret: str, step: int) -> str:
    return f"{int.from_bytes(_sign(secret, f'code:{step}')[:4], 'big') % 1_000_000:06}"


def check(company: dict, staff: dict, code: str, t: int | None = None) -> bool:
    """Is this code, typed or scanned now, one of the last ~2 minutes' codes of the person's OWN office?"""
    branch = location.office_for(company, staff)
    if not branch or not branch["qr_secret"] or not re.fullmatch(r"[0-9]{6}", code):
        return False
    step = (clock.now() if t is None else t) // STEP
    return any(_same(code_at(branch["qr_secret"], step - k), code) for k in range(VALID_STEPS))


def _screen_key(secret: str) -> str:
    return base64.urlsafe_b64encode(_sign(secret, "screen")).decode()[:32]


def screen_url(company: dict, branch: dict) -> str:
    """The key comes from the office's secret, so "New link" stops the old one."""
    return links.url("screen", f"{branch['id']}-{_screen_key(_secret_of(company, branch))}")


def by_screen(branch_id: int | str, key: str) -> dict | None:
    """→ {"company", "branch"} for a screen link. Its token is "<office id>-<key>": split it at the first "-"."""
    branch = db.branch_any_company(branch_id)
    if not branch or not branch["qr_secret"] or not _same(_screen_key(branch["qr_secret"]), key):
        return None
    return {"company": db.company_by_id(branch["company_id"]), "branch": branch}


def new_screen_link(company: dict, branch: dict) -> str:
    branch["qr_secret"] = None
    return screen_url(company, branch)


def screen_now(company: dict, branch: dict, t: int | None = None) -> dict:
    """What the screen shows right now."""
    t = clock.now() if t is None else t
    step = t // STEP
    code = code_at(_secret_of(company, branch), step)
    phone = re.sub(r"[^0-9]", "", company["wa_number"] or "")
    link = f"https://wa.me/{phone}?text=CODE%20{code}" if len(phone) >= 10 else None
    svg = segno.make(link, error="m", micro=False).svg_inline(scale=10, border=4, light="#fff") if link else None
    return {"code": code, "link": link, "svg": svg, "next_in": (step + 1) * STEP - t, "time": clock.nice(t), "office": branch["name"]}
