-- Undo 357_voice_campaigns.sql (live name 355_voice_campaigns). Drops both Bulk Calls tables and every campaign and call result in them.
-- The 'voice-campaign-audio' bucket is left alone: storage objects must be removed through the Storage
-- API first (a bucket with files in it cannot be deleted by SQL), and an empty public bucket harms nothing.
SET LOCAL lock_timeout = '5s';

DROP FUNCTION IF EXISTS public.voice_campaign_counts(uuid, uuid[]);
DROP TABLE IF EXISTS voice_campaign_calls;
DROP TABLE IF EXISTS voice_campaigns;
