-- Review only. Depends on DRAFT_mem0_native_runtime.sql. No automatic grants.
-- Use an isolated database per environment and a dedicated non-owner login per tenant.
CREATE TABLE public.anril_memory_lab_events (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  payload JSONB NOT NULL,
  CHECK (jsonb_typeof(payload) = 'object' AND
    payload ?& ARRAY['tenantId','contractVersion','engine','stage','at','outcome','chatSource','traceId'] AND
    (payload - ARRAY['tenantId','contractVersion','engine','stage','at','outcome','chatSource',
                     'traceId','messageId','conversationId','agentId','latencyMs','memoryId',
                     'configurationVersion','modelId','billingOperationId','tokens','error']) = '{}'::jsonb AND
    payload->>'tenantId' IS NOT DISTINCT FROM tenant_id AND
    payload->>'contractVersion' IS NOT DISTINCT FROM 'memory-lab-1' AND
    payload->>'engine' IN ('ninai','mem0_oss') AND
    payload->>'chatSource' IN ('playground','connected_api') AND
    payload->>'outcome' IN ('passed','failed','skipped','warning') AND
    NOT jsonb_path_exists(payload, '$.* ? (@ == null)') AND
    (NOT payload ? 'error' OR (jsonb_typeof(payload->'error')='object' AND
       payload->'error' ?& ARRAY['code','message'] AND
       ((payload->'error') - ARRAY['code','message'])='{}'::jsonb AND
       payload#>>'{error,code}' = payload#>>'{error,message}' AND
       payload#>>'{error,code}' ~ '^[a-z_]{1,64}$')) AND
    (NOT payload ? 'tokens' OR (jsonb_typeof(payload->'tokens')='object' AND
       payload->'tokens' ?& ARRAY['input','output','cached'] AND
       ((payload->'tokens') - ARRAY['input','output','cached'])='{}'::jsonb)) AND
    ((payload->>'engine'='ninai' AND payload ? 'configurationVersion' AND
      payload->>'configurationVersion' IN ('card_v2','unified') AND
      payload->>'stage' IN ('incoming_message','eligibility','context_assembly','writer','proposals',
       'evidence_validation','certainty_validation','correction_handling','conflict_reconciliation',
       'storage','embedding','retrieval','reply_context','reply_generation','reply_validation','final_reply'))
    OR (payload->>'engine'='mem0_oss' AND NOT payload ? 'configurationVersion' AND
      payload->>'stage' IN ('incoming_message','native_extraction','exact_text_dedup','storage',
      'advisory_classification','native_search','reply_context','reply_generation','reply_validation','final_reply')))
  )
);
CREATE INDEX anril_lab_page ON public.anril_memory_lab_events (tenant_id, id);
CREATE INDEX anril_lab_expiry ON public.anril_memory_lab_events (created_at);
ALTER TABLE public.anril_memory_lab_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY anril_lab_binding ON public.anril_memory_lab_events
  USING (tenant_id = current_setting('app.tenant_id',true)
    AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name=current_user));
REVOKE ALL ON public.anril_memory_lab_events FROM PUBLIC;
DO $$
DECLARE r TEXT;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname=r) THEN
      EXECUTE format('REVOKE ALL ON public.anril_memory_lab_events FROM %I',r);
    END IF;
  END LOOP;
END $$;

CREATE INDEX anril_lab_source ON public.anril_memory_lab_events
 (tenant_id, (payload->>'messageId'), (payload->>'agentId')) WHERE payload->>'stage'='final_reply';
CREATE INDEX anril_lab_trace ON public.anril_memory_lab_events (tenant_id, (payload->>'traceId'));

-- Minimal deletion permissions for each existing bound login, granted by operator after review.
-- GRANT DELETE ON public.anril_memory_lab_events TO tenant_login;
-- GRANT SELECT, INSERT (tenant_id,kind,identifier) ON public.anril_lab_erased TO tenant_login;
CREATE TABLE public.anril_lab_erased (
  tenant_id text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('conversationId','traceId','agentId','tenant')),
  identifier text NOT NULL CHECK (identifier ~ '^[a-f0-9]{32}$'),
  erased_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX anril_lab_erased_lookup ON public.anril_lab_erased (tenant_id,kind,identifier);
ALTER TABLE public.anril_lab_erased ENABLE ROW LEVEL SECURITY;
CREATE POLICY anril_erasure_binding ON public.anril_lab_erased
 USING (tenant_id = current_setting('app.tenant_id',true)
    AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name=current_user));
REVOKE ALL ON public.anril_lab_erased FROM PUBLIC;
DO $$
DECLARE r TEXT;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname=r) THEN
      EXECUTE format('REVOKE ALL ON public.anril_lab_erased FROM %I',r);
    END IF;
  END LOOP;
END $$;
