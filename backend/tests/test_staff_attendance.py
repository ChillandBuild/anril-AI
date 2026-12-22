"""Staff Attendance (its own row in the main menu; NOT the telecallers' Team > Attendance): the switch, who may open it,
and taking staff messages out of the webhook. The feature itself is tested in tests/staff_attendance/.

Example: the operator switches it on for Kelir with a spare number. Staff messages to that number go to attendance (never
to leads or the AI), and only Kelir's owner and the people they gave a role see the menu row.
"""
import asyncio
import json
from types import SimpleNamespace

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
from app.staff_attendance import db as att
from app.staff_attendance import inbound, templates
from tests.fake_supabase import FakeSupabase
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer (ATTENDANCE_TEST_DATABASE_URL)")

TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER = "aaaaaaaa-0000-0000-0000-000000000002"
MAIN_NUMBER, STAFF_NUMBER, WABA = "111111111111111", "222222222222222", "333333333333333"
TOKEN = "token-one-" + "x" * 20
URL = f"/api/v1/operator/clients/{TENANT}/staff-attendance"
OWNER = {"tenant_id": TENANT, "user_id": "u1", "role": "owner"}


@pytest.fixture
def db(monkeypatch):
    pgtest.empty()
    fake = FakeSupabase()
    fake.rows("tenants").append({"id": TENANT, "name": "Kelir", "status": "active"})
    for num, primary, paused in ((MAIN_NUMBER, True, False), (STAFF_NUMBER, False, True)):
        fake.rows("phone_numbers").append({
            "id": num, "tenant_id": TENANT, "number": "+91" + num[:10], "display_name": None, "meta_phone_number_id": num,
            "role": "primary" if primary else "standby", "paused_outbound": paused, "status": "active",
            "meta_status": "CONNECTED"})
    for key, value in (("meta_access_token", TOKEN), ("meta_waba_id", WABA), ("meta_phone_number_id", MAIN_NUMBER)):
        fake.rows("app_settings").append({"tenant_id": TENANT, "key": key, "value": value})
    monkeypatch.setattr("app.db.supabase.get_supabase", lambda: fake)
    for module in (sa, routes, operator_routes, webhook, numbers_routes):
        monkeypatch.setattr(module, "get_supabase", lambda: fake)
    monkeypatch.setattr(routes, "record_audit_event", lambda _db, **kw: fake.rows("audit").append(kw))
    monkeypatch.setattr(operator_routes, "record_audit_event", lambda _db, **kw: None)
    monkeypatch.setattr(config_dynamic, "_CACHE", {})
    monkeypatch.setattr(templates, "_call", lambda *a, **kw: pytest.fail("switching must send nothing to Meta"))
    return fake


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


def test_only_the_anril_team_can_switch_it(db):
    assert TestClient(app).patch(URL, json={"enabled": True}).status_code in (401, 403)
    assert att.companies() == []


def test_switching_on_makes_the_company_and_saves(db, client):
    res = _on(client, owner_whatsapp="+91 98000 00000")
    assert res.status_code == 200 and res.json() == {"enabled": True, "phone_number_id": STAFF_NUMBER}
    company = att.company_by_tenant(TENANT)
    assert (company["name"], company["phone_number_id"], company["status"]) == ("Kelir", STAFF_NUMBER, "active")
    assert (company["summary_to"], company["owner_to"], company["wa_number"]) == ("919800000000", "919800000000", "912222222222")
    assert company["staff_salary_on"] == 0  # staff see their salary only once the client switches it on
    owner, = att.users(company["id"])
    assert (owner["role"], owner["phone"], owner["anril_user_id"]) == ("owner", "919800000000", None)
    assert len(att.leave_types(company["id"])) == 5 and att.default_shift(company["id"])["name"] == "General"
    assert templates.status_of(company) == {}  # sent only from Templates > Set up templates
    sa.templates_sent(TENANT, ["staff_welcome", "not_ours"])
    assert templates.status_of(att.company_by_tenant(TENANT)) == {"staff_welcome": "PENDING"}
    assert db.rows("audit")[0]["action"] == "operator.staff_attendance_updated"
    assert client.get(URL).json()["made_before"] is True
    assert TOKEN not in json.dumps(_saved(db)) + res.text + json.dumps(db.rows("audit")) + json.dumps(company)


