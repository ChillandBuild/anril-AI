-- Run before DRAFT_memory_lab_events_rollback.sql. First unset MEMORY_LAB_VERDICTS on the server.
BEGIN;
DROP TABLE IF EXISTS public.anril_memory_lab_verdicts;
ALTER TABLE IF EXISTS public.anril_memory_lab_events DROP CONSTRAINT IF EXISTS anril_lab_event_owner;
COMMIT;
