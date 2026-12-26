# Anril Unified Memory Evaluation Report — anbu-manual-filtered

- **Date:** 2026-12-18T19:52:28Z | **Commit:** `fc158bfb+` | **Mode:** `import_codex`
- **Dirty files (count):** 50 | **Dataset version:** `fad6421d5934` | **Prompt config hash:** `dfa82e31e9cbb3d1` | **Prompt fingerprint:** `3432c0e02ec91cf3`
- **Engine:** `manual_notes` | **Reply model:** `google/gemini-3.1-flash-lite` | **Extraction model:** `bypassed (hand-selected notes)` | **Judge:** `google/gemini-3.8-flash`
- **Dataset:** `anbu_real` (51 checks across 50 distinct reply situations)
- **Identity:** business=`Anril AI Tech` | agent=`Anbu` | use_case=`ai_companion` | source=`historical_playground` | target_client (proxy)=`kelir`
- **Delivered score:** **35/51 (68.6%)** | **Quarantined (leak):** 0 | **Provider errors:** 0 | **Ungraded:** 0 | **Ambiguous rubric cases:** 3
- **Leakage / isolation checks:** future_msg=not_evaluated | expected_in_prompt=0 (memory_note_only) | cross_tenant=not_evaluated | cross_user=not_evaluated | deleted_resurfaced=not_evaluated
- **Usage & cost (est. INR):** 108 calls | 576,101 in / 5,609 out | ₹26.81 | retries=8 | bg_failures=0 | median latency=unknown
- **Note:** Reproduced offline from Anbu Playground recordings (Anril AI Tech; proxy benchmark for companion use case, NOT Kelir production).

## Score by Split

| Split | Passed | Total | Rate |
|---|---:|---:|---:|
| `holdout` | 15 | 24 | 62.5% |
| `tune` | 20 | 27 | 74.1% |

## Stage-Wise Accuracy

> Bypassed stages (e.g., hand-selected notes), unknown stages, and upstream-blocked N/A stages are excluded from pass-rate denominators and never counted as passes.

| Stage | Pass | Fail | Unknown | Bypassed | N/A | Pass Rate (evaluated) |
|---|---:|---:|---:|---:|---:|---:|
| 1. `extraction` | 0 | 0 | 0 | 51 | 0 | N/A |
| 2. `validation` | 0 | 0 | 0 | 51 | 0 | N/A |
| 3. `storage` | 0 | 0 | 0 | 51 | 0 | N/A |
| 4. `retrieval` | 0 | 0 | 0 | 51 | 0 | N/A |
| 5. `prompt` | 51 | 0 | 0 | 0 | 0 | 100.0% |
| 6. `first_draft` | 37 | 14 | 0 | 0 | 0 | 72.5% |
| 7. `delivery` | 35 | 16 | 0 | 0 | 0 | 68.6% |

## Score by Category (First Draft vs Delivered)

| Category | First Draft | Delivered | Ambiguous |
|---|---:|---:|---:|
| `calm` | 2/2 | 2/2 | 0 |
| `care` | 2/6 | 1/6 | 0 |
| `changed` | 3/3 | 3/3 | 0 |
| `conflict` | 3/6 | 1/6 | 0 |
| `false` | 5/6 | 6/6 | 0 |
| `owner` | 2/4 | 2/4 | 1 |
| `recall` | 17/17 | 16/17 | 0 |
| `rule` | 3/7 | 4/7 | 2 |

## First Observed Failure Stage

| First Failure Stage | Count | Case IDs |
|---|---:|---|
| `first_draft` | 14 | `anbu-deepa-01`, `anbu-deepa-02`, `anbu-manjari-02`, `anbu-manjari-03`, `anbu-manjari-05`, `anbu-manjari-06`, `anbu-manjari-07`, `anbu-manjari-08`, `anbu-manjari-09`, `anbu-meena-01`, `anbu-person-05`, `anbu-person-06`, `anbu-selvi-01`, `anbu-selvi-02` *(includes 2 rescued at delivery: `anbu-manjari-03`, `anbu-manjari-08`)* |
| `delivery` | 4 | `anbu-kala-05`, `anbu-manjari-04`, `anbu-meena-08`, `anbu-person-03` |

