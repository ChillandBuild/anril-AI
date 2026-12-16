# PLAN — AI Spend: true cost, Playground split, auto prices, Google credits

Status: DRAFT, waiting for Prem's approval. Untracked, project root. Admin only (operator console).
Written 2026-12-16 against origin/main 5b32371e (8 companion commits ahead of local main: **pull/rebase before
Task 1**, they touch `app/companion/engine.py`; nothing in this plan edits engine.py). Next migration: **402**.

## Why (live evidence, 15–16 Dec IST)
- AI Spend said ₹713 for 2 days. ~₹510 (72%) was Anril AI Tech's Agents use: 2,755 `companion_reply` calls but only
  199 Playground replies still saved ("Start over" deletes them, store.py:631). Playground turns are metered as
  `companion_reply`, same as live customers, so they can't be told apart.
- Our estimate for 1–16 Dec: ₹3,083. Google charged ₹2,538.64 (+18% GST ₹456.96). We read ~22% high although Google
  counted MORE tokens (42.8M vs ~34M over 7 days): `gemini_client._record` ignores cached tokens and prices every
  input token at the full rate.
- Credits ran out twice (402s: ~300 on 13 Dec, ~55 on 16/17 Dec). Customers got the sorry line; no admin was told
  (`ai_reply.describe_llm_error` shows it in the Playground only).
- Google offers no API for balance, top-ups, usage, spend or prices (aistudio.google.com/docs/billing, /docs/pricing).
  Auto-reload stays OFF for now (Prem).
- Astro Tamil's Agents replies on gemini-3.8-flash average ~20,000 input tokens (1.52M / 76 calls) vs ~4,700 on
  flash-lite: the biggest per-reply cost for a paying client, invisible today.

## Decisions (Prem, this session)
1. Anril AI Tech counts as a client (no "internal" flag). The Live/Playground/Testing split shows its test use.
2. Prepay; auto-reload off. Top-up field on AI Spend for early warnings + instant out-of-credits alert.
3. Prices update automatically from Google's official pricing page; auto-apply when checks pass, else Needs attention.
4. Admin only. Costs shown incl. 18% GST.

**Correction to what I said in chat:** the Vertex AI pricing page is a different product and its prices can differ
from AI Studio's, so it is NOT used as a fallback price source. If the AI Studio page can't be read, old prices stay
and Needs attention says so. (Prem to confirm this is fine.)

---

## Task 1 — Migration 402 `402_ai_spend_credits.sql` (+ `undo/402_ai_spend_credits.sql`) — Claude only
Only adds; a backend from before it keeps working (new params default, new keys ignored).
- `tenant_token_usage.cached_input_tokens bigint NOT NULL DEFAULT 0` — a part of `input_tokens`, never extra.
- `provider_model_rates.cached_input_rate_per_1k_inr numeric NULL` and the same on `provider_model_rate_changes`
  (NULL = not known → cached tokens priced at the full input rate, i.e. never under-counted).
- `increment_token_usage`: DROP + CREATE with a 7th param `p_cached_input_tokens bigint DEFAULT 0`; re-issue the
  REVOKE (from PUBLIC, anon, authenticated). Old 6-named-arg calls still resolve.
- `add_token_usage_batch`: same signature, reads optional `cached_input_tokens` (COALESCE 0).
- `token_usage_rollup`: same signature, adds `cached_input_tokens` sums to "groups" and "daily".
- `ai_credit_entries` (id uuid pk, provider text default 'gemini', kind text check in ('balance','topup'),
  amount_inr numeric not null check >= 0, spend_before_inr numeric not null default 0 — today's metered spend at the
  moment a 'balance' row is saved, entered_at timestamptz default now(), entered_by uuid, note text).
- `ai_credit_outages` (id uuid pk, provider text, started_at, last_failed_at, failed_calls int, resolved_at null).
- `ai_price_watch` (id smallint pk = 1, page_hash text, checked_at, ok_at, last_error text, usd_inr numeric
  default 96.7) and `ai_price_watch_log` (id, run_at, model, field, old_value, new_value, effective_from,
  applied bool, reason text).
- All new tables: RLS on, REVOKE ALL from PUBLIC/anon/authenticated (service role only, like 396).
- Apply BEFORE the code deploy.

