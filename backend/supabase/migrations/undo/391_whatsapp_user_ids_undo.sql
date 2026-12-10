-- Undo 391_whatsapp_user_ids.sql. Run only together with reverting the backend that reads these columns
-- (services/wa_identity.py, routes/webhook.py): inbound WhatsApp handling fails without them.
-- Leads that exist only by WhatsApp ID (phone NULL) are kept, not deleted: the old identity rule comes back
-- NOT VALID, so it binds new rows only. Their WhatsApp ID is lost with the column.

DROP FUNCTION IF EXISTS public.join_wa_lead(uuid, uuid, uuid);
ALTER TABLE public.leads DROP CONSTRAINT IF EXISTS leads_needs_identity;
ALTER TABLE public.leads ADD CONSTRAINT leads_needs_identity CHECK (
  phone IS NOT NULL OR ig_user_id IS NOT NULL OR tg_user_id IS NOT NULL OR fb_user_id IS NOT NULL
) NOT VALID;
DROP INDEX IF EXISTS public.uq_leads_tenant_wa_user_id;
ALTER TABLE public.leads DROP COLUMN IF EXISTS joined_into_lead_id;
ALTER TABLE public.leads DROP COLUMN IF EXISTS wa_username;
ALTER TABLE public.leads DROP COLUMN IF EXISTS wa_user_id;
