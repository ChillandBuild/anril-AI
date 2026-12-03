-- 364_whatsapp_shop.sql
-- WhatsApp shop, step 1 (spec docs/superpowers/specs/2026-12-02-whatsapp-shop-step1-design.md).
--   1. a personal shop link per customer (no login)        -> table shop_links
--   2. a cart that survives closing the page               -> table shop_carts
--   3. saved delivery addresses                             -> table customer_addresses
--   4. shop orders carry their address and COD state        -> deals.ship_to, shop_payment, cod_confirm_by, cod_confirmed_at
--
-- Example: Priya taps "View catalogue". A shop_links row (token, 30 days) points at her lead. She adds a
-- red kurti, size L, to her cart (shop_carts.lines), enters her address (customer_addresses) and picks
-- cash on delivery: a deal is made with shop_payment 'cod', ship_to = her address and cod_confirm_by =
-- now + 2 hours. She taps Confirm in WhatsApp: cod_confirmed_at is set.
--
-- Add-only: three new tables and four nullable columns. Nothing existing changes meaning.
-- Undo: undo/364_whatsapp_shop_undo.sql

SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS shop_links (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  lead_id        uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
  token          text NOT NULL UNIQUE CHECK (length(token) >= 22),
  created_at     timestamptz NOT NULL DEFAULT now(),
  expires_at     timestamptz NOT NULL,
  last_opened_at timestamptz
);
CREATE INDEX IF NOT EXISTS shop_links_lead ON shop_links (tenant_id, lead_id, expires_at DESC);

CREATE TABLE IF NOT EXISTS shop_carts (
  tenant_id  uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  lead_id    uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
  lines      jsonb NOT NULL DEFAULT '[]'::jsonb,   -- [{"item_id","variant_id","qty"}]
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, lead_id)
);

CREATE TABLE IF NOT EXISTS customer_addresses (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  lead_id      uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
  name         text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  phone        text,
  line1        text NOT NULL CHECK (length(line1) BETWEEN 1 AND 200),
  line2        text,
  city         text,
  state        text,
  pincode      text NOT NULL CHECK (pincode ~ '^[1-9][0-9]{5}$'),
  created_at   timestamptz NOT NULL DEFAULT now(),
  last_used_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS customer_addresses_lead ON customer_addresses (tenant_id, lead_id, last_used_at DESC);

ALTER TABLE deals
  ADD COLUMN IF NOT EXISTS ship_to          jsonb,
  ADD COLUMN IF NOT EXISTS shop_payment     text CHECK (shop_payment IN ('online', 'cod')),
  ADD COLUMN IF NOT EXISTS cod_confirm_by   timestamptz,
  ADD COLUMN IF NOT EXISTS cod_confirmed_at timestamptz;

-- The COD timeout job looks for unconfirmed COD orders past their time.
CREATE INDEX IF NOT EXISTS deals_cod_waiting ON deals (cod_confirm_by)
  WHERE shop_payment = 'cod' AND cod_confirmed_at IS NULL;

-- RLS on with no policies: service role only, like 357 and 361. Every query filters tenant_id in code.
ALTER TABLE shop_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE shop_carts ENABLE ROW LEVEL SECURITY;
ALTER TABLE customer_addresses ENABLE ROW LEVEL SECURITY;
