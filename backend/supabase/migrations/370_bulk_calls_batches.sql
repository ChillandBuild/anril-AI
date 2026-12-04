-- 370_bulk_calls_batches.sql
-- Bulk Calls: add numbers to a campaign that already ran (Prem, 4 Dec 2026).
-- Every list of people that enters a campaign is one "batch": the first list at creation, then each
-- "+ Add numbers". Each call row points at its batch, so the results page can say which list worked.
--
-- Example: AstroTamil's "New year offer" starts on 2 Dec with the group "Chennai leads" (batch 1, 500 people).
-- On 4 Dec they add chennai-dec.csv (batch 2: 320 rows, 12 already in the campaign, 3 do-not-call,
-- 2 invalid -> 303 added). Results show 1,103 people; "Added: 4 Dec · CSV" shows batch 2's 40 interested.
--
-- Add-only: one new table, one NULL-by-default column, one function, two indexes. The backfill gives every
-- existing campaign one batch ('first', or 'again' for a "(again)" campaign) and points its calls at it
-- (9 campaigns / 9 call rows in production on 2026-12-04).
-- Apply BEFORE the backend that uses it is deployed. Undo: undo/370_bulk_calls_batches_undo.sql

SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS voice_campaign_batches (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  campaign_id         uuid NOT NULL REFERENCES voice_campaigns(id) ON DELETE CASCADE,
  tenant_id           uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  source_kind         text NOT NULL CHECK (source_kind IN ('first', 'group', 'csv', 'paste', 'again')),
  source_name         text CHECK (source_name IS NULL OR length(source_name) <= 120),
  added_count         integer NOT NULL DEFAULT 0 CHECK (added_count >= 0),
  skipped_already     integer NOT NULL DEFAULT 0 CHECK (skipped_already >= 0),
  skipped_do_not_call integer NOT NULL DEFAULT 0 CHECK (skipped_do_not_call >= 0),
  skipped_invalid     integer NOT NULL DEFAULT 0 CHECK (skipped_invalid >= 0),
  created_by          uuid,
  created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS voice_campaign_batches_by_campaign
  ON voice_campaign_batches (campaign_id, created_at);

ALTER TABLE voice_campaign_batches ENABLE ROW LEVEL SECURITY;   -- service role only, like 357

COMMENT ON TABLE voice_campaign_batches IS
  'Bulk Calls: one list of people that entered a campaign (the first list, or one "+ Add numbers").';

ALTER TABLE voice_campaign_calls
  ADD COLUMN IF NOT EXISTS batch_id uuid REFERENCES voice_campaign_batches(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS voice_campaign_calls_by_batch
  ON voice_campaign_calls (campaign_id, batch_id);

-- Backfill: one batch per existing campaign, its calls pointed at it.
INSERT INTO voice_campaign_batches (campaign_id, tenant_id, source_kind, added_count, created_by, created_at)
SELECT v.id, v.tenant_id, CASE WHEN v.name LIKE '% (again)' THEN 'again' ELSE 'first' END,
       v.total_count, v.created_by, v.created_at
  FROM voice_campaigns v
 WHERE NOT EXISTS (SELECT 1 FROM voice_campaign_batches b WHERE b.campaign_id = v.id);

UPDATE voice_campaign_calls c
   SET batch_id = b.id
  FROM voice_campaign_batches b
 WHERE b.campaign_id = c.campaign_id
   AND c.batch_id IS NULL;

-- People and rupees per (batch, status, result) for ONE campaign, for the results page's batch filter.
-- Same rupees sum as voice_campaign_costs (361): the person's side plus a telecaller's side.
CREATE OR REPLACE FUNCTION public.voice_campaign_batch_counts(p_tenant_id uuid, p_campaign_id uuid)
RETURNS TABLE (batch_id uuid, status text, result text, people bigint, rupees numeric)
LANGUAGE sql
STABLE
SET search_path = public, pg_temp
AS $$
  SELECT c.batch_id, c.status, c.result, count(*),
         coalesce(sum(coalesce(c.cost_inr, 0) + coalesce(c.connect_cost_inr, 0)), 0)
    FROM public.voice_campaign_calls c
   WHERE c.tenant_id = p_tenant_id
     AND c.campaign_id = p_campaign_id
   GROUP BY c.batch_id, c.status, c.result
$$;

REVOKE ALL ON FUNCTION public.voice_campaign_batch_counts(uuid, uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.voice_campaign_batch_counts(uuid, uuid) TO service_role;
