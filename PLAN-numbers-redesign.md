# Plan: build design A into the Numbers page

Source design: canvas "Numbers page redesign", boards **A · Shared limit first** (desktop) and
**A · Phone view**. Page: `/dashboard/numbers`, the "pool" tab. The Activity tab is unchanged.

Rule for the whole build: same features, new look. Every action the page has today stays
(add, sync one / sync all, make main, pause, remove, copy number, Meta's quality next steps,
"Which number does what" picks, search, filters). Nothing in the backend's sending changes.

## 1. Backend: the hour-by-hour chart (the only new data)

Today the API gives one 24h total (`numbers_pool.meta_sent_24h`) and one per number
(`health.sent_24h`). The chart needs those same people split by hour.

**Migration `401_messaging_limit_hourly.sql`** (additive, read-only function, nothing else):

```sql
messaging_limit_hourly(p_tenant uuid)
  RETURNS TABLE (phone_number_id uuid, hours_ago int, recipients bigint)
```
- For each person sent a template in the last 24 h, take their **latest** send (that is when
  they stop counting: 24 h after it). `hours_ago` = whole hours since that send, 0–23.
- Rows with a `phone_number_id` = per number; `phone_number_id NULL` = the whole business,
  each person counted once across numbers. So the bars always add up to the gauge's number.
- Reads `template_send_log` only, on its existing `(tenant_id, sent_at)` index; at most
  24 × (numbers + 1) rows back. Service role only (same REVOKE as `messaging_limit_usage`).

**`backend/app/services/outbound_router.py`**: `load_hourly(db, tenant_id) -> Hourly`,
`Hourly(total: list[int], per_number: dict[str, list[int]])`, 24 slots each, oldest hour first.

**`backend/app/routes/numbers.py` `_pool_response`**: add to `numbers_pool`
- `hourly: {"total": [24 ints], "per_number": {number_id: [24 ints]}}`. If the function fails,
  24 zeros and a warning log (like `_usage_or_empty`); the page never breaks over the chart.
- `portfolio_name`: from the `meta_business_portfolio_name` setting (already saved by Sync), or null.

**Tests, written first and seen failing:** `backend/tests/test_numbers_hourly.py`
- `test_load_hourly_puts_oldest_hour_first`: RPC rows `hours_ago` 0 and 23 → `total[23]` and `total[0]`.
- `test_load_hourly_splits_per_number`
- `test_pool_response_has_hourly_and_portfolio_name`
- `test_pool_response_survives_hourly_failure`: RPC raises → 200, 24 zeros.

## 2. Frontend

Split out of the 1,574-line `page.tsx` (the page keeps data loading and the action handlers):

**`frontend/app/dashboard/numbers/LimitPanel.tsx`** (D's dark panel, as on the canvas)
- Gauge: "121 / of 2,000 people · 6%", "1,879 left · shared by every number".
- "Who counts toward today's limit": tabs All + one per active number, 24 bars, axis
  "24 h ago · 18 h · 12 h · 6 h · now", each bar with a tooltip/aria label ("9 people, 14 h ago").
- Chips: "Next to free up: N people in about H h" (from the oldest non-empty bar) and
  "Next level 10,000 a day: use half your limit (1,000) in 7 days". That is the page's existing
  wording for Meta's rule (TierGuide). It is hidden once the business is on the unlimited level.
- No limit from Meta yet → gauge says "Limit not synced yet" with Sync. Unlimited → "No daily limit".
- A "How limits work" link opens the existing TierGuide content (kept, no longer an auto banner).
- Phone (< 640 px): compact card: "121 / 2,000", "6% used", 56 px bars, one free-up line.

**`frontend/app/dashboard/numbers/SenderNumbers.tsx`**
- Filter segmented control with counts: All / Main / Backup / Needs Meta check / Paused, plus search.
- Rose notice when any number is `health.state === "meta_pending"`:
  "N number(s) can't send until Meta verifies it." with Review → filter + open that number.
- Desktop table: Number | Meta check (Verified / Needs Meta check) | Quality | Status |
  Sent in 24 h (bar) | actions (sync, open details).
- Details row: jobs it does, Meta number ID, last synced, Make main / Pause / Remove, and the
  existing `QualityNextSteps` when quality is not green. Unverified numbers get the Meta-help
  panel: Meta's reason, the two steps, "Check again with Meta" (= the existing sync), "How to verify"
  (WhatsApp Manager link), Remove.
- Phone: one card list; each row is name · role, one status line, a thin sent bar; details on tap.

**`page.tsx`**: new header: "Numbers" + portfolio chip, Activity log (→ `?tab=activity`),
Sync from Meta, "Add number · N free". Drop the four KPI cards and the auto TierGuide banner
(their facts move into the panel and table). `NumberJobsPanel` is reused as is, in the right-hand
column on desktop; on phone it folds into one "Which number does what" row.

Colours/fonts: the app's theme tokens (`primary` = #038285, navy for the dark panel), no new palette.

## 3. Checks before saying done
- `cd backend && PYTHONUTF8=1 python -m pytest` (new tests + the numbers tests)
- `cd frontend && npm run typecheck && npm run lint`, plus `NumberJobsPanel.test.ts`
- `/code-review`, `/simplify`
- UI QA in the built-in browser at 1440 px and 390 px: a verified number, an unverified one,
  paused, no numbers, limit not synced. Screenshots to you.

## Order and who does what
1. Migration 401 + backend + tests (me; migrations aren't delegated). The migration goes to live
   Supabase **only after your yes**; until then the page shows the chart as empty, nothing breaks.
2. `LimitPanel.tsx`, then `SenderNumbers.tsx`, then `page.tsx` wiring.
3. Checks and QA. Nothing is committed or pushed without your OK.
