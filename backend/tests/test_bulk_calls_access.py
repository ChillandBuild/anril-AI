"""Bulk Calls lives under Call IQ with its own Roles permission (bulk_calls.view / bulk_calls.manage),
and the menu row shows only for clients the Anril team switched it on for (/team/me says "bulk_calls")."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routes import voice_campaigns as vc
from app.services import rbac, voice_campaign_common as common


def test_permissions_are_in_the_roles_catalog_under_telecalling():
    keys = {p["key"]: p["group"] for p in rbac.PERMISSION_CATALOG}
    assert keys.get("bulk_calls.view") == "Telecalling"
    assert keys.get("bulk_calls.manage") == "Telecalling"


def test_built_in_staff_roles_do_not_get_bulk_calls():
    # It dials on Anril's paid Piopiy account: the owner ticks it per role, nobody gets it by default.
    for preset in (rbac.DEFAULT_TELECALLER_PERMISSIONS, rbac.DEFAULT_TEAM_LEADER_PERMISSIONS):
        assert not any(p.startswith("bulk_calls.") for p in preset)


def _ctx(*permissions, role="member"):
    return {"tenant_id": "t1", "user_id": "u1", "role": role, "permissions": list(permissions)}


def test_reach_permission_no_longer_opens_bulk_calls():
    with pytest.raises(HTTPException) as err:
        vc.require_view(ctx=_ctx("outbound_leads.manage"))
    assert err.value.status_code == 403
    with pytest.raises(HTTPException):
        vc.require_manage(ctx=_ctx("outbound_leads.manage"))


def test_view_permission_can_look_but_not_run():
    assert vc.require_view(ctx=_ctx("bulk_calls.view"))
    with pytest.raises(HTTPException):
        vc.require_manage(ctx=_ctx("bulk_calls.view"))


def test_manage_permission_can_look_and_run():
    assert vc.require_view(ctx=_ctx("bulk_calls.manage"))
    assert vc.require_manage(ctx=_ctx("bulk_calls.manage"))


def test_owner_always_passes():
    assert vc.require_manage(ctx=_ctx(role="owner"))


def _config(enabled, caller_id):
    return SimpleNamespace(enabled=enabled, caller_id=caller_id)


@pytest.mark.parametrize("enabled,caller_id,expected", [
    (True, "914446000000", ["whatsapp", "bulk_calls"]),
    (True, None, ["whatsapp"]),            # switched on but no caller id yet: the API still refuses, so no row
    (False, "914446000000", ["whatsapp"]),
])
def test_me_features_carry_the_switch(monkeypatch, enabled, caller_id, expected):
    monkeypatch.setattr(common, "get_bulk_calls_config", lambda tenant_id, strict=False: _config(enabled, caller_id))
    assert common.with_bulk_calls_feature(["whatsapp"], "t1") == expected


def test_me_features_never_duplicate_or_mutate(monkeypatch):
    monkeypatch.setattr(common, "get_bulk_calls_config", lambda tenant_id, strict=False: _config(True, "914446000000"))
    original = ["whatsapp", "bulk_calls"]
    assert common.with_bulk_calls_feature(original, "t1") == ["whatsapp", "bulk_calls"]
    assert original == ["whatsapp", "bulk_calls"]


def test_a_stored_bulk_calls_feature_cannot_force_the_row_on(monkeypatch):
    monkeypatch.setattr(common, "get_bulk_calls_config", lambda tenant_id, strict=False: _config(False, None))
    assert common.with_bulk_calls_feature(["whatsapp", "bulk_calls"], "t1") == ["whatsapp"]


def test_me_features_survive_a_settings_error(monkeypatch):
    def boom(tenant_id, strict=False):
        raise RuntimeError("db down")
    monkeypatch.setattr(common, "get_bulk_calls_config", boom)
    assert common.with_bulk_calls_feature(["whatsapp"], "t1") == ["whatsapp"]


def test_groups_route_is_behind_bulk_calls_view():
    route = next(r for r in vc.router.routes if getattr(r, "path", "") == "/groups")
    deps = [d.call for d in route.dependant.dependencies]
    assert vc.require_view in deps
    # registered before "/{campaign_id}" so "groups" is never read as a campaign id
    paths = [getattr(r, "path", "") for r in vc.router.routes]
    assert paths.index("/groups") < paths.index("/{campaign_id}")
