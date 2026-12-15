-- The Numbers page's hour-by-hour chart (2026-12-16).
--
-- Same people messaging_limit_usage counts (template_send_log, last 24 hours,
-- unique recipients), split by the hour of each person's LATEST send: that is
-- when they stop counting toward Meta's moving 24-hour limit. So the bars add up
-- to the gauge, and the oldest bar is the next group to free up.
--
-- Rows with phone_number_id = that number's people; phone_number_id NULL = the
-- whole business, each person once across numbers. hours_ago is 0..23.
-- At most 24 x (numbers + 1) rows. Additive and read-only: nothing else changes.

CREATE OR REPLACE FUNCTION public.messaging_limit_hourly(p_tenant uuid)
RETURNS TABLE (phone_number_id uuid, hours_ago int, recipients bigint)
LANGUAGE sql STABLE
SET search_path = public
AS $$
  WITH recent AS (
    SELECT l.phone_number_id, l.recipient, l.sent_at
    FROM template_send_log l
    WHERE l.tenant_id = p_tenant AND l.sent_at > now() - interval '24 hours'
  ),
  per_number AS (
    SELECT r.phone_number_id, r.recipient, max(r.sent_at) AS last_sent
    FROM recent r
    WHERE r.phone_number_id IS NOT NULL
    GROUP BY r.phone_number_id, r.recipient
  ),
  business AS (
    SELECT r.recipient, max(r.sent_at) AS last_sent
    FROM recent r
    GROUP BY r.recipient
  )
  SELECT p.phone_number_id,
         least(23, floor(extract(epoch FROM now() - p.last_sent) / 3600))::int,
         count(*)
  FROM per_number p
  GROUP BY 1, 2
  UNION ALL
  SELECT NULL::uuid,
         least(23, floor(extract(epoch FROM now() - b.last_sent) / 3600))::int,
         count(*)
  FROM business b
  GROUP BY 2;
$$;

REVOKE ALL ON FUNCTION public.messaging_limit_hourly(uuid) FROM PUBLIC, anon, authenticated;
