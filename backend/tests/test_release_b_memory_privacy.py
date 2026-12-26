"""Tests for Phase 2C purpose-based privacy protection for Release B / Mem0 memory writing."""

from __future__ import annotations

import asyncio
import inspect
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from app.companion import agent_config as ac
from app.companion import config_catalog as catalog
from app.companion import engine, memory_card, memory_lab, memory_privacy, memory_refresh, memory_sweep, release_b_runtime, store
from app.companion.gateway import (
    AdapterRawResponse,
    CredentialVault,
    InMemorySecretBackend,
    RouteCapabilities,
    SpendingLedger,
    UnifiedGateway,
    build_default_adapters,
)
from app.companion.lifecycle import ForgettingStore, MemoryPauseTracker, SharingStore
from app.companion.memory_privacy import (
    EMAIL_HIDDEN,
    PHONE_HIDDEN,
    PURPOSE_PERMISSIONS,
    ScrubResult,
    safe_log_summary,
    scrub_exchange_for_memory_writer,
    scrub_for_memory_writer,
)
from app.companion.release_b_runtime import ReleaseBRuntime
from app.services import ai_reply

ADMIN = ac.Actor(user_id="admin-privacy", role="system_admin")
USD = ac.UNITS_PER_USD
PICKS = {
    "engine": "mem0_oss",
    "writer_model_id": "openai/gpt-6-luna",
    "reply_model_id": "deepseek/deepseek-v4.1-flash-1214",
}


# ---------------------------------------------------------------------------
# 1. Purpose-based permission matrix & zero consent workflow
# ---------------------------------------------------------------------------


def test_purpose_permissions_matrix_and_no_consent_workflow():
    assert set(PURPOSE_PERMISSIONS.keys()) == {"reply", "chat_history", "memory_writer", "logs"}

    # Reply and chat_history preserve authorised app functionality
    assert PURPOSE_PERMISSIONS["reply"]["phone_numbers"] == "allow"
    assert PURPOSE_PERMISSIONS["chat_history"]["phone_numbers"] == "allow"
    assert PURPOSE_PERMISSIONS["chat_history"]["birth_details"] == "allow"
    assert PURPOSE_PERMISSIONS["chat_history"]["secrets_and_keys"] == "redact"

    # Memory writer is strict on all PII / secrets / birth details while allowing life facts
    mw = PURPOSE_PERMISSIONS["memory_writer"]
    assert mw["phone_numbers"] == "redact"
    assert mw["emails"] == "redact"
    assert mw["birth_details"] == "redact"
    assert mw["otps_and_pins"] == "redact"
    assert mw["secrets_and_keys"] == "redact"
    assert mw["life_facts"] == "allow"

    # Logs never permit raw data
    logs = PURPOSE_PERMISSIONS["logs"]
    for key in ("phone_numbers", "emails", "birth_details", "otps_and_pins", "secrets_and_keys", "life_facts"):
        assert logs[key] == "deny"
    assert logs["redacted_kinds_summary"] == "allow"

    # Zero consent workflow flags or references in memory_privacy
    src = inspect.getsource(memory_privacy).lower()
    assert "consent" not in src


# ---------------------------------------------------------------------------
# 2. Phone number redaction across Indian & international formats
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_phone,text",
    [
        ("9876543210", "Call me on 9876543210 tomorrow"),
        ("98765 43210", "My number is 98765 43210"),
        ("98765-43210", "WhatsApp 98765-43210 please"),
        ("987 654 3210", "Reach me at 987 654 3210"),
        ("987-654-3210", "Phone: 987-654-3210."),
        ("+91 9876543210", "Call +91 9876543210 anytime"),
        ("+91-98765-43210", "My mobile +91-98765-43210"),
        ("+919876543210", "Ping +919876543210"),
        ("919876543210", "Save 919876543210"),
        ("09876543210", "Dial 09876543210"),
        ("044-23456789", "Landline 044-23456789"),
        ("+1 (415) 555-2671", "US contact +1 (415) 555-2671"),
        ("+44 7911 123456", "UK mobile +44 7911 123456"),
        ("+65 9123 4567", "SG number +65 9123 4567"),
    ],
)
def test_phone_numbers_are_redacted(raw_phone, text):
    res = scrub_for_memory_writer(text)
    assert isinstance(res, ScrubResult)
    assert res.changed is True
    assert "phone" in res.redacted_kinds
    assert PHONE_HIDDEN in res.text
    assert raw_phone not in res.text


