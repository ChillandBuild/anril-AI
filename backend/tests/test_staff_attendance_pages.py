"""Staff Attendance over HTTP: which login may open and change what (routes/staff_attendance.py), and the pages staff open from
WhatsApp without a login (routes/attendance_public.py). What the actions do is tested in tests/staff_attendance/."""
import base64
import io
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.main import app, limiter
from app.routes import attendance_public
from app.routes import staff_attendance as routes
from app.staff_attendance import access, clock, links, officeqr, selfies, staffview, wa
from app.staff_attendance import db as att
from tests.staff_attendance import pgtest
from tests.test_staff_attendance import OTHER, TENANT, _on, client, db  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer (ATTENDANCE_TEST_DATABASE_URL)")

PANEL, PUBLIC = "/api/v1/staff-attendance", "/api/v1/public/attendance"
NOW = clock.unix_at("2027-01-20", "09:20")  # a Wednesday
HERE = {"lat": 11.0169, "lng": 76.9559, "accuracy": 10}
ROLES = {"owner": "u1", "hr": "u-hr", "branch_manager": "u-bm"}
NEEDS = {**{f"page/{name}": needs for name, (needs, _show) in routes.PAGES.items()},
         **{f"do/{name}": needs for name, (needs, _act) in routes.ACTIONS.items()}}


@pytest.fixture
def co(db, client, monkeypatch):  # noqa: F811
    """Kelir with an Owner, HR and a manager of the North office; one person in each of its two offices."""
    c = SimpleNamespace(at=NOW, out=[], photos={}, client=client, db=db)
    monkeypatch.setattr(clock, "now", lambda: c.at)
    monkeypatch.setattr(wa, "_deliver", lambda _company, payload: c.out.append(payload) or True)
    store = SimpleNamespace(upload=lambda path, photo, _o: c.photos.__setitem__(path, photo), download=lambda path: c.photos[path])
    monkeypatch.setattr(selfies, "_store", lambda: store)
    monkeypatch.setattr(links, "BASE", "https://anril.example.com")
    monkeypatch.setattr(attendance_public, "_visits", attendance_public._SlidingWindow(3000, 60))
    monkeypatch.setattr(limiter, "enabled", False)
    assert _on(client, owner_whatsapp="919800000000").status_code == 200
    c.id = att.company_by_tenant(TENANT)["id"]
    c.north, c.south = (att.add_branch(c.id, {"name": n, "lat": 11.0168, "lng": 76.9558}) for n in ("North", "South"))
    for phone, name, office in (("919800000001", "Asha", c.north), ("919800000002", "Selvi", c.south)):
        att.add_staff(c.id, {"phone": phone, "name": name, "branch_id": office, "joined_on": "2027-01-01", "lang": "en", "consent_at": 1})
    c.asha, c.selvi = (att.staff_by_phone_any(c.id, p) for p in ("919800000001", "919800000002"))
    att.add_user(c.id, {"name": "Hema", "role": "hr", "anril_user_id": "u-hr"})
    att.add_user(c.id, {"name": "Mano", "role": "branch_manager", "branch_id": c.north, "anril_user_id": "u-bm"})
    for user_id, name, role in (("u1", "Olga", "owner"), ("u-hr", "Hema", "telecaller"), ("u-bm", "Mano", "telecaller"), ("u-new", "Nila", "telecaller")):
        db.rows("tenant_users").append({"tenant_id": TENANT, "user_id": user_id, "full_name": name, "role": role})
    db.rows("tenant_users").append({"tenant_id": OTHER, "user_id": "u-else", "full_name": "Else", "role": "owner"})

    def login(role: str | None = "owner", **over):
        who = {"tenant_id": TENANT, "user_id": ROLES.get(role, role), "role": "owner" if role == "owner" else "telecaller", **over}
        app.dependency_overrides[get_current_user] = lambda: {"user_id": who["user_id"]}
        app.dependency_overrides[get_tenant_and_role] = lambda: who
    c.login = login
    login()
    yield c
    for dependency in (get_current_user, get_tenant_and_role):
        app.dependency_overrides.pop(dependency, None)


