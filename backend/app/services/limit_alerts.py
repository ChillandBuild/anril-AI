"""Meta's account_alerts webhook: Meta did not raise a business's messaging limit, and says why.

Tells the owner and whoever manages WhatsApp numbers what to do next. Other account alerts (official badge, profile
picture) are only logged. Payload: Meta's webhooks/reference/account_alerts. Never raises."""
import logging

from app.services.notify import notify_user
from app.services.number_sync import number_alert_user_ids

logger = logging.getLogger(__name__)

ALERT_TYPE = "messaging_limit_not_raised"
TITLE = "WhatsApp didn't raise your daily messaging limit"
_VERIFY = "verify your business in Meta Business Suite (Settings, then Security Center)"
NEXT_STEP = {
    "INCREASED_CAPABILITIES_ELIGIBILITY_DEFERRED": (
        f"Meta hasn't decided yet. To speed it up, {_VERIFY}, or keep sending good-quality templates "
        "to customers who asked to hear from you."
    ),
    "INCREASED_CAPABILITIES_ELIGIBILITY_FAILED": (
        f"Meta won't raise it because of past messaging. To try again, {_VERIFY}, or deliver good-quality "
        "templates to 2,000 different customers within 30 days."
    ),
    "INCREASED_CAPABILITIES_ELIGIBILITY_NEED_MORE_INFO": (
        "Meta needs to confirm your identity first. Open Meta Business Suite, then Security Center, and complete "
        "identity verification."
    ),
}


def handle_account_alert(db, tenant_id: str, value) -> int:
    """Alert the people who manage WhatsApp when Meta did not raise the limit. Returns how many were told."""
    try:
        info = value.get("alert_info") if isinstance(value, dict) else None
        if not isinstance(info, dict):
            return 0
        alert_type, status = info.get("alert_type"), info.get("alert_status")
        next_step = NEXT_STEP.get(alert_type)
        if not next_step or status != "ACTIVE":
            logger.info(f"account_alerts: tenant={tenant_id} type={alert_type} status={status} -- not a limit alert")
            return 0
        users = number_alert_user_ids(db, tenant_id)
        for user_id in users:
            notify_user(tenant_id, user_id, ALERT_TYPE, TITLE, next_step, db=db, push_url="/dashboard/numbers")
        logger.info(f"account_alerts: tenant={tenant_id} type={alert_type} told={len(users)}")
        return len(users)
    except Exception as e:
        logger.warning(f"account_alerts: alert not sent for tenant {tenant_id}: {e}")
        return 0
