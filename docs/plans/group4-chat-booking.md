# Group 4: booking inside the WhatsApp chat

Status: built, not committed, not deployed. Migration 415 is a file only.

## What it does

Owner switch "Book inside the WhatsApp chat" on Bookings > Booking link. Off for everyone; needs an active service;
works whether or not the link is on. When it is on:

- The customer taps service, day (7 at a time), time (up to 10 rows), then a summary with Confirm. Nothing is held or
  booked before Confirm.
- No advance: booked at once, with the usual confirmation. Advance: held until the group 3 deadline, and one message
  with the pay button.
- Move and Cancel work the same way, inside the owner's cut-off and the limit of 3 customer moves.
- It opens on a short exact message (`WORDS` in booking_chat.py), when the AI calls `start_booking`, or from the
  Move / Cancel buttons on our own messages inside the 24-hour window.

When it is off, the prompt text and the messages are as before. Instagram, Facebook, voice and SMS keep the link.

## Decisions

- **No state.** The tap id carries the choice, and every tap checks everything again, because old lists stay tappable.
- **`create_booking(in_chat=True)`** is a third mode: the link's rules, no 15-minute number check, and no booking when
  the pay link can't be made. The staff and link modes are unchanged.
- **Two quick Confirms:** after saving, the later booking looks for earlier ones of the same phone and takes itself back
  if it breaks the rules (`_undo_if_beaten`). A move saves only if the booking is still at the time the customer saw.
- **Price or advance changed** since the summary: the summary is shown again before anything is booked.
- **Moving a held booking** now sets its deadline from the new time, for staff and the link too. The old deadline could
  run past the new visit. It is never under 15 minutes from now. Link holds waiting for the number check are untouched.
- **The staff name** is in the summary only when one person does the service; otherwise the confirmation says who.
- **Our tap that fails or is unknown** is answered by us. Before, `bk_...` taps like that went to the AI.
- **"cancel my booking" with no booking** goes to the AI: it may be about an order or a course.
- **Switch turned off later:** old lists say it is closed (link or a person). Cancelling still works.
- **WhatsApp customers with no visible phone number** get the link or a person, because a booking needs a number.
- The approved templates keep their two buttons. Move is added only to the in-window reminder.

## Files

- New: `backend/app/services/booking_chat.py`, `backend/tests/test_booking_chat.py`,
  `backend/supabase/migrations/415_booking_in_chat.sql` and its undo.
- Changed services: `bookings.py`, `booking_setup.py`, `booking_messages.py`, `booking_ai.py`, `deal_actions.py`,
  `deal_turn.py`, `ai_reply.py`. Routes: `bookings.py`, `webhook.py`.
- Changed on purpose: `tests/test_webhook_bookings.py::test_errors_never_raise` (a failed tap is now ours).
- Frontend: `bookings/LinkTab.tsx`, `bookings/bookingsLogic.ts` and its test, `lib/bookingsApi.ts`.

## Tests

`cd backend && PYTHONUTF8=1 python -m pytest -q tests/test_booking_chat.py`, and
`cd frontend && npx vitest run app/dashboard/bookings`.
WhatsApp, Razorpay and the AI model are faked in these.

## Before deploy

1. Apply migration 415. Any order works: without the column the switch reads as off and can't be turned on.
2. Turn it on for a test business and book, move and cancel from a real phone, once with an advance.
3. Check that the AI calls `start_booking` in Tamil, Tanglish and English. This has not been run on a real model.

## Hostile review (2026-12-21), each checked in the code

1. **A link booking opened in the chat kept its 15-minute limit**, although the customer's own WhatsApp proves the
   number, so an unpaid one was lost after a move. Fixed: moving it, or the new "Confirm it" button, counts as the
   number check (`booking_messages.number_proved`, shared with the BK code). Only looking at it proves nothing:
   anyone can type someone else's number on the link page.
2. **A move could switch the doctor / stylist.** The link page keeps the person; the chat offered anyone's times.
   Fixed: a move stays with the same person, or anyone when that person is off or no longer does the service.
3. **"My booking" said "waiting for the advance" with nothing due.** Fixed: it says it isn't confirmed yet.
4. **A link booking made inside the cut-off looked confirmed** in "my booking" although nobody had confirmed it.
   Fixed: it says so and offers "Confirm it" alone.

Migration 415 applied to the live database on 2026-12-21; the switch is off for every business.
