# Journeys: more starts (group 1 of 6)

Status: draft for Prem's review, 20 Dec 2026. Builds on Journeys steps 1–2 (migrations 408, 409;
`services/journeys.py`, `services/journey_runs.py`, `routes/journeys.py`, `frontend/app/dashboard/journeys/`).

Covers these items from "Partly and No items, 19 Dec": abandoned cart, birthday wish, exchange window and
reorder reminders, delay message, asked the price but didn't buy, staff task "call this customer", and more
journey starts (Paid, Delivered). Group 2 (offers), 3 (payments), 4 (booking in chat), 5 (order stages),
6 (collision rules, one limit for all messages) come after, each with its own plan.

## A. Decisions

From Prem (20 Dec):
1. Birthday comes from a field on the customer (staff, CSV import) and from ad or website forms.
2. "Paid" means an order is paid, or a booking advance is paid. Not fee instalments.
3. "Asked the price, didn't buy" starts when the customer asks about an item. It stops when they order.
4. A delay message goes out when staff move an order's ready-by date later. Never automatically.
5. Reorder counts from the last delivered order: a Delivered journey with a wait. A new order stops it.
6. A "call this customer" step goes to the customer's own caller, else the shared list.

Made in this plan (check them):
7. **Correction, item asks.** Anril does not note item asks by itself today: `leads.interested_item_ids`
   is filled by staff only. So "Asks about an item" starts when (a) the AI shows a catalogue item in chat
   (its `recommend_catalog_item` tool, which already fires when the customer shows interest in a product),
   or (b) staff add an item to "Interested in". Case (a) also adds the item to "Interested in", so staff
   see it.
8. **Cart left** = items in the WhatsApp shop cart, untouched for 1 hour, no order placed. The journey's
   own first wait adds to that hour.
9. **Birthday** starts at 10:00 AM India time on the day. 29 Feb birthdays start on 28 Feb in other years.
10. **No repeats.** Birthday: once a year. Cart: once per cart change. Item: once per item, and not
    while that journey is already running for the customer. Date moved: once per new date.
11. **New stop rule** "Stop when they order" (`stop_on_ordered`): on by default for Paid, Delivered,
    Asks about an item and Cart left. A new order is any order made after the run started, other than
    the one that started it, and not cancelled.
12. **Each run carries its own details** (order number, new date, item name, cart link, service), so
    steps can say them. Today a step can only fill in the name and phone.
13. A call step is not a message: message hours and the daily limit don't hold it. Do Not Call and
    "said stop" customers are skipped.

## B. The starts

| Start (key) | Words on screen | Fires from | Run ref | Details for steps |
|---|---|---|---|---|
| `order_paid` | An order is paid | `deals.mark_won`, after its claim succeeds, when no booking has this `deal_id` | deal id | order number, amount |
| `booking_paid` | A booking advance is paid | same place, when a booking has this `deal_id` | booking id | service, date and time |
| `order_delivered` | An order is delivered | `orders.move_delivery`, action `delivered` | deal id | order number |
| `order_date_moved` | An order's date is moved later | new `orders.change_ready_by` | deal id + key `date:<new date>` | order number, new date |
| `item_asked` | Asks about an item | AI `recommend_catalog_item`; staff "Interested in" (newly added ids only) | key `item:<item id>` | item name, item price |
| `cart_left` | Leaves items in the cart | new scan every 10 minutes | key `cart:<cart updated_at>` | cart link, item count |
| `birthday` | It's their birthday | new daily scan (first run after 10:00 IST) | key `birthday:<year>` | — |

The service filter stays for `booking_came`, `booking_no_show` and `booking_paid` only; `validate`
refuses service ids for any other start ("Services can only be picked for booking starts").

## C. Database: migration `410_journey_starts.sql` (+ `undo/410_journey_starts_undo.sql`)

