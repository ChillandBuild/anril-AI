"""Read-only checks for a Jothidar candidate. No policy updates, routing writes or provider calls."""
from .agent_config import AgentConfigStore, EffectiveConfig
from .config_catalog import FIXED_EMBEDDING_DIMS, FIXED_EMBEDDING_MODEL, ModelEntry
from .jothidar_replay import picked_writer
from .jothidar_replay_inventory import ReplayScope

REPLY_MODEL = "google/gemini-3.8-flash"


def _writer_route(entry: ModelEntry) -> str:
    return "direct_google" if "direct_google" in entry.allowed_routes else entry.default_route


def preview(scope: ReplayScope, *, writer_model_id: str) -> dict:
    """Only model overrides. The caller must preserve sharing, retention and other agent controls."""
    return {
        "engine": "mem0_oss", "preset_id": "custom", "reply_model_id": REPLY_MODEL,
        "writer_model_id": picked_writer(writer_model_id).model_id, "writer_mode": "single", "specialised_writers": None,
        "embedding_model_id": FIXED_EMBEDDING_MODEL, "embedding_dims": FIXED_EMBEDDING_DIMS,
        "reply_fallback_chain": (), "writer_fallback_chain": (), "small_talk_enabled": False,
        "small_talk_model_id": None, "extraction_timing": {"mode": "per_exchange"},
    }


def validate_candidate(store: AgentConfigStore, scope: ReplayScope, *, credential_id: str,
                       writer_model_id: str) -> EffectiveConfig:
    """Verify the snapshot in isolation. This does not prove key validity or authorise activation."""
    writer_route = _writer_route(picked_writer(writer_model_id))
    policy = store.get_policy_internal(scope.tenant_id)
    effective = store.resolve_effective(scope.tenant_id, scope.agent_id)
    if not policy or policy.credit_fallback_enabled or policy.default_funding_source != "customer_byok":
        raise ValueError("Require customer funding with fallback disabled")
    keys = [ref for ref in store.list_credential_refs_internal(scope.tenant_id)
            if ref.owner_type == "customer_byok" and ref.status == "active" and not ref.revoked_at]
    refs = [ref for ref in keys if ref.provider == "google" and ref.route_id == "direct_google"]
    if (len(refs) != 1 or not credential_id or refs[0].id != credential_id
            or not refs[0].isolation_verified or refs[0].tenant_id != scope.tenant_id):
        raise ValueError("Expected a verified client-owned Gemini credential")
    if writer_route != "direct_google":
        writer_keys = [ref for ref in keys if ref.route_id == writer_route]
        if (len(writer_keys) != 1 or not writer_keys[0].isolation_verified
                or writer_keys[0].tenant_id != scope.tenant_id):
            raise ValueError("Expected one verified client-owned key for the memory writer")
    if (effective.mode != "release_b" or not effective.dispatch_allowed or effective.unavailable_reasons
            or not effective.memory_enabled or effective.engine != "mem0_oss"
            or effective.reply_model_id != REPLY_MODEL or effective.writer_model_id != writer_model_id
            or effective.writer_mode != "single" or effective.specialised_writers
            or effective.extraction_timing.get("mode") != "per_exchange"
            or effective.embedding_model_id != FIXED_EMBEDDING_MODEL or effective.embedding_dims != FIXED_EMBEDDING_DIMS
            or effective.reply_route != "direct_google" or effective.embedding_route != "direct_google"
            or effective.writer_routes != {writer_model_id: writer_route}
            or {effective.reply_funding_source, effective.writer_funding_source,
                effective.embedding_funding_source} != {"customer_byok"}
            or effective.small_talk_enabled or effective.reply_fallback_chain or effective.writer_fallback_chain):
        raise ValueError("Jothidar model, funding, or dispatch mismatch")
    return effective
