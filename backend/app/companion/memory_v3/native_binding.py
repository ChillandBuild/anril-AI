"""Request-local native memory binding for isolated offline conversation replays.

Only the host can supply a session. No provider, identity or flag is read from
user messages, customer settings or request JSON. Without a bound replay session,
mem0_host decides; it is off by default.
"""
from contextlib import contextmanager
from contextvars import ContextVar

_session = ContextVar("offline_native_session", default=None)


@contextmanager
def bind_offline_session(session):
    from .mem0_native_runtime import MEM0_NATIVE_ENGINE_NAME, RuntimeSession

    if (not isinstance(session, RuntimeSession) or session.identity.environment != "offline"
            or session.identity.engine != MEM0_NATIVE_ENGINE_NAME or not session.identity.conversation_id):
        raise ValueError("An offline native session with a conversation is required")
    token = _session.set(session)
    try:
        yield session
    finally:
        _session.reset(token)


def for_conversation(tenant, companion, conversation):
    session = _session.get()
    if session is None:
        from . import mem0_host

        return mem0_host.select(tenant, companion, conversation)
    from .contracts import ScopeError

    identity = session.identity
    if (identity.tenant_id != tenant or identity.agent_id != companion["id"]
            or identity.user_id != conversation["end_user_id"]
            or identity.conversation_id != conversation["id"]
            or conversation.get("tenant_id", tenant) != tenant
            or companion.get("tenant_id", tenant) != tenant
            or conversation.get("companion_id", companion["id"]) != companion["id"]
            or (companion.get("memory_level") or 1) < 2 or companion.get("_pilot")):
        raise ScopeError("Offline memory session conflicts with the active conversation")
    return session
