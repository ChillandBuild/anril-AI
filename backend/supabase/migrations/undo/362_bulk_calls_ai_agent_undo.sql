-- Undo 362_bulk_calls_ai_agent.sql. Loses: every AI conversation's meter and transcript, each campaign's AI
-- settings, what the AI concluded per person (reason, note, handover), and every AI-mode campaign with its
-- people's results (the old rules cannot hold a campaign with no recording). Recording campaigns' results
-- and bills are not touched.
-- Deploy the older backend first: the newer one reads these columns.
-- AI campaigns would break the old rules (mode 'ai', no recording), so they are stopped and removed first;
-- a recording campaign whose press of 1 went to the AI goes back to the call-back list.
SET LOCAL lock_timeout = '5s';

UPDATE voice_campaigns SET status = 'stopped', stop_reason = 'undo_362', finished_at = coalesce(finished_at, now())
 WHERE mode = 'ai' AND status IN ('draft', 'scheduled', 'running');
DELETE FROM voice_campaigns WHERE mode = 'ai';
UPDATE voice_campaigns SET on_interested = 'callback' WHERE on_interested = 'ai';

DROP FUNCTION IF EXISTS public.voice_ai_month_usage(uuid, timestamptz);
DROP TABLE IF EXISTS voice_ai_calls;

ALTER TABLE voice_campaign_calls
  DROP COLUMN IF EXISTS ai_verdict,
  DROP COLUMN IF EXISTS ai_handover,
  DROP COLUMN IF EXISTS ai_note,
  DROP COLUMN IF EXISTS ai_reason,
  DROP COLUMN IF EXISTS call_kind;

ALTER TABLE voice_campaigns DROP COLUMN IF EXISTS ai_settings;
ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_recording_has_audio;
ALTER TABLE voice_campaigns ALTER COLUMN audio_url SET NOT NULL;

ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_on_interested_check;
ALTER TABLE voice_campaigns ADD CONSTRAINT voice_campaigns_on_interested_check
  CHECK (on_interested IN ('callback', 'connect'));
ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_mode_check;
ALTER TABLE voice_campaigns ADD CONSTRAINT voice_campaigns_mode_check CHECK (mode = 'recording');
