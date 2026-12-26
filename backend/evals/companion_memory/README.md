# Anril Unified Memory Evaluation System (Phase 1)

This framework evaluates all 7 stages of the Anril companion memory and reply pipeline independently — **and runs cleanly from a fresh git checkout** with zero dependency on untracked files or private conversations.

1. **Extraction** — Did the memory model identify the right facts and relationships?
2. **Validation** — Did `memory_card.validate_ops()` (or adapter validator) accept/reject correctly with reason codes?
3. **Storage** — Was the fact saved against the right business, agent, user, entity, relationship, version, timestamp, and status (with isolation & deletion safeguards)?
4. **Retrieval** — Was the required memory retrieved within top-`k` when relevant (exact rank recorded)?
5. **Prompt** — Did the retrieved information actually reach the assembled `prompt.build_messages()` prompt?
6. **First draft** — Did the reply model use the supplied prompt correctly before reply filters?
7. **Delivery** — Did real reply filters (`friend_guard.problems` + `engine._friend_finish`) and code checks help or hurt the final answer?

Missing evidence is marked `unknown`; bypassed historical stages are marked `bypassed`; upstream-blocked stages are marked `not_applicable` (`blocked_by`). None of these are ever counted as passes. Provider errors and ungraded cases are excluded from pass-rate denominators. Unevaluated leak checks render as `not_evaluated` (never a fake `0`).

## Modules

- `unified_schema.py` — Shared schema (`EvalCase`, `StageResult`, `CaseRecord`, `EvalRun`, tri-state `LeakChecks`, `CostMetrics`, `DraftVsFinal`), separated identity fields (`business`, `agent`, `use_case`, `dataset_source`, `target_client`), effective-date INR rate schedule (including `2027-01-01` `gemini-3.8-flash` change), and dataset/prompt hashing.
- `recorder.py` — Standalone JSONL LLM recorder/replayer (no dependency on untracked `save_check.py`; backward-compatible SHA-256 key).
- `cost_estimate.py` — Prefix-deduplicated INR cost estimator separating guaranteed vs estimated calls, subtracting cached entries, and flagging unknown model prices instead of defaulting to `₹0`.
- `adapters.py` — Pluggable `MemoryEvalAdapter` protocol (`CardAdapter`, `CardV2Adapter`, `ManualNotesAdapter`, and clearly marked incomplete stubs `mem0`/`anril_v3`).
- `stage_trace.py` — Non-invasive `ContextVar` tracer, leakage detectors, isolation/deletion auditor, validation reason classifier, and offline HTTP blocker (`httpx` + `urllib`).
- `pipeline.py` — Real 7-stage offline end-to-end pipeline + 17-scenario boundary-level fault-injection suite.
- `diagnose.py` — First-failure attribution, tri-state leak aggregation, filter-effect classification, and fully dynamic paired run comparator.
- `unified.py` — CLI runner (`--mode synthetic`, `--run-fault-suite`, `--import-codex`, `--mode dry`, `--compare`).
- `unified_report.py` — Sanitized Markdown summary, per-case CSV, dynamic comparison report, and gitignored private appendix.
- `fixtures/synthetic_cases.json` — 100% synthetic multilingual fixtures (`ta-en`, `ta`, `en`, `mixed`) including AstroTamil/Jothidar proxy, Kelir proxy, generic business, supersession, and filter-preservation checks.

## Clean-Checkout Verification Commands (from `backend/`)

If the checkout has no `.env`, supply dummy Supabase env vars (no live network call is made):

```bash
# Run the unified test suite (works on a clean checkout with ZERO private data)
SUPABASE_URL=https://example.invalid SUPABASE_SERVICE_KEY=offline-dummy \
  python -m pytest tests/test_eval_unified.py -v

# Run all 5 synthetic cases end-to-end across all 7 stages (₹0.00)
python -m evals.companion_memory.unified --mode synthetic

# Run the 17-scenario boundary-level fault-injection suite (₹0.00)
python -m evals.companion_memory.unified --run-fault-suite

# Dry-run cost quote (uses real_stories/ if supplied, else synthetic fixtures; ₹0.00)
python -m evals.companion_memory.unified --mode dry --engine card
python -m evals.companion_memory.unified --mode dry --engine card --case synth-diya-01
```

## Optional Private Historical Data Commands (authorized machines only)

```bash
# Reproduce the 51 Anbu Playground checks offline (₹0.00)
.venv/bin/python -m evals.companion_memory.unified \
  --import-codex /Users/prem/.codex/visualizations/2026/12/18/01a289f9-945c-7dc1-8605-67e5fd82515a

# Single-case historical inspection (dynamically scoped cost & denominators)
.venv/bin/python -m evals.companion_memory.unified \
  --import-codex <codex_dir> --case anbu-manjari-04

# Scoped dry-run cost quote on real_stories/ (single case vs full 51)
.venv/bin/python -m evals.companion_memory.unified --mode dry --engine card
.venv/bin/python -m evals.companion_memory.unified --mode dry --engine card --case anbu-manjari-04

# Compare any two saved run JSONs
.venv/bin/python -m evals.companion_memory.unified \
  --compare <run_a.json> <run_b.json>
```

## Identity & Benchmark Labelling

Every record explicitly separates:
- `business` — actual tenant (e.g. `Anril AI Tech` for Anbu Playground)
- `agent` — character/agent name (e.g. `Anbu`)
- `use_case` — product role (`ai_companion`, `jothidar`, `generic`)
- `dataset_source` — origin (`historical_playground`, `synthetic`, `production`)
- `target_client` — proxy target when applicable (e.g. `kelir`, `astrotamil`, or empty)

Historical Anbu Playground results are **never** presented as Kelir production results.

## Adding New Cases, Models & Providers

- **Cases:** Add entries matching `fixtures/synthetic_cases.json` (or `EvalCase`), keeping `expect` / `expected_facts` / `prohibited_claims` separate from model input. Place private datasets outside Git.
- **Memory providers:** Implement `MemoryEvalAdapter` in `adapters.py` and register in `get_adapter()`. Unimplemented providers must keep `is_implemented = False`.
- **Models:** Pass `--extraction-model` / `--reply-model` / `--judge-model` (and add rates with effective dates to `RATE_SCHEDULES` in `unified_schema.py`). Unknown rates are flagged and never silently treated as `₹0`.

## Privacy & Safety

- Public reports (`results/unified-*.md`, `results/unified-*.csv`, `results/fault-injection-report.md`) contain **zero raw customer chats, drafts, or replies**.
- Private appendices and recordings live under `results/private/` (gitignored).
- `--mode live` is disabled by default in Phase 1 and requires explicit `--max-inr` approval before any paid call.
