-- Undo 389_saved_lead_keys.sql. Run only together with reverting the backend that calls saved_lead_keys
-- (reach_audience.saved_keys: /upload/parse and /upload/saved-numbers fail without it).

DROP FUNCTION IF EXISTS public.saved_lead_keys(uuid, text[]);
