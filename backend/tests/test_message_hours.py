"""The "Messages go out" rule (services/message_hours.py). 2026-12-07 is a Monday (IST)."""
from datetime import datetime, timezone

import pytest

from app.services import message_hours as mh
from app.services.message_hours import IST, get_message_hours, may_send_now, next_send_time

MON = 7  # Dec 2026
SUN = 6


def at(day: int, hh: int, mm: int = 0) -> datetime:
    return datetime(2026, 12, day, hh, mm, tzinfo=IST)


def hours(**kw) -> dict:
    return {**mh.default_hours(), **kw}


def test_default_window():
    h = mh.default_hours()
    assert may_send_now(h, at(MON, 9, 0)) is True
    assert may_send_now(h, at(MON, 21, 0)) is False
    assert may_send_now(h, at(MON, 8, 59)) is False


def test_naive_and_utc_now_are_read_as_utc():
    h = mh.default_hours()
    # 04:00 UTC = 09:30 IST
    assert may_send_now(h, datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc)) is True
    assert may_send_now(h, datetime(2026, 12, 7, 4, 0)) is True


def test_overnight_window():
    h = hours(start="20:00", end="02:00")
    assert may_send_now(h, at(MON, 23, 0)) is True
    assert may_send_now(h, at(MON + 1, 1, 59)) is True
    assert may_send_now(h, at(MON + 1, 2, 0)) is False
    assert may_send_now(h, at(MON, 12, 0)) is False


def test_overnight_day_check_uses_the_day_the_window_started():
    h = hours(start="20:00", end="02:00", days=[0])  # Monday only
    assert may_send_now(h, at(MON, 23, 0)) is True       # Mon evening
    assert may_send_now(h, at(MON + 1, 1, 0)) is True    # Tue 01:00 is Monday's tail
    assert may_send_now(h, at(MON, 1, 0)) is False       # Mon 01:00 is Sunday's tail
    assert may_send_now(h, at(MON + 1, 23, 0)) is False  # Tue evening


def test_day_off():
    h = hours(days=[0, 1, 2, 3, 4, 5])  # no Sunday
    assert may_send_now(h, at(SUN, 12, 0)) is False
    nxt = next_send_time(h, at(SUN, 12, 0))
    assert nxt.tzinfo is not None and nxt.utcoffset().total_seconds() == 0
    assert nxt.astimezone(IST) == at(MON, 9, 0)


def test_next_send_time_is_now_when_allowed():
    h = mh.default_hours()
    now = at(MON, 10, 0)
    assert next_send_time(h, now) == now


def test_next_send_time_same_day_before_window_and_after_it():
    h = mh.default_hours()
    assert next_send_time(h, at(MON, 7, 0)).astimezone(IST) == at(MON, 9, 0)
    assert next_send_time(h, at(MON, 22, 0)).astimezone(IST) == at(MON + 1, 9, 0)


def test_next_send_time_overnight_waits_for_evening():
    h = hours(start="20:00", end="02:00")
    assert next_send_time(h, at(MON, 12, 0)).astimezone(IST) == at(MON, 20, 0)


def test_off_means_always():
    h = hours(on=False)
    assert may_send_now(h, at(SUN, 3, 0)) is True
    assert next_send_time(h, at(SUN, 3, 0)).astimezone(IST) == at(SUN, 3, 0)


@pytest.mark.parametrize("raw", [None, "", "not json", "[1]", '{"on": "yes"}', '{"on": true, "days": [], "start": "09:00", "end": "21:00"}',
                                 '{"on": true, "days": [0], "start": "9:00", "end": "21:00"}',
                                 '{"on": true, "days": [0], "start": "10:00", "end": "10:00"}',
                                 '{"on": true, "days": [7], "start": "09:00", "end": "21:00"}', 5])
def test_bad_json_falls_back_to_default(raw):
    assert mh.parse_message_hours(raw) == mh.default_hours()


def test_good_json_is_read_and_days_normalised():
    raw = '{"on": true, "days": [4, 2, 2], "start": "10:00", "end": "18:30"}'
    assert mh.parse_message_hours(raw) == {"on": True, "days": [2, 4], "start": "10:00", "end": "18:30"}


class _Q:
    def __init__(self, data=None, boom=False):
        self._data, self._boom = data, boom

    def __getattr__(self, name):
        return lambda *a, **k: self

    def execute(self):
        if self._boom:
            raise RuntimeError("db down")

        class R:
            pass
        r = R()
        r.data = self._data
        return r


class _DB:
    def __init__(self, q):
        self._q = q

    def table(self, _):
        return self._q


def test_get_message_hours_reads_row_default_when_missing_or_failing():
    stored = '{"on": false, "days": [1], "start": "08:00", "end": "09:00"}'
    assert get_message_hours(_DB(_Q({"value": stored})), "t")["on"] is False
    assert get_message_hours(_DB(_Q(None)), "t") == mh.default_hours()
    assert get_message_hours(_DB(_Q(boom=True)), "t") == mh.default_hours()