```sql
ALTER TABLE public.journeys DROP CONSTRAINT IF EXISTS journeys_trigger_check;
ALTER TABLE public.journeys ADD CONSTRAINT journeys_trigger_check CHECK (trigger IN (
  'booking_came','booking_no_show','booking_paid','order_paid','order_delivered','order_date_moved',
  'item_asked','cart_left','birthday'));
ALTER TABLE public.journeys ADD COLUMN IF NOT EXISTS stop_on_ordered boolean NOT NULL DEFAULT false;
ALTER TABLE public.journey_runs ADD COLUMN IF NOT EXISTS ref_key text;
ALTER TABLE public.journey_runs ADD COLUMN IF NOT EXISTS context jsonb NOT NULL DEFAULT '{}'::jsonb;
DROP INDEX IF EXISTS public.journey_runs_once;
CREATE UNIQUE INDEX journey_runs_once ON public.journey_runs
  (journey_id, lead_id, ref_id, coalesce(ref_key, '')) WHERE test_phone IS NULL;
ALTER TABLE public.leads ADD COLUMN IF NOT EXISTS birthday date;
CREATE INDEX IF NOT EXISTS leads_birthday_md ON public.leads
  (tenant_id, extract(month FROM birthday), extract(day FROM birthday)) WHERE birthday IS NOT NULL;
```
Check the real name of the trigger CHECK constraint on live first (`pg_constraint`), and that no existing
row breaks the new index. RLS: no new tables, nothing to add. Applied by Claude with Prem's go-ahead.

## D. Backend

### D1. `services/journeys.py`
- `TRIGGERS` gains the 7 keys above with their words. `BOOKING_TRIGGERS = {"booking_came","booking_no_show","booking_paid"}`.
- `ORDER_STOP_DEFAULT = {"order_paid","order_delivered","item_asked","cart_left"}`.
- `MESSAGE_TYPES = ("text", "template", "call")`.
- `_clean_step`: `call` takes an optional `note` (max 200 chars) and no message or template; `can_wait` is
  stored false.
- `validate`: service ids only for `BOOKING_TRIGGERS`; `stop_on_ordered` = the payload's value, else on for
  `ORDER_STOP_DEFAULT`.
