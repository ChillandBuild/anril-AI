"""Paid writer and embedding calls for Mem0 Native, billed to the client whose memory it is.

Every call goes through LiveProviders: pinned models and routes, a daily limit per client, charge reserved
before sending, one attempt. An unclear charge stops that client's memory (never another client's) until a
person checks it.
"""
import threading
from pathlib import Path

from .live_providers import WRITER_MODEL, LiveProviders
from .mem0_native import NativeEmbedderBridge, NativeWriterAdapter

WRITER_TOKENS = 1000   # what the paid staging runs used; Mem0 lists several facts in one answer


def _live(path, tenant, cap):
    from app.config_dynamic import require_tenant_setting

    key = require_tenant_setting("openrouter_api_key", tenant)
    return LiveProviders(path, tenant, cap, key, key, writer_tokens=WRITER_TOKENS, writer_json=True,
                         embed_via="openrouter")


class _Writer(NativeWriterAdapter):
    def __init__(self, providers):
        super().__init__(WRITER_MODEL, transport=_unused)
        self._providers = providers

    def generate_response(self, messages, *, scope=None):
        return self._providers.of(scope.tenant_id).write(messages)


class _Embedder(NativeEmbedderBridge):
    def __init__(self, providers):
        super().__init__(self._send)
        self._providers, self._now = providers, threading.local()

    def _dispatch(self, text, action, *, scope=None):
        self._now.tenant = scope.tenant_id
        return super()._dispatch(text, action, scope=scope)

    def _send(self, text, task):
        kind = "query" if task == self.query_task else "document"
        return self._providers.of(self._now.tenant).embed(text, kind)


def _unused(*_args, **_kwargs):
    raise RuntimeError("Mem0 calls must go through the client's own account")


class TenantProviders:
    def __init__(self, root, environment, daily_cap_inr, make=_live):
        self._path = Path(root) / f"provider-budget-{environment}.sqlite3"
        self._cap, self._make = daily_cap_inr, make

    def of(self, tenant):
        # made per call, so a changed key or limit applies at once; the ledger file holds all the state
        return self._make(self._path, tenant, self._cap)

    def has_room(self, tenant):
        return self.of(tenant).has_room()

    def writer(self):
        return _Writer(self)

    def embedder(self):
        return _Embedder(self)
