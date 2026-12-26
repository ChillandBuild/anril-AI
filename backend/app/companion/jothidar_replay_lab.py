"""Shows a Jothidar replay in Memory Lab, under "Staging Replay": one line per exchange, labels only, no chat text.

It reads the replay journal and calls no model. Each line says whether the exchange was saved and whether its money is
settled. Rupee amounts stay in the journal, because Memory Lab keeps its amounts in dollars.
"""
from __future__ import annotations

from app.companion.jothidar_replay_inventory import digest
from app.companion.jothidar_replay_journal import ReplayJournal
from app.companion.memory_lab_v2 import ReleaseBDiagnosticStore, StageVerdict, build_diagnostic_record

_STATES = ("active", "interrupted", "retryable", "done")
_MONEY = ("not_recorded", "unresolved", "settled")


def show_in_memory_lab(journal: ReplayJournal, store: ReleaseBDiagnosticStore) -> int:
    """Write what the journal says now. Safe to repeat: the same state is one line. → how many exchanges it covers"""
    rows = journal.exchange_states()
    for row in rows:
        done = row["state"] == "done"
        saved = done and row["outcome"] != "nothing_to_store"
        waiting = "not_evaluated" if row["state"] == "retryable" else "inconclusive"
        money = "unresolved" if row["unsettled"] else "settled" if row["calls"] else "not_recorded"
        step = _STATES.index(row["state"]) * len(_MONEY) + _MONEY.index(money)      # a new state is a new version
        store.record_turn_diagnostic(build_diagnostic_record(
            tenant_id=journal.scope.tenant_id, agent_id=journal.scope.agent_id,
            trace_id="replay-" + digest("replay-lab", journal.scope.agent_id, row["exchange_id"])[:32],
            source="staging_replay", engine="mem0_oss",
            record_version=row["attempt"] * len(_STATES) * len(_MONEY) + step,
            requested_model=row["writer_model"], created_at=row["observed_at"].isoformat(),
            ledger_status=money, operation_completed=done,
            stage_verdicts={
                "write_eligibility": StageVerdict("pass"),
                "extraction": StageVerdict("pass" if done else waiting),
                "storage": StageVerdict("pass" if saved else "not_evaluated" if done else waiting),
            },
        ))
    return len(rows)
