"""A failed reply says why (a short code, server door only), and 3 failed replies in a row tell the owner.

Real case (23-24 Dec 2026): Google refused every Gemini call for one business for 25 hours. Each /chat came
back 200 with tag "failed", the business's developer could not tell why, and nothing alerted anyone.
"""
import httpx
import pytest

from app.companion import engine, reply_failure
from tests.test_companion_chat_api import PUB, bearer, env, signed  # noqa: F401  (env is a fixture)


def _http_error(code: int, body: str = "") -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/x")
    return httpx.HTTPStatusError("boom", request=req, response=httpx.Response(code, text=body, request=req))


def _llm(monkeypatch, outcome):
    async def plain(*a, **kw):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome
    monkeypatch.setattr(engine.ai_reply, "_llm_chat", plain)


def _chat(env, **extra):  # noqa: F811
    return env.client.post(f"{PUB}/chat", headers=bearer(env.key),
                           json={"companion_id": env.live["id"], "user_id": "48213", "message": "Hiii", **extra})


@pytest.fixture(autouse=True)
def _fresh_streaks():
    reply_failure.reset_streaks()
    yield
    reply_failure.reset_streaks()


# --- the code ------------------------------------------------------------------------------------

@pytest.mark.parametrize("exc,code", [
    (_http_error(402, '{"error": {"message": "Your prepayment credits are depleted."}}'), "ai_credits_used_up"),
    (_http_error(429, '{"error": {"message": "Your prepayment credits are depleted."}}'), "ai_credits_used_up"),
    (_http_error(403, '{"error": {"message": "Billing is not enabled"}}'), "ai_billing_problem"),
    (_http_error(429, '{"error": {"message": "Quota exceeded per minute"}}'), "ai_rate_limited"),
    (_http_error(401), "ai_key_refused"),
    (_http_error(403), "ai_key_refused"),
    (_http_error(400, "API key not valid. Please pass a valid API key."), "ai_key_refused"),
    (_http_error(404), "ai_model_unavailable"),
    (_http_error(503), "ai_provider_error"),
    (_http_error(400, "bad request"), "ai_provider_error"),
    (httpx.ReadTimeout("slow"), "ai_provider_error"),
    (ValueError("odd"), "ai_provider_error"),
])
def test_each_failure_gets_its_code(exc, code):
    assert reply_failure.classify(exc) == code
    assert code in reply_failure.REASONS


def test_a_failed_reply_says_why_on_the_server_door(env, monkeypatch):  # noqa: F811
    _llm(monkeypatch, _http_error(402, "Your prepayment credits are depleted."))
    r = _chat(env, reply_format={})
    body = r.json()
    assert r.status_code == 200
    assert body["tag"] == "failed"
    assert body["reason"] == "ai_credits_used_up"
    assert body["text"] == engine.fallback_line("ta-en")       # the customer still gets the sorry line
    assert "problem" not in body and "ai.studio" not in r.text  # the owner's own sentence never leaves


def test_the_code_comes_without_a_reply_format_too(env, monkeypatch):  # noqa: F811
    _llm(monkeypatch, _http_error(429, "Quota exceeded per minute"))
    assert _chat(env).json()["reason"] == "ai_rate_limited"


def test_an_empty_answer_is_its_own_code(env, monkeypatch):  # noqa: F811
    _llm(monkeypatch, "")
    body = _chat(env).json()
    assert body["reason"] == "ai_empty_reply"


def test_a_working_reply_has_no_code(env):  # noqa: F811
    body = _chat(env).json()
    assert body["text"] and body["reason"] is None


def test_the_website_widget_never_shows_the_code(env, monkeypatch):  # noqa: F811
    """The widget runs in the visitor's own browser: the reason is for the business's server only."""
    _llm(monkeypatch, _http_error(402, "Your prepayment credits are depleted."))
    r = env.client.post(f"{PUB}/widget/chat", json={**signed(env), "message": "hi"})
    assert r.status_code == 200
    assert "reason" not in r.json() and "credits" not in r.text


