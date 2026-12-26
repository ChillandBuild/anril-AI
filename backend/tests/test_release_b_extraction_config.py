"""Tests for Phase 2A/2B weekly tidy-up switch and memory extraction controls."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion import config_changes as cc
from app.companion.agent_config import (
    Actor,
    AgentConfig,
    AgentConfigStore,
    ConfigError,
    CredentialRef,
    ExtractionExample,
    MemoryExtractionConfig,
    build_effective_extraction_instructions,
)
from app.companion.release_b_engines import upkeep as upkeep_mod
from app.companion.release_b_engines.contract import Owner
from app.routes import companions, config_changes as cc_routes, release_b_config
from tests.test_release_b_config import ADMIN, MEMBER_A, OWNER_A, PICKS, _base_policy, _register_anril_creds

T = "tenant-a"
A = "agent-maya"
BASE = f"/api/v1/companions/{A}"


def _make_store() -> AgentConfigStore:
    store = AgentConfigStore(":memory:")
    store.put_policy(_base_policy(tenant_id=T), ADMIN)
    _register_anril_creds(store, tenant_id=T)
    store.register_credential_ref(
        CredentialRef(
            id="abyok",
            tenant_id=T,
            owner_type="anril_managed",
            provider="openrouter",
            route_id="anthropic_byok",
            secret_ref="vault://tenant-a/abyok",
            masked_tail="4321",
            isolation_verified=True,
        ),
        ADMIN,
    )
    store.create_agent_config(T, A, OWNER_A, overrides=dict(PICKS))
    return store


def _make_http_env(monkeypatch, *, role: str = "owner", user_id: str = "owner-a", tenant_id: str = T):
    store = _make_store()
    release_b_config.set_config_store_for_tests(store)

    class _FakeRuntime:
        def __init__(self, s):
            self.config_store = s

        def owns_agent(self, tid, companion):
            return self.config_store.get_agent_config_internal(tid, str(companion["id"])) is not None

        def resolve_effective(self, tid, companion, **kw):
            return self.config_store.resolve_effective(
                tid, str(companion["id"]), actor=OWNER_A, legacy_companion=companion
            )

        def spending_block(self, tid):
            return ()

    runtime = _FakeRuntime(store)
    monkeypatch.setattr(cc_routes.release_b_runtime, "get_runtime", lambda: runtime)
    monkeypatch.setattr(cc_routes.release_b_runtime, "_PILOT", None)

    async def _get_companion(tid, cid):
        if tid == T and cid == A:
            return {"id": A, "name": "Maya", "memory_engine": "mem0_oss"}
        return None

    monkeypatch.setattr(release_b_config.companion_store, "get_companion", _get_companion)
    monkeypatch.setattr(cc_routes.companion_store, "get_companion", _get_companion)
    monkeypatch.setattr(cc_routes, "_business_name", lambda tid: "Sun Studio")
    monkeypatch.setattr(cc_routes, "_user_names", lambda ids: {"owner-a": "Asha"})

    ctx = {"tenant_id": tenant_id, "role": role, "user_id": user_id}
    app = FastAPI()
    app.include_router(release_b_config.companion_config_router, prefix="/api/v1/companions")
    app.include_router(cc_routes.router, prefix="/api/v1/companions")
    app.include_router(companions.router, prefix="/api/v1/companions")
    app.dependency_overrides[release_b_config.require_companions_manage] = lambda: ctx
    app.dependency_overrides[companions.require_companions_manage] = lambda: ctx
    return TestClient(app), ctx, store


# --- Backwards compatibility ------------------------------------------------


def test_old_json_row_missing_new_fields_loads_with_safe_defaults():
    store = _make_store()
    raw = store.get_agent_config_internal(T, A).to_dict()
    raw.pop("weekly_tidy_enabled", None)
    raw.pop("memory_extraction", None)
    with store._tx() as conn:
        conn.execute(
            "UPDATE agent_configs SET payload = ? WHERE tenant_id = ? AND agent_id = ?",
            (json.dumps(raw), T, A),
        )

    loaded = store.get_agent_config(T, A, OWNER_A)
    assert loaded is not None
    assert loaded.weekly_tidy_enabled is True
    assert loaded.memory_extraction == MemoryExtractionConfig()
    assert build_effective_extraction_instructions(loaded) == ""

    eff = store.resolve_effective(T, A, actor=OWNER_A)
    assert eff.weekly_tidy_enabled is True
    assert eff.memory_extraction == MemoryExtractionConfig().to_dict()
    assert build_effective_extraction_instructions(eff) == ""


# --- Effective extraction instructions builder & validation -----------------


def test_build_effective_extraction_instructions_defaults_empty():
    cfg = AgentConfig(tenant_id=T, agent_id=A, engine="mem0_oss", reply_model_id=PICKS["reply_model_id"],
                      writer_model_id=PICKS["writer_model_id"])
    assert build_effective_extraction_instructions(MemoryExtractionConfig()) == ""
    assert build_effective_extraction_instructions(cfg) == ""
    assert build_effective_extraction_instructions(None) == ""


def test_build_effective_extraction_instructions_guided_and_manual_deterministic():
    guided = MemoryExtractionConfig(
        mode="guided",
        customer_instructions="Extract birth date, time, and city.",
        assistant_instructions="Do not store speculative predictions made by the assistant.",
        remember_rules=("Birth details and family relationships", "Preferred consultation language"),
        ignore_rules=("Greetings and small talk", "One-time OTP codes"),
        languages=("ta", "ta-en", "en"),
        preserve_original_language=True,
        detail_level="detailed",
        examples=(
            ExtractionExample(
                input="Vanakkam, en birth date 14 May 1995, Chennai la born.",
                remember="Born on 14 May 1995 in Chennai",
                ignore="Vanakkam",
            ),
        ),
    )
    rendered = build_effective_extraction_instructions(guided)
    assert rendered == build_effective_extraction_instructions(guided)
    assert "Detail level (detailed):" in rendered
    assert "Tamil (ta), Tanglish (ta-en), English (en)" in rendered
    assert "Preserve the original language" in rendered
    assert "Customer message instructions:\nExtract birth date, time, and city." in rendered
    assert "Assistant message instructions:\nDo not store speculative predictions made by the assistant." in rendered
    assert "Always remember:\n- Birth details and family relationships\n- Preferred consultation language" in rendered
    assert "Ignore and do not store:\n- Greetings and small talk\n- One-time OTP codes" in rendered
    assert "Example 1:\nInput: Vanakkam, en birth date 14 May 1995, Chennai la born." in rendered
    assert "Remember: Born on 14 May 1995 in Chennai" in rendered
    assert "Ignore: Vanakkam" in rendered

    concise_normalized = MemoryExtractionConfig(
        mode="guided",
        languages=("ta-en",),
        preserve_original_language=False,
        detail_level="concise",
    )
    concise_out = build_effective_extraction_instructions(concise_normalized)
    assert "Detail level (concise):" in concise_out
    assert "Tanglish (ta-en)" in concise_out
    assert "Normalize memories" in concise_out

    manual = MemoryExtractionConfig(
        mode="manual",
        customer_instructions="Should not appear in manual mode",
        remember_rules=("Ignored in manual mode",),
        manual_instructions="Store only verified astrological profile facts.",
        languages=("ta",),
        preserve_original_language=True,
    )
    manual_out = build_effective_extraction_instructions(manual)
    assert "Store only verified astrological profile facts." in manual_out
    assert "Tamil (ta)" in manual_out
    assert "Should not appear in manual mode" not in manual_out
    assert "Ignored in manual mode" not in manual_out


@pytest.mark.parametrize(
    "bad_data",
    [
        {"mode": "auto"},
        {"detail_level": "extreme"},
        {"customer_instructions": "x" * 2001},
        {"assistant_instructions": "x" * 2001},
        {"manual_instructions": "x" * 4001},
        {"remember_rules": [f"rule-{i}" for i in range(21)]},
        {"ignore_rules": ["y" * 201]},
        {"remember_rules": ["   "]},
        {"languages": ["bad\nlang"]},
        {"languages": [f"l{i}" for i in range(11)]},
        {"examples": [{"input": "hi", "remember": "r", "ignore": ""} for _ in range(11)]},
        {"examples": [{"input": "   ", "remember": "r"}]},
        {"examples": [{"input": "hi", "remember": "", "ignore": ""}]},
        {"unknown_extra": True},
    ],
)
def test_invalid_extraction_payloads_rejected(monkeypatch, bad_data):
    client, _, _ = _make_http_env(monkeypatch)
    try:
        r_prev = client.post(f"{BASE}/config/extraction-preview", json={"memory_extraction": bad_data})
        assert r_prev.status_code == 422, (bad_data, r_prev.text)
        r_patch = client.patch(
            f"{BASE}/config",
            json={"expected_version": 1, "memory_extraction": bad_data},
        )
        assert r_patch.status_code == 422, (bad_data, r_patch.text)
    finally:
        release_b_config.set_config_store_for_tests(None)


def test_store_rejects_invalid_weekly_tidy_and_secrets_in_extraction():
    store = _make_store()
    with pytest.raises(ConfigError):
        store.update_agent_config(T, A, {"weekly_tidy_enabled": "no"}, OWNER_A, expected_version=1)
    with pytest.raises(ConfigError):
        store.update_agent_config(
            T,
            A,
            {"memory_extraction": {"customer_instructions": "use sk-1234567890abcdef"}},
            OWNER_A,
            expected_version=1,
        )


# --- HTTP preview endpoint, auth, isolation & non-mutation ------------------


def test_extraction_preview_endpoint_enforces_auth_isolation_and_saves_nothing(monkeypatch):
    client, ctx, store = _make_http_env(monkeypatch)
    try:
        before_cfg = store.get_agent_config_internal(T, A).to_dict()
        before_audit = store.list_audit_events(T, OWNER_A, agent_id=A)

        payload = {
            "memory_extraction": {
                "mode": "guided",
                "customer_instructions": "Save client nakshatra and rasi.",
                "languages": ["ta", "ta-en"],
                "preserve_original_language": True,
                "detail_level": "balanced",
                "remember_rules": ["Birth star"],
                "ignore_rules": ["Small talk"],
                "examples": [{"input": "En nakshatra Rohini", "remember": "Nakshatra is Rohini", "ignore": ""}],
            }
        }
        res = client.post(f"{BASE}/config/extraction-preview", json=payload)
        assert res.status_code == 200, res.text
        body = res.json()
        assert set(body) == {"effective_instructions", "char_count", "warnings"}
        assert body["char_count"] == len(body["effective_instructions"])
        assert "Save client nakshatra and rasi." in body["effective_instructions"]
        assert "Tamil (ta), Tanglish (ta-en)" in body["effective_instructions"]
        assert body["warnings"] == []

        # Nothing was mutated or audited
        assert store.get_agent_config_internal(T, A).to_dict() == before_cfg
        assert store.list_audit_events(T, OWNER_A, agent_id=A) == before_audit

        # Secret in preview is rejected
        secret_res = client.post(
            f"{BASE}/config/extraction-preview",
            json={"memory_extraction": {"manual_instructions": "sk-secretkey12345678"}},
        )
        assert secret_res.status_code == 422

        # Cross-tenant returns 404
        ctx["tenant_id"] = "tenant-b"
        cross = client.post(f"{BASE}/config/extraction-preview", json=payload)
        assert cross.status_code == 404
    finally:
        release_b_config.set_config_store_for_tests(None)


def test_extraction_preview_requires_manage_permission_and_avoids_internal_terms():
    app = FastAPI()
    app.include_router(release_b_config.companion_config_router, prefix="/api/v1/companions")
    client = TestClient(app)
    res = client.post(
        f"{BASE}/config/extraction-preview",
        json={"memory_extraction": {"customer_instructions": "test"}},
    )
    assert res.status_code in (401, 403)

    # Ensure warnings never leak banned internal names
    client2_store = _make_store()
    release_b_config.set_config_store_for_tests(client2_store)
    try:
        client2_store.update_agent_config(T, A, {"memory_enabled": False}, OWNER_A, expected_version=1)

        async def _get_comp(tid, cid):
            return {"id": A, "name": "Maya", "memory_engine": "mem0_oss"}

        with patch.object(release_b_config.companion_store, "get_companion", new=AsyncMock(side_effect=_get_comp)):
            app.dependency_overrides[release_b_config.require_companions_manage] = lambda: {
                "tenant_id": T,
                "role": "owner",
                "user_id": "owner-a",
            }
            warn_res = client.post(
                f"{BASE}/config/extraction-preview",
                json={"memory_extraction": {"mode": "manual", "customer_instructions": "ignored", "manual_instructions": ""}},
            )
            assert warn_res.status_code == 200
            warnings = warn_res.json()["warnings"]
            assert len(warnings) == 3
            joined = " ".join(warnings)
            for term in ("Release B", "Aira", "Mem0 OSS"):
                assert term not in joined
    finally:
        release_b_config.set_config_store_for_tests(None)


# --- Persistence, config_changes diff/history/restore -----------------------


def test_weekly_tidy_and_extraction_persist_and_restore_via_config_changes(monkeypatch):
    client, _, store = _make_http_env(monkeypatch)
    try:
        # 1. PATCH weekly_tidy_enabled=False & initial extraction instructions (version 1 -> 2)
        v1_extraction = {
            "mode": "guided",
            "customer_instructions": "Remember food allergies only.",
            "languages": ["en"],
            "preserve_original_language": True,
            "detail_level": "concise",
            "remember_rules": ["Allergies"],
            "ignore_rules": ["Greetings"],
            "assistant_instructions": "",
            "examples": [],
            "manual_instructions": "",
        }
        r_patch = client.patch(
            f"{BASE}/config",
            json={
                "expected_version": 1,
                "weekly_tidy_enabled": False,
                "memory_extraction": v1_extraction,
            },
        )
        assert r_patch.status_code == 200, r_patch.text
        cfg_data = r_patch.json()["config"]
        eff_data = r_patch.json()["effective"]
        assert cfg_data["config_version"] == 2
        assert cfg_data["weekly_tidy_enabled"] is False
        assert cfg_data["memory_extraction"]["customer_instructions"] == "Remember food allergies only."
        assert eff_data["weekly_tidy_enabled"] is False
        assert eff_data["memory_extraction"]["detail_level"] == "concise"

        # 2. Review & apply change via config_changes (version 2 -> 3)
        v2_extraction = {
            **v1_extraction,
            "mode": "manual",
            "manual_instructions": "Only save confirmed travel dates.",
        }
        proposed = {"weekly_tidy_enabled": True, "memory_extraction": v2_extraction}
        rev = client.post(f"{BASE}/config-changes/review", json={"proposed": proposed})
        assert rev.status_code == 200, rev.text
        rev_json = rev.json()
        assert rev_json["can_apply"] is True
        assert set(rev_json["changed"]) == {"weekly_tidy", "memory_extraction"}
        row_map = {r["field"]: r for r in rev_json["rows"]}
        assert row_map["weekly_tidy"]["current"]["id"] == "disabled"
        assert row_map["weekly_tidy"]["proposed"]["id"] == "enabled"
        assert row_map["memory_extraction"]["proposed"]["id"] == "manual"

        applied = client.post(
            f"{BASE}/config-changes/apply",
            json={"proposed": proposed, "base_version": 2, "origin": "settings"},
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["config_version"] == 3
        assert set(applied.json()["changed"]) == {"weekly_tidy", "memory_extraction"}

        # Also change language directly so we verify restore leaves unrelated fields untouched
        store.update_agent_config(T, A, {"language": "ta"}, OWNER_A, expected_version=3)

        # 3. History shows extraction & tidy diffs cleanly, and restores v2 cleanly
        hist = client.get(f"{BASE}/config-history").json()
        entries = hist["entries"]
        assert [e["version"] for e in entries] == [4, 3, 2, 1]
        v3_entry = next(e for e in entries if e["version"] == 3)
        v2_entry = next(e for e in entries if e["version"] == 2)
        assert {c["field"] for c in v3_entry["changed"]} == {"weekly_tidy", "memory_extraction"}
        assert v2_entry["restorable"] is True

        rev_restore = client.post(f"{BASE}/config-history/{v2_entry['id']}/review", json={})
        assert rev_restore.status_code == 200, rev_restore.text
        assert set(rev_restore.json()["changed"]) == {"weekly_tidy", "memory_extraction"}

        restored = client.post(
            f"{BASE}/config-history/{v2_entry['id']}/restore",
            json={"base_version": 4},
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["config_version"] == 5

        final = store.get_agent_config_internal(T, A)
        assert final.weekly_tidy_enabled is False
        assert final.memory_extraction.mode == "guided"
        assert final.memory_extraction.customer_instructions == "Remember food allergies only."
        assert final.language == "ta"

        # Member cannot mutate
        client_member, _, _ = _make_http_env(monkeypatch, role="agent", user_id=MEMBER_A.user_id)
        try:
            assert client_member.post(
                f"{BASE}/config-changes/apply",
                json={"proposed": {"weekly_tidy_enabled": False}, "base_version": 1, "origin": "settings"},
            ).status_code == 403
        finally:
            release_b_config.set_config_store_for_tests(None)
    finally:
        release_b_config.set_config_store_for_tests(None)


# --- MemoryService.run_upkeep_once / _tidy gate -----------------------------


from tests.test_release_b_startup import env as startup_env  # noqa: F401


def test_weekly_tidy_disabled_skips_with_zero_calls_and_preserves_memories(startup_env, monkeypatch):
    pytest.importorskip("mem0")
    from tests.test_release_b_startup import NOW, _configure, _save, _start
    from tests.test_release_b_upkeep_service import ENGINE, LASTING, TidyNetwork, _now, _texts

    net = TidyNetwork({"superseded": ["Lives in Chennai"]})
    svc = _start(net)
    _configure(svc, ENGINE)
    for idx, fact in enumerate(("Lives in Chennai", "Moved to Coimbatore", *LASTING)):
        _save(svc, ENGINE, f"e{idx}", fact)

    svc.config_store.update_agent_config(
        "tenant-a",
        "agent-1",
        {"weekly_tidy_enabled": False},
        OWNER_A,
        expected_version=1,
    )

    events = []
    svc.service.lab = events.append
    req_before = len(net.requests)
    spent_before = svc.ledger.summary("tenant-a")
    tidy_calls = []
    orig_tidy = upkeep_mod.tidy_cards
    monkeypatch.setattr(upkeep_mod, "tidy_cards", lambda *a, **kw: (tidy_calls.append(a), orig_tidy(*a, **kw))[1])

    status = svc.service.run_upkeep_once("w-disabled", now=_now())

    assert status == "skipped"
    assert tidy_calls == []
    assert net.tidy_prompts == []
    assert len(net.requests) == req_before
    assert svc.ledger.summary("tenant-a") == spent_before
    owner = Owner("tenant-a", "agent-1", "user-1", "conv-1")
    assert svc.service.upkeep.archived(owner) == []
    assert "Lives in Chennai" in _texts(svc, owner)
    assert any(
        e.get("stage") == "upkeep" and e.get("outcome") == "skipped" and e.get("code") == "weekly_tidy_disabled"
        for e in events
    )
    assert NOW is not None
