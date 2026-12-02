"""Bulk Calls: the shared rules (which numbers may be phoned, the client's switch)."""
import json
from datetime import datetime, timezone
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config_dynamic import SettingReadError  # noqa: E402
from app.services import voice_campaign_common as common  # noqa: E402


@pytest.mark.parametrize("raw,want", [
    ("+91 98400 11223", "919840011223"), ("9840011223", "919840011223"), ("09840011223", "919840011223"),
    ("919840011223", "919840011223"),
    ("2125551234", None),      # would be dialled as Morocco (+212)
    ("12125551234", None),     # United States
    ("914428001234", None),    # an Indian landline: not a mobile
    ("5840011223", None), ("12", None), ("abc", None), ("", None), ("9.19E+11", None),
])
def test_only_indian_mobiles_normalize(raw, want):
    assert common.normalize_phone(raw) == want


def test_phone_forms_cover_every_way_a_lead_is_stored():
    assert common.phone_forms("919840011223") == ["+919840011223", "919840011223", "9840011223"]


@pytest.mark.parametrize("lead,blocked", [
    ({"do_not_call": True}, True), ({"opted_out": True}, True), ({"call_status": "dnc"}, True),
    ({"call_status": "hot", "do_not_call": False, "opted_out": False}, False), ({}, False),
])
def test_is_blocked(lead, blocked):
    assert common.is_blocked(lead) is blocked


def test_caller_id_may_be_a_landline_and_the_switch_needs_one(monkeypatch):
    saved = {"enabled": True, "caller_id": "+91 44 2800 1234", "monthly_answered_cap": 500}
    monkeypatch.setattr(common, "get_setting", lambda key, tenant_id=None: json.dumps(saved))
    config = common.get_bulk_calls_config("t1")
    assert (config.enabled, config.caller_id, config.monthly_answered_cap) == (True, "914428001234", 500)
    saved["caller_id"] = ""
    assert common.get_bulk_calls_config("t1").enabled is False


def test_strict_read_raises_instead_of_looking_switched_off(monkeypatch):
    def down(key, tenant_id=None):
        raise SettingReadError("db down")

    monkeypatch.setattr(common, "get_setting_strict", down)
    monkeypatch.setattr(common, "get_setting", lambda key, tenant_id=None: None)
    assert common.get_bulk_calls_config("t1").enabled is False
    with pytest.raises(SettingReadError):
        common.get_bulk_calls_config("t1", strict=True)


_IST = common.IST


@pytest.mark.parametrize("now,want", [
    (datetime(2026, 12, 2, 21, 16, tzinfo=_IST), datetime(2026, 12, 3, 9, 0, tzinfo=_IST)),   # Myphone, 9:16 pm
    (datetime(2026, 12, 2, 21, 0, tzinfo=_IST), datetime(2026, 12, 3, 9, 0, tzinfo=_IST)),    # 9:00 pm sharp is out
    (datetime(2026, 12, 3, 0, 30, tzinfo=_IST), datetime(2026, 12, 3, 9, 0, tzinfo=_IST)),    # after midnight: same day
    (datetime(2026, 12, 31, 22, 0, tzinfo=_IST), datetime(2027, 1, 1, 9, 0, tzinfo=_IST)),    # year end
    (datetime(2026, 12, 2, 15, 0, tzinfo=_IST), None),                                        # calls go out now
    (datetime(2026, 12, 2, 20, 59, tzinfo=_IST), None),
])
def test_next_calling_start_is_the_next_9_am_india_time(now, want):
    assert common.next_calling_start(now.astimezone(timezone.utc)) == want


@pytest.mark.parametrize("facts,want", [
    ((True, False, False), common.WAIT_AFTER_HOURS),
    ((False, True, False), common.WAIT_OUR_SIDE),
    ((False, False, True), common.WAIT_LINES_BUSY),
    ((False, False, False), None),
])
def test_one_reason_alone_is_that_reason(facts, want):
    assert common.pick_waiting_reason(*facts) == want


@pytest.mark.parametrize("facts,want", [
    ((True, True, True), common.WAIT_AFTER_HOURS),    # 9:16 pm and Piopiy broken: the clock, with its 9 am time
    ((True, True, False), common.WAIT_AFTER_HOURS),
    ((False, True, True), common.WAIT_OUR_SIDE),      # broken beats busy: busy lines clear in a minute
])
def test_when_several_hold_calls_the_clock_wins_then_our_side(facts, want):
    assert common.pick_waiting_reason(*facts) == want
