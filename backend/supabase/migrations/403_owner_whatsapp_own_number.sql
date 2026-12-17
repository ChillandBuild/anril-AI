-- Anril in WhatsApp moves to each business's own primary number (2026-12-17). Before, every owner wrote to Anril's
-- own number (90473...); now the team writes to the business's primary number, and anyone whose role has
-- "Use Anril in WhatsApp" (owner_whatsapp.use) can connect their phone.
--
-- last_number_id: the Meta phone_number_id the person last wrote to. Meta's free 24 hours belong to one number, so
--   after a failover to another primary the window is closed (app/owner_wa/send.py window_open).
-- customer_mode_at: set while the phone talks to the business as a customer ("customer mode"); cleared by
--   "owner mode", and ignored once 2 hours pass with no message (app/owner_wa/links.py in_customer_mode).
ALTER TABLE owner_wa_links ADD COLUMN IF NOT EXISTS last_number_id text;
ALTER TABLE owner_wa_links ADD COLUMN IF NOT EXISTS customer_mode_at timestamptz;

-- Phones connected to Anril's number would now be answered on a different number: they connect again from scratch
-- (Prem's call, 2026-12-17). On 2026-12-17 this was one link (Astro Tamil - ORG).
UPDATE owner_wa_links SET status = 'revoked', revoked_at = now(), awaiting = NULL WHERE status IN ('active', 'pending');

-- One person per phone in a business: the webhook routes a message by (business, phone).
CREATE UNIQUE INDEX IF NOT EXISTS owner_wa_links_one_active_phone_idx
  ON owner_wa_links (tenant_id, wa_id) WHERE status = 'active';
