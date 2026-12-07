-- Undo 382_bulk_calls_call_again.sql. Deploy the older backend first.
-- Refuses once anyone has been called again: going back to "one row per phone" would mean deleting the
-- older rows, and the monthly bill is added up from them.
SET LOCAL lock_timeout = '5s';

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM public.voice_campaign_calls WHERE replaced_at IS NOT NULL) THEN
    RAISE EXCEPTION 'Cannot undo 382: some people were called again, and their older call rows carry billing.';
  END IF;
END
$$;

DROP TRIGGER IF EXISTS voice_campaign_calls_restore_uncalled ON voice_campaign_calls;
DROP FUNCTION IF EXISTS public.voice_campaign_restore_uncalled();
DROP FUNCTION IF EXISTS public.voice_campaign_call_again(uuid, uuid, uuid, uuid[]);

CREATE OR REPLACE FUNCTION public.voice_campaign_counts(p_tenant_id uuid, p_campaign_ids uuid[])
RETURNS TABLE (campaign_id uuid, status text, result text, people bigint)
LANGUAGE sql
STABLE
SET search_path = public, pg_temp
AS $$
  SELECT c.campaign_id, c.status, c.result, count(*)
    FROM public.voice_campaign_calls c
   WHERE c.tenant_id = p_tenant_id
     AND c.campaign_id = ANY (p_campaign_ids)
   GROUP BY c.campaign_id, c.status, c.result
$$;

CREATE OR REPLACE FUNCTION public.voice_campaign_connect_counts(p_tenant_id uuid, p_campaign_ids uuid[])
RETURNS TABLE (campaign_id uuid, connect_status text, people bigint)
LANGUAGE sql
STABLE
SET search_path = public, pg_temp
AS $$
  SELECT c.campaign_id, c.connect_status, count(*)
    FROM public.voice_campaign_calls c
   WHERE c.tenant_id = p_tenant_id
     AND c.campaign_id = ANY (p_campaign_ids)
     AND c.connect_status IS NOT NULL
   GROUP BY c.campaign_id, c.connect_status
$$;

ALTER TABLE voice_campaign_calls ADD CONSTRAINT voice_campaign_calls_campaign_id_phone_key UNIQUE (campaign_id, phone);
DROP INDEX IF EXISTS voice_campaign_calls_one_current;
ALTER TABLE voice_campaign_calls DROP COLUMN IF EXISTS replaces_id;
ALTER TABLE voice_campaign_calls DROP COLUMN IF EXISTS replaced_at;
ALTER TABLE voice_campaigns      DROP COLUMN IF EXISTS hidden_at;

NOTIFY pgrst, 'reload schema';
