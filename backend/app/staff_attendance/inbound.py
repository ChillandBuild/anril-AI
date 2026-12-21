"""WhatsApp messages written to a client's attendance number. The webhook (routes/webhook.py) has checked Meta's signature
for this client before anything gets here."""
import logging

from app.staff_attendance import bot, db

logger = logging.getLogger(__name__)


def handle(tenant_id: str, values: list[dict]) -> None:
    """values: Meta's `value` of each "messages" change. One person's messages are answered one at a time, in order, so the
    second of two quick taps sees what the first one did. bot.handle takes each message id once (Meta repeats)."""
    if not any(v.get("messages") or any(s.get("status") == "failed" for s in v.get("statuses") or []) for v in values):
        return  # only "sent / delivered / read": about three for every message we send, nothing to do
    company = db.company_by_tenant(tenant_id)
    if not company:
        logger.error("attendance is on for tenant %s but it has no company", tenant_id)
        return
    for value in values:
        for status in value.get("statuses") or []:
            _delivery(company, status)
        for message in value.get("messages") or []:
            try:
                with db.serial(f"chat:{company['id']}:{message['from']}"), db.scope():
                    bot.handle(company, message)
            except Exception:
                logger.exception("attendance: message %s of company %s was not handled", message.get("id"), company["id"])


def _delivery(company: dict, status: dict) -> None:
    """A message Meta accepted can still fail later (131047: outside the 24-hour window). Failures are logged once each,
    without the text, with only the last 4 digits of the number."""
    if status.get("status") != "failed" or not status.get("id") or db.already_seen(f"status:{str(status['id'])[:200]}"):
        return
    errors = "; ".join(f"{e.get('code')} {str(e.get('title') or e.get('message') or '')[:120]}" for e in status.get("errors") or [])
    logger.error("attendance: delivery FAILED, company %s, message %s, to ...%s: %s", company["id"], str(status["id"])[:80],
                 str(status.get("recipient_id") or "")[-4:], errors or "no reason given")
