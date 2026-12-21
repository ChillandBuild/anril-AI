-- Undo 412_payments_auto_cancel.sql. Run only together with reverting the backend that reads these
-- (orders.close_overdue_orders, the booking advance deadline and halfway note): those queries fail without them.
-- Logged auto-cancel messages go first, or the old rule can't be put back. The two booking rules are lost.

DELETE FROM public.deal_messages WHERE kind = 'auto_cancelled';
ALTER TABLE public.deal_messages DROP CONSTRAINT IF EXISTS deal_messages_kind_check;
ALTER TABLE public.deal_messages ADD CONSTRAINT deal_messages_kind_check CHECK (kind = ANY (ARRAY[
  'bill', 'confirmed', 'ready', 'shipped', 'delivered', 'reminder', 'pay_link', 'quote', 'quote_reminder',
  'refund', 'cancelled', 'cod_timeout', 'sold_out']));
ALTER TABLE public.booking_settings DROP COLUMN IF EXISTS advance_before_min, DROP COLUMN IF EXISTS advance_wait_min;
ALTER TABLE public.bookings DROP COLUMN IF EXISTS advance_note_at;
DROP INDEX IF EXISTS public.deals_overdue_open;
ALTER TABLE public.deals DROP COLUMN IF EXISTS overdue_done_at;
