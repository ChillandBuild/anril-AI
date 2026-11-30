-- Undo 356: let 'inbound' steps exist again. The deleted rows are not restored here; their copies are in
-- lead_reply_followups (355) if they are needed.
ALTER TABLE public.reengagement_steps DROP CONSTRAINT IF EXISTS reengagement_steps_type_check;
ALTER TABLE public.reengagement_steps ADD CONSTRAINT reengagement_steps_type_check
  CHECK (type IN ('broadcast', 'inbound', 'campaign_reply'));