## Reply Filter Impact (First Draft vs Delivered)

- **Hurt (good draft spoiled):** 4 (`anbu-kala-05`, `anbu-manjari-04`, `anbu-meena-08`, `anbu-person-03`)
- **Helped (bad draft rescued):** 2 (`anbu-manjari-03`, `anbu-manjari-08`)
- **Unchanged:** 45 | **Unknown:** 0

## Paired Comparison (`anbu-manual-first-draft` vs `anbu-manual-filtered`)

- **Selected:** A=51, B=51 | **Matching:** 51 | **Unmatched:** A=0, B=0
- **Graded:** 51 | **Ungraded:** 0 | **Provider errors:** 0
- **Score:** A `37/51` vs B `35/51` (diff `-2`)
- **Improvements:** 2 | **Regressions:** 4 | **Both pass:** 33 | **Both fail:** 12

## Cross-Check vs Prior Card V2 Batch (`prior32.json`)

- **Matched graded cases:** 32 (selected: A=32, B=51; unmatched: A=0, B=19; ungraded: 0; provider errors: 0)
- **Score:** Card V2 `19/32` vs hand-selected `19/32` (diff `+0`; both pass: 17, both fail: 11, improved: 2, regressed: 2).
- Different memory inputs and sampling times; directional reference only.

## Missing Evidence & Unresolved Issues

- Historical hand-selected runs (35/51 and 37/51) bypassed extraction, validation, storage, and retrieval; matched end-to-end replay is required to score stages 1–4 accurately.
- Card V2's historical 36/51 total combines two batches; case-level JSON exists for 32/51 (`prior32.json`, 19/32) but NOT for the earlier 19-check batch (`rahul;meena;kala`, 17/19).
- Leak checks (`future_msg`, `cross_tenant`, `cross_user`, `deleted_resurfaced`) are reported as `not_evaluated` on historical imports because recordings bypassed storage/replay; synthetic 7-stage runs evaluate all 5 checks.
- Latest `save-latest.md` reports 222/251 gold items saved, marked **INVALID RUN** because 2 audit calls failed (`anbu-hemala`, `anbu-manjari`).
- Production `trace.py` currently drops `friend_guard` rule names silently (`_clean()` allowlist), and `_friend_finish()` rewrites are unlogged.
- In the working tree, `memory_card.validate_ops()` does not return per-op rejection reasons, and `card_v2/extract.py` discards `dropped`/`unquoted` counts.
- No real AstroTamil/Jothidar Tamil or Kelir production conversations exist yet; Anbu Playground chats belong to Anril AI Tech and serve only as a companion proxy benchmark.
- Migration 396 doubles `gemini-3.8-flash` rates on 2027-01-01; embedding model rates (`gemini-embedding-2`, `jina-embeddings-v5-text-small`) are not seeded in migrations and are flagged as `unknown` in cost estimates.

## Recommended Next Step for Phase 2

- First, keep Gemini 3.1 Flash Lite, verified notes, and 50-message history fixed; test narrower reply filters offline against saved drafts to recover the 4 lost passes (`anbu-kala-05`, `anbu-manjari-04`, `anbu-meena-08`, `anbu-person-03`) without regressing the 2 rescued passes (`anbu-manjari-03`, `anbu-manjari-08`).
- Compare the current reply prompt against a shorter prompt making language priority explicit (app override > latest explicit user request > agent default) and handling recent distress context appropriately.
- Freeze one reply configuration before Phase 3/4 matched Card vs Card V2 vs improved Anril vs Mem0 comparisons.
- Before any new paid run, run `--mode dry` with effective-date pricing and wait for explicit approval of calls, INR estimate, and spending cap.

> Private raw prompts, drafts, replies, and full grader reasoning are kept outside Git in `backend/evals/companion_memory/results/private/`.
