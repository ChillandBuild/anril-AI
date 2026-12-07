-- 382: Bulk Calls "Call again" inside the same campaign, and hiding a campaign from the list.
--
-- Call again never overwrites a call row: the monthly answered-calls count and the rupees are added up from
-- these rows. The old row is marked replaced_at and a new queued row takes its place.
--   People counts  -> current rows only (replaced_at IS NULL): New year stays 120 people.
--   Money, usage   -> every row, so both rounds are billed.
--   Batch counts   -> every row, so the first round reads exactly as it did.
-- Safe to apply before the code that uses it: nothing is replaced or hidden until that code runs.

SET LOCAL lock_timeout = '5s';

ALTER TABLE voice_campaigns      ADD COLUMN IF NOT EXISTS hidden_at   timestamptz;
ALTER TABLE voice_campaign_calls ADD COLUMN IF NOT EXISTS replaced_at timestamptz;
ALTER TABLE voice_campaign_calls ADD COLUMN IF NOT EXISTS replaces_id uuid;   -- the earlier row this one stands in for

-- One CURRENT row per phone per campaign (was: one row, ever).
CREATE UNIQUE INDEX IF NOT EXISTS voice_campaign_calls_one_current
  ON voice_campaign_calls (campaign_id, phone) WHERE replaced_at IS NULL;
ALTER TABLE voice_campaign_calls DROP CONSTRAINT IF EXISTS voice_campaign_calls_campaign_id_phone_key;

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
     AND c.replaced_at IS NULL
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
     AND c.replaced_at IS NULL
   GROUP BY c.campaign_id, c.connect_status
$$;

-- Retire the old rows and queue their replacements in ONE transaction: a failure half way leaves nothing changed.
-- A queued or ringing row is never touched. Returns how many people were queued.
CREATE OR REPLACE FUNCTION public.voice_campaign_call_again(
  p_tenant_id uuid, p_campaign_id uuid, p_batch_id uuid, p_call_ids uuid[])
RETURNS integer
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
DECLARE
  v_ids   uuid[];
  v_added integer;
BEGIN
  WITH old AS (
    UPDATE public.voice_campaign_calls
       SET replaced_at = now()
     WHERE tenant_id = p_tenant_id
       AND campaign_id = p_campaign_id
       AND id = ANY (p_call_ids)
       AND replaced_at IS NULL
       AND status IN ('done', 'cancelled')
    RETURNING id
  )
  SELECT array_agg(id) INTO v_ids FROM old;

  INSERT INTO public.voice_campaign_calls (campaign_id, tenant_id, lead_id, phone, name, contact_values, batch_id, replaces_id)
  SELECT campaign_id, tenant_id, lead_id, phone, name, contact_values, p_batch_id, id
    FROM public.voice_campaign_calls
   WHERE id = ANY (v_ids);
  GET DIAGNOSTICS v_added = ROW_COUNT;

  UPDATE public.voice_campaign_batches
     SET added_count = v_added
   WHERE id = p_batch_id AND tenant_id = p_tenant_id;
  RETURN v_added;
END
$$;

REVOKE ALL ON FUNCTION public.voice_campaign_call_again(uuid, uuid, uuid, uuid[]) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.voice_campaign_call_again(uuid, uuid, uuid, uuid[]) TO service_role;

-- A new round that is cancelled before it rings (Stop, Cancel, a monthly limit) must not wipe what we knew:
-- the earlier row becomes current again and the cancelled one stays only in its round. Without this, a person
-- who said "not interested" would turn into "never called" and be rung by the next Call again.
-- A trigger, so every place that cancels (the Stop button, the dispatcher) is covered.
CREATE OR REPLACE FUNCTION public.voice_campaign_restore_uncalled()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
  UPDATE public.voice_campaign_calls SET replaced_at = now() WHERE id = NEW.id;
  UPDATE public.voice_campaign_calls SET replaced_at = NULL  WHERE id = NEW.replaces_id AND tenant_id = NEW.tenant_id;
  RETURN NULL;
END
$$;

REVOKE ALL ON FUNCTION public.voice_campaign_restore_uncalled() FROM PUBLIC, anon, authenticated;

DROP TRIGGER IF EXISTS voice_campaign_calls_restore_uncalled ON voice_campaign_calls;
CREATE TRIGGER voice_campaign_calls_restore_uncalled
  AFTER UPDATE OF status ON voice_campaign_calls
  FOR EACH ROW
  WHEN (OLD.status = 'queued' AND NEW.status = 'cancelled' AND NEW.replaces_id IS NOT NULL AND NEW.replaced_at IS NULL)
  EXECUTE FUNCTION public.voice_campaign_restore_uncalled();

NOTIFY pgrst, 'reload schema';
