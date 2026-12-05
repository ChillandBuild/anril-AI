-- 371_order_code.sql
-- Each order keeps the number it was made with (P2-21, Prem 5 Dec 2026).
-- A client picks its own order number format in Orders settings (app_settings key
-- 'order_number_prefix', e.g. 'AST-'). New orders get "<prefix><number>" saved on the order;
-- old orders keep the number already on their bills.
--
-- Example: AstroTamil has D-0001 .. D-0010. On 6 Dec they set the prefix to 'AST-'.
-- D-0001 .. D-0010 stay as they are; the next order is AST-0011 (the counter keeps running).
--
-- Add-only: one NULL-by-default column, one trigger function, one trigger, one index.
-- The backfill gives every existing order its current label, 'D-' + 4 digits
-- (20 orders in production on 2026-12-05). The backend falls back to D-0001 when
-- order_code is empty, so applying this before or after the deploy is safe.
-- Undo: undo/371_order_code_undo.sql

SET LOCAL lock_timeout = '5s';

ALTER TABLE deals ADD COLUMN IF NOT EXISTS order_code text
  CHECK (order_code IS NULL OR length(order_code) <= 24);

UPDATE deals
   SET order_code = 'D-' || CASE WHEN deal_number < 10000 THEN lpad(deal_number::text, 4, '0')
                                 ELSE deal_number::text END
 WHERE order_code IS NULL AND deal_number IS NOT NULL;

-- Stamps the number when an order is made, whichever code path makes it.
CREATE OR REPLACE FUNCTION set_deal_order_code() RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
DECLARE
  prefix text;
BEGIN
  IF NEW.order_code IS NULL AND NEW.deal_number IS NOT NULL THEN
    SELECT nullif(btrim(value), '') INTO prefix
      FROM app_settings
     WHERE tenant_id = NEW.tenant_id AND key = 'order_number_prefix'
     LIMIT 1;
    NEW.order_code := coalesce(prefix, 'D-')
      || CASE WHEN NEW.deal_number < 10000 THEN lpad(NEW.deal_number::text, 4, '0')
              ELSE NEW.deal_number::text END;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS deals_set_order_code ON deals;
CREATE TRIGGER deals_set_order_code
  BEFORE INSERT ON deals
  FOR EACH ROW EXECUTE FUNCTION set_deal_order_code();

-- Search by the number the customer quotes ("AST-0011").
CREATE INDEX IF NOT EXISTS deals_tenant_order_code_idx ON deals (tenant_id, order_code);
