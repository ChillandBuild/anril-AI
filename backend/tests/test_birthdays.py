"""Birthday field (docs/plans/journeys-more-starts.md, D5)."""
from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from app.services import birthdays


@pytest.fixture(autouse=True)
def _today():
    with patch.object(birthdays, "_today", return_value=date(2026, 12, 21)):
        yield


@pytest.mark.parametrize("raw", ["1990-03-07", "07-03-1990", "07/03/1990", "07.03.1990", "7 Mar 1990",
                                 "07 March 1990", " 7/3/1990 ", date(1990, 3, 7), "1990-03-07T00:00:00"])
def test_parse_formats(raw):
    assert birthdays.parse(raw) == date(1990, 3, 7)


@pytest.mark.parametrize("raw", ["", None, "soon", "31/02/1990", "1899-12-31", "2027-01-01", "13/13/1990", 19900307])
def test_parse_refuses_future_and_bad(raw):
    assert birthdays.parse(raw) is None


def test_from_answers_keys():
    assert birthdays.from_answers({"Date of Birth": "07/03/1990"}) == date(1990, 3, 7)
    assert birthdays.from_answers({"full_name": "Asha", "dob": "1990-03-07"}) == date(1990, 3, 7)
    assert birthdays.from_answers({"Birth date": "7 Mar 1990"}) == date(1990, 3, 7)
    assert birthdays.from_answers({"date_of_birth": ["07-03-1990"]}) == date(1990, 3, 7)   # Meta gives lists
    assert birthdays.from_answers({"city": "Chennai"}) is None
    assert birthdays.from_answers({"birthday": "not a date"}) is None
    assert birthdays.from_answers(None) is None


def test_birthday_saves_and_clears():
    """Customer details: a date saves; sending null clears it; leaving it out keeps it."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.dependencies.tenant import get_tenant_id
    from app.routes import leads as routes
    from tests.fake_supabase import FakeSupabase
    lead_id = "11111111-1111-4111-8111-111111111111"
    db = FakeSupabase()
    db.add("leads", id=lead_id, tenant_id="t1", name="Asha", phone="919800000001", segment="B", score=5, source="whatsapp",
           created_at="2026-12-01T00:00:00+00:00", updated_at="2026-12-01T00:00:00+00:00")
    app = FastAPI()
    app.include_router(routes.router, prefix="/api/v1/leads")
    app.dependency_overrides[get_tenant_id] = lambda: "t1"
    with patch.object(routes, "get_supabase", return_value=db), patch.object(routes, "sync_follow_up_jobs"):
        client = TestClient(app)
        url = f"/api/v1/leads/{lead_id}"
        saved = client.patch(url, json={"birthday": "1990-03-07"})
        kept = client.patch(url, json={"name": "Asha R"})
        bad = client.patch(url, json={"birthday": "2030-01-01"})
        cleared = client.patch(url, json={"birthday": None})
    assert saved.status_code == 200 and saved.json()["birthday"] == "1990-03-07"
    assert kept.json()["birthday"] == "1990-03-07"
    assert bad.status_code == 422
    assert cleared.status_code == 200 and cleared.json()["birthday"] is None


def test_csv_birthday_column():
    from app.routes import upload
    assert upload._birthday_of({"phone": "9198", "Date of Birth": "07/03/1990"}) == "1990-03-07"
    assert upload._birthday_of({"phone": "9198", "DOB": "1990-03-07"}) == "1990-03-07"


def test_bad_birthday_still_imports_row():
    from app.routes import upload
    assert upload._birthday_of({"phone": "9198", "birthday": "someday"}) is None
    assert upload._birthday_of({"phone": "9198"}) is None


def test_whatsapp_form_birthday_fills_once_by_label_or_key():
    from app.services import whatsapp_forms
    from tests.fake_supabase import FakeSupabase
    db = FakeSupabase()
    db.add("leads", id="L1", tenant_id="t1", birthday=None)
    form = {"answer_map": {"fields": {"f_dob1": {"key": "dob1", "label": "Date of birth", "type": "date"}}}}
    whatsapp_forms._fill_birthday(db, "t1", "L1", form, {"f_dob1": "1990-03-07", "flow_token": "x"})
    assert db.rows("leads")[0]["birthday"] == "1990-03-07"
    whatsapp_forms._fill_birthday(db, "t1", "L1", {}, {"birthday": "1985-01-01"})
    assert db.rows("leads")[0]["birthday"] == "1990-03-07"      # never overwritten
    whatsapp_forms._fill_birthday(MagicMock(side_effect=RuntimeError), "t1", "L1", form, {"x": 1})   # never raises


def test_month_first_for_meta_forms():
    assert birthdays.parse("03/07/1990", month_first=True) == date(1990, 3, 7)
    assert birthdays.parse("01/31/1990", month_first=True) == date(1990, 1, 31)
    assert birthdays.parse("1990-03-07", month_first=True) == date(1990, 3, 7)
    assert birthdays.from_answers({"date_of_birth": "01/31/1990"}, month_first=True) == date(1990, 1, 31)
