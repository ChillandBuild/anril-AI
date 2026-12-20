-- 409_journey_report.sql
-- Journeys step 2 (docs/plans/journeys-page-step-2.md, A1): one journey's report as grouped counts, in one call.
-- supabase-py returns at most 1,000 rows a call, so counting rows in Python would be wrong for a busy journey.
-- Read-only. Test runs are left out (they have test_phone and no lead). Service key only, like 326.
-- Also an index for the chat panel's Journeys card (GET /journeys/for-lead/{id}): 408 has none on lead_id.

CREATE INDEX IF NOT EXISTS journey_runs_lead_idx
  ON public.journey_runs (lead_id, updated_at DESC) WHERE lead_id IS NOT NULL;

CREATE OR REPLACE FUNCTION public.journey_report_counts(p_tenant_id uuid, p_journey_id uuid)
RETURNS TABLE(kind text, step_index int, key text, n bigint)
LANGUAGE sql
STABLE
SET search_path = public
AS $$
  SELECT 'run_status', NULL::int, r.status, count(*)
    FROM journey_runs r
   WHERE r.tenant_id = p_tenant_id AND r.journey_id = p_journey_id AND r.test_phone IS NULL
   GROUP BY r.status
  UNION ALL
  SELECT 'stop_reason', NULL::int, coalesce(r.stop_reason, 'unknown'), count(*)
    FROM journey_runs r
   WHERE r.tenant_id = p_tenant_id AND r.journey_id = p_journey_id AND r.test_phone IS NULL
     AND r.status = 'stopped'
   GROUP BY r.stop_reason
  UNION ALL
  SELECT 'step_status', s.step_index, s.status, count(*)
    FROM journey_sends s
   WHERE s.tenant_id = p_tenant_id AND s.journey_id = p_journey_id AND s.lead_id IS NOT NULL
     AND s.status <> 'waiting'
   GROUP BY s.step_index, s.status
  UNION ALL
  -- A waiting row is rewritten when its step finally goes, so only "held right now" can be counted.
  SELECT 'waiting_reason', NULL::int, coalesce(s.reason_code, 'unknown'), count(*)
    FROM journey_sends s
    JOIN journey_runs r ON r.id = s.run_id AND r.status = 'running'
   WHERE s.tenant_id = p_tenant_id AND s.journey_id = p_journey_id AND s.lead_id IS NOT NULL
     AND s.status = 'waiting'
   GROUP BY s.reason_code;
$$;

REVOKE ALL ON FUNCTION public.journey_report_counts(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.journey_report_counts(uuid, uuid) FROM anon, authenticated;
GRANT EXECUTE ON FUNCTION public.journey_report_counts(uuid, uuid) TO service_role;
