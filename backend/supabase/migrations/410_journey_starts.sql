-- 410_journey_starts.sql
-- Journeys, more starts (docs/plans/journeys-more-starts.md, C): seven new starts, a "stop when they order"
-- switch, a run's own details (context) and key, and the customer's birthday.
-- New starts with no booking id (birthday, cart, item) are told apart by ref_key, so the once-only index
-- coalesces both: a NULL in a plain unique index would let the same birthday start twice.

ALTER TABLE public.journeys DROP CONSTRAINT IF EXISTS journeys_trigger_check;
ALTER TABLE public.journeys ADD CONSTRAINT journeys_trigger_check CHECK (trigger IN (
  'booking_came', 'booking_no_show', 'booking_paid', 'order_paid', 'order_delivered', 'order_date_moved',
  'item_asked', 'cart_left', 'birthday'));
ALTER TABLE public.journeys ADD COLUMN IF NOT EXISTS stop_on_ordered boolean NOT NULL DEFAULT false;

ALTER TABLE public.journey_runs ADD COLUMN IF NOT EXISTS ref_key text;
ALTER TABLE public.journey_runs ADD COLUMN IF NOT EXISTS context jsonb NOT NULL DEFAULT '{}'::jsonb;
DROP INDEX IF EXISTS public.journey_runs_once;
CREATE UNIQUE INDEX journey_runs_once ON public.journey_runs
  (journey_id, lead_id, coalesce(ref_id::text, ''), coalesce(ref_key, '')) WHERE test_phone IS NULL;

-- The birthday, and its month and day as one number (1220 = 20 Dec) so the daily scan is a plain filter.
ALTER TABLE public.leads ADD COLUMN IF NOT EXISTS birthday date;
ALTER TABLE public.leads ADD COLUMN IF NOT EXISTS birthday_mmdd smallint
  GENERATED ALWAYS AS ((extract(month FROM birthday) * 100 + extract(day FROM birthday))::smallint) STORED;
CREATE INDEX IF NOT EXISTS leads_birthday_mmdd ON public.leads (birthday_mmdd) WHERE birthday IS NOT NULL;
