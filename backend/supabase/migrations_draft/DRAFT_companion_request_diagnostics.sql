-- Draft for review. Existing request rows have no diagnostics.
BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.companion_request_log
  ADD COLUMN IF NOT EXISTS diagnostics jsonb;

COMMENT ON COLUMN public.companion_request_log.diagnostics IS
  'Request diagnostics v1 with timings, counts and fixed outcomes. No prompts, messages or memory IDs.';

COMMIT;
