-- Undo 390_shop_cod_holds_confirm.sql. Run only together with reverting the backend that calls these
-- (shop_catalog holds, shop_cod confirm): stock pages and COD confirm fail without them.

DROP FUNCTION IF EXISTS public.shop_cod_confirm(uuid, uuid, timestamptz);
DROP FUNCTION IF EXISTS public.shop_cod_holds(uuid, uuid);
DROP INDEX IF EXISTS public.deals_shop_cod_open_idx;
ALTER TABLE public.deals DROP COLUMN IF EXISTS cod_asked_at, DROP COLUMN IF EXISTS cod_confirm_via;
-- Logged shop outcome messages must go first, or the old rule can't be put back.
DELETE FROM public.deal_messages WHERE kind IN ('cancelled', 'cod_timeout', 'sold_out');
ALTER TABLE public.deal_messages DROP CONSTRAINT IF EXISTS deal_messages_kind_check;
ALTER TABLE public.deal_messages ADD CONSTRAINT deal_messages_kind_check CHECK (kind = ANY (ARRAY[
  'bill', 'confirmed', 'ready', 'shipped', 'delivered', 'reminder', 'pay_link', 'quote', 'quote_reminder', 'refund']));
