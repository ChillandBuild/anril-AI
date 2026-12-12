-- Undo 396_provider_rate_changes.sql. Run only together with reverting the backend that reads
-- provider_model_rate_changes. The gemini-3.8-flash row in provider_model_rates stays: it is a real price.
-- token_usage_rollup goes back to migration 385's version.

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

DROP TABLE IF EXISTS public.provider_model_rate_changes;
