"""Targeted regression tests for migration preflight writer checks, unverified-gate removal,
and approval invalidation when staged configuration changes.
"""

from __future__ import annotations

import dataclasses

import pytest

from app.companion import config_catalog as catalog
from app.companion.migration.cutover import CutoverApproval, CutoverBlockedError
from app.routes import release_b_config
from tests.test_release_b_gateway import ADMIN
from tests.test_release_b_jothidar_migration_e2e import (  # noqa: F401  (fixtures)
    A,
    BASE,
    PICKED,
    REPLY_MODEL,
    T,
    _engine_of,
    _prepare_and_approve,
    _probes,
    _seed_jothidar,
    env,
    world,
)

ALT_WRITER = "deepseek/deepseek-v4.1-flash-1214"


def test_unverified_models_allowed_even_when_legacy_policy_flag_is_false(world):
    w = world
    _seed_jothidar(w)
    cur = w.svc.config_store.get_policy_internal(T)
    w.svc.config_store.put_policy(
        dataclasses.replace(cur, allow_unverified_models=False),
        ADMIN,
        expected_version=cur.policy_version,
    )
    assert catalog.get_model(REPLY_MODEL).verification_status == "unverified"
    r = w.http.post(BASE, json=PICKED)
    assert r.status_code == 201, r.text
    assert r.json()["serving_engine"] == "card"