# ---------------------------------------------------------------------------
# 3. OTPs, verification codes, PINs (English, Tanglish, Tamil)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "secret_digits,text",
    [
        ("482913", "my OTP is 482913"),
        ("918273", "Your verification code is 918273."),
        ("554433", "code: 554433"),
        ("776655", "The code is 776655"),
        ("482913", "482913 is my verification code"),
        ("4821", "My ATM pin is 4821"),
        ("8899", "passcode is 8899"),
        ("654321", "2fa code 654321"),
        ("482913", "en otp 482913"),
        ("482913", "482913 dhaan otp"),
        ("482913", "482913 nu otp vandhuchu"),
        ("482913", "enoda otp number vandhu 482913"),
        ("4821", "4821 dhaan en pin"),
        ("482913", "ஓடிபி 482913"),
        ("4821", "பின் எண் 4821"),
    ],
)
def test_otps_and_pins_english_tanglish_tamil_are_redacted(secret_digits, text):
    res = scrub_for_memory_writer(text)
    assert res.changed is True
    assert "otp" in res.redacted_kinds
    assert secret_digits not in res.text
    assert memory_card.HIDDEN in res.text


# ---------------------------------------------------------------------------
# 4. Secrets, API keys, emails, cards via mask_secrets + privacy guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sensitive_value,text,expected_kind",
    [
        ("ABCDE1234F", "My PAN is ABCDE1234F", "secret"),
        ("SBIN0001234", "IFSC SBIN0001234", "secret"),
        ("4111 1111 1111 1111", "Card 4111 1111 1111 1111", "secret"),
        ("1234 5678 9012", "Aadhaar 1234 5678 9012", "secret"),
        ("tiger123", "My password is tiger123", "secret"),
        ("sk-proj-1234567890abcdef", "Key is sk-proj-1234567890abcdef", "secret"),
        ("AIzaSyDummySecretValue12345", "Use AIzaSyDummySecretValue12345", "secret"),
        ("eyJhbGciOiJIUzI1NiJ9.payload", "Bearer eyJhbGciOiJIUzI1NiJ9.payload", "secret"),
        ("my_secret_value_99", "api_key=my_secret_value_99", "secret"),
        ("priya.k@example.com", "Email me at priya.k@example.com", "email"),
    ],
)
def test_secrets_api_keys_cards_and_emails_are_redacted(sensitive_value, text, expected_kind):
    res = scrub_for_memory_writer(text)
    assert res.changed is True
    assert expected_kind in res.redacted_kinds
    assert sensitive_value not in res.text


# ---------------------------------------------------------------------------
# 5. Birth details redacted AND false positives preserved
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "forbidden_fragment,text,expected_kept",
    [
        ("19 Nov 2003", "I was born on 19 Nov 2003 at 10:30 AM in Madurai. Will I get a job?", "Will I get a job?"),
        ("19-11-2003", "My DOB is 19-11-2003. I live in Chennai.", "I live in Chennai."),
        ("19-11-2003", "My DOB is 19-11-2003 and I live in Chennai.", ""),
        ("10:30 AM", "Birth date: 19-11-2003\nBirth time: 10:30 AM\nBirth place: Madurai", ""),
        ("06:15 AM", "Name is Arun, TOB: 06:15 AM, POB: Trichy.", "Name is Arun"),
        ("15-08-1990", "My birthday is 15-08-1990, I work in Salem.", "I work in Salem."),
        ("madurai", "I was born in madurai. I work in Chennai.", "I work in Chennai."),
        ("porandhen", "naan 2003la porandhen, Madurai la. Enakku coffee pidikkum.", "Enakku coffee pidikkum."),
        ("madurai la", "naan madurai la porandhen. Ipo Chennai la irukken.", "Ipo Chennai la irukken."),
        ("மதுரையில்", "நான் 10.30 மணிக்கு மதுரையில் பிறந்தேன். வேலை கிடைக்குமா?", "வேலை கிடைக்குமா?"),
        ("மதுரையில்", "நான் மதுரையில் பிறந்தேன். சென்னையில் வேலை செய்கிறேன்.", "சென்னையில் வேலை செய்கிறேன்."),
        ("78.1198", "Place coordinates: 9.9252, 78.1198", ""),
    ],
)
def test_birth_details_redacted_while_non_birth_clauses_stay(forbidden_fragment, text, expected_kept):
    res = scrub_for_memory_writer(text)
    assert res.changed is True
    assert "birth_details" in res.redacted_kinds
    assert forbidden_fragment not in res.text
    if expected_kept:
        assert expected_kept in res.text


