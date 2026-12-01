-- 361_bulk_calls_library_schedule_live.sql
-- Bulk Calls, the fuller page (Prem, 1 Dec 2026). Five things a client could not do before:
--   1. keep recordings in a library and reuse them        -> table voice_recordings, voice_campaigns.recording_id
--   2. see answered calls and rupees used this month       -> functions voice_campaign_month_usage / _costs
--   3. be told when calls are paused by a broken setting   -> one-row table voice_dispatch_health
--   4. schedule a campaign for later                       -> voice_campaigns.scheduled_for, status 'scheduled'
--   5. see "Ringing now / Talking now", more keys, values  -> voice_campaign_calls.live_status, ringing_at,
--                                                             live_ended_at, contact_values; voice_campaigns.key_actions
--
-- Example: AstroTamil uploads "Pongal offer (Tamil)" once (a voice_recordings row). On Friday it creates the
-- campaign "Pongal offer, old customers" with recording_id = that row, key_actions {"2": "callback", "9": "stop"}
-- and schedules it: status 'scheduled', scheduled_for Monday 10:00 IST. On Monday the dispatcher turns it to
-- 'running'. Ravi's row goes live_status 'ringing' -> 'answered' -> 'ended'; his contact_values hold
-- {"city": "Madurai"} from the uploaded file.
--
-- Add-only for data: one new table for recordings, one one-row table, columns that are NULL by default, two
-- functions, two indexes. The ONE changed rule: the status check on voice_campaigns is replaced by the same
-- check plus 'scheduled'. The backend running before this migration never writes 'scheduled', so it keeps working.
-- Apply BEFORE the backend that uses it is deployed. Undo: undo/361_bulk_calls_library_schedule_live_undo.sql

SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS voice_recordings (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name          text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  audio_url     text NOT NULL CHECK (audio_url LIKE 'https://%'),
  audio_seconds integer CHECK (audio_seconds IS NULL OR audio_seconds BETWEEN 1 AND 600),
  file_name     text,
  created_by    uuid,
  created_at    timestamptz NOT NULL DEFAULT now(),
  deleted_at    timestamptz   -- "Delete" only hides the row: old campaigns still point at the file
);

CREATE INDEX IF NOT EXISTS voice_recordings_tenant_recent
  ON voice_recordings (tenant_id, created_at DESC) WHERE deleted_at IS NULL;

-- RLS on with no policies: service role only, like 357. Every query filters tenant_id in code.
ALTER TABLE voice_recordings ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE voice_recordings IS
  'Bulk Calls: a client''s saved recordings (upload once, pick in any campaign). deleted_at hides a row; the file stays.';

ALTER TABLE voice_campaigns
  ADD COLUMN IF NOT EXISTS recording_id  uuid REFERENCES voice_recordings(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS scheduled_for timestamptz,
  ADD COLUMN IF NOT EXISTS key_actions   jsonb
    CHECK (key_actions IS NULL OR jsonb_typeof(key_actions) = 'object');

-- The same four states as before, plus 'scheduled' (created, waiting for its start time).
ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_status_check;
ALTER TABLE voice_campaigns ADD CONSTRAINT voice_campaigns_status_check
  CHECK (status IN ('draft', 'scheduled', 'running', 'stopped', 'done'));
ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_scheduled_has_time;
ALTER TABLE voice_campaigns ADD CONSTRAINT voice_campaigns_scheduled_has_time
  CHECK (status <> 'scheduled' OR scheduled_for IS NOT NULL);

CREATE INDEX IF NOT EXISTS voice_campaigns_scheduled   -- the dispatcher's "whose start time has come" scan
  ON voice_campaigns (scheduled_for) WHERE status = 'scheduled';

COMMENT ON COLUMN voice_campaigns.key_actions IS
  'Keys other than 1, e.g. {"2": "callback", "9": "stop"}. Actions: connect | callback | stop. Key 1 always follows on_interested. NULL = only key 1 counts.';
COMMENT ON COLUMN voice_campaigns.scheduled_for IS
  'When a scheduled campaign should start. Set together with status ''scheduled''; kept afterwards as a record.';

ALTER TABLE voice_campaign_calls
  ADD COLUMN IF NOT EXISTS live_status    text CHECK (live_status IN ('ringing', 'answered', 'ended')),
  ADD COLUMN IF NOT EXISTS ringing_at     timestamptz,
  ADD COLUMN IF NOT EXISTS live_ended_at  timestamptz,
  ADD COLUMN IF NOT EXISTS contact_values jsonb
    CHECK (contact_values IS NULL OR jsonb_typeof(contact_values) = 'object');

COMMENT ON COLUMN voice_campaign_calls.live_status IS
  'From Piopiy''s live events for the person''s side: ringing | answered | ended. Moves forward only. NULL = no event yet.';
COMMENT ON COLUMN voice_campaign_calls.contact_values IS
  'Up to 5 extra values for this person from the uploaded file, e.g. {"city": "Madurai", "amount": "1200"}.';

-- One row for the whole account: Bulk Calls runs on ONE Piopiy login, so a broken setting pauses every client.
CREATE TABLE IF NOT EXISTS voice_dispatch_health (
  id            smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  blocked_since timestamptz,   -- NULL = calls are going out
  reason        text,
  updated_at    timestamptz NOT NULL DEFAULT now()
);
INSERT INTO voice_dispatch_health (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
ALTER TABLE voice_dispatch_health ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE voice_dispatch_health IS
  'Bulk Calls: one row. blocked_since is set by the dispatcher when calls cannot be sent (broken Piopiy setting) and cleared on the next call that goes out.';

-- "Answered calls and rupees this month" for the tiles on the page. answered = the same rule the monthly
-- limit uses (billed_seconds > 0). rupees = the person's side plus the telecaller's side of a joined call.
-- Example: 312 answered, 14 of them joined to a telecaller for one minute -> rupees 127.14 (326 x 0.39).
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

-- Rupees per campaign, for the campaign list and the results page.
CREATE OR REPLACE FUNCTION public.voice_campaign_costs(p_tenant_id uuid, p_campaign_ids uuid[])
RETURNS TABLE (campaign_id uuid, rupees numeric)
LANGUAGE sql
STABLE
SET search_path = public, pg_temp
AS $$
  SELECT c.campaign_id, coalesce(sum(coalesce(c.cost_inr, 0) + c.connect_cost_inr), 0)
    FROM public.voice_campaign_calls c
   WHERE c.tenant_id = p_tenant_id
     AND c.campaign_id = ANY (p_campaign_ids)
   GROUP BY c.campaign_id
$$;

REVOKE ALL ON FUNCTION public.voice_campaign_costs(uuid, uuid[]) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.voice_campaign_costs(uuid, uuid[]) TO service_role;
