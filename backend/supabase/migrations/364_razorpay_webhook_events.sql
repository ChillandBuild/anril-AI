-- 364_razorpay_webhook_events.sql
-- Razorpay delivers each webhook at least once and says to drop repeats by the x-razorpay-event-id
-- header. Both Razorpay webhook routes (pasted keys and the OAuth partner app) claim the id here
-- before acting; a second delivery of the same id finds the row and does nothing.
-- status: 'processing' while a handler runs, 'done' after it finished. A handler that raises deletes
-- its row; one whose server died mid-way leaves 'processing', and after 2 minutes Razorpay's retry
-- may take it over (services/razorpay_events.py), so a restart never loses a payment event.
-- Rows older than 7 days are pruned by the razorpay-refund-check job: Razorpay retries for 24 hours.
-- APPLY BEFORE the backend that uses it is live: until then every claim fails and the routes fall
-- back to running the handler without the repeat check.
-- Service key only (RLS on, no policies).
CREATE TABLE IF NOT EXISTS public.razorpay_webhook_events (
  event_id    text PRIMARY KEY,
  tenant_id   uuid REFERENCES public.tenants(id) ON DELETE CASCADE,
  event       text NOT NULL,
  status      text NOT NULL DEFAULT 'processing' CHECK (status IN ('processing', 'done')),
  claimed_at  timestamptz NOT NULL DEFAULT now(),
  received_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS razorpay_webhook_events_received_idx
  ON public.razorpay_webhook_events (received_at);

ALTER TABLE public.razorpay_webhook_events ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE public.razorpay_webhook_events IS
  'Razorpay webhook event ids already handled (x-razorpay-event-id), so a repeat delivery does nothing. Service key only.';
