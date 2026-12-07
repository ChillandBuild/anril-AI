-- Undo 361_bulk_calls_library_schedule_live.sql. Loses: the recordings library (the audio FILES stay in
-- storage), every campaign's schedule time, extra-key settings, live call states and per-person values.
-- Campaign results (interested / not interested / no answer) and bills are not touched.
-- Deploy the older backend first: the newer one reads these columns.
-- A campaign still 'scheduled' would break the old status rule, so it is stopped first.
SET LOCAL lock_timeout = '5s';

UPDATE voice_campaigns SET status = 'stopped', stop_reason = 'undo_361', finished_at = now()
 WHERE status = 'scheduled';

DROP FUNCTION IF EXISTS public.voice_campaign_costs(uuid, uuid[]);
DROP FUNCTION IF EXISTS public.voice_campaign_month_usage(uuid, timestamptz);
DROP TABLE IF EXISTS voice_dispatch_health;

ALTER TABLE voice_campaign_calls
  DROP COLUMN IF EXISTS contact_values,
  DROP COLUMN IF EXISTS live_ended_at,
  DROP COLUMN IF EXISTS ringing_at,
  DROP COLUMN IF EXISTS live_status;

DROP INDEX IF EXISTS voice_campaigns_scheduled;
ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_scheduled_has_time;
ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_status_check;
ALTER TABLE voice_campaigns ADD CONSTRAINT voice_campaigns_status_check
  CHECK (status IN ('draft', 'running', 'stopped', 'done'));

ALTER TABLE voice_campaigns
  DROP COLUMN IF EXISTS key_actions,
  DROP COLUMN IF EXISTS scheduled_for,
  DROP COLUMN IF EXISTS recording_id;

DROP TABLE IF EXISTS voice_recordings;