- `CONTEXT_FIELDS: dict[trigger, list[(key, label)]]` (e.g. `order_date_moved`: `order_number` "Order
  number", `new_date` "New date"), served by `GET /api/v1/journeys/meta` so the editor offers them.

### D2. `services/journey_runs.py`
- `start_for_event(db, tenant_id, lead_id, trigger, ref_id, service_id=None, at=None, *, ref_key=None,
  context=None, once_while_running=False) -> int`. New keyword arguments only; booking callers unchanged.
  `once_while_running` skips a journey that already has a running run for this customer.
- `_ordered_since(db, run) -> bool`: a `deals` row for this lead, `created_at > started_at`,
  `id != ref_id`, `stage != 'lost'`.
- `check`: after the booked check, `if journey.get("stop_on_ordered") and _ordered_since(...)` → stop "ordered".
  Call steps skip the daily-limit and message-hours checks (their `can_wait` is false already).
- `_advance`: a `call` step goes to `_call_step(db, run, k, step, lead, journey_name)` instead of
  `deliver_step`. It inserts `follow_up_jobs` {channel "phone", cadence "callback", status "pending",
  scheduled_for now, message_preview "Journey: <name>. <note>"}, sets `call_status` "callback" with the
  same rule as `routes/follow_ups.create_callback` (move that rule into `services/callbacks.py`
  `add_callback(db, tenant_id, lead, when, note, by_caller_id=None)` and call it from both). Do Not Call
  or opted out → skipped "no_call". Recorded as status `called`.
- Test runs: a call step records `test_call` and adds nothing.
- `_WORDS` gains `ordered` "They placed an order", `no_call` "Can't be called", `called` "Added to Leads to call".
- Steps get the run's `context`: `deliver_step(..., values=run["context"])`; text steps replace
  `{order_number}`, `{new_date}`, `{item}`, `{cart_link}`, `{service}`, `{name}`.

### D3. `services/reengagement_service.send_followup_template`
- New keyword `values: dict | None = None`. A variable name found in `values` is filled from it; `name`
  and `phone` work as today; anything else stays "" as today.
- `lead_reply_followups.deliver_step` passes `values` through (default None: follow-ups unchanged).

### D4. The hooks (each wrapped so a journey problem never stops the action)
- `services/deals.mark_won`: after the claim updated a row, `journey_starts.on_paid(db, tenant_id, deal)`.
- `services/orders.move_delivery`: after the update, for `delivered`, `journey_starts.on_delivered(...)`.
- New `services/orders.change_ready_by(db, tenant_id, deal_id, ready_by: str, user_id) -> dict`: refuses a
  cancelled or delivered order and a date in the past; saves; when the old date existed and the new one is
  later, `journey_starts.on_date_moved(...)`. Route `POST /api/v1/orders/{deal_id}/ready-by`
  {ready_by: "YYYY-MM-DD"}, same permission as moving delivery.
- `services/ai_reply.py` `recommend_catalog_item` handling: `interested_in.add_item(db, tenant_id, lead_id,
  item_id)` (new: appends without dropping the others) and `journey_starts.on_item_asked(...)`.
- `interested_in.set_items`: for ids not in the old list, `on_item_asked`.
- New `services/journey_starts.py` holds `on_paid`, `on_delivered`, `on_date_moved`, `on_item_asked`
  (each builds `context` and calls `start_for_event`), plus `scan_carts(db, now)` and
  `scan_birthdays(db, now)`.
- `queue/tasks.py`: periodic `journey_starts` every 10 minutes (class "C", never retried) runs both scans.
  `scan_birthdays` only acts after 10:00 IST and relies on `birthday:<year>` for once a year.
  `scan_carts` picks carts with lines, `updated_at` between 25 hours and 1 hour ago, whose lead has no
  order made after the cart's `updated_at`. The cart link is the shop's existing WhatsApp cart link
  (`shop_public`), else empty.

### D5. Birthday field
- New `services/birthdays.py`: `parse(value) -> date | None` (accepts `YYYY-MM-DD`, `DD-MM-YYYY`,
  `DD/MM/YYYY`, `DD.MM.YYYY`, `DD Mon YYYY`; refuses future dates and years before 1900) and
  `from_answers(answers: dict) -> date | None` (keys or labels `date_of_birth`, `dob`, `birthday`,
  `birth date`, case and spaces ignored).
- `models/schemas.LeadUpdate` gains `birthday: Optional[date] = None`; `routes/leads.update_lead` saves it
  when it is in `model_fields_set`, so sending null clears it.
- `routes/upload.py`: a column named birthday / dob / date of birth fills `birthday` through `parse`; a bad
  value is left empty and the row still imports.
- `services/meta_lead_forms.py`: when a lead is saved, `from_answers(answers)` fills `birthday` if it is
  empty. Same for WhatsApp form responses (`whatsapp_form_responses` save path).
- Website forms: there is no separate website form path in the code today (website leads come in through
  WhatsApp and Meta forms). Nothing extra to build; noted so it isn't missed.

## E. Frontend
- `journeys/journeysLogic.ts`: labels and short labels for the 7 starts; `BOOKING_TRIGGERS`; step kind
  `call`; `stopOrdered` in the draft, defaulting per start.
- Journey editor (`[id]` page): the start picker in three groups (Bookings, Orders, Customers); the
  services picker only for booking starts; a "Stop when they order" switch; "Details you can use" under
  each step lists the start's fields (`GET /meta`), insertable into text and template variables.
- `JourneySteps.tsx`: a third step kind "Call them" with an optional note: "Adds them to Calling › Leads
  to call. Goes to their own caller, else anyone."
- `ReadyMade.tsx`: 3 new ready-made journeys, saved switched off: "Left items in the cart" (1 hour),
  "Birthday wish", "Reorder reminder" (Delivered + 30 days).
- `components/lead-details-panel.tsx`: a Birthday date field.
- `deals/orders/[id]/page.tsx`: a "Change date" button next to "Promised by …", with a date picker.
  The help text says: "If you move it later and a journey uses 'An order's date is moved later', the
  customer gets that message."
- `lib/api.ts`: `orders.changeReadyBy`, the lead `birthday`, journey `stop_on_ordered` and step `note`.
- No tenant is assumed: no default journeys are switched on; the ready-mades use the business's own
  approved templates.

## F. Tests (written first, each seen failing)

Backend (`backend/tests/`):
- `test_journeys_validate.py`: `test_new_starts_are_accepted`, `test_services_only_for_booking_starts`,
  `test_stop_on_ordered_defaults_per_start`, `test_call_step_needs_no_message_and_never_waits`,
  `test_call_note_is_capped`.
- `test_journey_runs.py`: `test_ordered_since_stops_the_run`, `test_the_order_that_started_it_does_not_stop_it`,
  `test_cancelled_order_does_not_stop_it`, `test_call_step_adds_a_callback_and_moves_on`,
  `test_call_step_skips_do_not_call`, `test_call_step_ignores_message_hours_and_daily_limit`,
  `test_test_run_call_step_adds_nothing`, `test_context_fills_template_variables_and_text`,
  `test_once_while_running_skips_a_second_start`, `test_same_ref_key_starts_once`.
- New `test_journey_starts.py`: `test_paid_order_starts_order_paid`, `test_paid_booking_advance_starts_booking_paid`,
  `test_mark_won_twice_starts_once`, `test_delivered_starts_order_delivered`,
  `test_date_moved_later_starts_once_per_date`, `test_date_moved_earlier_or_first_set_starts_nothing`,
  `test_ai_item_recommendation_starts_item_asked_and_adds_interest`, `test_staff_interest_starts_only_new_items`,
  `test_cart_left_an_hour_starts_once`, `test_cart_with_a_later_order_starts_nothing`,
  `test_birthday_starts_after_10_ist_once_a_year`, `test_feb_29_birthday_starts_on_feb_28`,
  `test_a_journey_error_never_breaks_the_action` (mark_won, move_delivery still succeed).
- `test_orders_*`: `test_change_ready_by_refuses_delivered_cancelled_and_past`.
- New `test_birthdays.py`: `test_parse_formats`, `test_parse_refuses_future_and_bad`, `test_from_answers_keys`.
- `test_leads_*`: `test_birthday_saves_and_clears`; upload: `test_csv_birthday_column`, `test_bad_birthday_still_imports_row`;
  Meta forms: `test_form_date_of_birth_fills_birthday_once`.
- `test_reengagement_*`: `test_values_fill_named_variables_and_name_phone_unchanged`.

Frontend (vitest): `journeysLogic.test.ts`: new labels, booking-only services, stop default per start,
call step round trip. `orders` page: change date button shows only before delivery.

## G. Order of work
1. Migration 410 (Claude applies on live after Prem's go-ahead).
2. D2–D3 engine (context, stop on ordered, call step) with tests.
3. D4 hooks and `journey_starts.py`, scans in the queue.
4. D5 birthday field, CSV, forms.
5. Frontend E, then UI check in the built-in browser (local, safe mode). Nothing is sent to customers.
6. `/code-review`, `/simplify`, full backend and frontend checks.

Workers: the planner does D2 (sends to customers), D4 `mark_won` hook (payments) and the migration.
Sonnet can take D5 and the frontend from this plan.

## H. Cost and risk
- No paid API calls to build. In use, each journey message is a normal WhatsApp send.
- Risk: `mark_won` and `move_delivery` are money and order paths. The hooks run after the update, in a
  try/except, and a test proves the action still succeeds when the journey code raises.
- Nothing reaches a customer until an owner makes and switches on a journey with these starts.

## I. What changed while building (20 Dec)
- The run details per start live in the frontend (`journeysLogic.ts` `DETAIL_FIELDS`), matching what
  `journey_starts.py` puts in each run's context. No `GET /meta` route; `GET /triggers` is unchanged.
- A call step records History status `sent` with what "Added to Leads to call" (journey_sends has no `called`
  status, so no schema change). A test run adds nobody and records "Call (test run: nobody added)".
- Came / Didn't come now also carry `{service}` (`journey_starts.on_booking`).
- A booking advance paid in part starts "A booking advance is paid" (`deals.record_payment` -> `on_part_paid`);
  paying the rest starts nothing new (the booking's once-only key).
- Meta Instant Form birthdays are read month first (MM/DD/YYYY); CSV and WhatsApp forms day first.
- Scans skip deleted customers and look things up 100 ids at a time.
- Template blanks not picked are filled with the name, then the start's details in order, never empty.
  Changing the start drops picked blanks it can't fill, and a text `{key}` it can't fill blocks saving.
- Ready-made: Abandoned cart, Asked about an item, Birthday wish, Reorder reminder (all saved off).

