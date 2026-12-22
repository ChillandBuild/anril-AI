-- 417_next_visit.sql
-- The next visit, saved on the booking the customer came for: either only a date ("come back around 12 Jan")
-- or a real booking with a time. It shows on the bill. A date gets its reminder from a journey with the new
-- start "Their next visit is tomorrow" (services/journey_starts.py scan_next_visits); a real booking gets the
-- normal booking reminder instead, so nobody is reminded twice.

ALTER TABLE public.bookings ADD COLUMN IF NOT EXISTS next_visit_on date;
ALTER TABLE public.bookings ADD COLUMN IF NOT EXISTS next_booking_id uuid REFERENCES public.bookings(id) ON DELETE SET NULL;
-- One or the other, never both.
ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS bookings_next_visit_one;
ALTER TABLE public.bookings ADD CONSTRAINT bookings_next_visit_one
  CHECK (next_visit_on IS NULL OR next_booking_id IS NULL);
CREATE INDEX IF NOT EXISTS bookings_next_visit_on ON public.bookings (tenant_id, next_visit_on)
  WHERE next_visit_on IS NOT NULL;
CREATE INDEX IF NOT EXISTS bookings_next_booking_id ON public.bookings (next_booking_id)
  WHERE next_booking_id IS NOT NULL;

ALTER TABLE public.journeys DROP CONSTRAINT IF EXISTS journeys_trigger_check;
ALTER TABLE public.journeys ADD CONSTRAINT journeys_trigger_check CHECK (trigger IN (
  'booking_came', 'booking_no_show', 'booking_paid', 'order_paid', 'order_delivered', 'order_date_moved',
  'item_asked', 'cart_left', 'birthday', 'sale_ending_cart', 'sale_ending_asked', 'coupon_unused',
  'next_visit_due'));
