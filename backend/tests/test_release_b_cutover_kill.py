"""Kill the process (os._exit, no cleanup) at every cutover stage; the next start-up must leave the settings
and the routing agreeing, and the sibling agent untouched."""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from app.companion.agent_config import AgentConfigStore
from app.companion.migration.cutover import CutoverController
from tests.test_release_b_migration import ADMIN

BACKEND = Path(__file__).resolve().parents[1]

CHILD = textwrap.dedent("""
    import os, sys
    from pathlib import Path
    from app.companion.release_b_pg import PgTarget
    from tests.test_release_b_migration import ADMIN, NOW, CutoverApproval, _full_verified_migration
    tmp, stage = Path(sys.argv[1]), sys.argv[2]
    dsn = os.environ.get("ANRIL_CUTOVER_KILL_TEST_DSN")
    target = PgTarget(dsn) if dsn else None
    _store, cfg_store, controller, _plan, report, _src, _sib = _full_verified_migration(tmp, pg_target=target)
    controller.crash_hook = lambda at: os._exit(137) if at == stage else None
    controller.execute_cutover(
        tenant_id="tenant-a", agent_id="agent-1", target_engine="mem0_oss", report=report,
        approval=CutoverApproval("mig-cut-1", "tenant-a", "agent-1", True, "admin-1", "system_admin"),
        actor=ADMIN, rollback_window_hours=24, config_store=cfg_store, cutover_at=NOW)
    os._exit(0)
""")


@pytest.mark.parametrize("stage, engine_after", [
    ("intent_written", "card"),      # nothing switched yet
    ("config_switched", "card"),     # settings switched, routing not: recovery puts settings back
    ("routing_committed", "mem0_oss"),      # both switched: recovery leaves it alone
    ("never", "mem0_oss"),                  # no crash
])
def test_killed_mid_cutover_recovers_to_one_consistent_engine(
    tmp_path, stage, engine_after, release_b_backend, request,
):
    target = request.getfixturevalue("pg_target") if release_b_backend == "postgres" else None
    child_env = {**os.environ, "PYTHONPATH": str(BACKEND), "ANRIL_CUTOVER_KILL_TEST_DSN": target.dsn if target else ""}
    done = subprocess.run([sys.executable, "-c", CHILD, str(tmp_path), stage], cwd=BACKEND,
                          env=child_env, capture_output=True, timeout=120)
    assert done.returncode == (0 if stage == "never" else 137), done.stderr.decode()[-2000:]

    cfg_store = AgentConfigStore(target or tmp_path / "cfg.db")        # the next start-up
    controller = CutoverController(target or tmp_path / "routing.db")
    before = cfg_store.get_agent_config_internal("tenant-a", "agent-1").engine
    if stage == "config_switched":     # the crash really left the two apart
        assert before == "mem0_oss" and controller.get_state("tenant-a", "agent-1").active_engine == "card"
    recovered = controller.recover_incomplete(cfg_store, ADMIN)
    assert len(recovered) == (1 if stage in ("intent_written", "config_switched") else 0)
    assert controller.pending_intents() == []

    routed = controller.get_state("tenant-a", "agent-1").active_engine
    configured = cfg_store.get_agent_config_internal("tenant-a", "agent-1").engine
    assert routed == configured == engine_after
    assert controller.get_state("tenant-a", "agent-2").active_engine == "mem0_oss"
    assert cfg_store.get_agent_config_internal("tenant-a", "agent-2").engine == "mem0_oss"
    assert controller.recover_incomplete(cfg_store, ADMIN) == []      # recovery runs once, not every start