@pytest.mark.parametrize("over,word", [
    ({"phone_number_id": MAIN_NUMBER}, "main number"),   # customers write there
    ({"phone_number_id": "999"}, "does not belong"),
    ({"phone_number_id": None}, "Pick"),
    ({"owner_whatsapp": "98000 00000"}, "country code"),
])
def test_refuses_a_wrong_number(db, client, over, word):
    res = _on(client, **over)
    assert res.status_code == 400 and word in res.json()["detail"]
    assert _saved(db) is None and att.companies() == []


def test_the_main_number_is_known_by_its_role(db, client):
    """is_primary is not the marker, and the default-sender setting may be empty."""
    db.rows("app_settings")[:] = [r for r in db.rows("app_settings") if r["key"] != "meta_phone_number_id"]
    res = _on(client, phone_number_id=MAIN_NUMBER)
    assert res.status_code == 400 and "main number" in res.json()["detail"]


@pytest.mark.parametrize("change", [{"paused_outbound": False}, {"role": "primary"}])
def test_anril_cannot_start_sending_on_the_attendance_number(db, client, change):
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


def test_the_attendance_number_cannot_be_deleted(db, client):
    """Without its row Anril can't tell whose messages they are, and every check-in would be dropped."""
    from uuid import UUID
    db.rows("phone_numbers")[1]["id"] = str(UUID(int=5))
    _on(client)
    with pytest.raises(HTTPException) as err:
        asyncio.run(numbers_routes.delete_phone_number(number_id=UUID(int=5), tenant_id=TENANT, _ctx={}))
    assert err.value.status_code == 400 and len(db.rows("phone_numbers")) == 2


def test_codes_alerts_and_replies_never_go_from_the_attendance_number(db, client):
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


def test_customers_are_never_lost_when_the_number_becomes_the_main_one(db, client):
    _on(client)
    next(r for r in db.rows("app_settings") if r["key"] == "meta_phone_number_id")["value"] = STAFF_NUMBER
    config_dynamic._CACHE.clear()
    payload = _body(_change(STAFF_NUMBER))
    assert sa.take(payload, TENANT) == ([], payload)
    # and Anril sends and answers on it again, like on any main number
    from app.services import number_jobs
    from app.services.outbound_router import reply_number_for
    row = next(r for r in db.rows("phone_numbers") if r["meta_phone_number_id"] == STAFF_NUMBER)
    row["meta_status"] = "CONNECTED"
    assert not sa.is_attendance_number(TENANT, STAFF_NUMBER)
    assert number_jobs.send_block_reason(row) != "Used for Staff Attendance"
    assert reply_number_for(db, TENANT, STAFF_NUMBER) == STAFF_NUMBER


def test_refuses_a_number_anril_still_sends_on(db, client):
    db.rows("phone_numbers")[1]["paused_outbound"] = False
    res = _on(client)
    assert res.status_code == 400 and "Pause" in res.json()["detail"] and att.companies() == []


def test_refuses_a_number_meta_does_not_show_as_connected(db, client):
    """Staff would write to it and never get an answer."""
    db.rows("phone_numbers")[1]["meta_status"] = "DISCONNECTED"
    res = _on(client)
    assert res.status_code == 400 and "connected" in res.json()["detail"] and att.companies() == []


def test_nothing_is_made_or_saved_when_a_step_fails(db, client, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("down")
    monkeypatch.setattr(att, "add_user", broken)
    assert _on(client).status_code == 502
    assert _saved(db) is None and att.companies() == []


def test_switching_off_pauses_and_on_again_keeps_everything(db, client):
    _on(client)
    cid = att.company_by_tenant(TENANT)["id"]
    att.save_settings(cid, {"summary_morning": "09:00"})
    res = client.patch(URL, json={"enabled": False})
    assert res.status_code == 200 and res.json()["enabled"] is False
    assert att.company_by_tenant(TENANT)["status"] == "suspended"
    _on(client, owner_whatsapp="919800000099")  # only used when the company is made
    company = att.company_by_tenant(TENANT)
    assert (company["id"], company["status"], company["summary_morning"], company["summary_to"]) == (cid, "active", "09:00", "")
    assert [c["new_value"] for c in reversed(att.changes(cid))] == ["active", "suspended", "active"]


def test_two_switches_at_once_make_one_company(db, client):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: sa.switch_on(TENANT, "Kelir", STAFF_NUMBER, None), range(4)))
    assert len(att.companies()) == 1 and len(att.users(1)) == 1


