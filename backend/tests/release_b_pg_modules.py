"""Which test modules also run against Postgres (see release_b_pg_support). Each one is every existing test of a
Release B store, run twice: once on SQLite as before, once with the stores pointed at a throwaway Postgres.

EXCLUDED_TESTS lists, by node-id fragment, the few tests that are about SQLite files themselves (they open the
file with sqlite3, copy it, or check its permissions). They still run on SQLite; each has a Postgres
counterpart named in its reason.
"""
import re
from pathlib import Path

_CLASSES = re.compile(r"\b(SpendingLedger|AgentConfigStore|EncryptedSecretBackend|JobQueue|UpkeepStore|ForgettingStore|"
                      r"SharingStore|MemoryPauseTracker|MigrationService|release_b_bootstrap)\b")


def _modules() -> frozenset[str]:
    here = Path(__file__).parent
    # the new test_release_b_pg_* files already run against Postgres by themselves: not twice
    return frozenset(p.stem for p in here.glob("test_*.py") if not p.stem.startswith("test_release_b_pg_")
                     and _CLASSES.search(p.read_text(errors="ignore")))


PG_MODULES = _modules()

EXCLUDED_TESTS: dict[str, str] = {
    # "test_module.py::test_name[postgres]" -> reason (name the Postgres counterpart test). Add under your store's marker.
    # --- ledger ---
    "test_release_b_gateway.py::test_ledger_reconcile_release_429_fails_closed_on_charge_and_pragmas[postgres]":
        "asserts SQLite's WAL journal mode on the ledger file; Postgres twin: test_release_b_pg_ledger.py::test_ledger_reconcile_release_429_fails_closed_on_charge_on_postgres",
    # --- config / secrets ---
    # --- queue / upkeep ---
    # --- lifecycle ---
    "test_release_b_lifecycle.py::test_forgetting_all_five_actions_and_zero_plaintext_markers[postgres]":
        "dumps the SQLite file with sqlite3; Postgres twin: test_release_b_pg_lifecycle.py::"
        "test_markers_survive_a_restart_and_hold_hashes_never_the_forgotten_text",
    # --- migration ---
    # --- bootstrap / startup ---
}
