"""The buttons / banner picture of messages Anril sent (whatsapp_sent_cards, written by
services/meta_cloud._remember_card), attached to chat rows when a chat is read."""
import logging

logger = logging.getLogger(__name__)

_CHUNK = 200  # ids per lookup, keeps the request URL short


def attach_cards(db, tenant_id: str, rows: list[dict]) -> list[dict]:
    """Add "card" to each outbound row whose WhatsApp message carried buttons, a list or a link.
    Rows without one are left as they are. Never raises."""
    ids = [r["meta_message_id"] for r in rows if r.get("direction") == "outbound" and r.get("meta_message_id")]
    if not ids:
        return rows
    cards: dict[str, dict] = {}
    try:
        for i in range(0, len(ids), _CHUNK):
            found = (db.table("whatsapp_sent_cards").select("meta_message_id,card").eq("tenant_id", tenant_id)
                     .in_("meta_message_id", ids[i:i + _CHUNK]).execute()).data or []
            cards.update({c["meta_message_id"]: c["card"] for c in found})
    except Exception as e:
        logger.warning("Sent cards not read for tenant %s: %s", tenant_id, type(e).__name__)
        return rows
    for r in rows:
        if r.get("meta_message_id") in cards and r.get("direction") == "outbound":
            r["card"] = cards[r["meta_message_id"]]
    return rows