def test_cannot_switch_on_before_the_server_is_set_up(db, client, monkeypatch):
    monkeypatch.setattr(sa.pg, "configured", lambda: False)
    body = client.get(URL).json()
    assert body["ready"] is False and body["made_before"] is False
    assert _on(client).status_code == 400 and att.companies() == []


def test_suspending_the_client_pauses_attendance(db, client):
    _on(client)
    url = f"/api/v1/operator/clients/{TENANT}/status"
    assert client.patch(url, json={"status": "suspended"}).json()["attendance_told"] is True
    assert att.company_by_tenant(TENANT)["status"] == "suspended"
    client.patch(url, json={"status": "active"})
    assert att.company_by_tenant(TENANT)["status"] == "active"
    client.patch(URL, json={"enabled": False})
    client.patch(url, json={"status": "suspended"})
    client.patch(url, json={"status": "active"})
    assert att.company_by_tenant(TENANT)["status"] == "suspended"  # switched off stays off


def test_a_failed_suspend_is_shown_and_can_be_repeated(db, client, monkeypatch):
    _on(client)
    url = f"/api/v1/operator/clients/{TENANT}/status"
    with monkeypatch.context() as broken:
        broken.setattr(sa, "_set_status", lambda *_a: 1 / 0)
        res = client.patch(url, json={"status": "suspended"})
    assert res.status_code == 200 and res.json()["attendance_told"] is False
    assert client.patch(url, json={"status": "suspended"}).json()["attendance_told"] is True
    assert att.company_by_tenant(TENANT)["status"] == "suspended"


def test_not_for_a_suspended_client(db, client):
    db.rows("tenants")[0]["status"] = "suspended"
    assert _on(client).status_code == 400 and att.companies() == []


def test_switching_off_never_forgets_the_company_when_the_database_is_down(db, client, monkeypatch):
    _on(client)
    config_dynamic._CACHE.clear()

    def down(*_a, **_k):
        raise config_dynamic.SettingReadError("down")
    monkeypatch.setattr(sa, "get_setting_strict", down)
    assert client.patch(URL, json={"enabled": False}).status_code == 502
    assert _saved(db)["enabled"] is True and att.company_by_tenant(TENANT)["status"] == "active"


# ---------- who sees it and who can open it ----------

def test_a_client_cannot_read_or_change_the_switch_in_their_own_settings():
    """It is a paid feature, and names the number whose messages are taken out of the chats."""
    from app.routes import app_settings
    assert app_settings._operator_only(sa.SETTINGS_KEY)  # GET /settings/ leaves these out
    with pytest.raises(HTTPException) as err:
        asyncio.run(app_settings.update_settings(
            app_settings.SettingsUpdate(updates={sa.SETTINGS_KEY: '{"enabled": true}'}), SimpleNamespace(), OWNER, {}))
    assert err.value.status_code == 403


def _member(user_id, role="caller", **over):
    return {"tenant_id": TENANT, "user_id": user_id, "role": role, **over}


def test_who_sees_the_row(db, client):
    assert sa.with_feature(["whatsapp"], OWNER) == ["whatsapp"]  # not switched on
    _on(client)
    assert sa.with_feature(["whatsapp"], OWNER) == ["whatsapp", "staff_attendance"]
    assert sa.with_feature(["whatsapp"], _member("u2")) == ["whatsapp"]
    assert sa.with_feature(["whatsapp"], {**OWNER, "acting_admin": True}) == ["whatsapp"]
    # a stored feature cannot force the row on
    assert sa.with_feature(["whatsapp", "staff_attendance"], {**OWNER, "tenant_id": OTHER}) == ["whatsapp"]
    att.add_user(1, {"name": "Priya", "role": "hr", "anril_user_id": "u2"})
    assert sa.with_feature(["whatsapp"], _member("u2")) == ["whatsapp", "staff_attendance"]


def test_the_owner_gets_the_owner_made_with_the_switch(db, client):
    _on(client, owner_whatsapp="919800000000")
    ctx = sa.sign_in(OWNER)
    assert (ctx.user["role"], ctx.user["phone"], ctx.by) == ("owner", "919800000000", "Kelir (Owner)")
    assert sa.sign_in(OWNER).user["id"] == ctx.user["id"] and len(att.users(1)) == 1
    att.update_user(1, ctx.user["id"], {"active": 0, "role": "hr"})  # whatever is stored, Anril's owner is the Owner
    assert sa.sign_in(OWNER).can("users")