## Task 2 — Cached tokens metered (Sonnet worker; planner reviews)
- **First, a live probe** (1 Gemini call, ~₹0.01): confirm the Interactions API usage key for cached tokens
  (expected `total_cached_tokens`) and that it is a part of `total_input_tokens`. Write the answer into the
  docstring of `_record`. If the key differs, use the real one.
- `app/services/gemini_client.py::_record` → pass `cached_input_tokens=usage.get("total_cached_tokens")`.
- `app/services/token_meter.py::record_tokens(..., cached_input_tokens: int | None = None)` → RPC param.
- `app/services/token_pricing.py`:
  - `get_rates`/`get_rate_changes` read the cached rate.
  - `estimate_cost(rates, provider, model, input_tokens, output_tokens, on=None, cached_input_tokens=0)`
    = (input − cached) × in + cached × (cached_rate or in) + output × out.
  - `GST_RATE = 0.18` and `with_gst(amount) -> float`. Comment the evidence (1 Dec: 456.96 = 18% of 2,538.64).
- Tests (`tests/test_token_pricing.py`, `tests/test_token_meter.py`):
  - `test_estimate_cost_prices_cached_tokens_at_cached_rate` — 1,000 in (400 cached), 100 out, rates in 0.1 /
    cached 0.025 / out 0.4 → 0.06 + 0.01 + 0.04 = 0.11.
  - `test_estimate_cost_without_cached_rate_uses_full_input_rate` — same tokens, cached rate None → 0.14.
  - `test_record_tokens_sends_cached_tokens` — fake supabase captures `p_cached_input_tokens=400`.
  - `test_gemini_record_reads_cached_usage` — usage block `{total_input_tokens:1000,total_cached_tokens:400,...}`.

## Task 3 — Live / Playground / Testing split (Sonnet worker)
- `token_meter`: a ContextVar `_SOURCE` and `metering_source("playground")` (context manager).
  `_metered_purpose`: testing run → `eval_<p>` (unchanged, wins); else playground → `<p>__playground`.
  `source_of(purpose)` → "testing" (eval_/sim_), "playground" (`__playground` suffix, or `sandbox` = Sales'
  Test Anril), else "live". `base_purpose(purpose)` strips the suffix. `product_of` unchanged (prefix-based, so
  `companion_reply__playground` is still Agents, `embed_companion__playground` still an embedding).
  Same suffix for `record_embedding_tokens` (purpose rewritten before the in-memory key).
- `app/routes/companions.py`: `test_chat` and `test_chat_continue` wrap the engine call in
  `token_meter.metering_source("playground")`. asyncio tasks and `to_thread` started inside copy the ContextVar, so
  the shared rewrite, KB judge, memory and embeddings of that turn are tagged too.
- `app/routes/operator.py`: `_aggregate_token_rows` keys `by_feature` on `base_purpose`; new `by_source` buckets;
  fleet `by_product[p]` gains `by_source`; each leaderboard row gains `by_source`. Response only gains keys
  (admin MCP `tools_fleet.py` keeps working; add the new keys to its output).
- Tests:
  - `test_playground_source_suffixes_purpose` — inside `metering_source("playground")`,
    `record_tokens(..., "companion_reply", ...)` sends `companion_reply__playground`; outside, unchanged.
  - `test_testing_run_wins_over_playground` — testing on + playground → `eval_companion_reply`.
  - `test_source_of_and_base_purpose` — table: companion_reply→live, companion_kb_rewrite__playground→playground,
    sandbox→playground, eval_ai_reply→testing, embed_companion__playground→playground and `is_embedding` True.
  - `test_test_chat_meters_as_playground` — route test with a fake engine that calls `record_tokens`; captured
    purpose ends with `__playground`.
  - `test_fleet_usage_splits_sources` — rollup with live + playground rows → `by_product.agents.by_source`.

## Task 4 — Credits: balance, top-ups, out-of-credits (planner writes; money-adjacent)
New `app/services/ai_credits.py`:
- `note_out_of_credits(provider="gemini")`: in-memory counter; writes at most once per 30 s (open the outage row or
  bump `failed_calls`/`last_failed_at`). Never raises.
- `note_success(provider="gemini")`: if an outage is open in memory, set `resolved_at`. Cheap no-op otherwise.
- `credit_status(db, today) -> dict`: last 'balance' entry B (at time t, `spend_before_inr` S0); top-ups T after t;
  Gemini spend since t = metered cost (incl. GST) for usage_date >= t's IST day − S0.
  `balance = B + T − spend`. `burn_per_day` = Gemini cost incl. GST, mean of the last 7 full IST days.
  `days_left = balance / burn` (None if burn 0). `runs_out_on` date. `warn_days` = 3. Open outage if any.
  No balance entry yet → `{"state": "not_set"}`.
