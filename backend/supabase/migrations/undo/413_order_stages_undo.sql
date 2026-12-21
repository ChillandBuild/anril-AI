-- Undo 413_order_stages.sql. Run only together with reverting the backend that reads these (the Orders list,
-- services/order_stages.py, orders.close_overdue_orders): those queries fail without them. Undo this before 412.
-- Logged stage messages go first, or the old rule can't be put back. Which stage each order was at is lost.

DELETE FROM public.deal_messages WHERE kind = 'stage';
ALTER TABLE public.deal_messages DROP CONSTRAINT IF EXISTS deal_messages_kind_check;
ALTER TABLE public.deal_messages ADD CONSTRAINT deal_messages_kind_check CHECK (kind = ANY (ARRAY[
  'bill', 'confirmed', 'ready', 'shipped', 'delivered', 'reminder', 'pay_link', 'quote', 'quote_reminder',
  'refund', 'cancelled', 'cod_timeout', 'sold_out', 'auto_cancelled']));
DROP TABLE IF EXISTS public.order_stage_notices;
ALTER TABLE public.deals DROP COLUMN IF EXISTS work_started_at, DROP COLUMN IF EXISTS work_stage_pos,
  DROP COLUMN IF EXISTS work_stage;
