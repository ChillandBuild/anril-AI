-- Undo 364_razorpay_webhook_events.sql. Loses: the record of which Razorpay webhook events were already
-- handled, so for 24 hours a repeated delivery runs its (idempotent) handler again.
-- Deploy the older backend first, or leave it: the newer one handles events anyway when this table is missing.
DROP TABLE IF EXISTS public.razorpay_webhook_events;
