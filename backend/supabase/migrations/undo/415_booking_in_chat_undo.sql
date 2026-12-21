-- Undo 415. Bookings already made in the chat stay; the switch goes back to off for everyone.
ALTER TABLE public.booking_settings DROP COLUMN IF EXISTS chat_on;
