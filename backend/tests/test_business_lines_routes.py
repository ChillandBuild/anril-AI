"""Businesses on one number: the Settings API (routes/business_lines.py)."""
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.routes import business_lines as r
from tests.fake_supabase import FakeSupabase

T, OTHER = "t1", "t2"
CTX = {"tenant_id": T}


@pytest.fixture
def db(monkeypatch):
    fake = FakeSupabase()
    monkeypatch.setattr(r, "get_supabase", lambda: fake)
    return fake


@pytest.fixture
def settings(monkeypatch):
    state: dict = {}
    monkeypatch.setattr(r.config_dynamic, "get_setting",
                        lambda key, fallback=None, tenant_id=None: state.get((tenant_id, key), fallback))
    monkeypatch.setattr(r.config_dynamic, "save_setting",
                        lambda key, value, tenant_id=None: state.__setitem__((tenant_id, key), value))
    return state


def _line(db, name, tenant=T, **kw):
    row = {"blurb": "", "about": "", "position": 0, "active": True, **kw}
    return db.add("business_lines", tenant_id=tenant, name=name, **row)


def _create(name="Saree", blurb="", about=""):
    return r.create_line(r.LineIn(name=name, blurb=blurb, about=about), CTX)


def _code(fn, *a):
    with pytest.raises(HTTPException) as e:
        fn(*a)
    return e.value.status_code


def test_eleventh_line_422(db):
    for i in range(10):
        _create(f"Biz {i}")
    assert _code(_create, "Biz 11") == 422
    assert len(db.rows("business_lines")) == 10


def test_archived_lines_do_not_count_toward_the_cap(db):
    for i in range(10):
        _line(db, f"Old {i}", active=False)
    for i in range(10):
        _create(f"Biz {i}")
    assert len([x for x in db.rows("business_lines") if x["active"]]) == 10


def test_duplicate_name_422_case_and_space_insensitive(db):
    _create("Saree")
    assert _code(_create, " saree ") == 422
    assert _code(_create, "SAREE") == 422
    assert len(db.rows("business_lines")) == 1


def test_name_is_trimmed_on_save(db):
    out = _create("  Saree  ")
    assert out["name"] == "Saree"


def test_name_over_20_422():
    with pytest.raises(ValidationError):
        r.LineIn(name="x" * 21)
    with pytest.raises(ValidationError):
        r.LineIn(name="   ")
    with pytest.raises(ValidationError):
        r.LineIn(name="ok", blurb="b" * 73)
    with pytest.raises(ValidationError):
        r.LineIn(name="ok", about="a" * 4001)


def test_name_over_20_is_http_422(db):
    app = FastAPI()
    app.include_router(r.router, prefix="/bl")
    app.dependency_overrides[r.require_settings_manage] = lambda: CTX
    res = TestClient(app).post("/bl/", json={"name": "x" * 21})
    assert res.status_code == 422
    assert db.rows("business_lines") == []


def test_archived_name_is_revived_not_a_500(db):
    old = _line(db, "Saree", active=False, about="old")
    out = _create("Saree", about="new")
    assert out["id"] == old["id"] and out["active"] is True and out["about"] == "new"
    assert len(db.rows("business_lines")) == 1


def test_list_returns_defaults_and_all_lines(db, settings):
    _line(db, "B", position=2)
    _line(db, "A", position=1)
    _line(db, "Gone", position=3, active=False)
    _line(db, "Other tenant", tenant=OTHER)
    out = r.get_business_lines({**CTX, "role": "owner"})
    assert out["enabled"] is False and out["welcome"] == "Welcome! What are you here for?"
    assert [x["name"] for x in out["lines"]] == ["A", "B", "Gone"]
    assert set(out["lines"][0]) == {"id", "name", "blurb", "about", "position", "active"}


def test_put_settings_saves_both_keys(db, settings):
    out = r.put_settings(r.SettingsIn(enabled=True, welcome="Hi, pick one"), CTX)
    assert settings[(T, "business_lines_enabled")] == "true"
    assert settings[(T, "business_lines_welcome")] == "Hi, pick one"
    assert out == {"enabled": True, "welcome": "Hi, pick one"}
    with pytest.raises(ValidationError):
        r.SettingsIn(enabled=True, welcome="w" * 301)


