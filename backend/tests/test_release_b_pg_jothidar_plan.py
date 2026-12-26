"""Jothidar's post-switch settings in a disposable schema only."""
import dataclasses

import pytest

from app.companion.agent_config import Actor, AgentConfigStore, ClientPolicy, CredentialRef
from app.companion.jothidar_replay_inventory import ReplayScope


LUNA = "openai/gpt-6-luna"
FLASH_LITE = "google/gemini-3.5-flash-lite"


def _google(credential_id, tenant):
    return CredentialRef(credential_id, tenant, "customer_byok", "google", "direct_google", "vault/fixture", "1234",
                         isolation_verified=True)


def _openrouter(credential_id, tenant, **over):
    return CredentialRef(**{**dict(id=credential_id, tenant_id=tenant, owner_type="customer_byok", provider="openrouter",
                                   route_id="openrouter_standard", secret_ref="vault/fixture", masked_tail="1234",
                                   isolation_verified=True), **over})


def test_jothidar_plan_uses_the_picked_writer_on_its_own_client_owned_route(pg_target):
    from app.companion.jothidar_plan import preview, validate_candidate

    scope = ReplayScope("test-business", "test-character")
    admin = Actor("operator", "system_admin")
    store = AgentConfigStore(pg_target)
    reply = "google/gemini-3.8-flash"
    store.put_policy(ClientPolicy(
        tenant_id=scope.tenant_id, allowed_reply_models=(reply,), allowed_writer_models=(LUNA, FLASH_LITE),
        allow_unverified_models=True, provider_routes={"google": "direct_google", "embedding": "direct_google"},
        default_funding_source="customer_byok", daily_limit_usd_pico=10**12), admin)
    with pytest.raises(TypeError):
        preview(scope)
    for not_a_writer in (None, "", "google/gemini-3.1-flash-lite"):
        with pytest.raises(ValueError, match="memory writer"):
            preview(scope, writer_model_id=not_a_writer)
    store.create_agent_config(scope.tenant_id, scope.agent_id, admin, overrides=preview(scope, writer_model_id=LUNA))
    store.register_credential_ref(_google("expected", scope.tenant_id), admin)

    def check(writer=LUNA):
        return validate_candidate(store, scope, credential_id="expected", writer_model_id=writer)

    with pytest.raises(ValueError):          # nobody has given a key that can pay for Luna
        check()
    store.register_credential_ref(_openrouter("anrils", scope.tenant_id, owner_type="anril_managed"), admin)
    with pytest.raises(ValueError):          # Anril's own key does not stand in for the client's
        check()
    store.register_credential_ref(_openrouter("clients", scope.tenant_id), admin)
    candidate = check()
    assert candidate.writer_model_id == LUNA
    assert candidate.writer_routes == {LUNA: "openrouter_standard"}
    with pytest.raises(ValueError):          # what is saved must be what was picked
        check(FLASH_LITE)
    # The store keeps one client key per route: a new one takes the old one's place, and must be checked itself.
    store.register_credential_ref(_openrouter("second", scope.tenant_id, isolation_verified=False), admin)
    with pytest.raises(ValueError):
        check()
    store.register_credential_ref(_openrouter("second", scope.tenant_id), admin)
    assert check().writer_routes == {LUNA: "openrouter_standard"}
    store.revoke_credential_ref(scope.tenant_id, "second", admin)
    with pytest.raises(ValueError):
        check()


def test_jothidar_plan_preserves_other_agents_and_requires_direct_customer_routes(pg_target):
    from functools import partial

    from app.companion import jothidar_plan
    WRITER_MODEL = FLASH_LITE
    preview = partial(jothidar_plan.preview, writer_model_id=WRITER_MODEL)
    validate_candidate = partial(jothidar_plan.validate_candidate, writer_model_id=WRITER_MODEL)

    scope = ReplayScope("test-business", "test-character")
    admin = Actor("operator", "system_admin")
    store = AgentConfigStore(pg_target)
    reply = "google/gemini-3.8-flash"
    policy = ClientPolicy(
        tenant_id=scope.tenant_id, allowed_reply_models=(reply,), allowed_writer_models=(WRITER_MODEL,),
        allow_unverified_models=True, provider_routes={"google": "direct_google", "embedding": "direct_google"},
        default_funding_source="customer_byok", daily_limit_usd_pico=10**12,
    )
    store.put_policy(policy, admin)
    before = store.resolve_effective(scope.tenant_id, "other")
    proposal = preview(scope)
    assert store.resolve_effective(scope.tenant_id, scope.agent_id).mode == "legacy_pinned"
    store.create_agent_config(scope.tenant_id, scope.agent_id, admin, overrides=proposal)
    with pytest.raises(ValueError):
        validate_candidate(store, scope, credential_id="expected")
    store.register_credential_ref(CredentialRef("expected", scope.tenant_id, "customer_byok", "google",
                                               "direct_google", "vault/fixture", "1234", isolation_verified=True), admin)
    candidate = validate_candidate(store, scope, credential_id="expected")
    assert candidate.reply_model_id == reply
    assert candidate.writer_model_id == "google/gemini-3.5-flash-lite"
    assert candidate.embedding_model_id == "gemini-embedding-2"
    assert candidate.preset_id == "custom"
    assert store.resolve_effective(scope.tenant_id, "other") == before
    for wrong in (ReplayScope("other", scope.agent_id), ReplayScope(scope.tenant_id, "other")):
        with pytest.raises(ValueError):
            validate_candidate(store, wrong, credential_id="expected")
    with pytest.raises(ValueError):
        validate_candidate(store, scope, credential_id="other")
    store.put_policy(dataclasses.replace(policy, credit_fallback_enabled=True,
                                         credit_fallback_sources=("anril_managed",)), admin)
    with pytest.raises(ValueError):
        validate_candidate(store, scope, credential_id="expected")
