-- Order: 1. DRAFT_memory_lab_verdicts_rollback.sql, 2. this file. Out of order this one stops and changes nothing.
-- First unset MEMORY_LAB_EVENTS on the server. Data loss: every Memory Lab event and every erase marker goes.
BEGIN;
DROP TABLE IF EXISTS public.anril_lab_erased;
DROP TABLE IF EXISTS public.anril_memory_lab_events;
COMMIT;