- Hook points: `gemini_client` — one helper `_raise_for_status(resp)` replacing the 9 `resp.raise_for_status()`
  calls: 402 → `note_out_of_credits()`; 2xx → `note_success()`. `app/companion/memory_embed.py` (402 branch).
- Routes (`app/routes/operator.py`, system admin only, audited like `set_provider_rate`):
  `GET /operator/ai-credits`, `POST /operator/ai-credits/topup {amount_inr, note?}`,
  `POST /operator/ai-credits/balance {amount_inr}` (snapshots today's spend into `spend_before_inr` and returns
  "our estimate was ₹X, Δ%"). Pydantic: amount 0 < x ≤ 500,000.
- Alerts: `_compute_operator_alerts` reads `credit_status` and passes it to `compute_alerts(..., ai_credits=...)`
  (pure). `ai_credits:outage` **critical** "Google credits ran out at 14:32 — N AI calls failed", href `/operator/ai-spend`;
  `ai_credits:low` **warning** when days_left < 3. Needs attention gets both through the existing alerts feed.
- Tests (`tests/test_ai_credits.py`, `tests/test_operator_alerts.py`):
  - `test_balance_is_last_balance_plus_topups_minus_spend` — balance 2,941.14 on 16 Dec, top-up 3,000 on 18 Dec,
    spend 300/day incl. GST 17–19 Dec → 5,041.14.
  - `test_balance_entry_subtracts_spend_already_counted_that_day` — S0 = 120 → only later spend counts.
  - `test_days_left_uses_last_7_full_days` and `test_days_left_none_when_no_burn`.
  - `test_not_set_without_balance_entry`.
  - `test_402_opens_outage_once_and_counts` — 5 × 402 within 30 s → one insert, failed_calls 5.
  - `test_success_resolves_open_outage`.
  - `test_compute_alerts_credit_outage_is_critical`, `test_compute_alerts_low_credit_warning_under_3_days`,
    `test_compute_alerts_no_credit_alert_when_not_set`.
  - `test_topup_rejects_zero_and_huge_amounts`, `test_credit_routes_need_system_admin`.

## Task 5 — Automatic prices (Sonnet worker for the parser; planner writes apply/checks)
New `app/services/price_watch.py`, queue task `ai-price-watch` (class "B", daily 08:30 IST = cron `0 3 * * *`):
1. GET https://aistudio.google.com/docs/pricing (plain HTTP, free). sha256 of the visible text.
   Same hash as `ai_price_watch.page_hash` → update `checked_at`, stop (no LLM call).
2. Changed → one `gemini_client.gemini_chat_completion_json` call on gemini-3.1-flash-lite (~30k tokens ≈ ₹0.75),
   tenant None (not billed to a client): "for each model: input, output, cached price per 1M USD, and any dated
   change (from date, new prices); JSON only".
3. Checks per model we have usage for (`distinct_token_usage_pairs`): present; output > input; cached < input;
   new/old within 0.2×–5×; dates parse and are not in the past by > 1 day. Convert ₹/1K = $/1M × usd_inr / 1000.
4. Pass → `token_pricing.upsert_rate(..., effective_from=<date or today IST>)` (never edits the base row, so past
   days keep their price); new model with no row → base row. Every change → `ai_price_watch_log` (applied true).
   Fail → nothing applied, log rows with reason, `last_error` set.
5. Alerts: `price_watch:failed` warning "Couldn't read Google's prices (since <date>)" when `ok_at` > 2 days old;
   `price_watch:applied` info "gemini-3.8-flash input ₹0.0725 → ₹0.1451 from 1 Jan" for 3 days after a change.
- `RETRY_CLASS`, `tests/test_queue_tasks.py` tables (class B, path, `["08:30"]`).
- Tests (`tests/test_price_watch.py`, fixtures = saved page text + canned LLM JSON, no network):
  - `test_same_page_hash_skips_llm` (LLM fake asserts not called).
  - `test_price_rise_with_date_saved_as_rate_change` — 3.8 Flash $0.75→$1.50 from 2027-01-01 → change row 0.1451.
  - `test_cached_price_saved`.
  - `test_wild_value_rejected` — $75 instead of $0.75 → nothing applied, log reason "out of range".
  - `test_missing_model_rejected`, `test_output_below_input_rejected`.
  - `test_new_model_gets_base_row`.
  - `test_past_usage_keeps_old_price` — estimate_cost on 2026-12-20 unchanged after a 2027-01-01 change.

