-- Undo 387_bulk_calls_inbound.sql. Deploy the older backend first, and clear the Piopiy Answer URL.
-- The incoming-call rows (and their rupees) are dropped; call-back jobs they made stay in follow_up_jobs.
SET LOCAL lock_timeout = '5s';

CREATE OR REPLACE FUNCTION public.voice_campaign_month_usage(p_tenant_id uuid, p_since timestamptz)
RETURNS TABLE (answered bigint, rupees numeric)
LANGUAGE sql
STABLE
SET search_path = public, pg_temp
AS $$
  SELECT count(*) FILTER (WHERE c.billed_seconds > 0),
         coalesce(sum(coalesce(c.cost_inr, 0) + c.connect_cost_inr), 0)
    FROM public.voice_campaign_calls c
   WHERE c.tenant_id = p_tenant_id
     AND c.ended_at >= p_since
$$;

REVOKE ALL ON FUNCTION public.voice_campaign_month_usage(uuid, timestamptz) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.voice_campaign_month_usage(uuid, timestamptz) TO service_role;

DROP INDEX IF EXISTS voice_recordings_one_callback_greeting;
ALTER TABLE voice_recordings DROP COLUMN IF EXISTS callback_greeting;
DROP TABLE IF EXISTS voice_inbound_calls;
