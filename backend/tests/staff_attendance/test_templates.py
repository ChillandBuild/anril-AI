"""The WhatsApp templates' daily check: once per India day, not every minute the jobs run."""
import pytest

from app.staff_attendance import clock, db, jobs, templates
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")
MORNING = clock.unix_at("2027-05-04", "00:01")


@pytest.fixture
def asked(monkeypatch):
    pgtest.start()
    pgtest.empty()
    db.add_company("tenant-a", "Asha Traders", "PN_A")
    seen: list[int] = []
    monkeypatch.setattr(templates, "sync", lambda cid: seen.append(cid))
    monkeypatch.setattr(templates, "ensure", lambda cid: None)
    return seen


def test_the_templates_are_read_from_meta_once_a_day(asked):
    for minute in range(3):
        templates.daily(MORNING + minute * 60)
    assert len(asked) == 1
    templates.daily(clock.unix_at("2027-05-04", "23:59"))
    assert len(asked) == 1
    templates.daily(clock.unix_at("2027-05-05", "00:00"))
    assert len(asked) == 2


def test_the_minute_jobs_ask_meta_once_a_day(asked, monkeypatch):
    for name in ("check_outs", "summaries", "leave_reminders", "request_reminders", "prune"):
        monkeypatch.setattr(jobs, name, lambda t: None)
    for minute in range(3):
        jobs.run_jobs(MORNING + minute * 60)
    assert len(asked) == 1
