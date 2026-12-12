"""Dated provider rates (migration 396): usage keeps the price of its own day when a price changes.
Gemini 3.8 Flash: Rs 0.0725 / 0.3626 per 1K tokens to 31 Dec 2026, Rs 0.1451 / 0.7253 from 1 Jan 2027."""
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.dependencies.system_admin import get_system_admin
from app.main import app
from app.services.token_pricing import estimate_cost, get_rates

FLASH = ("gemini", "gemini-3.8-flash")
BASE = {"provider": FLASH[0], "model": FLASH[1], "input_rate_per_1k_inr": 0.0725, "output_rate_per_1k_inr": 0.3626}
CHANGE = {"provider": FLASH[0], "model": FLASH[1], "effective_from": "2027-01-01",
          "input_rate_per_1k_inr": 0.1451, "output_rate_per_1k_inr": 0.7253}


def _db(changes=(CHANGE,), groups=()):
    rows = {"provider_model_rates": [BASE], "provider_model_rate_changes": list(changes), "tenants": []}
    tables = {name: MagicMock(name=name) for name in rows}
    for name, data in rows.items():
        sel = tables[name].select.return_value
        sel.execute.return_value.data = sel.order.return_value.execute.return_value.data = data
        sel.execute.return_value.count = 1
        sel.in_.return_value.execute.return_value.data = []
    db = MagicMock()
    db.table.side_effect = lambda n: tables[n]
    db.rpc.side_effect = lambda n, p: MagicMock(execute=lambda: MagicMock(
        data={"groups": list(groups), "daily": []} if n == "token_usage_rollup" else []))
    db.tables = tables
    return db


@pytest.mark.parametrize("on,cost", [
    (None, 0.0725 + 0.3626), ("2026-12-31", 0.0725 + 0.3626),
    ("2027-01-01", 0.1451 + 0.7253), ("2027-06-30", 0.1451 + 0.7253)])
def test_each_day_is_priced_at_its_own_rate(on, cost):
    assert estimate_cost(get_rates(_db()), *FLASH, 1000, 1000, on=on) == pytest.approx(cost)


def test_the_latest_change_in_force_wins():
    later = {**CHANGE, "effective_from": "2027-07-01", "input_rate_per_1k_inr": 1, "output_rate_per_1k_inr": 1}
    rates = get_rates(_db(changes=(later, CHANGE)))
    assert estimate_cost(rates, *FLASH, 1000, 1000, on="2027-06-30") == pytest.approx(0.8704)
    assert estimate_cost(rates, *FLASH, 1000, 1000, on="2027-07-01") == 2


def test_a_model_with_no_rate_stays_unknown():
    assert estimate_cost(get_rates(_db()), "gemini", "other", 1000, 1000, on="2027-01-01") is None


@pytest.fixture
def client():
    app.dependency_overrides[get_system_admin] = lambda: {"user_id": "admin-1"}
    yield TestClient(app)
    app.dependency_overrides.clear()


def _group(rate_from):
    return {"tenant_id": "t1", "purpose": "ai_reply", "provider": FLASH[0], "model": FLASH[1], "calls": 1,
            "input_tokens": 1000, "output_tokens": 1000, "rate_from": rate_from}


@pytest.mark.parametrize("url", ["/api/v1/operator/token-usage/fleet?all_time=true",
                                 "/api/v1/operator/clients/t1/token-usage?all_time=true"])
def test_reports_add_up_both_prices(client, url):
    with patch("app.routes.operator.get_supabase", return_value=_db(groups=[_group(None), _group("2027-01-01")])):
        totals = client.get(url).json()["data"]["totals"]
    assert totals["estimated_cost"] == pytest.approx(0.4351 + 0.8704) and totals["calls"] == 2


def test_rates_list_shows_the_changes_under_their_model(client):
    with patch("app.routes.operator.get_supabase", return_value=_db()):
        row = client.get("/api/v1/operator/provider-rates").json()["data"]["configured"][0]
    assert [c["effective_from"] for c in row["changes"]] == ["2027-01-01"]
    assert row["changes"][0]["output_rate_per_1k_inr"] == 0.7253


def test_saving_with_a_date_writes_a_change_and_leaves_the_first_price(client):
    db = _db()
    body = {"provider": FLASH[0], "model": FLASH[1], "input_rate_per_1k_inr": 0.2, "output_rate_per_1k_inr": 0.8}
    with patch("app.routes.operator.get_supabase", return_value=db):
        assert client.put("/api/v1/operator/provider-rates",
                          json={**body, "effective_from": "2027-03-01"}).status_code == 200
        db.tables["provider_model_rates"].upsert.assert_not_called()
        row, kw = db.tables["provider_model_rate_changes"].upsert.call_args
        assert row[0]["effective_from"] == "2027-03-01" and kw["on_conflict"] == "provider,model,effective_from"
        assert client.put("/api/v1/operator/provider-rates", json=body).status_code == 200
        db.tables["provider_model_rates"].upsert.assert_called_once()
        assert client.put("/api/v1/operator/provider-rates",
                          json={**body, "effective_from": "soon"}).status_code == 422
