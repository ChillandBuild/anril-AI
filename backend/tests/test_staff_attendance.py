"""Staff Attendance (its own row in the main menu; NOT the telecallers' Team > Attendance).

Example: the operator switches it on for Kelir with a spare number. The attendance service is told about the company,
staff messages to that number go there (never to leads or the AI), and only Kelir's owner sees the menu row and can
open it.
"""
import asyncio
import hashlib
import hmac
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import config_dynamic
from app.dependencies.system_admin import get_system_admin
from app.main import app
from app.routes import numbers as numbers_routes
from app.routes import operator as operator_routes
from app.routes import staff_attendance as routes
from app.routes import webhook
from app.services import staff_attendance as sa
from tests.fake_supabase import FakeSupabase

TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER = "aaaaaaaa-0000-0000-0000-000000000002"
MAIN_NUMBER, STAFF_NUMBER, WABA = "111111111111111", "222222222222222", "333333333333333"
TOKEN = "token-one-" + "x" * 20
URL = f"/api/v1/operator/clients/{TENANT}/staff-attendance"
OWNER = {"tenant_id": TENANT, "user_id": "u1", "role": "owner"}


class Service:
    """The attendance service: remembers every partner call and answers `code` (None = it is down)."""
    def __init__(self):
        self.calls, self.code, self.body = [], 200, {"owner_username": f"t-{TENANT}"}

    def post(self, url, content=None, headers=None, timeout=None):
        if self.code is None:
            raise httpx.ConnectError("down")
        self.calls.append((url, json.loads(content), content, headers))
        return httpx.Response(self.code, json=self.body)


@pytest.fixture
def db(monkeypatch):
    fake = FakeSupabase()
    fake.rows("tenants").append({"id": TENANT, "name": "Kelir", "status": "active"})
    for num, primary, paused in ((MAIN_NUMBER, True, False), (STAFF_NUMBER, False, True)):
        fake.rows("phone_numbers").append({
            "id": num, "tenant_id": TENANT, "number": "+91" + num[:10], "display_name": None, "meta_phone_number_id": num,
            "role": "primary" if primary else "standby", "paused_outbound": paused, "status": "active"})
    for key, value in (("meta_access_token", TOKEN), ("meta_waba_id", WABA), ("meta_phone_number_id", MAIN_NUMBER)):
        fake.rows("app_settings").append({"tenant_id": TENANT, "key": key, "value": value})
    monkeypatch.setattr("app.db.supabase.get_supabase", lambda: fake)
    for module in (sa, routes, operator_routes, webhook, numbers_routes):
        monkeypatch.setattr(module, "get_supabase", lambda: fake)
    monkeypatch.setattr(routes, "record_audit_event", lambda _db, **kw: fake.rows("audit").append(kw))
    monkeypatch.setattr(operator_routes, "record_audit_event", lambda _db, **kw: None)
    monkeypatch.setattr(config_dynamic, "_CACHE", {})
    monkeypatch.setattr(sa, "_token_wait", {})
    monkeypatch.setattr(sa.settings, "attendance_url", "https://attendance.example.com/")
    monkeypatch.setattr(sa.settings, "anril_partner_secret", "p" * 40)
    monkeypatch.setattr(sa.settings, "anril_sso_secret", "s" * 40)
    return fake


@pytest.fixture
def service(monkeypatch):
    s = Service()
    monkeypatch.setattr(sa.httpx, "post", s.post)
    return s


@pytest.fixture
def client():
    app.dependency_overrides[get_system_admin] = lambda: {"user_id": "admin-1"}
    yield TestClient(app)
    app.dependency_overrides.pop(get_system_admin, None)


def _on(client, **over):
    return client.patch(URL, json={"enabled": True, "phone_number_id": STAFF_NUMBER, **over})


def _saved(db):
    rows = [r for r in db.rows("app_settings") if r["key"] == sa.SETTINGS_KEY]
    return json.loads(rows[0]["value"]) if rows else None


# ---------- the operator's switch ----------

def test_off_until_switched_on(db, client):
    body = client.get(URL).json()
    assert body["enabled"] is False and body["ready"] is True
    # the main number is listed but cannot be picked, and says why
    assert {n["phone_number_id"]: bool(n["blocked"]) for n in body["numbers"]} == {MAIN_NUMBER: True, STAFF_NUMBER: False}