def test_other_tenant_line_404(db):
    foreign = _line(db, "Theirs", tenant=OTHER)
    assert _code(r.patch_line, foreign["id"], r.LinePatch(name="Mine"), CTX) == 404
    assert _code(r.delete_line, foreign["id"], CTX) == 404
    assert db.rows("business_lines")[0]["name"] == "Theirs" and db.rows("business_lines")[0]["active"] is True


def test_patch_changes_fields_and_position(db):
    ln = _line(db, "Saree")
    out = r.patch_line(ln["id"], r.LinePatch(name="Silk", blurb="b", about="a", position=5), CTX)
    assert (out["name"], out["blurb"], out["about"], out["position"]) == ("Silk", "b", "a", 5)


def test_patch_rename_to_existing_active_name_422(db):
    _line(db, "Saree")
    other = _line(db, "Silk")
    assert _code(r.patch_line, other["id"], r.LinePatch(name=" SAREE "), CTX) == 422


def test_patch_keeping_own_name_is_fine(db):
    ln = _line(db, "Saree")
    assert r.patch_line(ln["id"], r.LinePatch(name="saree", about="x"), CTX)["name"] == "saree"


def test_delete_only_archives(db):
    ln = _line(db, "Saree")
    out = r.delete_line(ln["id"], CTX)
    assert out["active"] is False
    assert len(db.rows("business_lines")) == 1 and db.rows("business_lines")[0]["active"] is False


def test_reactivating_respects_the_cap(db):
    for i in range(10):
        _line(db, f"Biz {i}")
    gone = _line(db, "Archived", active=False)
    assert _code(r.patch_line, gone["id"], r.LinePatch(active=True), CTX) == 422
    assert gone["active"] is False


def test_reactivating_a_duplicate_of_an_active_name_422(db):
    _line(db, "Saree")
    gone = _line(db, "saree ", active=False)
    assert _code(r.patch_line, gone["id"], r.LinePatch(active=True), CTX) == 422


def test_reactivating_works_when_room_and_unique(db):
    gone = _line(db, "Saree", active=False)
    assert r.patch_line(gone["id"], r.LinePatch(active=True), CTX)["active"] is True


def test_lead_patch_sets_and_clears_line(db):
    ln = _line(db, "Saree")
    lead = db.add("leads", tenant_id=T, business_line_id=None)
    r.patch_lead_line(lead["id"], r.LeadLineIn(business_line_id=ln["id"]), CTX)
    assert db.rows("leads")[0]["business_line_id"] == ln["id"]
    r.patch_lead_line(lead["id"], r.LeadLineIn(business_line_id=None), CTX)
    assert db.rows("leads")[0]["business_line_id"] is None


def test_lead_patch_other_tenant_line_400(db):
    foreign = _line(db, "Theirs", tenant=OTHER)
    lead = db.add("leads", tenant_id=T, business_line_id=None)
    assert _code(r.patch_lead_line, lead["id"], r.LeadLineIn(business_line_id=foreign["id"]), CTX) == 400
    assert db.rows("leads")[0]["business_line_id"] is None


def test_lead_patch_archived_line_400(db):
    old = _line(db, "Old", active=False)
    lead = db.add("leads", tenant_id=T, business_line_id=None)
    assert _code(r.patch_lead_line, lead["id"], r.LeadLineIn(business_line_id=old["id"]), CTX) == 400
    assert db.rows("leads")[0]["business_line_id"] is None


def test_lead_patch_other_tenant_lead_404(db):
    ln = _line(db, "Saree")
    lead = db.add("leads", tenant_id=OTHER, business_line_id=None)
    assert _code(r.patch_lead_line, lead["id"], r.LeadLineIn(business_line_id=ln["id"]), CTX) == 404
    assert db.rows("leads")[0]["business_line_id"] is None


def _client(db):
    app = FastAPI()
    app.include_router(r.router, prefix="/bl")
    for dep in (r.require_settings_manage, r.get_tenant_and_role, r.require_leads_manage):
        app.dependency_overrides[dep] = lambda: CTX
    return TestClient(app)


