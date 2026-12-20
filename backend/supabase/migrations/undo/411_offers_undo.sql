-- Undo 411_offers.sql. Deletes journeys with the offer starts first, or the old CHECK can't return.
-- Sales, coupons, their uses and sends, and item asks are lost.
DELETE FROM public.journey_runs WHERE journey_id IN (
  SELECT id FROM public.journeys WHERE trigger IN ('sale_ending_cart', 'sale_ending_asked', 'coupon_unused'));
DELETE FROM public.journeys WHERE trigger IN ('sale_ending_cart', 'sale_ending_asked', 'coupon_unused');
ALTER TABLE public.journeys DROP CONSTRAINT IF EXISTS journeys_trigger_check;
ALTER TABLE public.journeys ADD CONSTRAINT journeys_trigger_check CHECK (trigger IN (
  'booking_came', 'booking_no_show', 'booking_paid', 'order_paid', 'order_delivered', 'order_date_moved',
  'item_asked', 'cart_left', 'birthday'));
DROP FUNCTION IF EXISTS public.redeem_coupon(uuid, uuid, uuid, uuid, int);
DROP TRIGGER IF EXISTS deal_items_keep_item_ids ON public.deal_items;
DROP FUNCTION IF EXISTS public.deals_keep_item_ids();
DROP INDEX IF EXISTS public.deals_won_item_ids;
ALTER TABLE public.deals DROP COLUMN IF EXISTS item_ids;
ALTER TABLE public.scheduled_broadcasts DROP COLUMN IF EXISTS coupon_id;
ALTER TABLE public.deals DROP COLUMN IF EXISTS coupon_id;
DROP TABLE IF EXISTS public.item_asks;
DROP TABLE IF EXISTS public.coupon_sends;
DROP TABLE IF EXISTS public.coupon_uses;
DROP TABLE IF EXISTS public.coupons;
DROP TABLE IF EXISTS public.sales;
