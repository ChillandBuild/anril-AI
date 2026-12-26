from datetime import datetime, timezone

import pytest

from app.companion.reply_clock import reply_clock


@pytest.mark.parametrize(
    ("zone", "local_day", "local_time", "months"),
    [
        (
            "Asia/Kolkata",
            "Friday, 1 January 2027",
            "01:00",
            ("December 2026", "January 2027", "February 2027"),
        ),
        (
            "America/Toronto",
            "Thursday, 31 December 2026",
            "14:30",
            ("November 2026", "December 2026", "January 2027"),
        ),
    ],
)
def test_reply_clock_uses_local_day_and_month_boundaries(zone, local_day, local_time, months):
    now = datetime(2026, 12, 31, 19, 30, tzinfo=timezone.utc)
    clock = reply_clock(now, zone)
    assert f"[TODAY]\nToday is {local_day}." in clock
    assert f"Local time is {local_time} in {zone}" in clock
    for label, month in zip(("Last month", "This month", "Next month"), months):
        assert f"{label} is {month}." in clock
    assert "keep it uncertain" in clock


def test_reply_clock_rejects_an_instant_without_a_timezone():
    with pytest.raises(ValueError, match="aware"):
        reply_clock(datetime(2027, 1, 1), "Asia/Kolkata")
