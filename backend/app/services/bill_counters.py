"""Settings > Business details & bills > Bill numbers: read and move the next bill / credit-note number.

The numbers come from invoice_counters (migration 294): one row per business and key, where the key
is the financial year ("2026-27") for bills and "CN/2026-27" for credit notes. next_invoice_number
adds 1 and hands that out, so the next number is always last_number + 1.

The owner may only move a number UP, past the highest one already given. deals has a unique index
on (tenant_id, invoice_number), so a lower number would make the next sale fail on a duplicate, and
the accountant would see one number on two bills. The write is a single conditional update
("... where last_number < wanted"), so a sale landing at the same moment can never be pushed back.

Credit notes keep the "CN/<fy>" counter whatever prefix they print, so changing the prefix never
restarts their numbering at 1."""
import logging
from typing import Literal

from app.services.audit_log import record_audit_event
from app.services.bill_number_format import PREFIX_RE

logger = logging.getLogger(__name__)

Series = Literal["bill", "credit_note"]
SERIES = ("bill", "credit_note")
MAX_NEXT = 999_999
DEFAULT_CREDIT_NOTE_PREFIX = "CN"
_NOUN = {"bill": "bill", "credit_note": "credit note"}


class BillNumberError(ValueError):
    """A next number we can't accept; the message is plain English for the owner."""


def counter_key(series: str, fy: str) -> str:
    return fy if series == "bill" else f"CN/{fy}"


def format_credit_note(prefix: str, fy: str, n: int) -> str:
    """'CN/2026-27/0001'. A missing or broken prefix prints the default CN."""
    prefix = prefix if prefix and PREFIX_RE.match(prefix) else DEFAULT_CREDIT_NOTE_PREFIX
    return f"{prefix}/{fy}/{n:04d}"


def credit_note_prefix(tenant_id: str, db) -> str:
    """The shop's credit-note prefix. Never raises: a refund must not fail over a setting."""
    try:
        from app.services.business_details import get_business_details
        prefix = (get_business_details(tenant_id, db) or {}).get("credit_note_prefix") or ""
        return prefix if PREFIX_RE.match(prefix) else DEFAULT_CREDIT_NOTE_PREFIX
    except Exception as e:
        logger.warning(f"bill_counters: default credit note prefix for {tenant_id}: {e}")
        return DEFAULT_CREDIT_NOTE_PREFIX


def _last(db, tenant_id: str, key: str) -> int | None:
    """The highest number already given under this key, or None when none was ever given."""
    row = (
        db.table("invoice_counters").select("last_number").eq("tenant_id", tenant_id).eq("fy", key)
        .maybe_single().execute()
    )
    data = row.data if row else None
    return int(data["last_number"]) if data and data.get("last_number") is not None else None


def read_next(db, tenant_id: str, series: Series, fy: str) -> int:
    return (_last(db, tenant_id, counter_key(series, fy)) or 0) + 1


def _too_low(series: str, last: int) -> str:
    return f"The next number must be more than {last}. {last} is already on a {_NOUN[series]}."


def _check(series: str, next_number) -> int:
    if series not in SERIES:
        raise BillNumberError("Pick bills or credit notes.")
    if isinstance(next_number, bool) or not isinstance(next_number, int):
        raise BillNumberError("The next number must be a whole number.")
    if next_number < 1:
        raise BillNumberError("The next number must be 1 or more.")
    if next_number > MAX_NEXT:
        raise BillNumberError(f"The next number can be at most {MAX_NEXT}.")
    return next_number


def set_next(
    db, tenant_id: str, series: Series, fy: str, next_number: int, *, actor_user_id, actor_role,
) -> dict:
    """Make next_number the next one handed out. Returns {"from": old next, "to": new next}.
    Raises BillNumberError when it isn't above the highest number already given. Asking for the
    number that is already next changes nothing and writes no Activity log entry."""
    wanted = _check(series, next_number)
    key = counter_key(series, fy)
    target = wanted - 1  # the counter stores the last number given
    for attempt in range(2):
        last = _last(db, tenant_id, key)
        current = (last or 0) + 1
        if wanted == current:
            return {"from": current, "to": wanted}
        if last is not None and wanted <= last:
            raise BillNumberError(_too_low(series, last))
        if last is None:
            try:
                db.table("invoice_counters").insert(
                    {"tenant_id": tenant_id, "fy": key, "last_number": target}
                ).execute()
            except Exception as e:
                # Most likely a sale made the row a moment ago (primary key): look again once.
                logger.info(f"bill_counters: insert for {tenant_id}/{key} lost a race: {e}")
                if attempt == 0:
                    continue
                raise
        else:
            moved = (
                db.table("invoice_counters").update({"last_number": target})
                .eq("tenant_id", tenant_id).eq("fy", key).lt("last_number", target).execute()
            )
            if not (moved.data if moved else None):
                # A sale took a number between the read and the write: look again once.
                if attempt == 0:
                    continue
                raise BillNumberError("Bills were being made just now. Please try again.")
        record_audit_event(
            db, tenant_id=tenant_id, actor_user_id=actor_user_id, actor_role=actor_role,
            action="bill_number.next_changed", target_type="invoice_counter",
            metadata={"series": series, "fy": fy, "from": current, "to": wanted},
        )
        return {"from": current, "to": wanted}
    raise BillNumberError("Bills were being made just now. Please try again.")