def test_non_uuid_ids_are_422_not_a_postgres_500(db):
    c = _client(db)
    assert c.patch("/bl/not-a-uuid", json={"name": "X"}).status_code == 422
    assert c.delete("/bl/not-a-uuid").status_code == 422
    assert c.patch("/bl/leads/not-a-uuid", json={"business_line_id": None}).status_code == 422
    lead = db.add("leads", tenant_id=T, business_line_id=None)
    assert c.patch(f"/bl/leads/{lead['id']}", json={"business_line_id": "nope"}).status_code == 422


def test_uuid_ids_still_work_over_http(db):
    ln = _line(db, "Saree")
    lead = db.add("leads", tenant_id=T, business_line_id=None)
    c = _client(db)
    assert c.patch(f"/bl/{ln['id']}", json={"blurb": "hi"}).json()["blurb"] == "hi"
    assert c.patch(f"/bl/leads/{lead['id']}", json={"business_line_id": ln["id"]}).status_code == 200
    assert db.rows("leads")[0]["business_line_id"] == ln["id"]


def test_position_is_bounded():
    for bad in (-1, 10001):
        with pytest.raises(ValidationError):
            r.LinePatch(position=bad)
    assert r.LinePatch(position=0).position == 0 and r.LinePatch(position=10000).position == 10000


def test_settings_enabled_is_required(db, settings):
    with pytest.raises(ValidationError):
        r.SettingsIn(welcome="only a welcome")
    res = _client(db).put("/bl/settings", json={"welcome": "only a welcome"})
    assert res.status_code == 422 and settings == {}


def test_any_team_member_can_read_names_for_the_chat_chip(db, settings):
    """A telecaller without settings.view still sees which business a lead is on (chat chip, badges)."""
    _line(db, "Consultation", about="Chart reading Rs 501", blurb="Talk to an astrologer")
    settings[(T, "business_lines_enabled")] = "true"
    settings[(T, "business_lines_welcome")] = "Welcome to Astro Tamil!"
    out = r.get_business_lines({"tenant_id": T, "role": "agent", "permissions": ["conversations.view"]})
    assert out["enabled"] is True
    [line] = out["lines"]
    assert line["name"] == "Consultation" and line["blurb"] == "Talk to an astrologer"
    assert line["about"] == "" and out["welcome"] == ""   # settings-only text stays with settings readers


def test_settings_reader_gets_about_and_welcome(db, settings):
    _line(db, "Consultation", about="Chart reading Rs 501")
    settings[(T, "business_lines_welcome")] = "Welcome to Astro Tamil!"
    out = r.get_business_lines({"tenant_id": T, "role": "agent", "permissions": ["settings.view"]})
    assert out["lines"][0]["about"] == "Chart reading Rs 501" and out["welcome"] == "Welcome to Astro Tamil!"


def test_get_route_needs_only_a_signed_in_team_member():
    from app.dependencies.tenant import get_tenant_and_role
    [route] = [x for x in r.router.routes if x.path == "/" and "GET" in x.methods]
    assert [d.call for d in route.dependant.dependencies] == [get_tenant_and_role]


def test_switching_on_stamps_the_time_once(db, settings):
    r.put_settings(r.SettingsIn(enabled=True, welcome="Hi"), CTX)
    first = settings[(T, "business_lines_enabled_at")]
    assert first
    r.put_settings(r.SettingsIn(enabled=True, welcome="Hello"), CTX)   # still on: keep the stamp
    assert settings[(T, "business_lines_enabled_at")] == first


def test_switching_off_then_on_restamps(db, settings):
    settings[(T, "business_lines_enabled")] = "true"
    settings[(T, "business_lines_enabled_at")] = "2026-01-01T00:00:00+00:00"
    r.put_settings(r.SettingsIn(enabled=False, welcome="Hi"), CTX)
    assert settings[(T, "business_lines_enabled_at")] == "2026-01-01T00:00:00+00:00"   # off: untouched
    r.put_settings(r.SettingsIn(enabled=True, welcome="Hi"), CTX)
    assert settings[(T, "business_lines_enabled_at")] > "2026-01-01T00:00:00+00:00"
