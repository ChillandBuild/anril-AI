"""Chat history as the customer saw it, for anything that hands messages to an AI.

A message that didn't deliver (delivery_status "failed") never reached the customer, so the AI must
not treat it as said (Prem, 2026-12-11). Filtered in Python, after the query, so rows with no status
(inbound, older sends) are kept; each reader selects delivery_status for this.
"""


def drop_undelivered(rows: list[dict] | None) -> list[dict]:
    return [r for r in rows or [] if r.get("delivery_status") != "failed"]
