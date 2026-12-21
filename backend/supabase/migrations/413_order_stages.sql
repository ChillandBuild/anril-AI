-- 413_order_stages.sql
-- Group 5 Order stages (docs/plans/group5-order-stages.md). The stage list itself is in app_settings
-- "orders_settings" (services/order_stages.py). Each order keeps its own copy of the stage it is at, so editing the
-- list never renames an old order.
-- Apply after 412 and before the backend goes out: the Orders list reads the new columns.

ALTER TABLE public.deals
  ADD COLUMN IF NOT EXISTS work_stage text,
  ADD COLUMN IF NOT EXISTS work_stage_pos smallint,          -- its place in the list when it got there, from 0
  ADD COLUMN IF NOT EXISTS work_started_at timestamptz;      -- left its first stage: never auto-cancelled

-- The customer is told once per stage per order: the row is claimed before the message goes. Service key only.
CREATE TABLE IF NOT EXISTS public.order_stage_notices (
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  deal_id uuid NOT NULL REFERENCES public.deals(id) ON DELETE CASCADE,
  stage_key text NOT NULL,                                   -- the stage's name in lower case
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (deal_id, stage_key)
);
CREATE INDEX IF NOT EXISTS order_stage_notices_tenant ON public.order_stage_notices (tenant_id);
ALTER TABLE public.order_stage_notices ENABLE ROW LEVEL SECURITY;

-- The stage message (orders.TEMPLATE_FOR_KIND). tests/test_shop_cod_staff_side.py checks this list.
ALTER TABLE public.deal_messages DROP CONSTRAINT IF EXISTS deal_messages_kind_check;
ALTER TABLE public.deal_messages ADD CONSTRAINT deal_messages_kind_check CHECK (kind = ANY (ARRAY[
  'bill', 'confirmed', 'ready', 'shipped', 'delivered', 'reminder', 'pay_link', 'quote', 'quote_reminder',
  'refund', 'cancelled', 'cod_timeout', 'sold_out', 'auto_cancelled', 'stage']));
