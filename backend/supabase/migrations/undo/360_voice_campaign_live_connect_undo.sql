-- Undo 360_voice_campaign_live_connect.sql. Drops the live-connect columns, so which telecaller was
-- rung on each call, and for how long, is lost. Campaign results (interested / not interested / no answer)
-- are not touched. Deploy the older backend first: the newer one reads these columns.
SET LOCAL lock_timeout = '5s';

DROP FUNCTION IF EXISTS public.voice_campaign_connect_counts(uuid, uuid[]);
DROP INDEX IF EXISTS voice_campaign_calls_connect_live;

ALTER TABLE voice_campaign_calls
  DROP COLUMN IF EXISTS connect_started_at,
  DROP COLUMN IF EXISTS connect_cost_inr,
  DROP COLUMN IF EXISTS connect_seconds,
  DROP COLUMN IF EXISTS connect_call_id,
  DROP COLUMN IF EXISTS connect_phone,
  DROP COLUMN IF EXISTS connect_caller_id,
  DROP COLUMN IF EXISTS connect_status;

ALTER TABLE voice_campaigns DROP COLUMN IF EXISTS on_interested;