def test_nobody_else_can_open_it(db, client):
    _on(client)
    for ctx in ({**OWNER, "acting_admin": True},  # Anril staff looking in: salaries and selfies of a client's staff
                {**OWNER, "tenant_id": OTHER}, _member("u2")):
        assert sa.sign_in(ctx) is None
    client.patch(URL, json={"enabled": False})
    assert sa.sign_in(OWNER) is None


def test_hr_and_branch_managers(db, client):
    _on(client)
    a, b = (att.add_branch(1, {"name": n, "lat": 11.0, "lng": 77.0}) for n in ("A", "B"))
    att.add_user(1, {"name": "Priya", "role": "hr", "anril_user_id": "hr"})
    att.add_user(1, {"name": "Mani", "role": "branch_manager", "anril_user_id": "bm", "branch_id": a})
    hr, bm = sa.sign_in(_member("hr"), office=b), sa.sign_in(_member("bm"), office=b)
    assert hr.can("salary") and not hr.can("settings") and (hr.branch_id, hr.view) == (None, b)
    assert not bm.can("salary") and (bm.branch_id, bm.view) == (a, None)  # own office, whatever is asked
    assert sa.sign_in(_member("hr"), office=999).view is None
    sa.member_removed(TENANT, "hr")  # taken off the team in Anril
    assert sa.sign_in(_member("hr")) is None


# ---------- WhatsApp messages ----------

def _change(number, field="messages"):
    return {"field": field, "value": {"metadata": {"phone_number_id": number}, "messages": [{"id": "m", "from": "91"}]}}


def _body(*changes):
    return {"entry": [{"id": "w", "changes": list(changes)}]}


def test_only_messages_to_the_attendance_number_are_taken(db, client):
    _on(client)
    kept = [_change(MAIN_NUMBER), _change(STAFF_NUMBER, "history")]
    assert sa.take(_body(_change(STAFF_NUMBER), *kept), TENANT) == ([_change(STAFF_NUMBER)["value"]], _body(*kept))


@pytest.mark.parametrize("tenant", [TENANT, OTHER])
def test_nothing_is_taken_when_it_is_off(db, tenant):
    payload = _body(_change(STAFF_NUMBER))
    assert sa.take(payload, tenant) == ([], payload)


@pytest.mark.parametrize("bad", [[], {"entry": None}, {"entry": [1]}, {"entry": [{"changes": [None, {"field": "messages", "value": None}]}]}])
def test_a_strange_body_is_left_alone(db, client, bad):
    _on(client)
    assert sa.take(bad, TENANT) == ([], bad)


def _post_webhook(monkeypatch, body: bytes, good_signature=True):
    async def read():
        return body
    monkeypatch.setattr(webhook, "verify_meta_signature", lambda *_a, **_k: good_signature)
    monkeypatch.setattr(webhook.wa_windows, "note_inbound", lambda *a, **k: pytest.fail("reached Anril's own handling"))
    tasks = []
    asyncio.run(webhook.whatsapp_webhook(SimpleNamespace(body=read, headers={"x-hub-signature-256": "sha256=abc"}),
                                         SimpleNamespace(add_task=lambda *a, **k: tasks.append(a))))
    return tasks


def test_webhook_gives_them_to_attendance_and_anril_does_not_handle_them(db, client, monkeypatch):
    _on(client)
    body = json.dumps(_body(_change(STAFF_NUMBER))).encode()
    assert _post_webhook(monkeypatch, body) == [(inbound.handle, TENANT, [_change(STAFF_NUMBER)["value"]])]


def test_webhook_ignores_a_body_with_a_bad_signature(db, client, monkeypatch):
    _on(client)
    assert _post_webhook(monkeypatch, json.dumps(_body(_change(STAFF_NUMBER))).encode(), good_signature=False) == []


def test_one_bad_message_does_not_stop_the_others(db, client, monkeypatch):
    _on(client)
    seen = []

    def answer(company, message):
        seen.append((company["tenant_id"], message["id"]))
        if message["id"] == "bad":
            raise RuntimeError("bug")
    monkeypatch.setattr(inbound.bot, "handle", answer)
    inbound.handle(TENANT, [{"messages": [{"id": "bad", "from": "91"}, {"id": "ok", "from": "91"}]}, {"statuses": [{"id": "x", "status": "failed"}]}])
    assert seen == [(TENANT, "bad"), (TENANT, "ok")]
    inbound.handle(OTHER, [{"messages": [{"id": "m", "from": "91"}]}])  # no company: nothing happens
    assert len(seen) == 2
