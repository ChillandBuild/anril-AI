-- Undo 392: back to 391's identity rule. Joined leads (no phone, no ID) would break it, so NOT VALID keeps them.
-- join_wa_lead stays as 392 left it (391's version could never succeed).
ALTER TABLE public.leads DROP CONSTRAINT IF EXISTS leads_needs_identity;
ALTER TABLE public.leads ADD CONSTRAINT leads_needs_identity CHECK (
  phone IS NOT NULL OR ig_user_id IS NOT NULL OR tg_user_id IS NOT NULL
  OR fb_user_id IS NOT NULL OR wa_user_id IS NOT NULL
) NOT VALID;
