"""Part 2 settings: pickup, accept orders first with a wait, and the Anril-only Web link / In chat switch."""
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient

from fake_supabase import FakeSupabase
from app.dependencies.system_admin import get_system_admin
from app.main import app
from app.services import shop_settings
from app.services.shop_settings import ShopError, save_shop_settings

T = "00000000-0000-0000-0000-000000000002"


def save(**data) -> dict:
    with patch("app.config_dynamic.invalidate_cache"):
        return save_shop_settings(MagicMock(), T, data)


def test_new_settings_start_off_with_a_two_hour_wait():
    d = shop_settings.DEFAULTS
    assert (d["pickup_enabled"], d["pickup_address"], d["accept_first"], d["accept_wait_minutes"]) == (False, "", False, 120)


def test_pickup_needs_an_address():
    with pytest.raises(ShopError, match="pickup address"):
        save(pickup_enabled=True, pickup_address="   ")


def test_pickup_address_is_tidied_and_kept():
    out = save(pickup_enabled=True, pickup_address="  14 Market Road,\n Madurai  ")
    assert out["pickup_enabled"] is True and out["pickup_address"] == "14 Market Road, Madurai"


@pytest.mark.parametrize("wait", [14, 721, 1440, 30.5, "60", True])
def test_the_wait_is_whole_minutes_from_15_minutes_to_12_hours(wait):
    # 12 hours at most (Prem, 2026-12-16): every message after Send order stays inside WhatsApp's 24-hour window.
    with pytest.raises(ShopError):
        save(accept_first=True, accept_wait_minutes=wait)


@pytest.mark.parametrize("wait", [15, 120, 720])
def test_a_wait_in_range_is_saved(wait):
    out = save(accept_first=True, accept_wait_minutes=wait)
    assert out["accept_first"] is True and out["accept_wait_minutes"] == wait


@pytest.mark.parametrize("stored,mode", [(None, "web"), ("chat", "chat"), ("web", "web"), ("banana", "web"), (" CHAT ", "chat")])
def test_order_mode_is_web_unless_set_to_chat(stored, mode):
    with patch("app.config_dynamic.get_setting", return_value=stored):
        assert shop_settings.order_mode(T) == mode


def test_a_client_cannot_switch_itself_to_in_chat():
    from app.routes import app_settings
    assert shop_settings.ORDER_MODE_KEY in app_settings._ANRIL_SET_KEYS


@pytest.fixture
def db():
    db = FakeSupabase()
    db.add("tenants", id=T, name="Meena Books", status="active", enabled_features=["whatsapp"])
    app.dependency_overrides[get_system_admin] = lambda: {"user_id": "admin-1"}
    with patch("app.routes.operator.get_supabase", return_value=db), \
         patch("app.routes.operator.record_audit_event", MagicMock()):
        yield db
    app.dependency_overrides.clear()


def saved(db):
    rows = [r for r in db.rows("app_settings") if r["key"] == shop_settings.ORDER_MODE_KEY]
    return rows[0]["value"] if rows else None


def test_the_console_save_takes_only_web_or_chat(db):
    res = TestClient(app).patch(f"/api/v1/operator/clients/{T}/config", json={"settings": {"shop_order_mode": "banana"}})
    assert res.status_code == 400 and saved(db) is None


@pytest.mark.parametrize("stored,shown", [({}, "web"), ({"shop_order_mode": "chat"}, "chat"), ({"shop_order_mode": "x"}, "web")])
def test_the_console_reads_web_or_chat(stored, shown):
    from app.routes.operator import shop_order_mode
    assert shop_order_mode(stored) == shown
