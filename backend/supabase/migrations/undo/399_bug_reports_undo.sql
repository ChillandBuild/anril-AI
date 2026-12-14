-- Undo 399. Every bug report is lost.
SET LOCAL lock_timeout = '5s';
DROP FUNCTION IF EXISTS public.record_bug_report(text, text, text, jsonb, uuid, text);
DROP TABLE IF EXISTS public.bug_reports;
