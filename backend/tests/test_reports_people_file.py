"""Reports people sheet (v9.2 wave 5 P109): the Excel of the people behind a number, and number hiding
on both the sheet and the file, per viewer, exactly like the leads list."""
import io
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from reports_seed import PERIOD, T1, at, seed, seed_money
from fake_supabase import FakeSupabase
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.main import app
from app.services import lost_reasons, reports_customers, reports_people

Q = "from=2026-10-10&to=2026-10-16"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
HEADER = ["Name", "Phone", "Orders, all time", "Paid, all time (₹)", "Came from", "Handled by"]


def ctx(role="owner", permissions=(), caller_id=None):
    return {"tenant_id": T1, "user_id": "u1", "role": role, "caller_id": caller_id, "permissions": list(permissions)}


CALLER = ("analytics.view", "leads.view")
CALLER_DL = CALLER + ("leads.download",)


@pytest.fixture
def db():
    d = seed_money(seed(FakeSupabase()))
    d.add("callers", id="c1", tenant_id=T1, name="Ravi")
    d.add("callers", id="c2", tenant_id=T1, name="Meena")
    for lead in d.tables["leads"]:
        if lead["id"] == "L1":
            lead["assigned_to"] = "c1"
        if lead["id"] == "L5":
            lead["assigned_to"] = "c2"
    return d


@pytest.fixture
def client(monkeypatch, db):
    monkeypatch.setattr("app.routes.reports.get_supabase", lambda: db)
    logged: list[dict] = []
    monkeypatch.setattr("app.routes.reports.log_download", lambda _db, _ctx, **kw: logged.append(kw))
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    holder = {"ctx": ctx()}
    app.dependency_overrides[get_tenant_and_role] = lambda: holder["ctx"]
    c = TestClient(app)
    c.holder = holder
    c.logged = logged
    c.db = db
    yield c
    app.dependency_overrides.clear()


def hide_numbers(monkeypatch, on=True):
    monkeypatch.setattr("app.services.call_rules.hides_numbers", lambda *a, **k: on)


def sheet(resp) -> list[list]:
    assert resp.status_code == 200, resp.text
    assert "spreadsheetml" in resp.headers["content-type"] and resp.content[:2] == b"PK"
    ws = load_workbook(io.BytesIO(resp.content)).active
    return [[c.value for c in row] for row in ws.iter_rows()]


# ── the file ────────────────────────────────────────────────────────────────

def test_owner_file_has_every_column_and_all_time_figures(client):
    r = client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}")
    rows = sheet(r)
    assert rows[0] == HEADER
    by_name = {row[0]: row for row in rows[1:]}
    assert set(by_name) == {"Asha", "Esha"}
    # Esha: two paid orders all time (one before the days), 200 + 500 rupees.
    assert by_name["Esha"][1:] == ['="919000000005"', 2, 700, "Chatted with you directly", "Meena"]
    assert by_name["Asha"][2:] == [1, 1180, "Meta ad", "Ravi"]
    assert 'filename="people-paid.xlsx"' in r.headers["content-disposition"]
    assert client.logged == [{"list_name": "Report: people · paid", "row_count": 2,
                              "filters": {"metric": "paid", "id": None, "from": "2026-10-10", "to": "2026-10-16"}}]


def test_refunds_come_off_paid_and_nobody_handling_is_blank(client):
    for d in client.db.tables["deals"]:
        if d["id"] == "D2":
            d["refunded_paise"] = 20_000
    for lead in client.db.tables["leads"]:
        if lead["id"] == "L5":
            lead["assigned_to"] = None
    rows = sheet(client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}"))
    esha = next(row for row in rows if row[0] == "Esha")
    assert esha[3] == 500 and esha[5] in (None, "")


def test_file_needs_analytics_leads_view_and_download(client):
    url = f"/api/v1/reports/people.xlsx?metric=paid&{Q}"
    client.holder["ctx"] = ctx("staff", ["leads.view", "leads.download"])
    assert client.get(url).status_code == 403  # no analytics.view
    client.holder["ctx"] = ctx("staff", ["analytics.view", "leads.download"])
    r = client.get(url)
    assert r.status_code == 403 and "leads.view" in r.json()["detail"]
    client.holder["ctx"] = ctx("staff", ["analytics.view", "leads.view"])
    r = client.get(url)
    assert r.status_code == 403 and "download" in r.json()["detail"].lower()
    assert client.logged == []
    client.holder["ctx"] = ctx("staff", ["analytics.view", "leads.view", "leads.download"])
    assert client.get(url).status_code == 200


def test_without_deals_view_there_is_no_paid_column(client):
    client.holder["ctx"] = ctx("staff", ["analytics.view", "leads.view", "leads.download"])
    rows = sheet(client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}"))
    assert rows[0] == ["Name", "Phone", "Orders, all time", "Came from", "Handled by"]
    assert all(len(row) == 5 for row in rows)
    client.holder["ctx"] = ctx("staff", ["analytics.view", "leads.view", "leads.download", "deals.view"])
    assert sheet(client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}"))[0] == HEADER


def test_a_formula_name_is_written_as_text(client):
    for lead in client.db.tables["leads"]:
        if lead["id"] == "L1":
            lead["name"] = '=HYPERLINK("http://x.example","click")'
    rows = sheet(client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}"))
    names = [row[0] for row in rows[1:]]
    assert "'=HYPERLINK(\"http://x.example\",\"click\")" in names
    assert not any(isinstance(n, str) and n.startswith("=") for n in names)


