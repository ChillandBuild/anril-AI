-- Undo 409_journey_report.sql: the read-only report function and the lead index; no data changes.
DROP FUNCTION IF EXISTS public.journey_report_counts(uuid, uuid);
DROP INDEX IF EXISTS public.journey_runs_lead_idx;