def test_the_provider_s_status_code_is_logged(env, monkeypatch, caplog):  # noqa: F811
    _llm(monkeypatch, _http_error(402, "Your prepayment credits are depleted."))
    with caplog.at_level("WARNING"):
        _chat(env)
    assert any("402" in m and "ai_credits_used_up" in m for m in caplog.messages)


# --- the alert -----------------------------------------------------------------------------------

def _told(env):  # noqa: F811
    return ([n for n in env.db.tables.get("app_notifications", []) if n["type"] == reply_failure.ALERT_TYPE],
            [i for i in env.db.tables.get("incidents", []) if i["type"] == reply_failure.ALERT_TYPE])


@pytest.fixture
def owner(env):  # noqa: F811
    env.db.add("tenant_users", tenant_id="t1", user_id="owner-1", role="owner")
    return "owner-1"


def test_three_failed_replies_in_a_row_tell_the_owner_once(env, monkeypatch, owner):  # noqa: F811
    _llm(monkeypatch, _http_error(402, "Your prepayment credits are depleted."))
    _chat(env), _chat(env)
    assert _told(env) == ([], [])                               # two failures: could be a blip
    _chat(env)
    bell, operator = _told(env)
    assert [n["user_id"] for n in bell] == [owner]
    assert "Jothidar AI" in bell[0]["message"] and "ai.studio/projects" in bell[0]["message"]
    assert len(operator) == 1 and operator[0]["tenant_id"] == "t1"
    _chat(env), _chat(env)
    assert tuple(map(len, _told(env))) == (1, 1)                # still failing: not told again


def test_a_working_reply_starts_the_count_again(env, monkeypatch, owner):  # noqa: F811
    _llm(monkeypatch, _http_error(503))
    _chat(env), _chat(env)
    _llm(monkeypatch, "[mood: warm] Vanakkam!")
    _chat(env)                                                  # it works again
    _llm(monkeypatch, _http_error(503))
    _chat(env), _chat(env)
    assert _told(env) == ([], [])                               # only 2 in a row since it worked


def test_after_it_recovers_a_new_run_of_failures_tells_again(env, monkeypatch, owner):  # noqa: F811
    _llm(monkeypatch, _http_error(503))
    for _ in range(3):
        _chat(env)
    _llm(monkeypatch, "[mood: warm] Vanakkam!")
    _chat(env)
    _llm(monkeypatch, _http_error(401))
    for _ in range(3):
        _chat(env)
    bell, _ = _told(env)
    assert len(bell) == 2 and "key" in bell[1]["message"].lower()


def test_each_character_has_its_own_count(env, monkeypatch, owner):  # noqa: F811
    _llm(monkeypatch, _http_error(503))
    _chat(env), _chat(env)
    reply_failure.observe("t1", "another-character", None)      # another character working changes nothing
    _chat(env)
    assert tuple(map(len, _told(env))) == (1, 1)


def test_the_alert_is_a_known_always_on_owner_alert():
    from app.owner_wa import alerts
    from app.services import alert_catalog, notification_config
    assert reply_failure.ALERT_TYPE in alert_catalog.alert_keys()
    assert reply_failure.ALERT_TYPE in notification_config.ALWAYS_ON_TYPES
    assert reply_failure.ALERT_TYPE in alerts.KINDS and reply_failure.ALERT_TYPE in alerts.URGENT


@pytest.mark.parametrize("status, expected", [
    (429, "ai_rate_limited"), (402, "ai_credits_used_up"), (401, "ai_key_refused"),
    (403, "ai_key_refused"), (404, "ai_model_unavailable"), (503, "ai_provider_error"),
])
def test_managed_gateway_preserves_failure_codes(status, expected):
    from app.companion.gateway.adapters import ProviderHttpError, RateLimitedError
    from app.companion.gateway.interface import UncertainBillingError

    error = RateLimitedError() if status == 429 else ProviderHttpError(status)
    wrapped = UncertainBillingError("credit text is not evidence", reservation_id="test", error_code="provider")
    wrapped.__cause__ = error
    assert reply_failure.classify(error) == expected
    assert reply_failure.classify(wrapped) == expected
    wrapped.__cause__ = ValueError("402 credits are depleted")
    assert reply_failure.classify(wrapped) == "ai_provider_error"
