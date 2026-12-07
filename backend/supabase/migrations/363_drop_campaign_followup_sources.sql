-- 363_drop_campaign_followup_sources.sql
-- Campaign follow-ups have no lead-source or Instant-form filter any more: the broadcast already picks the
-- people (Keerthi, 2026-12-03; every broadcast in the 30 days before went only to uploaded-list leads).
-- APPLY ONLY AFTER the backend from 2026-12-03 is live on Render: the older backend still writes
-- target_sources when a campaign follow-up is saved, and that save would fail once the column is gone.
ALTER TABLE public.campaign_followups DROP COLUMN IF EXISTS target_sources;
ALTER TABLE public.campaign_followups DROP COLUMN IF EXISTS target_form_ids;