def _do(co, action, /, **body):
    return co.client.post(f"{PANEL}/do/{action}", json=body)


def _call(co, what, query=""):
    return co.client.get(f"{PANEL}/{what}{query}") if what.startswith("page/") else co.client.post(f"{PANEL}/{what}", json={})


# ---------- the client's own page ----------

@pytest.mark.parametrize("role", list(ROLES))
def test_every_page_and_change_asks_for_its_right(co, role):
    co.login(role)
    for what, needs in NEEDS.items():
        status = _call(co, what).status_code
        if needs in access.CAN[role]:
            assert status in (200, 400, 404), (role, what, status)
        else:
            assert status == 403, (role, what, status)


@pytest.mark.parametrize("who", [
    {"role": "u-new"},                                           # in the client's team, but given no attendance role
    {"role": "u-else", "tenant_id": OTHER},                      # another client
    {"role": "u-hr", "tenant_id": OTHER},
    {"role": "owner", "acting_admin": "admin-1"},                # Anril's own team looking in on the client
])
def test_nobody_else_gets_anything(co, who):
    role = who.pop("role")
    co.login(role, **who)
    for what in [*NEEDS, "page/nothing"]:
        assert _call(co, what).status_code in (403, 404), what
    for path in ("me", "file/excel?from=2027-01-01", "file/excel?type=salary&month=2027-01", "file/staff-template", "file/roster-template", "selfie/1"):
        assert co.client.get(f"{PANEL}/{path}").status_code == 403, path
    assert co.client.post(f"{PANEL}/import/staff", files={"file": ("a.csv", b"Name,Phone")}).status_code == 403
    assert co.client.post(f"{PANEL}/import/staff/confirm", json={"rows": []}).status_code == 403
    assert co.client.post(f"{PANEL}/drive/connect").status_code == 403


def test_without_a_login():
    assert TestClient(app).get(f"{PANEL}/me").status_code in (401, 403)
    assert TestClient(app).post(f"{PANEL}/do/staff-add", json={}).status_code in (401, 403)


def test_switched_off_or_suspended_closes_it(co):
    assert co.client.get(f"{PANEL}/me").status_code == 200
    att.set_company(co.id, {"status": "suspended"})
    assert co.client.get(f"{PANEL}/me").status_code == 403


def test_me(co):
    me = co.client.get(f"{PANEL}/me").json()
    assert (me["role"], me["company"], me["today"]) == ("owner", "Kelir", "2027-01-20")
    assert [o["name"] for o in me["offices"]] == ["North", "South"] and "salary" in me["can"]
    co.login("branch_manager")
    me = co.client.get(f"{PANEL}/me?office={co.south}").json()
    assert [o["name"] for o in me["offices"]] == ["North"] and me["office"] is None and "salary" not in me["can"]


def test_a_branch_manager_only_reaches_their_own_office(co):
    co.login("branch_manager")
    assert _do(co, "staff-team", id=co.asha["id"], team="Sales").status_code == 200
    refused = _do(co, "staff-team", id=co.selvi["id"], team="Sales")
    assert refused.status_code == 400 and refused.json()["detail"] == "Person not found."
    for query in ("", f"?office={co.south}"):
        shown = json.dumps(_call(co, "page/staff", query).json())
        assert "Asha" in shown and "Selvi" not in shown


def test_the_owner_picks_an_office(co):
    shown = json.dumps(_call(co, "page/today", f"?office={co.south}").json()["people"])
    assert "Selvi" in shown and "Asha" not in shown


def test_salary_switched_off_is_closed_for_the_owner_too(co):
    att.save_settings(co.id, {"salary_on": 0})
    assert _call(co, "page/salary").status_code == 403 and _do(co, "salary-month", month="2026-12").status_code == 403
    assert co.client.get(f"{PANEL}/file/excel?type=salary&month=2026-12").status_code == 403
    assert "salary" not in co.client.get(f"{PANEL}/me").json()["can"]


