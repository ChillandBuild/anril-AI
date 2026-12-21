# Group 3: Payments (built 2026-12-21)

Approved by Prem. Two parts: unpaid pay-link orders cancel themselves (A), and unpaid booking advances free the
slot (B). Migration `412_payments_auto_cancel.sql` (+ undo). Not applied yet.

## A. Auto-cancel unpaid pay-link orders

- `orders.close_overdue_orders` runs first inside `send_due_reminders` (same 10 AM-7 PM IST window). Running it
  first means an order reminded in this run is never cancelled in the same run.
- It picks up orders that are `awaiting_payment`, have `reminders_from` set, have no `shop_payment`, have
  the reminders due before day N sent (`_reminders_before`) and have `overdue_done_at` null. Orders that carry a booking's advance (`bookings.deal_id`)
  are skipped: `release_holds` owns those.
- An order is due on day N after `reminders_from`. N comes from Settings › Payments (app_settings
  `unpaid_cancel_days`): default 8, range 3-30, or Off. The cancel also waits until 20 h after the last reminder,
  and only needs the reminders due before day N (day 5 needs days 1 and 3). If the setting can't be read, nothing is cancelled.
- `deals.overdue_done_at` is claimed before anything else, so each order is handled once.
- An order with ₹0 paid that isn't finished (no `ready_at`, delivery not ready/shipped/delivered, not taken) goes
  through `deals.mark_lost(..., only_unpaid=True)`. `only_unpaid` adds `paid_paise = 0` to the claiming UPDATE, so
  money that lands mid-run blocks the cancel. The reason is saved as "Not paid in N days", with no user
  (`created_by` null), so it reads as done by the system. Nothing to put back in stock: an unpaid order never took
  any (stock moves at won). `coupons.release` frees the code.
- Customer message: `notify(..., "auto_cancelled")` sends "Order AST-0012 was cancelled as it wasn't paid. Want
  it again? Reply here." Inside 24 h it goes as plain text. Outside 24 h it uses the template
  `anril_order_cancelled` (ORDER_TEMPLATES `order_cancelled`, listed in Set up templates). With no approved
  template it is skipped quietly.
- Any other order still owing on day N rings one bell, `order_balance_due` ("Balance still due"), to money
  viewers. That covers part-paid orders and ₹0 orders whose work is ready or handed over. It is a new alert key,
  added to the catalog, notification config, money alert types and the frontend's alertKinds.

## B. Booking advances

- Any booking with `advance_paise > 0` starts as `held`:
  - link bookings (unchanged)
  - staff and chat bookings with "send advance link"
- Hold time for a staff or chat booking: `booking_setup.advance_deadline` takes the earlier of created +
  `advance_wait_min` (24 h) and start − `advance_before_min` (3 h). It is never less than created + 15 min.
- Link bookings keep the 15-minute number check. When the customer sends their BK code and only the advance is
  missing, `hold_until` moves to the advance deadline. It never gets shorter.
- If the advance link fails on a staff booking, the booking is still made as booked, and the error is shown, as
  before.
- `_unchecked_holds` now counts link bookings only, so staff holds don't use up the 20-hold limit.
- Payment books the booking at once: `booking_messages.confirm_paid_booking` runs `confirm_if_ready` for held
  bookings on that order. It is called from:
  - the Razorpay webhook (`routes/intake._handle_deal_payment_event`, after the payment is recorded; signature
    checks untouched)
  - `orders.take_payment`
- Halfway note: `send_advance_notes` runs inside `release_holds`. It sends one note per hold:
  - text: "Hi Priya, pay ₹200 by <deadline> to keep your <slot> slot." plus the pay link
  - outside 24 h it uses the template `anril_advance_due` (BOOKING_TEMPLATES `advance_due`, in Set up templates)
  - it is stamped in `bookings.advance_note_at` before sending
  - it is skipped for holds of 15 minutes or less, for unconfirmed link numbers, and once the advance is paid
- At the deadline, `_release_one` already cancelled the booking and told the customer ("...is cancelled. The
  advance was not paid in time. Reply here to book another time."). New: it now also rings a `booking_cancelled`
  bell ("Booking released"), but only for real bookings (staff and chat, or link bookings with a confirmed
  number).
- Settings: Bookings › Rules has "Wait for the advance (hours)" and "Advance due before the visit (hours)". These
  are stored in minutes in `booking_settings`.

## Files

- Backend:
  - `app/services/orders.py`, `deals.py`, `alert_events.py`, `alert_catalog.py`, `notification_config.py`
  - `app/services/template_setup.py`, `booking_setup.py`, `bookings.py`, `booking_messages.py`
  - `app/routes/orders.py` (GET/PUT `/orders/unpaid-cancel`), `routes/bookings.py`, `routes/intake.py`,
    `routes/notifications.py`
- Migration: `supabase/migrations/412_payments_auto_cancel.sql` and `undo/412_payments_auto_cancel_undo.sql`
- Frontend:
  - `app/dashboard/settings/payments/page.tsx`, `paymentsDraft.ts`
  - `lib/balanceRemindersApi.ts`, `lib/bookingsApi.ts`
  - `app/dashboard/bookings/LinkTab.tsx`, `bookingsLogic.ts`
  - `components/bell/alertKinds.ts`

## Tests

- New: `tests/test_order_auto_cancel.py` (20 tests) and `tests/test_booking_advance_hold.py` (27 tests).
- Updated: `test_booking_messages`, `test_property_visit_messages` and `test_template_setup`, because the booking
  template set grew by one.
- Frontend: `paymentsDraft.test.ts`, `bookingsLogic.test.ts` and `alertKinds.test.ts`.

## Before deploy

- Apply 412 before the backend goes out. Saving booking rules writes the two new columns, and the cancel and
  note queries read the new ones.

## Hostile review (planner, 21 Dec)

- **Halfway note at night.** The hold sweep runs every minute, so a hold made in the evening sent its note at
  4-5 AM. The note now goes only inside the business's message hours: the first allowed minute after halfway,
  while the hold lasts.
- **Dead pay link in the note.** A pay link lives 24 h and is then cleared, but the advance wait could be set to
  72 h, so the note could say "Pay here: BK-12" while the slot stayed held. The wait is now at most 24 h
  (server, migration 412, screen), and with no live link no note goes.
- **Starved sweep.** `close_overdue_orders` read one unordered page of 200; orders skipped on every run (cancel
  Off, not due yet) could fill it for good. It now pages by id. The note sweep reads soonest deadline first.
- **An early cancel day was not kept (found in the browser check).** The screen said "On day 5 ... is cancelled", but
  the sweep waited for all three reminders (day 7), so days 3-7 all acted on day 8. It now waits only for the
  reminders due before the chosen day.
