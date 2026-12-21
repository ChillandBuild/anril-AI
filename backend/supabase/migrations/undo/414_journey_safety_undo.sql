-- Undo 414_journey_safety.sql. Run only together with reverting the backend that reads these
-- (journey_runs.process_due, journey_day, daily_limit): the journeys job fails without them.
-- Every journey's priority is lost; steps waiting for tomorrow simply go tomorrow.

DROP TABLE IF EXISTS public.automatic_notices;
DROP TABLE IF EXISTS public.journey_days;
ALTER TABLE public.journeys DROP CONSTRAINT IF EXISTS journeys_priority_check;
ALTER TABLE public.journeys DROP COLUMN IF EXISTS priority;
