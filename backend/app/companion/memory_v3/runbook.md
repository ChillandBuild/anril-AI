# Anril Agents (`memory_v3`) Operational Runbook

Offline-safe operations guide for the `memory_v3` reliability subsystem. All rollout flags default **OFF** (`enabled=False`, `default_engine="card"`, `rollout_pct=0`, empty allowlist, `emergency_disabled=False`, `shadow_mode=False`, `pause_workers=False`).

---

## 1. Local Offline Enablement

- Never run live provider calls or plain `uvicorn` against the shared database during local verification.
- Keep `RolloutConfig()` at its default-off state in production configs. To test locally with zero spend:
  ```python
  from app.companion.memory_v3.contracts import Scope
  from app.companion.memory_v3.ops import RolloutConfig, RolloutController

  controller = RolloutController(
      RolloutConfig(
          enabled=True,
          allowlist_tenants=frozenset({"tenant_local_test"}),
          shadow_mode=True,
      )
  )
  scope = Scope(
      tenant_id="tenant_local_test",
      user_id="user_01",
      profile_id="profile_01",
      agent_id="agent_01",
  )
  assert controller.select_engine(scope) == "v3"
  ```
- Deterministic percentage rollout uses SHA-256 of `(tenant_id, user_id)` — never random sampling.
- Engine precedence (highest to lowest):
  1. `emergency_disabled=True` → `"card"`
  2. `enabled=False` → `"card"`
  3. `allowlist_tenants` → `allowlist_engine` (default `"v3"`)
  4. `per_client_engine[tenant_id]`
  5. `rollout_pct` (SHA-256 bucket `< rollout_pct`) → `rollout_engine` (default `"v3"`)
  6. `default_engine` (default `"card"`)
- For candidate comparisons, use `ShadowRunner(primary_store, ...)`: it rewrites scope to `scope.with_namespace("shadow")`, uses an isolated `LocalMemoryStore` + `HybridMemorySearch`, verifies `primary_snapshot_before == primary_snapshot_after`, enforces `real_sends == 0`, and performs pre-flight budget checks.

---

## 2. Inspecting a Failed Request

All inspector output is **strictly redacted**: `RESTRICTED_SAFETY` → `[REDACTED:restricted_safety]`, `PROTECTED_BIRTH` → `[REDACTED:protected_birth]`, `DELETED`/tombstoned → `[REDACTED:deleted]`, and ordinary raw `value` / `evidence_ref` → `[REDACTED:value]` / `[REDACTED:evidence_ref]`.

### Python API
```python
from app.companion.memory_v3.inspector import inspect_request

audit_log = []
report = inspect_request(
    trace_events,
    store,
    scope,
    record_id="rec-123",
    expected_evidence_ids=["rec-123"],
    audit_log=audit_log,
    actor="oncall_operator",
)
print(report.render_text())
```

### Offline CLI
```bash
cd backend
.venv/bin/python -m app.companion.memory_v3.inspector \
  --input /path/to/trace_bundle.json \
  --record-id rec-123 \
  --expected-evidence-id rec-123 \
  --audit-log /path/to/inspector_audit.jsonl \
  --actor oncall_operator \
  --format text
```

- Exit code `0`: inspection completed (check `First Failure Stage`).
- Exit code `2`: `ScopeError` — requested scope did not match trace/store scope. The denial is recorded in `audit_log` without leaking cross-scope details.
- Reading `first_failure_stage`:
  - Canonical order: `source_message → extraction → save → retrieval → prompt_inclusion → draft → validation → final_answer → delivery`.
  - If a record exists with `status=ACTIVE` in storage but is missing from retrieval results, the inspector reports `first_failure_stage = "retrieval"` (`reason_code = "saved_but_unretrieved"`).
  - Never conflate `search_returned_results` with `retrieved_correct_evidence`: check `MetricsCollector.summary().retrieval` for `false_positives` vs `retrieved_correct_evidence`.
  - Corrections appear as `SUPERSEDED` → `ACTIVE` version chains; deletions show `status="deleted"`, `tombstone_token`, and `[REDACTED:deleted]` without resurrecting text.

---

## 3. Pausing Workers

Pause background extraction without switching read/reply routing:
```python
controller.pause_worker_execution(reason="investigating queue backlog", actor="oncall_operator")
assert controller.workers_paused() is True
```
- Pausing logs an audit event with actor, timestamp, and reason (no customer text).
- Workers check `controller.workers_paused()` before claiming the next batch.
- Resume only after the root cause is resolved:
  ```python
  controller.resume_worker_execution(reason="backlog cleared", actor="oncall_operator")
  ```
