"""The sticky note's memory gate against the real Release B runtime (real config store): memory on gives the
full note; memory switched off, or no memory service here, gives safety facts only (past facts guard the reply in
code, nothing shown or written). The gate asks the memory service itself, so it never drifts from what Mem0
memory may do. Consent was deleted on 24 Dec: no record of any kind is needed."""
from __future__ import annotations

import pytest

pytest.importorskip("mem0")

from app.companion import engine
from tests.test_release_b_gateway import OWNER_A
from tests.test_release_b_startup import Network, _configure, _start, env  # noqa: F401

COMP = {"id": "agent-1", "tenant_id": "tenant-a", "chart_guard": True, "memory_level": 1}

def _mode(svc, user, service="svc"):
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    return engine._sticky_note_mode("tenant-a", COMP, {"id": user}, eff, svc.service if service == "svc" else None)


def test_the_sticky_note_follows_release_b_memory(env):
    svc = _start(Network())
    _configure(svc)
    assert _mode(svc, "user-1") == "on"            # Release B decides, not the legacy level
    assert _mode(svc, "user-2") == "on"            # no record of any kind is needed any more
    cfg = svc.config_store.get_agent_config_internal("tenant-a", "agent-1")
    svc.config_store.update_agent_config("tenant-a", "agent-1", {"memory_enabled": False}, OWNER_A,
                                         expected_version=cfg.config_version)
    assert _mode(svc, "user-1") == "safety_only"   # the business switched memory off


def test_no_memory_service_means_safety_facts_only(env):
    svc = _start(Network())
    _configure(svc)
    assert _mode(svc, "user-1", service=None) == "safety_only"
