-- Undo 410_journey_starts.sql. Deletes journeys that use the new starts first, or the old CHECK can't return.
-- Birthdays typed in since are lost.
DROP INDEX IF EXISTS public.leads_birthday_mmdd;
ALTER TABLE public.leads DROP COLUMN IF EXISTS birthday_mmdd;
ALTER TABLE public.leads DROP COLUMN IF EXISTS birthday;
DROP INDEX IF EXISTS public.journey_runs_once;
DELETE FROM public.journey_runs WHERE journey_id IN (
  SELECT id FROM public.journeys WHERE trigger NOT IN ('booking_came', 'booking_no_show'));
DELETE FROM public.journeys WHERE trigger NOT IN ('booking_came', 'booking_no_show');
CREATE UNIQUE INDEX journey_runs_once ON public.journey_runs (journey_id, lead_id, ref_id) WHERE test_phone IS NULL;
ALTER TABLE public.journey_runs DROP COLUMN IF EXISTS context;
ALTER TABLE public.journey_runs DROP COLUMN IF EXISTS ref_key;
ALTER TABLE public.journeys DROP COLUMN IF EXISTS stop_on_ordered;
ALTER TABLE public.journeys DROP CONSTRAINT IF EXISTS journeys_trigger_check;
ALTER TABLE public.journeys ADD CONSTRAINT journeys_trigger_check CHECK (trigger IN ('booking_came', 'booking_no_show'));
