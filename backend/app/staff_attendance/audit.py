"""Change log: one line for every change a person (or the system) makes to attendance, leave, staff or settings.
Lines are only ever added, never edited or deleted, so there is always a record of who changed what."""
from app.staff_attendance import clock, db


def _text(value) -> str:
    return "" if value is None else clock.num(value)


def log(cid: int, who: str, what: str, target: str = "", old="", new="") -> None:
    """who: "Priya (HR)", "+919800000020", "System" · what: short label · target: who / what it is about."""
    db.log_change(cid, clock.now(), who or "System", what, target or "", _text(old), _text(new))


def log_all(cid: int, who: str, lines: list[tuple]) -> None:
    """Many lines (what, target, old, new) by one person, as log() would write them one by one, in one query."""
    db.log_changes(cid, clock.now(), who or "System",
                   [(what, target or "", _text(old), _text(new)) for what, target, old, new in lines])
