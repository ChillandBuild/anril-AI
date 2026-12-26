"""A failure after the settings write must not leave settings and routing apart."""
import json

import pytest

from tests.test_release_b_migration import ADMIN, NOW, CutoverApproval, _full_verified_migration


def test_failed_routing_commit_leaves_settings_and_routing_together(tmp_path, monkeypatch):
    _store, cfg_store, controller, _plan, report, _src, _sib = _full_verified_migration(tmp_path)

    def _boom(*_a, **_k):
        raise RuntimeError("crash after the settings write")

    monkeypatch.setattr(controller, "_audit", _boom)
    with pytest.raises(RuntimeError):
        controller.execute_cutover(
            tenant_id="tenant-a", agent_id="agent-1", target_engine="mem0_oss", report=report,
            approval=CutoverApproval("mig-cut-1", "tenant-a", "agent-1", True, "admin-1", "system_admin"),
            actor=ADMIN, rollback_window_hours=24, config_store=cfg_store, cutover_at=NOW,
        )
    routed = controller.get_state("tenant-a", "agent-1").active_engine
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-1").engine == routed
