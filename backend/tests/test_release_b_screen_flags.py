"""Both Release B screens are hidden in production by default: their APIs answer 404 on the real app until
the screen's flag is on, so a hidden screen can't be driven by calling the API either."""
import pytest
from fastapi.testclient import TestClient

from app.companion import release_b_bootstrap as boot
from app.main import app

POLICY = "/api/v1/operator/clients/tenant-a/ai-policy"
SETTINGS = "/api/v1/companions/agent-1/config"


@pytest.fixture
def client(monkeypatch):
    for flag in (boot.POLICY_UI_FLAG, boot.SETTINGS_UI_FLAG):
        monkeypatch.delenv(flag, raising=False)
    return TestClient(app)


def test_both_screens_are_hidden_with_no_flags(client):
    assert client.get(POLICY).status_code == 404
    assert client.get(SETTINGS).status_code == 404
    assert client.put(SETTINGS, json={}).status_code in (404, 405)


@pytest.mark.parametrize("flag, url, other", [(boot.POLICY_UI_FLAG, POLICY, SETTINGS),
                                              (boot.SETTINGS_UI_FLAG, SETTINGS, POLICY)])
def test_each_flag_opens_only_its_own_screen_and_still_needs_sign_in(client, monkeypatch, flag, url, other):
    monkeypatch.setenv(flag, "1")
    assert client.get(url).status_code in (401, 403)   # reached: now sign-in decides
    assert client.get(other).status_code == 404


def test_off_spellings_stay_off(client, monkeypatch):
    for value in ("", "0", "false", "off", "no"):
        monkeypatch.setenv(boot.POLICY_UI_FLAG, value)
        assert client.get(POLICY).status_code == 404


@pytest.mark.parametrize("method, path", [
    ("POST", "config-changes/review"), ("POST", "config-changes/apply"), ("GET", "config-history"),
    ("POST", "config-history/entry-1/review"), ("POST", "config-history/entry-1/restore"),
    ("GET", "playground-setups"), ("POST", "playground-setups")])
def test_trying_models_and_applying_them_follow_the_settings_screen(client, monkeypatch, method, path):
    url = f"/api/v1/companions/agent-1/{path}"
    assert client.request(method, url, json={} if method == "POST" else None).status_code == 404
    monkeypatch.setenv(boot.SETTINGS_UI_FLAG, "1")
    assert client.request(method, url, json={} if method == "POST" else None).status_code in (401, 403)