## Task 6 — Per-client insights (Sonnet worker)
In `get_client_token_usage` and the fleet leaderboard, per client:
- `top_features`: top 5 base purposes by cost (incl. GST), each with share %.
- `by_source` (Task 3), `by_model` (cost + tokens), `cached_share` (cached ÷ input).
- `per_reply`: for the main reply purposes (`companion_reply`, `ai_reply`), live only: avg input tokens, avg output
  tokens, avg cost per call, per model.
- `outlier`: true when a client's avg input per reply for a purpose+model is ≥ 2× the fleet median for that pair
  (needs ≥ 3 clients and ≥ 20 calls; else not computed). Reason text: "≈20,000 tokens per reply vs fleet ≈4,700".
- Tests: `test_per_reply_averages_live_only`, `test_outlier_needs_three_clients`, `test_outlier_flags_2x_median`,
  `test_top_features_merge_playground_into_base_purpose`.

## Task 7 — Frontend (admin only) — design reviewed here, built after approval (Sonnet worker, planner QA)
Files: `frontend/app/operator/(console)/ai-spend/page.tsx` (split into components, it is 567 lines),
new `ai-spend/CreditsPanel.tsx`, `ai-spend/SourceSplit.tsx`, `ai-spend/PriceWatchStatus.tsx`, `ai-spend/format.ts`
(labels: `__playground` → "Playground", `sandbox` → "Test Anril"), `client/[id]/views/TokenUsageCard.tsx`.
Existing styles only (cards, mono figures, teal bars as in the screenshot). Layout:

```
AI Spend                                            [30d][90d][All][Custom]
┌ GOOGLE CREDITS (Gemini) ─────────────────────────────────────────────┐
│ ₹2,941 left (estimate)   ≈ 9 days at ₹327/day   runs out ~25 Dec      │
│ Last set 16 Dec: ₹2,941.14 · top-ups since: ₹0                         │
│ [+ Add top-up]  [Set actual balance]        incl. 18% GST              │
│ (red strip when an outage is open: "Credits ran out 14:32 · 12 failed")│
└──────────────────────────────────────────────────────────────────────┘
[EST. TOTAL COST incl GST] [TOTAL TOKENS · 38% cached] [LLM CALLS] [ACTIVE CLIENTS]
COST BY PRODUCT
 Anril Agents  ₹…  ███████  Live ₹… · Playground ₹… · Testing ₹…   (stacked bar)
 Anril Sales   ₹…  █        Live ₹… · Test Anril ₹…
LEADERBOARD  client · cost · Live/Playground split · cost/reply · ⚠ outlier chip
PRICES  table as today + "Checked by Anril today 08:30 · last change 1 Jan" + change log
```
Client page `TokenUsageCard`: top features (bars), Live vs Playground, model mix, cost per reply with the outlier
note in plain words.
- Checks: `npm run typecheck && npm run lint`; UI QA in the built-in browser (local frontend →
  `bash scripts/dev-backend.sh`), screenshots of AI Spend and Astro Tamil's client page.

## Task 8 — Docs
`.agents/context/subsystem-notes.md` "AI Spend metering": cached tokens, source suffix, credits maths, price watch
(and that no Google API exists). `.agents/decisions/log.md`: migration 402 row + decisions above.

## Order, checks, who
1 → 2 → 3 → 4 → 5 → 6 → 7 → 8. Each test written first and seen failing. Then `/code-review`, `/simplify`,
`cd backend && PYTHONUTF8=1 python -m pytest`, frontend typecheck + lint, UI QA.
Planner (Opus): migration, Task 4, price-apply/checks in Task 5, every review. Sonnet: Tasks 2, 3, 5 parser, 6, 7.
Haiku: test tables in test_queue_tasks, docs. No commit/push without Prem's OK; migration applied by Claude with OK.

## Costs
Build: 1 probe call ≈ ₹0.01; first price-watch run ≈ ₹0.75. Running: ≈ ₹2–10/month (LLM only on page change).
Tokens on disk: one extra bigint per usage row.

## Not in scope
Client-facing usage view; auto-reload; reading Google's bill (no API); Vertex as a price source; Jina/Groq prices
(still manual).
