-- Undo 371_order_code.sql. Loses: custom order numbers (AST-0011 shows as D-0011 again).
-- Orders, payments and bills are not touched. Deploy the older backend first.
SET LOCAL lock_timeout = '5s';

DROP TRIGGER IF EXISTS deals_set_order_code ON deals;
DROP FUNCTION IF EXISTS public.set_deal_order_code();
DROP INDEX IF EXISTS deals_tenant_order_code_idx;
ALTER TABLE deals DROP COLUMN IF EXISTS order_code;
DELETE FROM app_settings WHERE key = 'order_number_prefix';
