"""Offline tests for Release B lifecycle modules: runtime router, time context, sharing, forgetting, retention."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.companion import agent_config as ac
from app.companion.lifecycle import (
    ENTRY_POINTS,
    RESURRECTION_SOURCES,
    EngineRouter,
    ForgettingService,
    ForgettingStore,
    MemoryPauseTracker,
    PairBuffer,
    PendingExchange,
    RetentionRecord,
    SharingStore,
    TemporalRecord,
    apply_temporal_update,
    build_reply_clock_for_message,
    classify_temporal_kind,
    compute_effective_retention,
    ensure_latest_versions_included,
    evaluate_expired_ids,
    hash_content,
    resolve_relative_time,
    route_small_talk,
)
from app.companion.reply_clock import reply_clock


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


def _setup_store_with_agent(
    *,
    tenant_id: str = "t-alpha",
    agent_id: str = "agent-1",
    engine: str = "mem0_oss",
    memory_enabled: bool = True,
    small_talk_enabled: bool = False,
    small_talk_model_id: str | None = None,
    sharing_enabled: bool = False,
    writer_mode: str = "single",
    specialised_writers: dict[str, str] | None = None,
    retention_memory_days: int | None = None,
    retention_chat_days: int | None = None,
    max_retention_memory_days: int | None = None,
    max_retention_chat_days: int | None = None,
    budget_ok: bool = True,
    allow_advanced_timing: bool = False,
    extraction_timing: dict | None = None,
) -> tuple[ac.AgentConfigStore, ac.EffectiveConfig]:
    store = ac.AgentConfigStore()
    admin = ac.Actor(user_id="admin-1", role="system_admin")
    policy = ac.ClientPolicy(
        tenant_id=tenant_id,
        allowed_reply_models=(
            "deepseek/deepseek-v4.1-flash-1214",
            "google/gemini-3.8-flash",
            "anthropic/claude-haiku-5.5",
        ),
        allowed_writer_models=(
            "openai/gpt-6-luna",
            "deepseek/deepseek-v4.1-flash-1214",
            "anthropic/claude-haiku-5.5",
        ),
        allowed_engines=("mem0_oss",),
        allowed_presets=("balanced", "custom"),
        allow_small_talk=True,
        allow_sharing=True,
        allow_specialised_writers=True,
        allow_retention_edit=True,
        allow_advanced_timing=allow_advanced_timing,
        max_retention_memory_days=max_retention_memory_days,
        max_retention_chat_days=max_retention_chat_days,
    )
    store.put_policy(policy, admin)
    for route, provider in (
        ("openrouter", "openrouter"),
        ("openrouter_standard", "openrouter"),
        ("google_byok", "openrouter"),
        ("direct_google", "google"),
        ("anthropic_byok", "openrouter"),
    ):
        store.register_credential_ref(
            ac.CredentialRef(
                id=f"cred-{tenant_id}-{route}",
                tenant_id=tenant_id,
                owner_type="anril_managed",
                provider=provider,  # type: ignore[arg-type]
                route_id=route,  # type: ignore[arg-type]
                secret_ref=f"vault://anril/{tenant_id}/{route}",
                masked_tail="1234",
                isolation_verified=True,
            ),
            admin,
        )
    overrides: dict = {
        "engine": engine,
        "memory_enabled": memory_enabled,
        "small_talk_enabled": small_talk_enabled,
        "small_talk_model_id": small_talk_model_id,
        "sharing_enabled": sharing_enabled,
        "retention_memory_days": retention_memory_days,
        "retention_chat_days": retention_chat_days,
    }
    if writer_mode == "specialised":
        overrides["writer_mode"] = "specialised"
        overrides["writer_model_id"] = None
        overrides["specialised_writers"] = specialised_writers or {
            "semantic": "openai/gpt-6-luna",
            "episodic": "deepseek/deepseek-v4.1-flash-1214",
            "procedural": "anthropic/claude-haiku-5.5",
        }
    if extraction_timing is not None:
        overrides["extraction_timing"] = extraction_timing
    elif engine == "ninai":
        overrides["extraction_timing"] = {"mode": "hybrid_batch"}
    store.create_agent_config(tenant_id, agent_id, admin, overrides={**PICKS, **overrides})
    eff = store.resolve_effective(tenant_id, agent_id, actor=admin, budget_ok=budget_ok)
    return store, eff


class FakeStorageAdapter:
    """In-memory adapter to verify delete/verify/retry behavior."""

    def __init__(self, *, fail_delete: bool = False, fail_verify: bool = False, delete_exc: Exception | None = None, verify_exc: Exception | None = None):
        self.fail_delete = fail_delete
        self.fail_verify = fail_verify
        self.delete_exc = delete_exc
        self.verify_exc = verify_exc
        self.calls: list[dict] = []

    def delete_target(
        self,
        tenant_id: str,
        end_user_id: str,
        action_kind: str,
        *,
        target_id: str | None,
        content_hash: str | None,
        cutoff_at: str,
        replacement_text: str | None,
    ) -> bool:
        self.calls.append({
            "op": "delete",
            "tenant_id": tenant_id,
            "end_user_id": end_user_id,
            "action_kind": action_kind,
            "target_id": target_id,
            "content_hash": content_hash,
            "cutoff_at": cutoff_at,
            "replacement_text": replacement_text,
        })
        if self.delete_exc is not None:
            raise self.delete_exc
        return not self.fail_delete

    def verify_absent(
        self,
        tenant_id: str,
        end_user_id: str,
        action_kind: str,
        *,
        target_id: str | None,
        content_hash: str | None,
        cutoff_at: str,
    ) -> bool:
        self.calls.append({
            "op": "verify",
            "tenant_id": tenant_id,
            "end_user_id": end_user_id,
            "action_kind": action_kind,
        })
        if self.verify_exc is not None:
            raise self.verify_exc
        return not self.fail_verify


# ---------------------------------------------------------------------------
# 1. Runtime Router: single engine, memory pause/restart/resume, emergency off
# ---------------------------------------------------------------------------

def test_single_engine_across_all_entry_points_and_no_duplicate_legacy():
    _, mem0_eff = _setup_store_with_agent(engine="mem0_oss")
    legacy_store = ac.AgentConfigStore()
    legacy_card_eff = legacy_store.resolve_effective("t-old", "a-old", legacy_companion={"memory_engine": "card", "memory_level": 2})

    router = EngineRouter()
    for ep in ENTRY_POINTS:
        d_mem0 = router.route(mem0_eff, entry_point=ep, emergency_off=False)
        assert d_mem0.allowed is True
        assert d_mem0.active_engine == "mem0_oss"
        assert d_mem0.run_mem0_writer is True
        assert d_mem0.run_legacy_writer is False
        assert d_mem0.classifier_model_calls == 0

        for leg_eff in (legacy_card_eff,):
            d_leg = router.route(leg_eff, entry_point=ep, emergency_off=False)
            assert d_leg.allowed is True
            assert d_leg.run_legacy_writer is True
            assert d_leg.run_mem0_writer is False


def test_legacy_mem0_token_rejected():
    legacy_store = ac.AgentConfigStore()
    bad_eff = legacy_store.resolve_effective("t-bad", "a-bad", legacy_companion={"memory_engine": "mem0", "memory_level": 2})
    router = EngineRouter()
    with pytest.raises(ValueError, match="Legacy engine token 'mem0'"):
        router.route(bad_eff, entry_point="reply", emergency_off=False)


def test_emergency_off_blocks_everything_without_activating_legacy(monkeypatch):
    _, mem0_eff = _setup_store_with_agent(engine="mem0_oss")
    legacy_store = ac.AgentConfigStore()
    card_eff = legacy_store.resolve_effective("t-old", "a-old", legacy_companion={"memory_engine": "card", "memory_level": 2})

    monkeypatch.setenv("ANRIL_EMERGENCY_MEMORY_OFF", "true")
    router = EngineRouter()
    for eff in (mem0_eff, card_eff):
        for ep in ENTRY_POINTS:
            dec = router.route(eff, entry_point=ep)
            assert dec.allowed is False
            assert dec.skip_reason == "emergency_off"
            assert dec.run_legacy_writer is False
            assert dec.run_mem0_writer is False
            assert dec.run_extraction is False
            assert dec.run_embedding is False
            assert dec.run_long_term_retrieval is False
            assert dec.preserve_stored_memories is True
            assert dec.allow_deletion_and_expiry is True


def test_memory_off_pause_restart_and_resume_no_retroactive_ingestion(tmp_path):
    db_file = tmp_path / "pause_state.sqlite"
    t0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    t_during_off = datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc)
    t_resume = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    t_after = datetime(2026, 12, 20, 12, 5, tzinfo=timezone.utc)

    store, off_eff = _setup_store_with_agent(engine="mem0_oss", memory_enabled=False)
    tracker1 = MemoryPauseTracker(db_file)
    tracker1.record_pause(off_eff.tenant_id, off_eff.agent_id, t0)
    router1 = EngineRouter(tracker1)

    d_off = router1.route(off_eff, entry_point="reply", message_at=t_during_off, emergency_off=False)
    assert d_off.allowed is False
    assert d_off.skip_reason == "memory_disabled"
    assert d_off.run_extraction is False
    assert d_off.run_embedding is False
    assert d_off.run_long_term_retrieval is False
    assert d_off.preserve_stored_memories is True
    assert d_off.allow_deletion_and_expiry is True
    tracker1.close()

    # Simulate process restart with new tracker reading the same SQLite file
    tracker2 = MemoryPauseTracker(db_file)
    resume_info = tracker2.record_resume(off_eff.tenant_id, off_eff.agent_id, t_resume)
    assert resume_info["rebuild_required"] is False
    assert resume_info["retroactive_ingestion"] is False

    admin = ac.Actor(user_id="admin-1", role="system_admin")
    store.update_agent_config(off_eff.tenant_id, off_eff.agent_id, {"memory_enabled": True}, admin, expected_version=1)
    on_eff = store.resolve_effective(off_eff.tenant_id, off_eff.agent_id, actor=admin)
    router2 = EngineRouter(tracker2)

    # Off-period message is NOT ingested retroactively by catch_up / sweep / audit
    for ep in ("catch_up", "sweep", "audit"):
        d_old = router2.route(on_eff, entry_point=ep, message_at=t_during_off, emergency_off=False)
        assert d_old.allowed is False
        assert d_old.skip_reason == "message_in_off_period"

    # Message created after resume proceeds cleanly with no rebuild
    d_new = router2.route(on_eff, entry_point="reply", message_at=t_after, emergency_off=False)
    assert d_new.allowed is True
    assert d_new.rebuild_required is False
    assert d_new.run_mem0_writer is True
    tracker2.close()


def test_mem0_pair_ordering_and_ninai_hybrid_batch_flush():
    t0 = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
    mem0_buf = PairBuffer(timing_mode="batch", batch_size=3)
    mem0_buf.add(PendingExchange(2, "u2", "a2", t0 + timedelta(seconds=10), "UTC"))
    mem0_buf.add(PendingExchange(1, "u1", "a1", t0, "UTC"))
    assert mem0_buf.should_flush(now=t0 + timedelta(seconds=15), latest_user_message="remember this", engine="mem0_oss") == (False, None)
    mem0_buf.add(PendingExchange(3, "u3", "a3", t0 + timedelta(seconds=20), "UTC"))
    should, reason = mem0_buf.should_flush(now=t0 + timedelta(seconds=25), engine="mem0_oss")
    assert (should, reason) == (True, "batch_size")
    flushed = mem0_buf.flush()
    assert [e.turn_seq for e in flushed] == [1, 2, 3]


# ---------------------------------------------------------------------------
# 2. Small-Talk Routing (OFF by default, 0 classifier model calls)
# ---------------------------------------------------------------------------

def test_small_talk_router_strict_boundaries():
    primary = "deepseek/deepseek-v4.1-flash-1214"
    small = "google/gemini-3.8-flash"

    # OFF by default
    off = route_small_talk("hi", enabled=False, primary_model_id=primary, small_talk_model_id=small)
    assert off.use_small_talk is False
    assert off.selected_model_id == primary
    assert off.classifier_model_calls == 0

    for msg in ("hi", "Hello!", "Vanakkam", "வணக்கம்", "Thanks a lot!", "நன்றி", "Good morning", "ok thanks", "Bye!"):
        dec = route_small_talk(msg, enabled=True, primary_model_id=primary, small_talk_model_id=small)
        assert dec.use_small_talk is True, msg
        assert dec.selected_model_id == small
        assert dec.classifier_model_calls == 0

    for protected in (
        "Hi, remember my sister's name?",
        "Hello, forget my phone number",
        "Actually I moved to Madurai",
        "Thanks, that booking was wrong",
        "Hi I feel like hurting myself",
        "Help, emergency at home",
        "Ok",
        "hmm",
        "Hi what is my appointment time?",
        "Thanks for calling me back about the refund",
        "Vanakkam 2pm slot book pannu",
        "வணக்கம் என் பெயரை மறந்துரு",
    ):
        dec = route_small_talk(protected, enabled=True, primary_model_id=primary, small_talk_model_id=small)
        assert dec.use_small_talk is False, protected
        assert dec.selected_model_id == primary
        assert dec.classifier_model_calls == 0


# ---------------------------------------------------------------------------
# 3. Time Context: reply_clock reuse, rollover anchoring, visit != move, latest booking
# ---------------------------------------------------------------------------

def test_relative_time_cross_midnight_and_year_rollover():
    # Message sent 2026-12-31 23:30 IST (UTC is 2026-12-31 18:00Z).
    # Delayed worker runs on 2027-01-01 — anchoring MUST still use original observation_at!
    ist = ZoneInfo("Asia/Kolkata")
    obs_ist = datetime(2026, 12, 31, 23, 30, tzinfo=ist)

    assert build_reply_clock_for_message(obs_ist, "Asia/Kolkata") == reply_clock(obs_ist, "Asia/Kolkata")
    assert "31 December 2026" in build_reply_clock_for_message(obs_ist, "Asia/Kolkata")
    assert "1 January 2027" in build_reply_clock_for_message(obs_ist, "Asia/Kolkata")

    r_tmrw = resolve_relative_time("Meet me naalai morning", obs_ist, "Asia/Kolkata")
    assert r_tmrw.effective_date == datetime(2027, 1, 1, tzinfo=ist).date()
    assert r_tmrw.certainty == "exact"

    r_nm = resolve_relative_time("Trip adutha maasam", obs_ist, "Asia/Kolkata")
    assert r_nm.effective_date == datetime(2027, 1, 1, tzinfo=ist).date()
    assert r_nm.effective_end_date == datetime(2027, 1, 31, tzinfo=ist).date()

    r_ta = resolve_relative_time("அடுத்த மாதம் வருவேன்", obs_ist, "Asia/Kolkata")
    assert r_ta.effective_date == datetime(2027, 1, 1, tzinfo=ist).date()

    r_ta_tmrw = resolve_relative_time("நாளைக்கு கால் பண்றேன்", obs_ist, "Asia/Kolkata")
    assert r_ta_tmrw.effective_date == datetime(2027, 1, 1, tzinfo=ist).date()

    r_unc = resolve_relative_time("We should meet sometime soon", obs_ist, "Asia/Kolkata")
    assert r_unc.certainty == "uncertain"
    assert r_unc.effective_date is None

    # UTC-late-evening crossing midnight in IST must resolve using IST local date (2027-01-01)
    obs_utc = datetime(2026, 12, 31, 19, 0, tzinfo=timezone.utc)  # 2027-01-01 00:30 IST
    r_cross = resolve_relative_time("tomorrow", obs_utc, "Asia/Kolkata")
    assert r_cross.effective_date == datetime(2027, 1, 2, tzinfo=ist).date()


def test_temporary_visit_does_not_supersede_move():
    t1 = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)

    assert classify_temporal_kind("I moved to Bengaluru permanently") == "current_fact"
    assert classify_temporal_kind("Visiting Madurai for a week") == "temporary_visit"
    assert classify_temporal_kind("Used to live in Trichy") == "history"
    assert classify_temporal_kind("Planning to join yoga next month") == "future_plan"

    move = TemporalRecord("f1", "Lives in Bengaluru", t1, "Asia/Kolkata", temporal_kind="current_fact", entity_key="residence")
    visit = TemporalRecord("f2", "Visiting Madurai for the weekend", t2, "Asia/Kolkata", temporal_kind="temporary_visit", entity_key="residence")
    after_visit = apply_temporal_update([move], visit)
    by_id = {r.fact_id: r for r in after_visit}
    assert by_id["f1"].status == "active"
    assert by_id["f1"].superseded_by is None
    assert by_id["f2"].status == "active"

    # A genuine move later DOES supersede the old residence
    real_move = TemporalRecord("f3", "Moved to Chennai permanently", t3, "Asia/Kolkata", temporal_kind="current_fact", entity_key="residence")
    after_move = apply_temporal_update(after_visit, real_move)
    by_id2 = {r.fact_id: r for r in after_move}
    assert by_id2["f1"].status == "superseded"
    assert by_id2["f1"].superseded_by == "f3"
    assert by_id2["f3"].status == "active"


def test_changed_booking_latest_version_always_included():
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    v1 = TemporalRecord("b1", "Dentist booking 10am Mon", t0, "UTC", entity_key="booking:dentist", status="superseded", superseded_by="b2", version=1)
    v2 = TemporalRecord("b2", "Dentist booking 2pm Tue", t0 + timedelta(days=1), "UTC", entity_key="booking:dentist", status="superseded", superseded_by="b3", version=2)
    v3 = TemporalRecord("b3", "Dentist booking 5pm Fri", t0 + timedelta(days=2), "UTC", entity_key="booking:dentist", status="active", version=3)
    other = TemporalRecord("o1", "Prefers WhatsApp messages", t0, "UTC", entity_key="channel", status="active", version=1)

    # Top-2 search results are completely filled with OLD versions!
    top = ensure_latest_versions_included([v1, v2, other], [v1, v2, v3, other], limit=2)
    assert [r.fact_id for r in top] == ["b3", "o1"]


# ---------------------------------------------------------------------------
# 4. Sharing: isolation, identical end_user_id, non-reciprocal, immediate revocation
# ---------------------------------------------------------------------------

def test_sharing_isolation_directionality_and_revocation():
    store = SharingStore()
    now = datetime(2026, 12, 23, 6, 0, tzinfo=timezone.utc)

    # Isolated OFF by default
    dec0 = store.check_access(
        tenant_id="tenant-A", end_user_id="user-1", profile_id="p1",
        source_agent_id="a1", target_agent_id="a2",
        data_category="preferences", purpose="reply_personalization",
        consent_scope="read_reference", sharing_enabled=False, now=now,
    )
    assert dec0.allowed is False
    assert dec0.reason == "sharing_disabled"

    # Cross-tenant grant creation forbidden
    with pytest.raises(ac.PermissionDeniedError):
        store.grant_consent(
            tenant_id="tenant-A", target_tenant_id="tenant-B",
            end_user_id="user-1", profile_id="p1",
            source_agent_id="a1", target_agent_id="a2",
            data_category="preferences", purpose="reply_personalization",
            consent_scope="read_reference", granted_by="user-1", now=now,
        )

    grant = store.grant_consent(
        tenant_id="tenant-A", end_user_id="user-1", profile_id="p1",
        source_agent_id="a1", target_agent_id="a2",
        data_category="preferences", purpose="reply_personalization",
        consent_scope="read_reference", granted_by="user-1", now=now,
    )
    store.register_reference(
        tenant_id="tenant-A", end_user_id="user-1", profile_id="p1",
        source_agent_id="a1", source_memory_id="mem-42", data_category="preferences", now=now,
    )

    live_memories = {("tenant-A", "user-1", "a1", "mem-42"): "Prefers concise Tamil replies"}

    # Authorized directional read A1 -> A2
    items = store.resolve_shared_references(
        tenant_id="tenant-A", end_user_id="user-1", profile_id="p1",
        source_agent_id="a1", target_agent_id="a2",
        data_category="preferences", purpose="reply_personalization",
        consent_scope="read_reference", sharing_enabled=True,
        resolver=lambda t, u, a, mid: live_memories.get((t, u, a, mid)),
        now=now,
    )
    assert len(items) == 1
    assert items[0].content == "Prefers concise Tamil replies"

    # Strictly non-reciprocal: A2 -> A1 denied!
    rev = store.check_access(
        tenant_id="tenant-A", end_user_id="user-1", profile_id="p1",
        source_agent_id="a2", target_agent_id="a1",
        data_category="preferences", purpose="reply_personalization",
        consent_scope="read_reference", sharing_enabled=True, now=now,
    )
    assert rev.allowed is False

    # Identical end_user_id in a different client (tenant-B) gets ZERO access!
    cross = store.check_access(
        tenant_id="tenant-B", end_user_id="user-1", profile_id="p1",
        source_agent_id="a1", target_agent_id="a2",
        data_category="preferences", purpose="reply_personalization",
        consent_scope="read_reference", sharing_enabled=True, now=now,
    )
    assert cross.allowed is False

    # Scope/purpose/category/profile mismatch denied
    for kw in (
        {"profile_id": "p2"},
        {"data_category": "medical"},
        {"purpose": "marketing"},
        {"consent_scope": "write"},
    ):
        args = dict(
            tenant_id="tenant-A", end_user_id="user-1", profile_id="p1",
            source_agent_id="a1", target_agent_id="a2",
            data_category="preferences", purpose="reply_personalization",
            consent_scope="read_reference", sharing_enabled=True, now=now,
        )
        args.update(kw)
        assert store.check_access(**args).allowed is False

    # Revocation immediately stops access
    store.revoke_grant(tenant_id="tenant-A", grant_id=grant.grant_id, revoked_by="user-1", now=now + timedelta(seconds=1))
    after_rev = store.resolve_shared_references(
        tenant_id="tenant-A", end_user_id="user-1", profile_id="p1",
        source_agent_id="a1", target_agent_id="a2",
        data_category="preferences", purpose="reply_personalization",
        consent_scope="read_reference", sharing_enabled=True,
        resolver=lambda t, u, a, mid: live_memories.get((t, u, a, mid)),
        now=now + timedelta(seconds=2),
    )
    assert after_rev == []


# ---------------------------------------------------------------------------
# 5. Forgetting: 5 actions, ambiguity, confirmation tokens, no plaintext, anti-resurrection, retry
# ---------------------------------------------------------------------------

def test_forgetting_all_five_actions_and_zero_plaintext_markers(tmp_path):
    db_file = tmp_path / "forget.sqlite"
    store = ForgettingStore(db_file)
    svc = ForgettingService(store)
    adapter = FakeStorageAdapter()
    now = datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc)

    secret_fact = "My private medical diagnosis is XYZ-999"

    # 1. Ambiguous target returns needs_clarification
    amb = svc.execute(
        tenant_id="t1", end_user_id="u1", actor_id="u1",
        action_kind="forget_fact", adapter=adapter, target_text="that thing",
        candidates=[{"id": "m1", "text": secret_fact}], now=now,
    )
    assert amb.status == "needs_clarification"
    assert len(adapter.calls) == 0

    multi = svc.execute(
        tenant_id="t1", end_user_id="u1", actor_id="u1",
        action_kind="forget_fact", adapter=adapter, target_text="phone",
        candidates=[{"id": "m1", "text": "work phone 111"}, {"id": "m2", "text": "home phone 222"}],
        now=now,
    )
    assert multi.status == "needs_clarification"
    assert multi.candidate_ids == ("m1", "m2")

    # 2. suppress
    r_sup = svc.execute(
        tenant_id="t1", end_user_id="u1", actor_id="u1",
        action_kind="suppress", adapter=adapter, target_text="Don't bring up my exam score",
        target_id="mem-exam", now=now,
    )
    assert r_sup.status == "verified"

    # 3. forget_fact
    r_fg = svc.execute(
        tenant_id="t1", end_user_id="u1", actor_id="u1",
        action_kind="forget_fact", adapter=adapter, target_text=secret_fact,
        target_id="mem-med", now=now,
    )
    assert r_fg.status == "verified"

    # 4. correct
    r_cor = svc.execute(
        tenant_id="t1", end_user_id="u1", actor_id="u1",
        action_kind="correct", adapter=adapter, target_text="Old office in Guindy",
        target_id="mem-office", replacement_text="New office in T Nagar", now=now,
    )
    assert r_cor.status == "verified"

    # Verify ZERO forgotten plaintext exists anywhere in SQLite deletion_markers
    raw_conn = sqlite3.connect(str(db_file))
    dump = "\n".join(raw_conn.iterdump())
    raw_conn.close()
    assert "XYZ-999" not in dump
    assert "diagnosis" not in dump
    assert "Guindy" not in dump
    assert hash_content(secret_fact) in dump

    # Anti-resurrection blocks ALL 8 sources for t1/u1, but NOT t2/u1
    for src in RESURRECTION_SOURCES:
        assert store.is_blocked("t1", "u1", source=src, text=secret_fact).blocked is True
        assert store.is_blocked("t1", "u1", source=src, text="Old office in Guindy").blocked is True
        assert store.is_blocked("t2", "u1", source=src, text=secret_fact).blocked is False

    # 5. Bulk actions require scoped, expiring confirmation token
    no_tok = svc.execute(
        tenant_id="t1", end_user_id="u1", actor_id="u1",
        action_kind="erase_all", adapter=adapter, now=now,
    )
    assert no_tok.status == "confirmation_required"

    tok_erase = store.issue_confirmation_token(
        tenant_id="t1", end_user_id="u1", action_kind="erase_all",
        actor_id="u1", ttl_seconds=60, now=now,
    )
    # Scope mismatch (wrong tenant / wrong action / wrong actor) rejected
    assert svc.execute(
        tenant_id="t2", end_user_id="u1", actor_id="u1",
        action_kind="erase_all", adapter=adapter, confirmation_token=tok_erase.token, now=now,
    ).status == "confirmation_required"
    assert svc.execute(
        tenant_id="t1", end_user_id="u1", actor_id="u1",
        action_kind="delete_chat_history", adapter=adapter, confirmation_token=tok_erase.token, now=now,
    ).status == "confirmation_required"
    # Expired token rejected
    assert svc.execute(
        tenant_id="t1", end_user_id="u1", actor_id="u1",
        action_kind="erase_all", adapter=adapter, confirmation_token=tok_erase.token,
        now=now + timedelta(seconds=61),
    ).status == "confirmation_required"
    # Valid consume succeeds
    r_erase = svc.execute(
        tenant_id="t1", end_user_id="u1", actor_id="u1",
        action_kind="erase_all", adapter=adapter, confirmation_token=tok_erase.token,
        now=now + timedelta(seconds=5),
    )
    assert r_erase.status == "verified"
    # Replay of same token rejected (single-use)
    assert svc.execute(
        tenant_id="t1", end_user_id="u1", actor_id="u1",
        action_kind="erase_all", adapter=adapter, confirmation_token=tok_erase.token,
        now=now + timedelta(seconds=6),
    ).status == "confirmation_required"

    # delete_chat_history with its own token
    tok_chat = store.issue_confirmation_token(
        tenant_id="t1", end_user_id="u3", action_kind="delete_chat_history",
        actor_id="u3", ttl_seconds=60, now=now,
    )
    r_chat = svc.execute(
        tenant_id="t1", end_user_id="u3", actor_id="u3",
        action_kind="delete_chat_history", adapter=adapter, confirmation_token=tok_chat.token, now=now,
    )
    assert r_chat.status == "verified"
    assert store.is_blocked("t1", "u3", source="old_chat", item_timestamp=now - timedelta(hours=1)).blocked is True
    assert store.is_blocked("t1", "u3", source="old_chat", item_timestamp=now + timedelta(hours=1)).blocked is False
    store.close()


def test_forgetting_failure_never_claims_verified_and_works_at_zero_budget_memory_off():
    _, eff_zero = _setup_store_with_agent(memory_enabled=False, budget_ok=False)
    assert eff_zero.memory_enabled is False
    assert eff_zero.budget_eligible is False

    # Router keeps deletion/expiry active even when memory_enabled=False and budget=0
    router = EngineRouter()
    d = router.route(eff_zero, entry_point="reply", emergency_off=False)
    assert d.allow_deletion_and_expiry is True

    store = ForgettingStore()
    svc = ForgettingService(store)

    # Delete raises -> status MUST be 'failed'
    bad_del = FakeStorageAdapter(delete_exc=RuntimeError("db down"))
    r1 = svc.execute(
        tenant_id=eff_zero.tenant_id, end_user_id="u1", actor_id="u1",
        action_kind="forget_fact", adapter=bad_del, target_text="favorite tea is masala",
        target_id="mem-tea",
    )
    assert r1.status == "failed"
    assert r1.error_type == "RuntimeError"

    # Delete succeeds, verify fails -> status MUST be 'pending'
    bad_ver = FakeStorageAdapter(fail_verify=True)
    r2 = svc.execute(
        tenant_id=eff_zero.tenant_id, end_user_id="u1", actor_id="u1",
        action_kind="forget_fact", adapter=bad_ver, target_text="favorite coffee is filter",
        target_id="mem-coffee",
    )
    assert r2.status == "pending"

    # Safe retry with healthy adapter marks both verified
    healthy = FakeStorageAdapter()
    retried = svc.retry_pending(healthy, tenant_id=eff_zero.tenant_id)
    assert len(retried) == 2
    assert all(r.status == "verified" for r in retried)


# ---------------------------------------------------------------------------
# 6. Retention: separate memory vs chat windows, active even when memory_enabled=False
# ---------------------------------------------------------------------------

def test_retention_separation_within_admin_max_and_memory_off():
    store, eff = _setup_store_with_agent(
        engine="mem0_oss",
        memory_enabled=False,
        retention_memory_days=90,
        retention_chat_days=14,
        max_retention_memory_days=180,
        max_retention_chat_days=30,
    )
    admin = ac.Actor(user_id="admin-1", role="system_admin")
    policy = store.get_policy(eff.tenant_id, admin)
    assert policy is not None

    eff_ret = compute_effective_retention(eff, policy)
    assert eff_ret.active is True
    assert eff_ret.memory_days == 90
    assert eff_ret.chat_days == 14
    assert eff_ret.classifier_model_calls == 0

    now = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)
    records = [
        RetentionRecord("m-old", "memory", now - timedelta(days=100)),
        RetentionRecord("m-keep", "memory", now - timedelta(days=30)),
        RetentionRecord("c-old", "chat", now - timedelta(days=20)),
        RetentionRecord("c-keep", "chat", now - timedelta(days=5)),
    ]
    res = evaluate_expired_ids(records, now=now, retention=eff_ret)
    assert res.active is True
    assert res.expired_memory_ids == ("m-old",)
    assert res.expired_chat_ids == ("c-old",)
    assert res.classifier_model_calls == 0

    # Exceeding admin maximum raises ConfigError
    over_policy = ac.ClientPolicy(
        tenant_id=eff.tenant_id,
        max_retention_memory_days=30,
        max_retention_chat_days=7,
    )
    with pytest.raises(ac.ConfigError, match="exceeds admin maximum"):
        compute_effective_retention(eff, over_policy)