@pytest.mark.parametrize(
    "safe_text",
    [
        "Lives in Chennai",
        "Exam is in May",
        "Son is in Class 5",
        "Daughter is in Class 5",
        "Wedding in May 2027",
        "Works in a bank in Madurai",
        "Salary is 50000",
        "Salary is Rs 50000 per month",
        "My postal pin code is 600001",
        "Use promo code 5000 at checkout",
        "Error code is 404",
        "My exam is on 5 Dec 2026.",
        "Rahu dasa started on 23 Jun 2026.",
        "Happy birthday!",
        "My baby was born healthy",
        "I was born at night",
        "என் பிறந்த நட்சத்திரம் உத்திரம்.",
        "ஜனன ஜாதகத்தில் 7ம் இடம் பலமாக உள்ளது.",
        "En peru Karthik, naan Coimbatore la software engineer ah work panren.",
        "நான் சென்னையில் வசிக்கிறேன், எனக்கு காபி ரொம்ப பிடிக்கும்.",
    ],
)
def test_ordinary_non_birth_facts_and_numbers_are_not_falsely_stripped(safe_text):
    res = scrub_for_memory_writer(safe_text)
    assert res.changed is False
    assert res.redacted_kinds == ()
    assert res.text == safe_text


# ---------------------------------------------------------------------------
# 6. End-to-end reply preserves live reply + chat history while scrubbing Mem0
# ---------------------------------------------------------------------------


class _FakeReplyStore:
    def __init__(self, companion: dict):
        self.companion = dict(companion)
        self.saved_messages: list[dict[str, Any]] = []
        self._seq = 0

    def install(self, monkeypatch) -> None:
        monkeypatch.setattr(store, "get_companion", self.get_companion)
        monkeypatch.setattr(store, "find_or_create_end_user", self.find_or_create_end_user)
        monkeypatch.setattr(store, "open_conversation", self.open_conversation)
        monkeypatch.setattr(store, "recent_messages", self.recent_messages)
        monkeypatch.setattr(store, "save_message", self.save_message)
        monkeypatch.setattr(store, "set_conversation_mood", self.set_conversation_mood)
        monkeypatch.setattr(store, "person_verdicts", self.person_verdicts)

    async def get_companion(self, tenant_id: str, companion_id: str):
        return dict(self.companion) if companion_id == self.companion["id"] and tenant_id == self.companion["tenant_id"] else None

    async def find_or_create_end_user(self, tenant_id, external_user_id, display_name=None, timezone_name=None, profile_name=None):
        return {"id": "eu-privacy-1", "tenant_id": tenant_id, "external_user_id": external_user_id, "timezone": timezone_name}

    async def open_conversation(self, tenant_id, companion_id, end_user_id, default_mood="calm"):
        return {"id": "conv-privacy-1", "tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": end_user_id, "mood": default_mood}

    async def recent_messages(self, tenant_id, companion_id, end_user_id, limit=10, after=None):
        return []

    async def save_message(self, tenant_id, conversation, role, content, **extra):
        self._seq += 1
        row = {"id": f"msg-{self._seq}", "role": role, "content": content, **extra}
        self.saved_messages.append(row)
        return row

    async def set_conversation_mood(self, tenant_id, conversation_id, mood):
        return None

    async def person_verdicts(self, tenant_id, companion_id, end_user_id, after=None):
        return []


class _PrivacyTransport:
    def __init__(self, reply_text: str):
        self.calls: list[dict[str, Any]] = []
        self.reply_text = reply_text

    def __call__(self, adapter_req) -> AdapterRawResponse:
        self.calls.append({"role": adapter_req.role, "body": dict(adapter_req.body)})
        if adapter_req.role == "writer":
            payload = {
                "model": adapter_req.model_id,
                "structured": {"memories": [{"id": "m1", "text": "Lives in Chennai"}]},
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "cost": 0.0001, "is_byok": False},
            }
        elif adapter_req.role == "embedding":
            payload = {
                "model": adapter_req.model_id,
                "embedding": [0.0] * catalog.FIXED_EMBEDDING_DIMS,
                "usage": {"prompt_tokens": 10, "completion_tokens": 0, "cost": 0.0, "is_byok": False},
            }
        else:
            payload = {
                "model": adapter_req.model_id,
                "content": self.reply_text,
                "usage": {"prompt_tokens": 40, "completion_tokens": 20, "cost": 0.0001, "is_byok": False},
            }
        return AdapterRawResponse(http_status=200, payload=payload, payer_owner_type=adapter_req.expected_funding_source)


