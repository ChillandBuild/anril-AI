-- Undo 417_next_visit.sql. Deletes journeys with the new start first, or the old CHECK can't return.
-- The saved next-visit dates are lost; bookings made as a next visit stay.
DELETE FROM public.journey_runs WHERE journey_id IN (SELECT id FROM public.journeys WHERE trigger = 'next_visit_due');
DELETE FROM public.journeys WHERE trigger = 'next_visit_due';
ALTER TABLE public.journeys DROP CONSTRAINT IF EXISTS journeys_trigger_check;
ALTER TABLE public.journeys ADD CONSTRAINT journeys_trigger_check CHECK (trigger IN (
  'booking_came', 'booking_no_show', 'booking_paid', 'order_paid', 'order_delivered', 'order_date_moved',
  'item_asked', 'cart_left', 'birthday', 'sale_ending_cart', 'sale_ending_asked', 'coupon_unused'));
DROP INDEX IF EXISTS public.bookings_next_booking_id;
DROP INDEX IF EXISTS public.bookings_next_visit_on;
ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS bookings_next_visit_one;
ALTER TABLE public.bookings DROP COLUMN IF EXISTS next_booking_id;
ALTER TABLE public.bookings DROP COLUMN IF EXISTS next_visit_on;