def test_only_the_anril_team_can_switch_it(db, service):
    assert TestClient(app).patch(URL, json={"enabled": True}).status_code in (401, 403)
    assert service.calls == []


def test_switching_on_tells_the_attendance_service_and_saves(db, client, service):
    res = _on(client, owner_whatsapp="+91 98000 00000")
    assert res.status_code == 200 and res.json()["enabled"] is True
    url, sent, raw, headers = service.calls[0]
    assert url == "https://attendance.example.com/api/partner/companies"
    assert sent["anril_business_id"] == TENANT and sent["name"] == "Kelir" and sent["status"] == "active"
    assert (sent["phone_number_id"], sent["waba_id"], sent["wa_token"]) == (STAFF_NUMBER, WABA, TOKEN)
    assert sent["owner"] == {"name": "Kelir", "username": f"t-{TENANT}", "whatsapp": "919800000000"}
    good = hmac.new(b"p" * 40, headers["X-Anril-Timestamp"].encode() + b"." + raw, hashlib.sha256).hexdigest()
    assert headers["X-Anril-Signature"] == good
    assert _saved(db)["owner_username"] == f"t-{TENANT}"
    assert db.rows("audit")[0]["action"] == "operator.staff_attendance_updated"
    assert TOKEN not in json.dumps(_saved(db)) + res.text + json.dumps(db.rows("audit"))


@pytest.mark.parametrize("over,word", [
    ({"phone_number_id": MAIN_NUMBER}, "main number"),   # customers write there
    ({"phone_number_id": "999"}, "does not belong"),
    ({"phone_number_id": None}, "Pick"),
    ({"owner_whatsapp": "98000 00000"}, "country code"),
])
def test_refuses_a_wrong_number(db, client, service, over, word):
    res = _on(client, **over)
    assert res.status_code == 400 and word in res.json()["detail"]
    assert service.calls == [] and _saved(db) is None


def test_the_main_number_is_known_by_its_role(db, client, service):
    """is_primary is not the marker, and the default-sender setting may be empty."""
    db.rows("app_settings")[:] = [r for r in db.rows("app_settings") if r["key"] != "meta_phone_number_id"]
    res = _on(client, phone_number_id=MAIN_NUMBER)
    assert res.status_code == 400 and "main number" in res.json()["detail"]


@pytest.mark.parametrize("change", [{"paused_outbound": False}, {"role": "primary"}])
def test_anril_cannot_start_sending_on_the_attendance_number(db, client, service, change):
    """A campaign from it would bring customers' answers to attendance."""
    from uuid import UUID
    number_id = UUID(int=5)
    db.rows("phone_numbers")[1]["id"] = str(number_id)
    _on(client)
    with pytest.raises(HTTPException) as err:
        asyncio.run(numbers_routes.update_phone_number(
            number_id=number_id, payload=numbers_routes.UpdatePhoneNumber(**change), tenant_id=TENANT, _ctx={}))
    assert err.value.status_code == 400 and "Staff Attendance" in err.value.detail
    assert db.rows("phone_numbers")[1]["paused_outbound"] is True and db.rows("phone_numbers")[1]["role"] == "standby"


def test_the_attendance_number_cannot_be_deleted(db, client, service):
    """Without its row Anril can't tell whose messages they are, and every check-in would be dropped."""
    from uuid import UUID
    db.rows("phone_numbers")[1]["id"] = str(UUID(int=5))
    _on(client)
    with pytest.raises(HTTPException) as err:
        asyncio.run(numbers_routes.delete_phone_number(number_id=UUID(int=5), tenant_id=TENANT, _ctx={}))
    assert err.value.status_code == 400 and len(db.rows("phone_numbers")) == 2


