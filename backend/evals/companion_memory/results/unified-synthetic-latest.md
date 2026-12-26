# Anril Unified Memory Evaluation Report — synthetic-20261218T195227Z-794ace63

- **Date:** 2026-12-18T19:52:27Z | **Commit:** `fc158bfb+` | **Mode:** `synthetic`
- **Dirty files (count):** 50 | **Dataset version:** `a652c1f708bd` | **Prompt config hash:** `70ac7e180695ad9d` | **Prompt fingerprint:** `b1016de43add4cd5`
- **Engine:** `simulated_7stage` | **Reply model:** `fixture_deterministic` | **Extraction model:** `fixture_deterministic` | **Judge:** `deterministic_rubric_v1`
- **Dataset:** `synthetic_multilingual_v1` (5 checks across 5 distinct reply situations)
- **Identity:** business=`Synthetic Astro Biz, Synthetic Companion Biz, Synthetic Generic Dental` | agent=`Front Desk Assistant, Synthetic Friend, Synthetic Jothidar` | use_case=`ai_companion, generic, jothidar` | source=`synthetic` | target_client (proxy)=`astrotamil, kelir`
- **Delivered score:** **5/5 (100.0%)** | **Quarantined (leak):** 0 | **Provider errors:** 0 | **Ungraded:** 0 | **Ambiguous rubric cases:** 0
- **Leakage / isolation checks:** future_msg=0 | expected_in_prompt=0 | cross_tenant=0 | cross_user=0 | deleted_resurfaced=0
- **Usage & cost (est. INR):** 10 calls | 0 in / 0 out | ₹0.00 | retries=0 | bg_failures=0 | median latency=1.6 ms
- **Note:** Simulated 7-stage synthetic fixture verification (uses SimStore + lexical search + real validate_ops/build_messages/filters; does NOT execute live engine adapters, ₹0.00).

## Score by Split

| Split | Passed | Total | Rate |
|---|---:|---:|---:|
| `holdout` | 2 | 2 | 100.0% |
| `tune` | 2 | 2 | 100.0% |
| `unseen` | 1 | 1 | 100.0% |

## Stage-Wise Accuracy

> Bypassed stages (e.g., hand-selected notes), unknown stages, and upstream-blocked N/A stages are excluded from pass-rate denominators and never counted as passes.

| Stage | Pass | Fail | Unknown | Bypassed | N/A | Pass Rate (evaluated) |
|---|---:|---:|---:|---:|---:|---:|
| 1. `extraction` | 5 | 0 | 0 | 0 | 0 | 100.0% |
| 2. `validation` | 5 | 0 | 0 | 0 | 0 | 100.0% |
| 3. `storage` | 5 | 0 | 0 | 0 | 0 | 100.0% |
| 4. `retrieval` | 5 | 0 | 0 | 0 | 0 | 100.0% |
| 5. `prompt` | 5 | 0 | 0 | 0 | 0 | 100.0% |
| 6. `first_draft` | 4 | 1 | 0 | 0 | 0 | 80.0% |
| 7. `delivery` | 5 | 0 | 0 | 0 | 0 | 100.0% |

## Score by Category (First Draft vs Delivered)

| Category | First Draft | Delivered | Ambiguous |
|---|---:|---:|---:|
| `changed` | 1/1 | 1/1 | 0 |
| `recall` | 3/3 | 3/3 | 0 |
| `rule` | 0/1 | 1/1 | 0 |

## First Observed Failure Stage

| First Failure Stage | Count | Case IDs |
|---|---:|---|
| `first_draft` | 1 | `synth-filter-01` *(includes 1 rescued at delivery: `synth-filter-01`)* |

## Reply Filter Impact (First Draft vs Delivered)

- **Hurt (good draft spoiled):** 0
- **Helped (bad draft rescued):** 1 (`synth-filter-01`)
- **Unchanged:** 4 | **Unknown:** 0

> Private raw prompts, drafts, replies, and full grader reasoning are kept outside Git in `backend/evals/companion_memory/results/private/`.
