-- Undo 385_token_usage_rollup.sql. Run only together with reverting the backend that calls
-- token_usage_rollup / add_token_usage_batch (that code fails without them).

DROP FUNCTION IF EXISTS public.token_usage_rollup(date, date, uuid, boolean);
DROP FUNCTION IF EXISTS public.add_token_usage_batch(jsonb);
DROP INDEX IF EXISTS public.tenant_token_usage_usage_date_idx;

-- distinct_token_usage_pairs as migration 146 left it.
DROP FUNCTION IF EXISTS public.distinct_token_usage_pairs();
CREATE FUNCTION public.distinct_token_usage_pairs()
RETURNS TABLE (provider text, model text)
LANGUAGE sql
SET search_path = public
AS $$
  SELECT DISTINCT provider, model FROM tenant_token_usage;
$$;
REVOKE EXECUTE ON FUNCTION public.distinct_token_usage_pairs() FROM anon, authenticated;
