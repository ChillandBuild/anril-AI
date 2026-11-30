-- 356_drop_inbound_reengagement_steps.sql
-- APPLY ONLY AFTER the backend with Lead Reply follow-ups (355) is live on Render: until then the old
-- backend still runs these rows. 355 copied each of them into lead_reply_followups; the new backend never
-- reads 'inbound' rows and the API refuses to create them.
DELETE FROM public.reengagement_steps WHERE type = 'inbound';  -- their reengagement_logs go with them (ON DELETE CASCADE)

ALTER TABLE public.reengagement_steps DROP CONSTRAINT IF EXISTS reengagement_steps_type_check;
ALTER TABLE public.reengagement_steps ADD CONSTRAINT reengagement_steps_type_check
  CHECK (type IN ('broadcast', 'campaign_reply'));
