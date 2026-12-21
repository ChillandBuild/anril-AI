# Group 6: Journey safety

Migration 414 (after 413). Apply it **before** the backend goes out: the every-minute journeys job reads
`journeys.priority` and writes `journey_days`.

## What it does

**Priority.** Each journey is High, Normal (default) or Low. It is read live from the journey, not from the run's own
copy, so a change counts at once for everyone already in it.

**One journey message per customer per India day**, across all journeys of the business.
- Just before a message goes, the runner inserts a `journey_days` row (primary key business + customer + India date).
  The insert decides between two workers. A message that never left (failed, skipped, no number free, crash) deletes it.
- Runs due in the same sweep (one minute, up to 200 runs) are handled highest priority first, then the run that
  started first. **First come keeps the day:** nothing is held back because a better journey might be due later.
- The others wait for tomorrow: when message hours open, or the same time tomorrow when there are no message hours
  (or the step ignores them), never at midnight. This wait moves `next_at`, so giving way never leads to the 2-day
  "waited too long" drop. An offer reminder that would then land after the offer's end stops as "too late", as before.
- The same step's own claim with no History row after 15 minutes means its worker died; the step is taken over.
- Not held and not claiming: call steps, test runs, service journeys.

**Service journeys** (`order_date_moved`, `booking_paid`) are never held by the day or the limit. They count. Message
hours still apply to them.

**One daily limit**, "Automatic messages per customer per day" (key `journey_daily_cap`, default 3, 1 to 10).

| | Held | Counted |
|---|---|---|
| Journey steps, offer reminders (they are journeys), Lead Reply and campaign follow-ups | yes | yes |
| Service journeys, journey steps set not to wait | no | yes |
| Broadcasts, auto-messages, order / booking / fee / payment messages | no | yes |
| OTPs, SMS, answers of the AI or staff | no | no |

Counted from chat rows, plus broadcasts that reached the customer without a chat row, plus `automatic_notices`. The
Meta message id tells when two are the same message.

## Decisions made while building

- **`automatic_notices` is new.** Payment links (`deals.send_payment_link`), payment receipts and the shop's "View
  order" button (`routes/intake.py`) were logged nowhere, so there was no table to count them from. `deal_messages` is
  not read: `orders.notify` always writes the chat row first, so it would only repeat it.
- **A second step of the same journey on the same day waits too** ("at most one journey step a day"). Its reason
  reads "this journey already messaged them today".
- **A step set not to wait still obeys the one-a-day rule** (only the two service starts are exempt). It keeps
  ignoring message hours and the daily limit.
- **The follow-ups' own limit stays.** It counts only follow-ups, so it matters when set lower than the shared one.
  The stricter one wins. Campaign follow-ups share the same send code, so the shared limit holds them too.
- A step held by the daily limit for more than 2 days in a row is still dropped, as before.
- **A birthday journey's message due on the birthday** goes first, and goes even when another journey has the day. Its
  later steps wait like any other.
- The journeys job and the follow-ups job run side by side, so at the same second each can send the last message
  under the limit. The one-a-day rule has no such gap.

## Files

- `backend/supabase/migrations/414_journey_safety.sql` and its undo
- `backend/app/services/journey_day.py` (new: claim, give back), `daily_limit.py`, `journey_runs.py`, `journeys.py`,
  `lead_reply_followups.py`, `followup_clock.py`, `deals.py`; `backend/app/routes/journeys.py`, `intake.py`
- `frontend/app/dashboard/journeys/`: list badge, editor priority, limit sheet, why a customer waits; `lib/journeysApi.ts`

## Tests

- `backend/tests/test_journey_safety.py`; `frontend/app/dashboard/journeys/journeysLogic.test.ts`
- Changed: `test_journey_runs.py::test_closed_window_uses_fallback_else_skips` put one customer in two journeys at
  once, which now sends one a day; it uses two customers.

## Hostile review (2026-12-21), each checked in the code

1. **A birthday wish could go out a day late** when another journey messaged that morning. Fixed: see the birthday
   decision above.
2. **With a limit of 1, giving way still dropped steps.** The limit was checked before the one-a-day rule and did not
   move the due time, so the fourth journey in line hit the 2-day drop. Fixed: when another journey step has the day,
   it counts as giving way.
3. **The limit sheet listed "a step you set not to wait" under "Always goes"**, but the one-a-day rule holds it. Fixed:
   the wording says so.

Migration 414 applied live 2026-12-21.
