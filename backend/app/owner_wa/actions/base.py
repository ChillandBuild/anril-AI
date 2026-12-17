"""What every action is made of, and how the owner's words find the right row."""
import unicodedata
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import cached_property

from fastapi import HTTPException

# The owner whose change is running now: alerts.py does not tell them about what they just did.
acting_user: ContextVar[str | None] = ContextVar("owner_wa_acting_user", default=None)

MAX_CHOICES = 10
NO_ROLE = "Your role in Anril doesn't allow this. Ask the owner if you need it."


@dataclass(frozen=True)
class Owner:
    """Who is asking, from the link row: the owner, or a team member whose role allows Anril in WhatsApp."""
    db: object
    tenant_id: str
    user_id: str

    @cached_property
    def _access(self) -> dict:
        from app.owner_wa.links import access
        return access(self.db, self.tenant_id, self.user_id) or {"role": "", "permissions": [], "caller_id": None}

    def ctx(self) -> dict:
        """The person as the dashboard's own functions expect them: their real role and permissions."""
        return {"tenant_id": self.tenant_id, "user_id": self.user_id, **self._access}

    def can(self, permission: str) -> bool:
        from app.dependencies.tenant import _has_permission
        return _has_permission(self._access, permission)

    def check(self, permission: str) -> None:
        if not self.can(permission):
            raise Refused(NO_ROLE)

    def scoped(self, query):
        """A caller sees only the customers given to them, as in the dashboard (routes/leads.py)."""
        a = self._access
        return query.eq("assigned_to", a["caller_id"]) if a["role"] == "caller" and a.get("caller_id") else query


@dataclass
class Step:
    """One change, ready to run. line is what the owner says yes to; params are resolved ids, never their words."""
    params: dict
    line: str


@dataclass
class Done:
    """undo: [{"name", "params"}] only when nobody was messaged and the old value can be put back."""
    text: str
    undo: list[dict] | None = None


class Ask(Exception):
    """The request isn't clear. choices: (value, title, small text); a tap puts value in args[param]."""

    def __init__(self, text: str, choices: list[tuple[str, str, str]] | None = None, param: str | None = None):
        super().__init__(text)
        self.text, self.choices, self.param = text, (choices or [])[:MAX_CHOICES], param


class Refused(Exception):
    """It can't be done, in words the owner can read."""


@dataclass(frozen=True)
class Action:
    name: str
    about: str                                              # for the AI that picks
    run: Callable[[Owner, dict], Awaitable]                 # a change returns Done; a look returns send.Say
    prepare: Callable[[Owner, dict], Step] | None = None    # None: a look, it changes nothing and needs no yes
    params: dict = field(default_factory=dict)
    required: tuple[str, ...] = ()
    part: str = "chats"                                     # shown only to a business that uses this part
    needs: str = "conversations.view"                       # the dashboard permission it takes (Settings › Roles)

    def tool(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.about,
            "parameters": {"type": "object", "properties": self.params, "required": list(self.required)}}}


def text_param(about: str) -> dict:
    return {"type": "string", "description": about}


def number_param(about: str) -> dict:
    return {"type": "number", "description": about}


# ── reading what the AI passed on ─────────────────────────────────────────────

def whole(args: dict, key: str, what: str, *, low: int = 0, high: int = 1_000_000) -> int:
    try:
        value = float(args.get(key))
    except (TypeError, ValueError):
        raise Ask(f"What number should {what} be?")
    if value != int(value) or not low <= value <= high:
        raise Ask(f"{what.capitalize()} must be a whole number from {low} to {high:,}.")
    return int(value)


def paise(args: dict, key: str, what: str) -> int:
    try:
        value = round(float(args.get(key)) * 100)
    except (TypeError, ValueError, OverflowError):
        raise Ask(f"How many rupees should {what} be?")
    if not 0 < value <= 100_000_000_00:
        raise Ask(f"{what.capitalize()} must be more than ₹0.")
    return value


def rupees(amount_paise: int | None) -> str:
    """₹45,00,000, the way owners here read it: a misread zero on a Yes / No card is a wrong price."""
    whole_rupees, rest = divmod(abs(int(amount_paise or 0)), 100)
    digits = str(whole_rupees)
    head, tail = digits[:-3], digits[-3:]
    while head:
        head, tail = head[:-2], f"{head[-2:]},{tail}"
    return f"{'-' if (amount_paise or 0) < 0 else ''}₹{tail}" + (f".{rest:02d}" if rest else "")


def plain(text: str | None) -> str:
    """Lower case, letters and numbers only. Marks stay: Tamil vowel signs are marks, not letters to Python."""
    return " ".join("".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in (text or "").lower()).split())


def _close(wanted: str, name: str) -> bool:
    """A spelling slip ("biriyani" / "biryani"), word by word, so "red saree" never finds "blue saree"."""
    names = name.split()
    return all(any(SequenceMatcher(None, w, n).ratio() >= 0.8 for n in names) for w in wanted.split())


def find(rows: list[dict], wanted: str | None, *, what: str, param: str,
         name: Callable[[dict], str], detail: Callable[[dict], str] = lambda r: "") -> dict:
    """The one row the owner means. Several or none: Ask, never a guess."""
    wanted = (wanted or "").strip()
    if not wanted:
        raise Ask(f"Which {what}?")
    if wanted.startswith("id:"):                            # a tap on one of our own choices
        row = next((r for r in rows if str(r["id"]) == wanted[3:]), None)
        if row:
            return row
        raise Ask(f"I can't find that {what} any more. Please type its name.")
    key = plain(wanted)
    names = [(r, plain(name(r))) for r in rows]
    for test in (lambda n: n == key,
                 lambda n: bool(key) and all(w in n.split() for w in key.split()),
                 lambda n: bool(key) and key in n,
                 lambda n: bool(key) and bool(n) and _close(key, n)):
        hits = [r for r, n in names if test(n)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            more = "" if len(hits) <= MAX_CHOICES else f" I found {len(hits)}, so type a little more of the name."
            raise Ask(f"Which {what} do you mean by “{wanted[:60]}”?{more}",
                      [(f"id:{r['id']}", name(r) or what, detail(r)) for r in hits], param)
    raise Ask(f"I can't find a {what} called “{wanted[:60]}”. Please check the name.")


def plain_error(e: Exception) -> str | None:
    """The app's own words for an error the owner can act on; None for anything unexpected."""
    from app.services.ai_teach import TeachError
    from app.services.booking_setup import BookingError
    from app.services.courses import CourseError
    from app.services.deals import DealError
    from app.services.orders import OrderError
    from app.services.properties import PropertyError
    if isinstance(e, HTTPException):
        return str(e.detail) if e.status_code < 500 else None
    if isinstance(e, (Refused, TeachError, BookingError, CourseError, DealError, OrderError, PropertyError)):
        return str(e)
    return None