def test_a_change_answers_or_says_what_is_wrong(co):
    res = _do(co, "staff-add", name="Chitra", phone="98000 00003", branch_id=co.north, field_staff=True, weekly_off=None)
    assert res.json() == {"ok": True, "welcome": "sent"}
    assert (att.staff_by_phone_any(co.id, "919800000003")["field_staff"], co.out[0]["to"]) == (1, "919800000003")
    res = _do(co, "staff-add", name="", phone="9800000004")
    assert (res.status_code, res.json()["detail"]) == (400, "Please type a name.")
    assert _do(co, "staff-add", name={"a": 1}).status_code == 400
    assert _do(co, "nothing").status_code == 404


def test_only_the_clients_own_team_members_get_a_role(co):
    assert _do(co, "user-add", name="X", role="hr", anril_user_id="u-else").status_code == 400
    assert _do(co, "user-add", name="Nila", role="hr", anril_user_id="u-new").status_code == 200
    co.login("u-new")
    assert co.client.get(f"{PANEL}/me").json()["role"] == "hr"


# ---------- files ----------

def test_excel_files(co):
    res = co.client.get(f"{PANEL}/file/excel?type=daily&from=2027-01-01&to=2027-01-20")
    assert res.status_code == 200 and res.content[:2] == b"PK" and res.headers["cache-control"] == "no-store"
    assert res.headers["content-disposition"] == 'attachment; filename="attendance-daily-2027-01-01-to-2027-01-20.xlsx"'
    assert co.client.get(f"{PANEL}/file/excel?from=2027-01-01&to=2027-03-04").status_code == 400   # 63 days
    assert co.client.get(f"{PANEL}/file/excel?from=2027-01-01&to=2027-03-03").status_code == 200   # 62
    for bad in ("", "?from=2027-02-01&to=2027-01-01", "?from=x", "?type=salary&month=2027-13"):
        assert co.client.get(f"{PANEL}/file/excel{bad}").status_code == 400, bad
    salary = co.client.get(f"{PANEL}/file/excel?type=salary&month=2026-12")
    assert salary.content[:2] == b"PK" and 'filename="salary-2026-12.xlsx"' in salary.headers["content-disposition"]
    co.login("branch_manager")
    for kind in ("type=salary&month=2027-01", "type=log&from=2027-01-01"):
        assert co.client.get(f"{PANEL}/file/excel?{kind}").status_code == 403


def test_importing_staff_and_the_roster(co):
    template = co.client.get(f"{PANEL}/file/staff-template")
    assert template.content[:2] == b"PK"
    csv = "Name,Phone,Branch\nChitra,9800000003,North\nBad,12,North\n".encode()
    seen = co.client.post(f"{PANEL}/import/staff", files={"file": ("staff.csv", csv)}).json()
    assert [bool(p["errors"]) for p in seen["people"]] == [False, True] and att.staff_by_phone_any(co.id, "919800000003") is None
    done = co.client.post(f"{PANEL}/import/staff/confirm", json={"rows": seen["rows"], "file": seen["file"]})
    assert done.json() == {"ok": True, "added": 1, "skipped": 1}
    chitra = att.staff_by_phone_any(co.id, "919800000003")
    assert chitra["welcome"] == "sent" and [m["to"] for m in co.out] == ["919800000003"]  # sent after the answer
    roster = co.client.get(f"{PANEL}/file/roster-template?week=2027-01-20")
    assert 'filename="roster-2027-01-18.xlsx"' in roster.headers["content-disposition"]
    back = co.client.post(f"{PANEL}/import/roster?week=2027-01-18", files={"file": ("roster.xlsx", roster.content)})
    assert back.json()["ok"] is True
    big = co.client.post(f"{PANEL}/import/staff", files={"file": ("big.csv", b"x" * (routes.MAX_FILE + 1))})
    assert big.status_code == 413


# ---------- what staff open from WhatsApp ----------

def _link(co, kind, minutes=2, staff=None):
    token = f"{kind}-{'t' * 24}-{co.at}"
    att.add_link(token, co.id, (staff or co.asha)["id"], kind, co.at + minutes * 60)
    return token


