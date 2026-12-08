-- 385: AI Spend at fleet scale (1,000+ clients), and embeddings metered in batches.
--
-- 1. Index on usage_date. The primary key starts with tenant_id, so the fleet page's
--    "last 30 days, every client" read scanned the whole table.
-- 2. token_usage_rollup(): sums rows in Postgres and returns ONE jsonb value. The old read
--    fetched raw rows over REST, which stops at 1,000 rows without saying so; the live table
--    had 824 rows on 2026-12-08, so "All time" was about to undercount.
-- 3. add_token_usage_batch(): adds many (client, IST day, purpose, provider, model) sums in one
--    call. The backend adds up embedding calls in memory and writes every few seconds instead of
--    one RPC per call. Rows for a client deleted meanwhile are skipped, so one cannot fail the batch.
-- 4. distinct_token_usage_pairs() gains "embedding" (every row of that model has an "embed_"
--    purpose), so the Set rates form can hide the output rate for embedding models.
--
-- All SECURITY INVOKER (RLS still applies); EXECUTE revoked from PUBLIC as well as the client
-- roles, because revoking from anon/authenticated alone leaves the default PUBLIC grant.

CREATE INDEX IF NOT EXISTS tenant_token_usage_usage_date_idx
  ON public.tenant_token_usage (usage_date);

-- p_rows: [{tenant_id, usage_date, purpose, provider, model, calls, input_tokens, output_tokens}],
-- each key at most once (the caller sums duplicates; ON CONFLICT cannot touch one row twice).
CREATE OR REPLACE FUNCTION public.add_token_usage_batch(p_rows jsonb)
RETURNS void
LANGUAGE sql
SET search_path = public
AS $$
  INSERT INTO tenant_token_usage
    (tenant_id, usage_date, purpose, provider, model, calls, input_tokens, output_tokens)
  SELECT r.tenant_id, r.usage_date, r.purpose, r.provider, r.model, r.calls, r.input_tokens, r.output_tokens
  FROM jsonb_to_recordset(p_rows) AS r(tenant_id uuid, usage_date date, purpose text, provider text,
                                       model text, calls bigint, input_tokens bigint, output_tokens bigint)
  WHERE EXISTS (SELECT 1 FROM tenants t WHERE t.id = r.tenant_id)
  ON CONFLICT (tenant_id, usage_date, purpose, provider, model)
  DO UPDATE SET
    calls = tenant_token_usage.calls + EXCLUDED.calls,
    input_tokens = tenant_token_usage.input_tokens + EXCLUDED.input_tokens,
    output_tokens = tenant_token_usage.output_tokens + EXCLUDED.output_tokens,
    updated_at = now();
$$;

REVOKE EXECUTE ON FUNCTION public.add_token_usage_batch(jsonb) FROM PUBLIC, anon, authenticated;

-- p_from inclusive, p_to exclusive, either may be NULL (open). p_tenant_id NULL = every client.
-- "groups": one entry per (tenant, purpose, provider, model) -- costs are priced per model in Python.
-- "daily":  one entry per (day, purpose, provider, model), all clients (or the one client) summed;
--           [] when p_daily is false (the prior window only needs totals for the trend).
CREATE OR REPLACE FUNCTION public.token_usage_rollup(
  p_from date DEFAULT NULL,
  p_to date DEFAULT NULL,
  p_tenant_id uuid DEFAULT NULL,
  p_daily boolean DEFAULT true
) RETURNS jsonb
LANGUAGE plpgsql
STABLE
SET search_path = public
AS $$
DECLARE
  result jsonb;
BEGIN
  -- Dynamic SQL so each call is planned with its real values: the date index for the fleet,
  -- the primary key (tenant_id first) for one client.
  EXECUTE format($q$
    WITH u AS MATERIALIZED (   -- one scan, read by both GROUP BYs
      SELECT tenant_id, usage_date, purpose, provider, model, calls, input_tokens, output_tokens
      FROM tenant_token_usage
      WHERE usage_date >= $1 AND usage_date < $2 %s
    )
    SELECT jsonb_build_object(
      'groups', COALESCE((
        SELECT jsonb_agg(g) FROM (
          SELECT tenant_id, purpose, provider, model,
                 sum(calls)::bigint AS calls,
                 sum(input_tokens)::bigint AS input_tokens,
                 sum(output_tokens)::bigint AS output_tokens
          FROM u GROUP BY tenant_id, purpose, provider, model
        ) g), '[]'::jsonb),
      'daily', CASE WHEN NOT $4 THEN '[]'::jsonb ELSE COALESCE((
        SELECT jsonb_agg(d) FROM (
          SELECT usage_date, purpose, provider, model,
                 sum(calls)::bigint AS calls,
                 sum(input_tokens)::bigint AS input_tokens,
                 sum(output_tokens)::bigint AS output_tokens
          FROM u GROUP BY usage_date, purpose, provider, model
        ) d), '[]'::jsonb) END
    )$q$,
    CASE WHEN p_tenant_id IS NULL THEN '' ELSE 'AND tenant_id = $3' END)
  INTO result
  USING COALESCE(p_from, '-infinity'::date), COALESCE(p_to, 'infinity'::date), p_tenant_id, p_daily;
  RETURN result;
END
$$;

REVOKE EXECUTE ON FUNCTION public.token_usage_rollup(date, date, uuid, boolean) FROM PUBLIC, anon, authenticated;

DROP FUNCTION IF EXISTS public.distinct_token_usage_pairs();
CREATE FUNCTION public.distinct_token_usage_pairs()
RETURNS TABLE (provider text, model text, embedding boolean)
LANGUAGE sql
SET search_path = public
AS $$
  SELECT provider, model, bool_and(purpose LIKE 'embed\_%') AS embedding
  FROM tenant_token_usage
  GROUP BY provider, model;
$$;

REVOKE EXECUTE ON FUNCTION public.distinct_token_usage_pairs() FROM PUBLIC, anon, authenticated;