def _build_test_runtime(tmp_path, transport):
    cfg_store = ac.AgentConfigStore()
    cfg_store.put_policy(
        ac.ClientPolicy(
            tenant_id="t-priv",
            allowed_reply_models=(PICKS["reply_model_id"],),
            allowed_writer_models=(PICKS["writer_model_id"],),
            allowed_engines=("mem0_oss",),
            allowed_presets=("balanced", "custom"),
        ),
        ADMIN,
    )
    vault = CredentialVault(config_store=cfg_store, secret_backend=InMemorySecretBackend())
    for route, provider in (
        ("openrouter", "openrouter"),
        ("openrouter_standard", "openrouter"),
        ("google_byok", "openrouter"),
        ("anthropic_byok", "openrouter"),
        ("direct_google", "google"),
        ("direct_anthropic", "anthropic"),
    ):
        vault.store_credential(
            tenant_id="t-priv",
            owner_type="anril_managed",
            provider=provider,
            route_id=route,
            plaintext_key=f"sk-fake-{route}-1234",
            actor=ADMIN,
            workspace_tag=f"ws-{route}",
            isolation_verified=True,
        )
    ledger = SpendingLedger(tmp_path / "ledger.sqlite")
    ledger.configure_budget("t-priv", daily_limit_pico=10 * USD, monthly_limit_pico=100 * USD, emergency_allowance_pico=0, budget_timezone="UTC")
    caps = {
        route: RouteCapabilities(
            route_id=route,
            supports_reply=True,
            supports_tools=True,
            supports_structured_output=True,
            supports_embedding=route in ("google_byok", "direct_google"),
            embedding_model_id=(catalog.FIXED_EMBEDDING_MODEL if route in ("google_byok", "direct_google") else None),
            embedding_dims=(catalog.FIXED_EMBEDDING_DIMS if route in ("google_byok", "direct_google") else None),
            verified=True,
        )
        for route in ("openrouter", "openrouter_standard", "google_byok", "anthropic_byok", "direct_google", "direct_anthropic")
    }
    adapters = build_default_adapters(transports={r: transport for r in caps}, capabilities_overrides=caps)
    gateway = UnifiedGateway(vault=vault, ledger=ledger, adapters=adapters)
    cfg_store.create_agent_config("t-priv", "agent-priv", ADMIN, language="en", overrides=PICKS)
    rt = ReleaseBRuntime(
        config_store=cfg_store,
        gateway=gateway,
        pause_tracker=MemoryPauseTracker(tmp_path / "pause.sqlite"),
        sharing_store=SharingStore(tmp_path / "sharing.sqlite"),
        forgetting_store=ForgettingStore(tmp_path / "forgetting.sqlite"),
    )
    return rt


def test_engine_reply_preserves_live_reply_and_chat_history_while_scrubbing_mem0(tmp_path, monkeypatch):
    transport = _PrivacyTransport(
        "[mood: calm] [used: talk] Got it, I noted your callback 9876543210 and that you live in Chennai."
    )
    rt = _build_test_runtime(tmp_path, transport)
    release_b_runtime.set_runtime_for_tests(rt)
    monkeypatch.setattr(ai_reply, "_provider_for", lambda tid, model=None: ("google", "fake"))
    monkeypatch.setattr(memory_refresh, "schedule", lambda *a, **kw: None)
    monkeypatch.setattr(memory_sweep, "zone_of", lambda *a, **kw: asyncio.sleep(0))
    monkeypatch.setattr(memory_lab, "reply_event", lambda *a, **kw: None)

    fake_store = _FakeReplyStore({
        "id": "agent-priv",
        "tenant_id": "t-priv",
        "name": "Priya",
        "status": "live",
        "language": "en",
        "default_mood": "calm",
        "memory_level": 2,
        "memory_engine": "card",
        "system_prompt": "You are Priya.",
    })
    fake_store.install(monkeypatch)

    try:
        user_msg = (
            "Call me on 9876543210, my OTP is 482913, email kavi@example.com. "
            "I was born on 19 Nov 2003 in Madurai. I live in Chennai."
        )
        res = asyncio.run(engine.reply("agent-priv", "t-priv", "ext-1", user_msg))

        # 1. Live reply keeps authorised functionality intact
        assert res.status == "done"
        assert "9876543210" in res.text
        assert "Chennai" in res.text

        # 2. DB chat history preserves existing mask_secrets behaviour (OTP masked, callback phone kept)
        saved_user = fake_store.saved_messages[0]["content"]
        saved_assistant = fake_store.saved_messages[1]["content"]
        assert "482913" not in saved_user
        assert "9876543210" in saved_user
        assert "kavi@example.com" in saved_user
        assert "19 Nov 2003" in saved_user
        assert "9876543210" in saved_assistant

        # 3. Mem0 writer call receives strictly scrubbed user and assistant messages
        writer_calls = [c for c in transport.calls if c["role"] == "writer"]
        assert len(writer_calls) == 1
        sent = str(writer_calls[0]["body"])
        for leaked in ("9876543210", "482913", "kavi@example.com", "19 Nov 2003", "Madurai"):
            assert leaked not in sent
        assert "I live in Chennai" in sent
        assert "Chennai" in sent
    finally:
        release_b_runtime.set_runtime_for_tests(None)


