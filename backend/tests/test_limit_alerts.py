"""Meta's account_alerts: when Meta does not raise a business's messaging limit, the people who manage
WhatsApp are told what to do next. Payload shapes are Meta's documented ones (webhooks/reference/account_alerts)."""
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import alert_catalog, limit_alerts
from app.services import notification_config as nc


def _alert(alert_type="INCREASED_CAPABILITIES_ELIGIBILITY_DEFERRED", status="ACTIVE"):
    return {"entity_type": "BUSINESS", "entity_id": "506914307656634", "alert_info": {
        "alert_severity": "WARNING", "alert_status": status, "alert_type": alert_type,
        "alert_description": "Limits cannot be increased for your business X."}}


@pytest.fixture
def sent():
    notify = MagicMock()
    with patch.object(limit_alerts, "number_alert_user_ids", return_value=["owner-1", "admin-2"]), \
         patch.object(limit_alerts, "notify_user", notify):
        yield notify


@pytest.mark.parametrize("alert_type", [
    "INCREASED_CAPABILITIES_ELIGIBILITY_DEFERRED",
    "INCREASED_CAPABILITIES_ELIGIBILITY_FAILED",
    "INCREASED_CAPABILITIES_ELIGIBILITY_NEED_MORE_INFO",
])
def test_a_limit_not_raised_tells_everyone_who_manages_whatsapp(sent, alert_type):
    assert limit_alerts.handle_account_alert(MagicMock(), "t1", _alert(alert_type)) == 2
    assert [c.args[1] for c in sent.call_args_list] == ["owner-1", "admin-2"]
    call = sent.call_args_list[0]
    assert call.args[0] == "t1" and call.args[2] == limit_alerts.ALERT_TYPE
    assert call.kwargs["push_url"] == "/dashboard/numbers"


def test_each_reason_gets_its_own_next_step(sent):
    texts = {}
    for alert_type in limit_alerts.NEXT_STEP:
        sent.reset_mock()
        limit_alerts.handle_account_alert(MagicMock(), "t1", _alert(alert_type))
        texts[alert_type] = sent.call_args_list[0].args[4]
    assert len(set(texts.values())) == 3
    assert "identity" in texts["INCREASED_CAPABILITIES_ELIGIBILITY_NEED_MORE_INFO"]


@pytest.mark.parametrize("value", [
    _alert(status="NONE"),          # Meta closed the alert: nothing to do
    _alert(alert_type="OBA_APPROVED"),
    _alert(alert_type="PROFILE_PICTURE_LOST"),
    {}, None, {"alert_info": "x"}, {"alert_info": None},
])
def test_other_alerts_and_bad_payloads_tell_nobody(sent, value):
    assert limit_alerts.handle_account_alert(MagicMock(), "t1", value) == 0
    sent.assert_not_called()


def test_never_raises_when_alerting_fails():
    with patch.object(limit_alerts, "number_alert_user_ids", side_effect=RuntimeError("db down")):
        assert limit_alerts.handle_account_alert(MagicMock(), "t1", _alert()) == 0


def test_the_alert_can_be_switched_off_in_alert_settings():
    assert limit_alerts.ALERT_TYPE in alert_catalog.alert_keys()
    assert limit_alerts.ALERT_TYPE in nc._NOTIFICATION_CONFIG_DEFAULT["events"]


def test_who_gets_it_matches_who_the_sender_tells():
    """The sender picks the owner and number admins, so the Alerts page must not offer a "who" choice it ignores."""
    assert alert_catalog.who_is_fixed(limit_alerts.ALERT_TYPE)