def test_codes_alerts_and_replies_never_go_from_the_attendance_number(db, client, service):
    from app.services import number_jobs
    from app.services.outbound_router import reply_number_for
    row = db.rows("phone_numbers")[1]
    row["meta_status"] = "CONNECTED"
    db.rows("app_settings").append({"tenant_id": TENANT, "key": "sender_for_otp", "value": row["id"]})
    assert number_jobs.sender_for(db, TENANT, "otp") == STAFF_NUMBER
    assert reply_number_for(db, TENANT, STAFF_NUMBER) == STAFF_NUMBER
    _on(client)
    assert number_jobs.sender_for(db, TENANT, "otp") is None      # None = the main number
    assert reply_number_for(db, TENANT, STAFF_NUMBER) is None


def test_customers_are_never_lost_when_the_number_becomes_the_main_one(db, client, service):
    _on(client)
    next(r for r in db.rows("app_settings") if r["key"] == "meta_phone_number_id")["value"] = STAFF_NUMBER
    config_dynamic._CACHE.clear()
    payload = _body(_change(STAFF_NUMBER))
    assert sa.take(payload, TENANT) == (False, payload)


def test_refuses_a_number_anril_still_sends_on(db, client, service):
    db.rows("phone_numbers")[1]["paused_outbound"] = False
    res = _on(client)
    assert res.status_code == 400 and "Pause" in res.json()["detail"] and service.calls == []


@pytest.mark.parametrize("code", [None, 401, 409, 500])
def test_nothing_is_saved_unless_the_service_says_yes(db, client, service, code):
    service.code, service.body = code, {"error": "no"}
    assert _on(client).status_code == 502
    assert _saved(db) is None


def test_switching_off_pauses_the_company(db, client, service):
    _on(client)
    res = client.patch(URL, json={"enabled": False})
    assert res.status_code == 200 and res.json()["enabled"] is False
    assert service.calls[-1][1] == {"anril_business_id": TENANT, "status": "suspended"}
    assert _saved(db)["owner_username"] == f"t-{TENANT}"  # the same login comes back when it is switched on again
    _on(client)
    assert service.calls[-1][1]["status"] == "active"


def test_it_stays_on_when_the_service_could_not_be_told(db, client, service):
    _on(client)
    service.code = None
    assert client.patch(URL, json={"enabled": False}).status_code == 502
    assert _saved(db)["enabled"] is True


def test_saving_again_does_not_send_active_again(db, client, service):
    """The attendance seller page can pause a company too; a routine save must not undo that."""
    _on(client)
    _on(client)
    assert "status" not in service.calls[-1][1]


@pytest.mark.parametrize("key,value", [("anril_sso_secret", None), ("anril_partner_secret", "s" * 40), ("attendance_url", "http://x.com")])
def test_cannot_switch_on_before_the_server_is_set_up(db, client, service, monkeypatch, key, value):
    monkeypatch.setattr(sa.settings, key, value)
    assert client.get(URL).json()["ready"] is False
    assert _on(client).status_code == 400 and service.calls == []


def test_suspending_the_client_pauses_attendance(db, client, service):
    _on(client)
    client.patch(f"/api/v1/operator/clients/{TENANT}/status", json={"status": "suspended"})
    assert service.calls[-1][1] == {"anril_business_id": TENANT, "status": "suspended"}
    service.code = None  # the service is down: the client is still let back in
    assert client.patch(f"/api/v1/operator/clients/{TENANT}/status", json={"status": "active"}).status_code == 200
    service.code, n = 200, len(service.calls)
    client.patch(f"/api/v1/operator/clients/{TENANT}/status", json={"status": "active"})  # no change: the seller's own pause stays
    assert len(service.calls) == n


def test_a_failed_suspend_is_shown_and_can_be_repeated(db, client, service):
    _on(client)
    url = f"/api/v1/operator/clients/{TENANT}/status"
    service.code = None
    assert client.patch(url, json={"status": "suspended"}).json()["attendance_told"] is False
    service.code = 200
    assert client.patch(url, json={"status": "suspended"}).json()["attendance_told"] is True
    assert service.calls[-1][1] == {"anril_business_id": TENANT, "status": "suspended"}


def test_not_for_a_suspended_client(db, client, service):
    db.rows("tenants")[0]["status"] = "suspended"
    assert _on(client).status_code == 400 and service.calls == []


