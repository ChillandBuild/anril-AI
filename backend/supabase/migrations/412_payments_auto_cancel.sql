-- 412_payments_auto_cancel.sql
-- Group 3 Payments (docs/plans/group3-payments.md).
-- A: an order with nothing paid is cancelled on day N after its pay link (Settings > Payments, app_settings
--    "unpaid_cancel_days", default 8, or Off); an order that still owes but is not cancelled rings "Balance still
--    due". deals.overdue_done_at is claimed before either, so it happens once per order. The customer's message
--    is logged as deal_messages kind 'auto_cancelled'.
-- B: a booking that needs an advance waits as "held" until paid. Its deadline is the earlier of created +
--    advance_wait_min and start - advance_before_min (booking rules), never under 15 minutes. One halfway note
--    per hold, stamped in bookings.advance_note_at.

ALTER TABLE public.deals ADD COLUMN IF NOT EXISTS overdue_done_at timestamptz;
CREATE INDEX IF NOT EXISTS deals_overdue_open ON public.deals (reminders_from)
  WHERE stage = 'awaiting_payment' AND overdue_done_at IS NULL AND shop_payment IS NULL;

ALTER TABLE public.bookings ADD COLUMN IF NOT EXISTS advance_note_at timestamptz;

ALTER TABLE public.booking_settings
  ADD COLUMN IF NOT EXISTS advance_wait_min integer NOT NULL DEFAULT 1440
    CHECK (advance_wait_min BETWEEN 60 AND 1440),   -- a pay link lives 24 h
  ADD COLUMN IF NOT EXISTS advance_before_min integer NOT NULL DEFAULT 180
    CHECK (advance_before_min BETWEEN 0 AND 2880);

-- The auto-cancel message (orders.TEMPLATE_FOR_KIND). tests/test_shop_cod_staff_side.py checks this list.
ALTER TABLE public.deal_messages DROP CONSTRAINT IF EXISTS deal_messages_kind_check;
ALTER TABLE public.deal_messages ADD CONSTRAINT deal_messages_kind_check CHECK (kind = ANY (ARRAY[
  'bill', 'confirmed', 'ready', 'shipped', 'delivered', 'reminder', 'pay_link', 'quote', 'quote_reminder',
  'refund', 'cancelled', 'cod_timeout', 'sold_out', 'auto_cancelled']));