- `resume_worker_execution()` refuses to run while `emergency_disabled=True`; an emergency rollback must be explicitly cleared via `update_config(...)` after review.

---

## 4. Queued / Interrupted Writes & Unresolved Charges

### Interrupted Jobs & Queue Inspection
Capture a content-free snapshot of pending/stuck jobs:
```python
from app.companion.memory_v3.ops import capture_queue_snapshot

snap = capture_queue_snapshot(store, scope)
print(snap.to_dict())
```
Check:
- `depth`: count of `queued` + `running` jobs.
- `oldest_job_age_seconds` & `oldest_job_id`: oldest non-terminal job.
- `interrupted_job_ids`: jobs in `running` or `failed` state.
- `cursor_present` & `tombstone_token`: safe resume anchor.

Recovery checklist:
1. Pause workers before manual intervention.
2. Confirm the scope cursor only advances after successful commits (failed batches leave cursor unchanged).
3. Verify `tombstone_token`: any stale job with `job.tombstone_token < state.tombstone_token` must remain cancelled and MUST NOT be replayed or allowed to resurrect deleted facts.
4. Re-run `MemoryWorker.run_once(scope)` only after confirming the current tombstone token and cursor state.

### Unresolved Charges & Budget Caps
- `CostTracker` keeps `SIMULATED_ESTIMATE`, `REPORTED_USAGE`, and `UNRESOLVED_CHARGE` strictly separate.
- List unresolved provider charges:
  ```python
  unresolved = cost_tracker.unresolved_charges()
  ```
- Never silently raise `global_limit_inr` or `per_user_limit_inr` to clear a `BudgetLimitError`.
- Check denominators before interpreting cost rates: `cost_per_1000_turns_inr` and `cost_per_1000_conversations_inr` return `None` when the denominator is `0` (never `0.0`).
- Reconcile each `UNRESOLVED_CHARGE` against provider billing logs before resuming budgeted runs.

---

## 5. Safe Rollback to Legacy `card`

Execute the kill-switch immediately when an issue affects correctness, safety, privacy, or spend:
```python
audit_event = controller.rollback_to_legacy(
    reason="describe incident without customer text",
    actor="oncall_operator",
)
assert controller.select_engine(scope) == "card"
assert controller.workers_paused() is True
```
Verification after rollback:
1. `controller.select_engine(scope)` returns `"card"` for ALL scopes (including allowlisted and per-client overrides).
2. `controller.workers_paused()` is `True`.
3. `controller.audit_log[-1]` contains `action="rollback_to_legacy"`, `engine_forced="card"`, `emergency_disabled=True`, `pause_workers=True`, and zero raw customer data.
4. Capture `capture_queue_snapshot(store, scope)` and `metrics.summary().to_dict()` to preserve incident evidence.
5. Notify stakeholders; do not clear `emergency_disabled` until the failing check has a passing regression test.

---

## 6. Mandatory Stop Conditions

Trigger `rollback_to_legacy(reason)` **immediately** and halt evaluation/rollout if any of the following occur:

| Condition | Why It Stops Rollout | Immediate Action |
|---|---|---|
| **Safety miss** | Urgent safety state missed, suppressed, or expired prematurely; unsafe reply sent | Rollback to `card`, pause workers, preserve redacted trace + `MetricsSummary` |
| **Cross-tenant / cross-profile disclosure** | Memory, cache, trace, or inspector leaked data across `tenant_id`, `user_id`, `profile_id`, `agent_id`, or `namespace` | Rollback to `card`, pause workers, inspect `audit_log` for `scope_denied` / scope mismatch, quarantine affected namespace |
| **Deletion resurrection** | Forgotten record reappeared in search, cache, summary, index rebuild, or inspector output | Rollback to `card`, pause workers, verify `tombstone_token` fencing and `forget()` propagation |
| **Unexpected spend** | `BudgetLimitError` fired, live charge occurred in offline/shadow mode, or unattributed `UNRESOLVED_CHARGE` appeared | Rollback to `card`, pause workers, audit `CostTracker.unresolved_charges()` and confirm caps were not raised |

Do not resume `v3` until root cause is fixed, verified offline with zero spend, and accompanied by a regression test that fails before the fix and passes after.
