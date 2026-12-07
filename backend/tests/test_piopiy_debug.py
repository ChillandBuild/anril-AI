"""Piopiy's app "Debug URL": what it sends is logged, cleaned, and nothing else happens."""
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.routes import voice_campaign_hooks

SECRET = "test-piopiy-secret-" + "x" * 20
TOKEN = "piopiy-api-token-" + "y" * 20
ROW = "9807ae2f-c70e-43ac-9e73-46873ab50aee"
KEYPRESS_URL = f"https://api.example.com/api/v1/voice-campaigns/hooks/{SECRET}/keypress?row={ROW}"


@pytest.fixture
def client(monkeypatch, caplog):
    monkeypatch.setattr(settings, "piopiy_webhook_secret", SECRET)
    monkeypatch.setattr(settings, "piopiy_token", TOKEN)
    caplog.set_level(logging.INFO, logger="app.routes.voice_campaign_hooks")
    app = FastAPI()
    app.include_router(voice_campaign_hooks.router, prefix="/hooks")
    return TestClient(app)


def _log(caplog) -> str:
    return "\n".join(r.getMessage() for r in caplog.records if r.name == "app.routes.voice_campaign_hooks")


def test_wrong_secret_is_404_and_logs_nothing(client, caplog):
    assert client.post("/hooks/" + "z" * 40 + "/debug", json={"error": "boom"}).status_code == 404
    assert _log(caplog) == ""


def test_an_echoed_request_keeps_the_error_and_hides_secrets_numbers_and_names(client, caplog):
    event = {
        "error": "INVALID_PCMO_SCHEMA", "reason": "pipeline/0 must NOT have additional properties",
        "authorization": "Bearer abc.def.ghi", "note": f"sent with {TOKEN}",
        "request": {"to_number": "919345679286", "caller_id": 917948568665, "spoken": "+91 93456 79286",
                    "pipeline": [{"on_result": {"url": KEYPRESS_URL}}],
                    "variables": {"name": "Lakshmi", "city": "Madurai", "vc_row": ROW}},
    }
    assert client.post(f"/hooks/{SECRET}/debug", json=event).json() == {"ok": True}
    line = _log(caplog)
    assert "INVALID_PCMO_SCHEMA" in line and "must NOT have additional properties" in line
    assert ROW in line and "hooks/***/keypress" in line
    for private in (SECRET, TOKEN, "abc.def.ghi", "919345679286", "917948568665", "93456 79286", "Lakshmi", "Madurai"):
        assert private not in line


def test_json_inside_a_text_field_is_cleaned_too(client, caplog):
    import json
    inner = json.dumps({"variables": {"name": "Lakshmi"}, "url": KEYPRESS_URL})
    client.post(f"/hooks/{SECRET}/debug", json={"request_body": inner})
    line = _log(caplog)
    assert "Lakshmi" not in line and SECRET not in line


def test_a_secret_cut_by_the_length_limit_never_leaks(client, caplog):
    client.post(f"/hooks/{SECRET}/debug", json={"detail": "." * 185 + SECRET})
    assert "test-piopiy" not in _log(caplog)


def test_a_body_that_is_not_json_is_accepted_and_cleaned(client, caplog):
    reply = client.post(f"/hooks/{SECRET}/debug", content=f"failed for 919345679286 at {KEYPRESS_URL}",
                        headers={"content-type": "text/plain"})
    line = _log(caplog)
    assert reply.status_code == 200 and "failed for" in line and "text/plain" in line
    assert "919345679286" not in line and SECRET not in line


def test_odd_bodies_never_break_it(client, caplog):
    assert client.post(f"/hooks/{SECRET}/debug", content="[" * 5000 + "]" * 5000).status_code == 200
    assert client.post(f"/hooks/{SECRET}/debug", content=b"").status_code == 200
    many = {f"k{i}": "v" * 150 for i in range(200)}
    assert client.post(f"/hooks/{SECRET}/debug", json=many).status_code == 200
    assert max(len(r.getMessage()) for r in caplog.records if r.name == "app.routes.voice_campaign_hooks") < 4100


def test_a_huge_body_is_refused(client):
    too_big = "x" * (voice_campaign_hooks.MAX_BODY_BYTES + 1)
    assert client.post(f"/hooks/{SECRET}/debug", content=too_big).status_code == 413


# Found by the security review: our request quoted back in a shape that is not clean JSON.
@pytest.mark.parametrize("body", [
    '{"message":"Invalid request: {\\"variables\\":{\\"name\\":\\"Lakshmi\\"}}"}',
    '{"echo":"{\\"variables\\":{\\"name\\":\\"Lakshmi\\""}',
    'variables[name]=Lakshmi&error=bad',
    '﻿{"variables":{"name":"Lakshmi"}}',
    '{"a":1}\n{"variables":{"name":"Lakshmi"}}',
    '{"custom_variables":{"name":"Lakshmi"}}',
    '{"instancePath":"/variables/name","data":"Lakshmi"}',
])
def test_a_name_never_leaks_however_the_request_is_quoted_back(client, caplog, body):
    assert client.post(f"/hooks/{SECRET}/debug", content=body.encode()).status_code == 200
    assert "piopiy debug" in _log(caplog) and "Lakshmi" not in _log(caplog)


def test_spaced_numbers_are_hidden_and_a_broken_character_still_logs(client, caplog):
    client.post(f"/hooks/{SECRET}/debug", json={"a": "934-567-9286", "b": "+91 934 567 9286"})
    assert "567" not in _log(caplog)
    client.post(f"/hooks/{SECRET}/debug", content=b'{"error":"bad \\ud800 text"}')
    assert _log(caplog).encode("utf-8") and "bad" in _log(caplog)
