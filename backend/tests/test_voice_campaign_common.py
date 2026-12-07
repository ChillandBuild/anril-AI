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
    assert common.next_calling_start(_RULES, now.astimezone(timezone.utc)) == want


_RULES = {"calling_hours_on": True, "calling_start": "09:00", "calling_end": "21:00"}
_TEN_TO_SIX = {**_RULES, "calling_start": "10:00", "calling_end": "18:00"}


def test_window_uses_tenant_hours():
    assert common.within_calling_hours(_TEN_TO_SIX, datetime(2026, 12, 2, 18, 30, tzinfo=_IST)) is False
    assert common.within_calling_hours(_TEN_TO_SIX, datetime(2026, 12, 2, 17, 59, tzinfo=_IST)) is True
    assert common.within_calling_hours(_TEN_TO_SIX, datetime(2026, 12, 2, 18, 0, tzinfo=_IST)) is False  # end is exclusive
    assert common.within_calling_hours(_TEN_TO_SIX, datetime(2026, 12, 2, 10, 0, tzinfo=_IST)) is True   # start inclusive


def test_waiting_reason_uses_tenant_start():
    assert common.next_calling_start(_TEN_TO_SIX, datetime(2026, 12, 2, 7, 0, tzinfo=_IST)) == datetime(2026, 12, 2, 10, 0, tzinfo=_IST)
    assert common.next_calling_start(_TEN_TO_SIX, datetime(2026, 12, 2, 18, 30, tzinfo=_IST)) == datetime(2026, 12, 3, 10, 0, tzinfo=_IST)
    assert common.next_calling_start(_TEN_TO_SIX, datetime(2026, 12, 2, 12, 0, tzinfo=_IST)) is None


def test_hours_off_still_keeps_bulk_calls_inside_9am_to_9pm():
    # Security review 2026-12-07: hours switched off must not let the dispatcher dial at 3 am.
    off = {**_RULES, "calling_hours_on": False}
    assert common.within_calling_hours(off, datetime(2026, 12, 2, 3, 0, tzinfo=_IST)) is False
    assert common.within_calling_hours(off, datetime(2026, 12, 2, 21, 0, tzinfo=_IST)) is False
    assert common.within_calling_hours(off, datetime(2026, 12, 2, 15, 0, tzinfo=_IST)) is True
    assert common.next_calling_start(off, datetime(2026, 12, 2, 3, 0, tzinfo=_IST)) == datetime(2026, 12, 2, 9, 0, tzinfo=_IST)
    assert common.next_calling_start(off, datetime(2026, 12, 2, 15, 0, tzinfo=_IST)) is None


def test_wide_business_hours_are_clamped_to_9am_to_9pm():
    wide = {**_RULES, "calling_start": "06:00", "calling_end": "23:30"}
    assert common.within_calling_hours(wide, datetime(2026, 12, 2, 7, 0, tzinfo=_IST)) is False
    assert common.within_calling_hours(wide, datetime(2026, 12, 2, 22, 0, tzinfo=_IST)) is False
    assert common.next_calling_start(wide, datetime(2026, 12, 2, 22, 0, tzinfo=_IST)) == datetime(2026, 12, 3, 9, 0, tzinfo=_IST)
    assert common.calling_hours_label(wide) == "9 am to 9 pm"


def test_hours_wholly_outside_9_to_9_fall_back_to_9_to_9():
    late = {**_RULES, "calling_start": "21:30", "calling_end": "23:00"}
    assert common.within_calling_hours(late, datetime(2026, 12, 2, 22, 0, tzinfo=_IST)) is False
    assert common.next_calling_start(late, datetime(2026, 12, 2, 22, 0, tzinfo=_IST)) == datetime(2026, 12, 3, 9, 0, tzinfo=_IST)


@pytest.mark.parametrize("start,end,want", [
    ("09:00", "21:00", "9 am to 9 pm"), ("10:00", "18:00", "10 am to 6 pm"), ("10:30", "18:00", "10:30 am to 6 pm"),
    ("09:00", "12:00", "9 am to 12 pm"), ("00:00", "12:00", "9 am to 12 pm"), ("12:00", "20:45", "12 pm to 8:45 pm"),
])
def test_calling_hours_label(start, end, want):
    assert common.calling_hours_label({**_RULES, "calling_start": start, "calling_end": end}) == want


def test_calling_hours_label_when_off():
    assert common.calling_hours_label({**_RULES, "calling_hours_on": False}) == "9 am to 9 pm"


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
