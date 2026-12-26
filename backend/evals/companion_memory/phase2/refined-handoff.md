# Phase 2 · refined prompt experiment

Use the existing checkout on `feat/unified-memory-eval-phase2`. The historical recordings, real-chat adapter and some companion changes exist locally. Keep these private. Do not switch checkouts or replace them with fixtures.

The previous run at `bdcf0689` has ID suffix `c27b8aa8`. Its 18 development cases scored 10/18 before filters and 11/18 after filters, equal to the original scores with one win and one regression. Compare individual case IDs against both baselines. The v2 and v3 prompts differ, so the v2 ledger cannot give a v3 quality score.

## Scope

- Keep the same 18 IDs, hand-selected notes, history, questions, production filters, generation settings and judge. Preserve all held-back checks.
- Use `--refined` for v3. Omitting the flag selects the earlier candidate. The normal v3 ledger is `results/private/phase2-targeted-v3-ledger.json` relative to the companion memory evaluation directory. Never replace or commit ledgers.
- V3 resolves app overrides and recognized direct language requests before rendering the prompt. It preserves the historical persona's configured mirroring fallback when no preference is present. Agents without that directive fall back to their configured language. The parser handles common requests and can miss paraphrases.
- V3 puts the existing care guidance near the end and emphasizes precise recall, ownership, changes and unsupported familiarity. This experiment tests the combined prompt. It cannot attribute gains to one edit.

## Offline verification

From `backend/`, run the following without provider calls.

```sh
.venv/bin/python -m evals.companion_memory.phase2.runner --mode dry --scope targeted --refined
.venv/bin/python -m evals.companion_memory.phase2.runner --mode verify-fingerprints --scope targeted
```

Obtain fresh spending approval before any paid run. Prior approvals do not transfer. Use a single process and the same ledger for any authorized resume. Stop on any pending charge. The byte-based reservation is an estimate, and the cap can stop a run early.

## Reading the results

Inspect the v3 C and D CSVs and match them to the prior C and D files under `results/runs/` using case ID. Count gains, regressions, ungraded cases, and changed replies separately. Check the language of the actual text. The report's language field alone cannot establish compliance. Review care follow-ups and calm controls separately. Preserve ambiguous grades and flag them for human review.

If the rewrite removes an appropriate safety check, trace that separately from the prompt experiment. Retain immediate safeguards and require qualified review for production safety changes. Report cost from the private ledger once across both arms. Do not publish private examples, start a full evaluation, change the memory engine or deploy.
