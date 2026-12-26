-- Review only. Depends on DRAFT_memory_lab_events.sql. No automatic grants.
-- One reviewed verdict per answer. It lives and dies with its event: the 7-day clean-up and erasure remove both.
BEGIN;
ALTER TABLE public.anril_memory_lab_events ADD CONSTRAINT anril_lab_event_owner UNIQUE (tenant_id, id);
CREATE TABLE public.anril_memory_lab_verdicts (
  tenant_id TEXT NOT NULL,
  event_id BIGINT NOT NULL,
  verdict TEXT NOT NULL CHECK (verdict IN ('correct','incorrect','inconclusive')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, event_id),
  FOREIGN KEY (tenant_id, event_id) REFERENCES public.anril_memory_lab_events (tenant_id, id) ON DELETE CASCADE
);
ALTER TABLE public.anril_memory_lab_verdicts ENABLE ROW LEVEL SECURITY;
CREATE POLICY anril_lab_verdict_binding ON public.anril_memory_lab_verdicts
  USING (tenant_id = current_setting('app.tenant_id',true)
    AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name=current_user));
REVOKE ALL ON public.anril_memory_lab_verdicts FROM PUBLIC;
DO $$
DECLARE r TEXT;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname=r) THEN
      EXECUTE format('REVOKE ALL ON public.anril_memory_lab_verdicts FROM %I',r);
    END IF;
  END LOOP;
END $$;
COMMIT;

-- Two logins per tenant, granted by the operator after review. The app can read verdicts and never write one.
-- GRANT SELECT ON public.anril_memory_lab_verdicts TO tenant_login;
-- GRANT SELECT ON public.anril_memory_lab_events, public.mem0_native_role_tenants TO tenant_reviewer_login;
-- GRANT INSERT (tenant_id,event_id,verdict) ON public.anril_memory_lab_verdicts TO tenant_reviewer_login;