# ---------------------------------------------------------------------------
# 7 & 8. Defense-in-depth in record_and_schedule_exchange & safe logging
# ---------------------------------------------------------------------------


def test_direct_record_and_schedule_exchange_scrubs_and_logs_only_kinds(tmp_path, caplog):
    transport = _PrivacyTransport("ok")
    rt = _build_test_runtime(tmp_path, transport)

    # Path A: direct call without memory_service (PendingExchange buffer -> writer dispatch)
    with caplog.at_level(logging.INFO, logger="app.companion.release_b_runtime"):
        result = rt.record_and_schedule_exchange(
            tenant_id="t-priv",
            companion={"id": "agent-priv"},
            end_user_id="eu-direct-1",
            user_message=(
                "Call 9876543210, verification code is 771122, email a@b.com, "
                "born on 19 Nov 2003 in Madurai. Works in Coimbatore."
            ),
            assistant_message="Sure, I noted 9876543210 and Coimbatore.",
            observation_at=datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc),
            timezone_name="Asia/Kolkata",
            conversation_id="conv-direct-1",
            exchange_id="ex-direct-1",
        )
    assert result.status == "dispatched"
    writer_calls = [c for c in transport.calls if c["role"] == "writer"]
    assert len(writer_calls) == 1
    dispatched_body = str(writer_calls[0]["body"])
    for leaked in ("9876543210", "771122", "a@b.com", "19 Nov 2003", "Madurai"):
        assert leaked not in dispatched_body
    assert "Works in Coimbatore" in dispatched_body

    # Logs must contain redaction kind names and NEVER raw PII
    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "redacted=" in log_text
    for kind in ("otp", "email", "phone", "birth_details"):
        assert kind in log_text
    for leaked in ("9876543210", "771122", "a@b.com", "19 Nov 2003", "Madurai", "Coimbatore"):
        assert leaked not in log_text

    # Path B: direct call WITH memory_service attached (Exchange passed to memory_service.record)
    recorded: list[Any] = []

    class _SpyMemoryService:
        jobs = None

        def record(self, eff, owner, exchange, *, flush_now=False):
            recorded.append((eff, owner, exchange, flush_now))
            return "queued"

    rt.memory_service = _SpyMemoryService()
    rt.record_and_schedule_exchange(
        tenant_id="t-priv",
        companion={"id": "agent-priv"},
        end_user_id="eu-direct-2",
        user_message="API sk-proj-1234567890abcdef, phone +91 98765 43210, lives in Salem.",
        assistant_message="Noted +91 98765 43210, lives in Salem.",
        observation_at=datetime(2026, 12, 25, 10, 5, tzinfo=timezone.utc),
        timezone_name="Asia/Kolkata",
        conversation_id="conv-direct-2",
        exchange_id="ex-direct-2",
    )
    assert len(recorded) == 1
    exchange = recorded[0][2]
    assert "sk-proj-1234567890abcdef" not in exchange.user_text
    assert "98765 43210" not in exchange.user_text
    assert "98765 43210" not in exchange.assistant_text
    assert "lives in Salem" in exchange.user_text
    assert "lives in Salem" in exchange.assistant_text


def test_scrub_exchange_and_safe_log_summary():
    u, a, kinds = scrub_exchange_for_memory_writer(
        "My phone is 9876543210 and I live in Chennai",
        "Your OTP 482913 is valid, email me@test.com",
    )
    assert "9876543210" not in u
    assert "I live in Chennai" in u
    assert "482913" not in a
    assert "me@test.com" not in a
    assert kinds == ("phone", "otp", "email")
    assert safe_log_summary(kinds) == "redacted=phone,otp,email"
    assert safe_log_summary(()) == "redacted=none"