def test_blocked_writer_or_reply_still_refused_in_preflight(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    runner = release_b_config._live_runner(w.svc)
    comp = w.store.companions[A]

    blocked_writer = dataclasses.replace(catalog.get_model(PICKED["writer_model_id"]), verification_status="blocked")
    monkeypatch.setitem(catalog._MODELS_BY_ID, PICKED["writer_model_id"], blocked_writer)
    pf = runner.preflight(T, A, comp, legacy_reply_model=REPLY_MODEL, staged_required=False,
                          writer_model_id=PICKED["writer_model_id"])
    assert not pf["ready"]
    assert f"writer_model_blocked:{PICKED['writer_model_id']}" in pf["reasons"]
    assert s["p1"]


@pytest.mark.parametrize("writer_id, expected_prefix", [
    ("unknown/not-a-model", "writer_model_not_in_catalogue:unknown/not-a-model"),
    (REPLY_MODEL, f"writer_model_cannot_write:{REPLY_MODEL}"),
    ("anthropic/claude-sonnet-5.5", "writer_model_cannot_write:anthropic/claude-sonnet-5.5"),
])
def test_preflight_validates_writer_catalogue_and_capability(world, writer_id, expected_prefix):
    w = world
    _seed_jothidar(w)
    runner = release_b_config._live_runner(w.svc)
    pf = runner.preflight(T, A, w.store.companions[A], legacy_reply_model=REPLY_MODEL,
                          staged_required=False, writer_model_id=writer_id)
    assert not pf["ready"]
    assert expected_prefix in pf["reasons"], pf["reasons"]


def test_preflight_checks_writer_policy_allowlist(world):
    w = world
    _seed_jothidar(w)
    runner = release_b_config._live_runner(w.svc)
    pf = runner.preflight(T, A, w.store.companions[A], legacy_reply_model=REPLY_MODEL,
                          staged_required=False, writer_model_id="qwen/qwen3.8-27b")
    assert not pf["ready"]
    assert "writer_model_not_allowed_by_policy:qwen/qwen3.8-27b" in pf["reasons"], pf["reasons"]


def test_prepare_refuses_writer_with_missing_price_before_staging(world, monkeypatch):
    w = world
    _seed_jothidar(w)
    unpriced_writer = dataclasses.replace(catalog.get_model(PICKED["writer_model_id"]), ref_price_verified=False)
    monkeypatch.setitem(catalog._MODELS_BY_ID, PICKED["writer_model_id"], unpriced_writer)
    embeds = w.net.embed_count()

    r = w.http.post(BASE, json=PICKED)
    assert r.status_code == 409, r.text
    assert f"writer_price_missing:{PICKED['writer_model_id']}" in r.json()["detail"]["reasons"], r.json()
    assert w.svc.config_store.get_agent_config_internal(T, A) is None
    assert w.net.embed_count() == embeds


def test_prepare_refuses_writer_with_missing_credential_before_staging(world):
    w = world
    _seed_jothidar(w)
    for cred in w.svc.config_store.list_credential_refs_internal(T):
        if cred.route_id == "openrouter_standard" and cred.status == "active":
            w.svc.config_store.revoke_credential_ref(T, cred.id, ADMIN)
    embeds = w.net.embed_count()

    r = w.http.post(BASE, json=PICKED)
    assert r.status_code == 409, r.text
    reasons = r.json()["detail"]["reasons"]
    assert any(reason.startswith("writer_credential_missing:") for reason in reasons), reasons
    assert w.svc.config_store.get_agent_config_internal(T, A) is None
    assert w.net.embed_count() == embeds


@pytest.mark.parametrize("patch_fn", [
    lambda cfg: {"writer_model_id": ALT_WRITER},
    lambda cfg: {"reply_model_id": ALT_WRITER},
    lambda cfg: {"memory_enabled": not cfg.memory_enabled},
])
def test_execute_invalidates_approval_when_staged_config_changes(world, patch_fn):
    w = world
    s = _seed_jothidar(w)
    mig, approval = _prepare_and_approve(w, s)
    cfg = w.svc.config_store.get_agent_config_internal(T, A)
    updated = w.svc.config_store.update_agent_config(
        T, A, patch_fn(cfg), ADMIN, expected_version=cfg.config_version
    )
    assert updated.config_version == cfg.config_version + 1

    embeds = w.net.embed_count()
    r = w.post(f"/{mig}/execute", {"approval_id": approval["approval_id"]})
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "staged_config_changed", r.json()
    assert w.net.embed_count() == embeds
    assert _engine_of(w) == "card"


def test_reverting_config_does_not_revive_old_approval_but_reprepare_works(world):
    w = world
    s = _seed_jothidar(w)
    mig, approval = _prepare_and_approve(w, s)
    cfg1 = w.svc.config_store.get_agent_config_internal(T, A)
    cfg2 = w.svc.config_store.update_agent_config(
        T, A, {"writer_model_id": ALT_WRITER}, ADMIN, expected_version=cfg1.config_version
    )
    # Even reverting back to the original writer increments config_version, so the old approval remains invalid.
    cfg3 = w.svc.config_store.update_agent_config(
        T, A, {"writer_model_id": PICKED["writer_model_id"]}, ADMIN, expected_version=cfg2.config_version
    )
    assert cfg3.config_version == 3

    r = w.post(f"/{mig}/execute", {"approval_id": approval["approval_id"]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "staged_config_changed", r.json()

    # Re-prepare and re-approve picks up the new config_version and succeeds.
    mig2, approval2 = _prepare_and_approve(w, s)
    done = w.post(f"/{mig2}/execute", {"approval_id": approval2["approval_id"]})
    assert done.status_code == 200 and done.json()["status"] == "cut_over", done.text


def test_approve_refuses_when_config_changed_after_prepare(world):
    w = world
    s = _seed_jothidar(w)
    plan = w.http.post(BASE, json=PICKED).json()
    cfg = w.svc.config_store.get_agent_config_internal(T, A)
    w.svc.config_store.update_agent_config(
        T, A, {"writer_model_id": ALT_WRITER}, ADMIN, expected_version=cfg.config_version
    )
    r = w.post(f"/{plan['migration_id']}/approval", {
        "fingerprint": plan["fingerprint"],
        "probes": _probes(s),
    })
    assert r.status_code == 409 and r.json()["detail"]["code"] == "staged_config_changed", r.json()


def test_cutover_controller_refuses_changed_expected_config(tmp_path):
    from tests.test_release_b_migration import _full_verified_migration, NOW
    _store, cfg_store, controller, _plan, report, src_ns_1, _ = _full_verified_migration(tmp_path)
    cfg = cfg_store.get_agent_config_internal("tenant-a", "agent-1")
    expected = {
        "config_version": cfg.config_version,
        "writer_model_id": cfg.writer_model_id,
        "reply_model_id": cfg.reply_model_id,
        "memory_enabled": cfg.memory_enabled,
    }
    cfg_store.update_agent_config(
        "tenant-a", "agent-1", {"memory_enabled": not cfg.memory_enabled}, ADMIN, expected_version=cfg.config_version
    )
    with pytest.raises(CutoverBlockedError, match="re-prepare and re-approve"):
        controller.execute_cutover(
            tenant_id="tenant-a",
            agent_id="agent-1",
            target_engine="mem0_oss",
            report=report,
            approval=CutoverApproval("mig-cut-1", "tenant-a", "agent-1", True, "admin-1", "system_admin"),
            actor=ADMIN,
            config_store=cfg_store,
            cutover_at=NOW,
            expected_config=expected,
        )
    assert controller.get_state("tenant-a", "agent-1").active_engine == "card"
    assert controller.get_state("tenant-a", "agent-1").active_namespace == src_ns_1