def test_people_file_unit_handles_rows_without_a_lead(db):
    rows = [{"lead_id": "", "name": None, "phone": "+919000000099", "detail": "2 stars"}]
    ws = load_workbook(io.BytesIO(reports_people.people_file(db, T1, rows, False))).active
    got = [[c.value for c in row] for row in ws.iter_rows()]
    assert got == [["Name", "Phone", "Orders, all time", "Came from", "Handled by"], [None, '="+919000000099"', 0, None, None]]


# ── telecallers: only their own people ──────────────────────────────────────

def test_caller_gets_only_assigned_rows_in_sheet_and_file(client):
    client.holder["ctx"] = ctx("caller", CALLER_DL, caller_id="c1")
    body = client.get(f"/api/v1/reports/people?metric=paid&{Q}").json()
    assert [p["name"] for p in body["people"]] == ["Asha"]
    rows = sheet(client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}"))
    assert [row[0] for row in rows[1:]] == ["Asha"]
    assert client.logged[0]["row_count"] == 1


def test_caller_without_a_caller_id_gets_an_empty_file(client):
    client.holder["ctx"] = ctx("caller", CALLER_DL, caller_id=None)
    rows = sheet(client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}"))
    assert rows == [["Name", "Phone", "Orders, all time", "Came from", "Handled by"]]


def test_caller_sees_only_their_own_gone_quiet_people(monkeypatch):
    d = FakeSupabase()
    for lid, who in (("Q1", "c1"), ("Q2", "c2"), ("Q3", None)):
        d.add("leads", id=lid, tenant_id=T1, name=lid, phone=f"91900000{lid}", source="whatsapp", assigned_to=who)
        d.add("deals", id=f"{lid}-d", tenant_id=T1, stage="won", lead_id=lid, total_paise=100,
              won_at=(NOW - timedelta(days=90)).isoformat())
    monkeypatch.setattr(reports_people, "_now", lambda: NOW)
    monkeypatch.setattr("app.routes.reports.get_supabase", lambda: d)
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    holder = {"ctx": ctx()}
    app.dependency_overrides[get_tenant_and_role] = lambda: holder["ctx"]
    try:
        c = TestClient(app)
        assert {p["lead_id"] for p in c.get(f"/api/v1/reports/people?metric=gone_quiet&{Q}").json()["people"]} == {"Q1", "Q2", "Q3"}
        holder["ctx"] = ctx("caller", CALLER, caller_id="c1")
        assert [p["lead_id"] for p in c.get(f"/api/v1/reports/people?metric=gone_quiet&{Q}").json()["people"]] == ["Q1"]
    finally:
        app.dependency_overrides.clear()


# ── number hiding, per viewer ───────────────────────────────────────────────

def test_hidden_numbers_are_masked_in_the_sheet_and_the_file(client, monkeypatch):
    hide_numbers(monkeypatch, True)
    client.holder["ctx"] = ctx("caller", CALLER_DL, caller_id="c1")
    person = client.get(f"/api/v1/reports/people?metric=paid&{Q}").json()["people"][0]
    assert person["phone"] == "90•••••001" and person["phone_hidden"] is True
    rows = sheet(client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}"))
    assert rows[1][1] == "90•••••001"
    assert not any("9000000001" in str(cell) for row in rows for cell in row)


def test_caller_on_a_sim_phone_sees_full_numbers(client, monkeypatch):
    hide_numbers(monkeypatch, False)
    client.holder["ctx"] = ctx("caller", CALLER_DL, caller_id="c1")
    person = client.get(f"/api/v1/reports/people?metric=paid&{Q}").json()["people"][0]
    assert person["phone"] == "919000000001" and person["phone_hidden"] is False
    assert sheet(client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}"))[1][1] == '="919000000001"'


def test_a_broken_hiding_check_hides_the_numbers(client, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("settings down")
    monkeypatch.setattr("app.services.call_rules.hides_numbers", broken)
    client.holder["ctx"] = ctx("caller", CALLER_DL, caller_id="c1")
    assert client.get(f"/api/v1/reports/people?metric=paid&{Q}").json()["people"][0]["phone"] == "90•••••001"
    assert sheet(client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}"))[1][1] == "90•••••001"


@pytest.mark.parametrize("viewer", [ctx(), ctx("staff", ["analytics.view", "leads.view", "leads.download"])])
def test_owner_and_staff_always_see_full_numbers(client, monkeypatch, viewer):
    hide_numbers(monkeypatch, True)  # the setting is for telecallers only
    client.holder["ctx"] = viewer
    people = client.get(f"/api/v1/reports/people?metric=paid&{Q}").json()["people"]
    assert {p["phone"] for p in people} == {"919000000001", "919000000005"}
    assert all(p["phone_hidden"] is False for p in people)
    rows = sheet(client.get(f"/api/v1/reports/people.xlsx?metric=paid&{Q}"))
    assert {row[1] for row in rows[1:]} == {'="919000000001"', '="919000000005"'}


# ── add-on: lost reasons never show typed text ──────────────────────────────

def test_lost_reason_people_show_the_group_not_the_typed_words():
    d = seed(FakeSupabase())
    d.tables["leads"][0].update(lost_at=at(12), lost_reason="Price too high · my phone is 98400 12345")
    d.tables["leads"][1].update(lost_at=at(12), lost_reason="strange typed words")
    ppl = reports_people.people(d, T1, "lost_reason", PERIOD, "Price too high")
    assert [p["detail"] for p in ppl] == ["Price too high"]
    other = reports_people.people(d, T1, "lost_reason", PERIOD, "Other")
    assert [p["detail"] for p in other] == ["Other"]


def test_reason_group_collapses_inner_spaces():
    g = reports_customers.reason_group
    assert g("Price   too  high · later", lost_reasons.COMMON) == "Price too high"
    assert g("  price\ttoo high  ", lost_reasons.COMMON) == "Price too high"
