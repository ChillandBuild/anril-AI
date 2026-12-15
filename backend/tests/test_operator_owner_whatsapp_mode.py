"""The Off / Menus / AI switch for Anril in WhatsApp: only the Anril team sets it, never the client."""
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
from app.owner_wa import links

T = "00000000-0000-0000-0000-000000000002"


@pytest.fixture
def db():
    db = FakeSupabase()
    db.add("tenants", id=T, name="Ravi Biryani Hut", status="active", enabled_features=["whatsapp"])
    app.dependency_overrides[get_system_admin] = lambda: {"user_id": "admin-1"}
    with patch("app.routes.operator.get_supabase", return_value=db), \
         patch("app.routes.operator.record_audit_event", MagicMock()) as audit:
        db.audit = audit
        yield db
    app.dependency_overrides.clear()


def features(db) -> list[str]:
    return db.rows("tenants")[0]["enabled_features"]


def saved_mode(db) -> str | None:
    rows = [r for r in db.rows("app_settings") if r["key"] == links.MODE_KEY]
    return rows[0]["value"] if rows else None


@pytest.mark.parametrize("mode", ["menus", "ai"])
def test_menus_or_ai_switches_it_on_and_saves_the_mode(db, mode):
    res = TestClient(app).patch(f"/api/v1/operator/clients/{T}/owner-whatsapp", json={"mode": mode})
    assert res.status_code == 200 and res.json() == {"mode": mode}
    assert features(db) == ["whatsapp", "owner_whatsapp"] and saved_mode(db) == mode
    assert db.audit.call_args.kwargs["metadata"] == {"mode": mode}


def test_off_takes_the_key_away_and_keeps_the_last_mode(db):
    client = TestClient(app)
    client.patch(f"/api/v1/operator/clients/{T}/owner-whatsapp", json={"mode": "ai"})
    res = client.patch(f"/api/v1/operator/clients/{T}/owner-whatsapp", json={"mode": "off"})
    assert res.status_code == 200 and features(db) == ["whatsapp"] and saved_mode(db) == "ai"


def test_an_unknown_mode_is_refused(db):
    res = TestClient(app).patch(f"/api/v1/operator/clients/{T}/owner-whatsapp", json={"mode": "banana"})
    assert res.status_code == 422 and saved_mode(db) is None


def test_the_general_config_save_takes_only_menus_or_ai(db):
    res = TestClient(app).patch(f"/api/v1/operator/clients/{T}/config", json={"settings": {links.MODE_KEY: "banana"}})
    assert res.status_code == 400 and saved_mode(db) is None


def test_a_client_cannot_switch_itself_to_ai():
    from app.routes import app_settings
    assert links.MODE_KEY in app_settings._ANRIL_SET_KEYS


@pytest.mark.parametrize("on,stored,shown", [(False, "ai", "off"), (True, None, "menus"), (True, "ai", "ai"),
                                             (True, "banana", "menus")])
def test_the_console_reads_off_menus_or_ai(on, stored, shown):
    from app.routes.operator import owner_whatsapp_mode
    assert owner_whatsapp_mode(["owner_whatsapp"] if on else [], {links.MODE_KEY: stored} if stored else {}) == shown


@pytest.mark.parametrize("stored,sent,kept", [(["whatsapp", "owner_whatsapp"], ["whatsapp", "sms"], True),
                                              (["whatsapp"], ["whatsapp", "sms", "owner_whatsapp"], False)])
def test_the_sidebars_feature_save_never_turns_anril_in_whatsapp_on_or_off(db, stored, sent, kept):
    db.rows("tenants")[0]["enabled_features"] = list(stored)
    res = TestClient(app).patch(f"/api/v1/operator/clients/{T}/features", json={"features": sent})
    assert res.status_code == 200
    assert ("owner_whatsapp" in features(db)) is kept and "sms" in features(db)
