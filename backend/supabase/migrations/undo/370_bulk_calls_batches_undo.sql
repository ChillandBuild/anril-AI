-- Undo 370_bulk_calls_batches.sql. Loses: which list each person came in with (the results page's
-- "Added" filter). Campaigns, call rows, results and bills are not touched.
-- Deploy the older backend first: the newer one writes batch rows and reads batch_id.
SET LOCAL lock_timeout = '5s';

DROP FUNCTION IF EXISTS public.voice_campaign_batch_counts(uuid, uuid);
DROP INDEX IF EXISTS voice_campaign_calls_by_batch;
ALTER TABLE voice_campaign_calls DROP COLUMN IF EXISTS batch_id;
DROP TABLE IF EXISTS voice_campaign_batches;
