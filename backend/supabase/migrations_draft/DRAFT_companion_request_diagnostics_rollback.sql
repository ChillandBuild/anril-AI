-- Drops the recorded diagnostics. Request rows and their original fields remain.
BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.companion_request_log
  DROP COLUMN IF EXISTS diagnostics;

COMMIT;