def test_switching_off_never_forgets_the_company_when_the_database_is_down(db, client, service, monkeypatch):
    _on(client)
    config_dynamic._CACHE.clear()

    def down(*_a, **_k):
        raise config_dynamic.SettingReadError("down")
    monkeypatch.setattr(sa, "get_setting_strict", down)
    assert client.patch(URL, json={"enabled": False}).status_code == 502
    assert _saved(db)["enabled"] is True and _saved(db)["owner_username"] == f"t-{TENANT}"


# ---------- who sees it and who can open it ----------

def test_a_client_cannot_read_or_change_the_switch_in_their_own_settings():
    """It names the login the owner is signed in as: writing it could open another client's salaries and selfies."""
    from app.routes import app_settings
    assert app_settings._operator_only(sa.SETTINGS_KEY)  # GET /settings/ leaves these out
    with pytest.raises(HTTPException) as err:
        asyncio.run(app_settings.update_settings(
            app_settings.SettingsUpdate(updates={sa.SETTINGS_KEY: '{"enabled": true}'}), SimpleNamespace(), OWNER, {}))
    assert err.value.status_code == 403


def test_only_the_owner_sees_the_row(db, client, service):
    assert sa.with_feature(["whatsapp"], OWNER) == ["whatsapp"]  # not switched on
    _on(client)
    assert sa.with_feature(["whatsapp"], OWNER) == ["whatsapp", "staff_attendance"]
    assert sa.with_feature(["whatsapp"], {**OWNER, "role": "caller"}) == ["whatsapp"]
    assert sa.with_feature(["whatsapp"], {**OWNER, "acting_admin": True}) == ["whatsapp"]
    # a stored feature cannot force the row on
    assert sa.with_feature(["whatsapp", "staff_attendance"], {**OWNER, "tenant_id": OTHER}) == ["whatsapp"]


def _link(ctx):
    return routes.open_link(SimpleNamespace(headers={}), SimpleNamespace(add_task=lambda *a: None), ctx)


def test_owner_gets_a_one_time_link_for_their_own_company(db, client, service):
    _on(client)
    urls = {_link(OWNER)["url"] for _ in range(2)}
    assert len(urls) == 2  # every link is different
    u = urlparse(urls.pop())
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    assert (u.netloc, u.path, q["u"]) == ("attendance.example.com", "/sso", f"t-{TENANT}")
    assert q["sig"] == hmac.new(b"s" * 40, f"{q['u']}.{q['exp']}.{q['n']}.{TENANT}".encode(), hashlib.sha256).hexdigest()


@pytest.mark.parametrize("ctx,code", [
    ({**OWNER, "role": "caller"}, 403),
    ({**OWNER, "acting_admin": True}, 403),   # Anril staff looking in: never signed in as the owner
    ({**OWNER, "tenant_id": OTHER}, 404),     # not switched on for that client
])
def test_nobody_else_gets_a_link(db, client, service, ctx, code):
    _on(client)
    with pytest.raises(HTTPException) as err:
        _link(ctx)
    assert err.value.status_code == code


# ---------- WhatsApp messages ----------

def _change(number, field="messages"):
    return {"field": field, "value": {"metadata": {"phone_number_id": number}, "messages": [{"id": "m", "from": "91"}]}}


def _body(*changes):
    return {"entry": [{"id": "w", "changes": list(changes)}]}


def test_only_messages_to_the_attendance_number_are_taken(db, client, service):
    _on(client)
    kept = [_change(MAIN_NUMBER), _change(STAFF_NUMBER, "history")]
    assert sa.take(_body(_change(STAFF_NUMBER), *kept), TENANT) == (True, _body(*kept))


@pytest.mark.parametrize("tenant", [TENANT, OTHER])
def test_nothing_is_taken_when_it_is_off(db, tenant):
    payload = _body(_change(STAFF_NUMBER))
    assert sa.take(payload, tenant) == (False, payload)


@pytest.mark.parametrize("bad", [[], {"entry": None}, {"entry": [1]}, {"entry": [{"changes": [None, {"field": "messages", "value": None}]}]}])
def test_a_strange_body_is_left_alone(db, client, service, bad):
    _on(client)
    assert sa.take(bad, TENANT) == (False, bad)


