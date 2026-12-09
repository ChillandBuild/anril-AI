-- 389: which uploaded numbers are already a client's customers, answered by the database.
--
-- Astro Tamil has 1,00,000 customers and uploads a 25,000-number list to Reach. Step 3 says "Already in Anril
-- 10,000 / New 15,000". The app used to download EVERY customer's phone to work that out; PostgREST answers at
-- most 1,000 rows, so past 1,000 customers the count was too low. Now the app sends only the list's numbers
-- (reach_audience.saved_keys, 5,000 per call) and the unique (tenant_id, phone) index answers each one, so the
-- cost follows the size of the LIST, not of the customer table. Measured on this database (2026-12-09, temp
-- tables): 25,000 numbers against 1,00,000 customers in 121 ms. One array comes back, so no row cap applies.
--
-- p_keys: digits with the country code (reach_audience.phone_key). A key matches "+<key>" (how Anril stores
-- phones), "<key>" and, for an Indian key, the bare 10 digits: live data had all three on 2026-12-09.
-- SECURITY INVOKER, EXECUTE revoked from PUBLIC and the client roles (like 385): only the backend's service
-- role calls it, with the tenant_id from the signed-in user, so no client can ask about another's customers.
-- Each call is capped at 8 s by the API connection (authenticator role: statement_timeout=8s); a SET on the
-- function would not cap the call already running. A 5,000-key call takes ~25 ms. Read-only: blocks no writer.
-- Safe to apply before the code that uses it.

CREATE OR REPLACE FUNCTION public.saved_lead_keys(p_tenant_id uuid, p_keys text[])
RETURNS text[]
LANGUAGE sql
STABLE
SET search_path = public
AS $$
  SELECT coalesce(array_agg(k.key), '{}')
  FROM unnest(p_keys) AS k(key)
  WHERE EXISTS (
    SELECT 1 FROM leads l
    WHERE l.tenant_id = p_tenant_id
      AND l.deleted_at IS NULL
      AND l.phone IN ('+' || k.key, k.key, CASE WHEN k.key ~ '^91[0-9]{10}$' THEN substr(k.key, 3) END)
  );
$$;

REVOKE EXECUTE ON FUNCTION public.saved_lead_keys(uuid, text[]) FROM PUBLIC, anon, authenticated;
