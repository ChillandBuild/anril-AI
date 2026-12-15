-- Meta's 24-hour free-reply window, per business number (2026-12-15).
--
-- A customer who writes to number A opens a window with A only; a template A sends inside it does not count toward
-- Meta's messaging limit. leads kept only the LAST number a customer wrote to, so writing to A then B forgot A and
-- Anril counted templates from A that Meta doesn't. One row per (business, Meta number, customer address), stamped
-- with Meta's message time by the webhook (services/wa_windows.py). Rows older than 2 days are pruned daily.
--
-- Additive. Apply BEFORE deploying the backend that writes/reads it.

CREATE TABLE IF NOT EXISTS public.whatsapp_windows (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  meta_phone_number_id text NOT NULL,
  recipient text NOT NULL,                 -- outbound_router.recipient_key(): "+91…" or a WhatsApp ID
  last_inbound_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, meta_phone_number_id, recipient)
);

CREATE INDEX IF NOT EXISTS whatsapp_windows_last_inbound_at ON public.whatsapp_windows (last_inbound_at);

-- Backend-only: RLS on with no policies, so only the service role reads/writes.
ALTER TABLE public.whatsapp_windows ENABLE ROW LEVEL SECURITY;

-- Record a customer's message; never moves the time back (Meta retries and delivers out of order).
CREATE OR REPLACE FUNCTION public.note_whatsapp_inbound(p_tenant uuid, p_number text, p_recipients text[], p_at timestamptz)
RETURNS void
LANGUAGE sql
SET search_path = public
AS $$
  INSERT INTO whatsapp_windows (tenant_id, meta_phone_number_id, recipient, last_inbound_at)
  SELECT p_tenant, p_number, r, p_at FROM unnest(p_recipients) AS r WHERE r <> ''
  ON CONFLICT (tenant_id, meta_phone_number_id, recipient)
  DO UPDATE SET last_inbound_at = GREATEST(whatsapp_windows.last_inbound_at, EXCLUDED.last_inbound_at);
$$;

REVOKE ALL ON FUNCTION public.note_whatsapp_inbound(uuid, text, text[], timestamptz) FROM PUBLIC, anon, authenticated;

-- Backfill the windows still open, from the one number leads remembered. Same key rule as recipient_key():
-- digits only, a bare 10-digit number is Indian. Missing rows only over-count, for at most a day.
INSERT INTO public.whatsapp_windows (tenant_id, meta_phone_number_id, recipient, last_inbound_at)
SELECT l.tenant_id, l.last_inbound_phone_number_id, k.recipient, l.last_inbound_at
FROM public.leads l
CROSS JOIN LATERAL (
  SELECT '+' || CASE WHEN length(d) = 10 THEN '91' || d ELSE d END AS recipient
  FROM (SELECT regexp_replace(coalesce(l.phone, ''), '\D', '', 'g') AS d) x WHERE d <> ''
  UNION
  SELECT l.wa_user_id WHERE coalesce(l.wa_user_id, '') <> ''
) k
WHERE l.last_inbound_phone_number_id IS NOT NULL
  AND l.last_inbound_at > now() - interval '24 hours'
ON CONFLICT DO NOTHING;