def _post_webhook(monkeypatch, body: bytes, good_signature=True):
    async def read():
        return body
    monkeypatch.setattr(webhook, "verify_meta_signature", lambda *_a, **_k: good_signature)
    monkeypatch.setattr(webhook.wa_windows, "note_inbound", lambda *a, **k: pytest.fail("reached Anril's own handling"))
    added = []
    monkeypatch.setattr(sa, "hand_over", lambda *args: added.append(args))
    tasks = SimpleNamespace(add_task=lambda *a: pytest.fail("Anril handled it"))
    asyncio.run(webhook.whatsapp_webhook(SimpleNamespace(body=read, headers={"x-hub-signature-256": "sha256=abc"}), tasks))
    return added


def test_webhook_passes_the_exact_body_on_and_anril_does_not_handle_it(db, client, service, monkeypatch):
    _on(client)
    body = json.dumps(_body(_change(STAFF_NUMBER)), indent=3).encode()
    assert _post_webhook(monkeypatch, body) == [(body, "sha256=abc", TENANT)]


def test_webhook_never_forwards_a_body_with_a_bad_signature(db, client, service, monkeypatch):
    _on(client)
    assert _post_webhook(monkeypatch, json.dumps(_body(_change(STAFF_NUMBER))).encode(), good_signature=False) == []


def _forward(monkeypatch, answers):
    seen, waits = [], []

    def handler(request):
        seen.append(request)
        answer = answers[len(seen) - 1]
        if answer is None:
            raise httpx.ConnectError("down")
        return httpx.Response(answer)

    async def no_wait(seconds):
        waits.append(seconds)
    real = httpx.AsyncClient
    monkeypatch.setattr(sa.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(sa.asyncio, "sleep", no_wait)
    return asyncio.run(sa.forward(b'{"a": 1}', "sha256=abc", TENANT)), seen, waits


def test_forward_retries_then_succeeds(db, monkeypatch):
    ok, seen, waits = _forward(monkeypatch, [None, 503, 200])
    assert ok is True and waits == [10, 20]
    assert seen[-1].content == b'{"a": 1}' and seen[-1].headers["X-Hub-Signature-256"] == "sha256=abc"


def test_forward_does_not_retry_a_refused_signature(db, monkeypatch):
    ok, seen, _ = _forward(monkeypatch, [401])
    assert ok is False and len(seen) == 1


def test_a_new_whatsapp_token_is_passed_on_once(db, client, service):
    """Several places save the client's token (connect, reconnect, console, onboarding), so the change is noticed on use."""
    _on(client)
    n = len(service.calls)
    sa.sync_token(TENANT)
    assert len(service.calls) == n  # unchanged: no call
    next(r for r in db.rows("app_settings") if r["key"] == "meta_access_token")["value"] = "token-two-" + "y" * 20
    config_dynamic._CACHE.clear()
    sa.sync_token(TENANT)
    sa.sync_token(TENANT)
    assert len(service.calls) == n + 1
    assert service.calls[-1][1] == {"anril_business_id": TENANT, "wa_token": "token-two-" + "y" * 20, "waba_id": WABA}


def test_a_switch_changed_during_the_token_hand_over_is_kept(db, client, service, monkeypatch):
    _on(client)
    next(r for r in db.rows("app_settings") if r["key"] == "meta_access_token")["value"] = "token-two-" + "y" * 20
    config_dynamic._CACHE.clear()

    def off_meanwhile(body, timeout):
        sa._save_config(TENANT, {**sa.get_config(TENANT), "enabled": False})
        return {}
    monkeypatch.setattr(sa, "_partner_call", off_meanwhile)
    sa.sync_token(TENANT)
    assert _saved(db)["enabled"] is False


def test_a_hanging_service_is_not_asked_for_every_message(db, client, service, monkeypatch):
    _on(client)
    next(r for r in db.rows("app_settings") if r["key"] == "meta_access_token")["value"] = "token-two-" + "y" * 20
    config_dynamic._CACHE.clear()
    tried = []

    def down(body, timeout):
        tried.append(timeout)
        raise sa.AttendanceError("down")
    monkeypatch.setattr(sa, "_partner_call", down)
    sa.sync_token(TENANT)
    sa.sync_token(TENANT)
    assert tried == [5]
