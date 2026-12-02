-- Undo 363: bring the two columns back, empty (every campaign follow-up = every source, every form).
ALTER TABLE public.campaign_followups
  ADD COLUMN IF NOT EXISTS target_sources jsonb NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN IF NOT EXISTS target_form_ids jsonb NOT NULL DEFAULT '[]'::jsonb;
