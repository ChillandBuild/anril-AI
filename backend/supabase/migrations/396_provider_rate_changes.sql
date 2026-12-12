-- 396: A price change with a start date (Gemini 3.8 Flash doubles on 1 Jan 2027).
--
-- provider_model_rates holds one rate per model and every report prices old usage with it, so editing it
-- on 1 January would also double November's and December's cost. Now:
--   * provider_model_rates       = the price from the beginning (unchanged; the running backend still works)
--   * provider_model_rate_changes = the price from a date on, one row per change
--   * token_usage_rollup() "groups" gains rate_from: the start date of the change in force on the usage day
--     (null = the first price). Usage before and after a change comes back as two groups, each priced at its own rate.
-- Only adds things: a backend from before this migration ignores the table and the extra key.

CREATE TABLE IF NOT EXISTS public.provider_model_rate_changes (
  provider text NOT NULL,
  model text NOT NULL,
  effective_from date NOT NULL,                 -- the first IST usage_date priced at this rate
  input_rate_per_1k_inr numeric NOT NULL CHECK (input_rate_per_1k_inr >= 0),
  output_rate_per_1k_inr numeric NOT NULL CHECK (output_rate_per_1k_inr >= 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (provider, model, effective_from)
);

-- Anril's own prices: the backend (service role) is the only reader and writer.
ALTER TABLE public.provider_model_rate_changes ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.provider_model_rate_changes FROM PUBLIC, anon, authenticated;

-- Same function as migration 385 plus rate_from in "groups". Same signature, so its grants stay.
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
    ),
    priced AS (   -- the change in force per (model, day), looked up once, not once per usage row
      SELECT d.provider, d.model, d.usage_date,
             (SELECT max(c.effective_from) FROM provider_model_rate_changes c
              WHERE c.provider = d.provider AND c.model = d.model
                AND c.effective_from <= d.usage_date) AS rate_from
      FROM (SELECT DISTINCT provider, model, usage_date FROM u) d
    )
    SELECT jsonb_build_object(
      'groups', COALESCE((
        SELECT jsonb_agg(g) FROM (
          SELECT u.tenant_id, u.purpose, u.provider, u.model, p.rate_from,
                 sum(u.calls)::bigint AS calls,
                 sum(u.input_tokens)::bigint AS input_tokens,
                 sum(u.output_tokens)::bigint AS output_tokens
          FROM u JOIN priced p USING (provider, model, usage_date)
          GROUP BY u.tenant_id, u.purpose, u.provider, u.model, p.rate_from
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

-- Gemini 3.8 Flash, aistudio.google.com/docs/pricing on 12 Dec 2026, at Rs 96.7 per dollar (the rate behind the
-- rows already here): $0.75 in / $3.75 out per 1M tokens to 31 Dec 2026, then $1.50 / $7.50.
INSERT INTO public.provider_model_rates (provider, model, input_rate_per_1k_inr, output_rate_per_1k_inr)
VALUES ('gemini', 'gemini-3.8-flash', 0.0725, 0.3626)
ON CONFLICT (provider, model) DO NOTHING;

INSERT INTO public.provider_model_rate_changes
  (provider, model, effective_from, input_rate_per_1k_inr, output_rate_per_1k_inr)
VALUES ('gemini', 'gemini-3.8-flash', '2027-01-01', 0.1451, 0.7253)
ON CONFLICT (provider, model, effective_from) DO NOTHING;
