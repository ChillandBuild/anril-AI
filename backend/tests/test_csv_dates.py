"""CSV dates read as '25 Nov 2026', on India's calendar day."""
from datetime import date

from app.services.csv_dates import csv_date


def test_bare_date_and_empty():
    assert csv_date("2026-11-05") == "5 Nov 2026"
    assert csv_date(date(2026, 1, 9)) == "9 Jan 2026"
    assert csv_date(None) == ""
    assert csv_date("not a date") == "not a date"


def test_a_late_evening_utc_timestamp_is_the_next_day_in_india():
    assert csv_date("2026-11-24T23:30:00+00:00") == "25 Nov 2026"
    assert csv_date("2026-11-24T23:30:00Z") == "25 Nov 2026"