def _photo():
    out = io.BytesIO()
    Image.new("RGB", (240, 320), "gray").save(out, "JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


def test_checking_in(co):
    token = _link(co, "in")
    page = co.client.get(f"{PUBLIC}/check/{token}")
    assert page.json()["state"] == "open" and page.headers["cache-control"] == "no-store"
    assert co.client.post(f"{PUBLIC}/check/{token}/place", json=HERE).json()["state"] == "inside"
    done = co.client.post(f"{PUBLIC}/check/{token}", json={**HERE, "photo": _photo(), "readings": 5}).json()
    assert done["ok"] is True
    mark, = att.marks_of_day(co.id, co.asha["id"], "2027-01-20")
    assert (mark["kind"], mark["at"], bool(co.photos)) == ("in", NOW, True)
    assert co.client.get(f"{PUBLIC}/check/{token}").json()["state"] == "used"
    # its selfie: the owner and their own manager see it, nobody else
    photo = co.client.get(f"{PANEL}/selfie/{mark['id']}")
    assert photo.content[:2] == b"\xff\xd8" and photo.headers["cache-control"] == "private, no-store"  # not kept on a shared PC
    other = att.add_mark(co.id, {**mark, "staff_id": co.selvi["id"]})
    co.login("branch_manager")
    assert [co.client.get(f"{PANEL}/selfie/{i}").status_code for i in (mark["id"], other)] == [200, 404]
    co.login("u-new")
    assert co.client.get(f"{PANEL}/selfie/{mark['id']}").status_code == 403


@pytest.mark.parametrize("body", [b"", b"[]", b"null", b"{", b"[" * 5000, b"\xff\xfe", b'"x"'])
def test_a_strange_body_is_refused_and_uses_nothing_up(co, body):
    token = _link(co, "in")
    for path in ("", "/place"):
        res = co.client.post(f"{PUBLIC}/check/{token}{path}", content=body)
        assert res.status_code == 400 and "Send Hi" in res.json()["detail"]
    assert co.client.get(f"{PUBLIC}/check/{token}").json()["state"] == "open"


def test_too_big_is_cut_off(co):
    token = _link(co, "in")
    assert co.client.post(f"{PUBLIC}/check/{token}", content=b" " * (attendance_public.MAX_PAGE + 1)).status_code == 413
    assert co.client.post(f"{PUBLIC}/check/{token}/place", content=b" " * (attendance_public.MAX_FORM + 1)).status_code == 413


def test_a_made_up_or_used_link_is_answered_before_its_body_is_read(co):
    for token in ("not-a-link", _link(co, "in"), _link(co, "leave")):
        if token != "not-a-link":
            att.use_link(token, clock.now())
        for path in ("check", "leave"):
            res = co.client.post(f"{PUBLIC}/{path}/{token}", content=b" " * (attendance_public.MAX_PAGE + 1))
            assert res.status_code == 200 and res.json()["ok"] is False  # not 413: the body was never read


def test_asking_for_leave(co):
    token = _link(co, "leave", 5)
    assert co.client.get(f"{PUBLIC}/leave/{token}").json()["state"] == "open"
    form = {"type": att.leave_types(co.id)[0]["name"], "from_day": "2027-01-25", "to_day": "2027-01-25", "reason": "Function"}
    page = co.client.post(f"{PUBLIC}/leave/{token}", json=form).json()
    assert page["ok"] is True, page
    assert len(att.leaves(co.id, staff_id=co.asha["id"])) == 1


def test_my_attendance_needs_the_session(co):
    att.save_settings(co.id, {"staff_dash_on": 1})
    token = _link(co, "dash", 5)
    assert co.client.get(f"{PUBLIC}/me").status_code == 401
    assert co.client.get(f"{PUBLIC}/me/open/{token}").json()["state"] == "ready"
    session = co.client.post(f"{PUBLIC}/me/open/{token}").json()["session"]
    assert session and co.client.post(f"{PUBLIC}/me/open/{token}").json()["session"] is None  # once
    head = {"X-Staff-Session": session}
    home = co.client.get(f"{PUBLIC}/me?month=2027-01&day=2027-01-20", headers=head).json()
    assert (home["name"], home["month"]) == ("Asha", "2027-01") and "Selvi" not in json.dumps(home)
    assert co.client.post(f"{PUBLIC}/me/leave", headers=head).json()["url"].startswith("https://anril.example.com/attendance/l/")
    mark = att.add_mark(co.id, {"staff_id": co.selvi["id"], "kind": "in", "shift_day": "2027-01-20", "at": NOW, "status": "Present", "selfie_file": "x/y/z.jpg"})
    assert co.client.get(f"{PUBLIC}/me/selfie/{mark}", headers=head).status_code == 404  # someone else's
    for bad in ("x", session[:-2] + "AA"):
        assert co.client.get(f"{PUBLIC}/me", headers={"X-Staff-Session": bad}).status_code == 401
    co.at += staffview.SESSION_MIN * 60 + 1
    assert co.client.get(f"{PUBLIC}/me", headers=head).status_code == 401


def test_the_office_screen(co):
    company, office = att.company_by_id(co.id), att.branch(co.id, co.north)
    token = officeqr.screen_url(company, office).rsplit("/", 1)[1]
    assert co.client.get(f"{PUBLIC}/screen/{token}").json()["state"] == "off"
    att.set_branch(co.id, co.north, {"qr_on": 1})
    shown = co.client.get(f"{PUBLIC}/screen/{token}").json()
    assert shown["state"] == "on" and len(shown["code"]) == 6 and "qr_secret" not in json.dumps(shown)
    assert _do(co, "office-screen", id=co.north).status_code == 200
    for old in (token, "", "x", f"{co.south}-x", "99999999999999999999-x", "٣-x"):
        assert old == "" or co.client.get(f"{PUBLIC}/screen/{old}").json()["state"] == "old", old


def test_a_whole_office_arrives_at_once(co, monkeypatch):
    """300 people behind one office address: Anril's usual 200 a minute must not stop them."""
    monkeypatch.setattr(limiter, "enabled", True)
    token = _link(co, "in")
    assert {co.client.get(f"{PUBLIC}/check/{token}").status_code for _ in range(230)} == {200}


def test_not_on_a_server_without_the_database(co, monkeypatch):
    from app.staff_attendance import pg
    monkeypatch.setattr(pg, "configured", lambda: False)
    assert co.client.get(f"{PUBLIC}/check/{'t' * 24}").status_code == 404


def test_a_month_out_of_range_is_this_month_or_refused_not_a_crash(co):
    att.save_settings(co.id, {"staff_dash_on": 1})
    session = co.client.post(f"{PUBLIC}/me/open/{_link(co, 'dash', 5)}").json()["session"]
    raw = TestClient(app, raise_server_exceptions=False)
    mine = raw.get(f"{PUBLIC}/me?month=9999-12&day=9999-12-31", headers={"X-Staff-Session": session})
    assert mine.status_code == 200
    assert raw.get(f"{PANEL}/file/excel?type=salary&month=9999-12").status_code == 400
    assert raw.get(f"{PANEL}/file/excel?type=monthly&from=9999-12-01&to=9999-12-31").status_code == 400


def test_deleted_on_the_roles_page_is_off_on_whatsapp_too(co, monkeypatch):
    from app.routes import rbac as rbac_routes
    from app.staff_attendance import employer
    monkeypatch.setattr(rbac_routes, "get_supabase", lambda: co.db)
    monkeypatch.setattr(rbac_routes, "record_audit_event", lambda *_a, **_k: None)
    hr = att.user_by_login(co.id, "u-hr")
    att.update_user(co.id, hr["id"], {"phone": "919811111111"})
    for i, m in enumerate(co.db.rows("tenant_users")):
        m.setdefault("id", f"tu-{i}")
    assert co.client.delete("/api/v1/rbac/users/u-hr").status_code == 200
    assert att.user_by_login(co.id, "u-hr")["active"] == 0
    assert employer.who(att.company_by_id(co.id), "919811111111") is None
