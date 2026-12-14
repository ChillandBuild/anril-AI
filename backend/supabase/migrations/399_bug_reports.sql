-- 399: The Developer console's bug list: what admins report and what Anril notices itself.
-- Only adds a table and one function. No existing table, row or client setting changes.
-- Undo: undo/399_bug_reports_undo.sql
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.bug_reports (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source       text NOT NULL CHECK (source IN (
                 'admin_report',     -- "Report a problem" in the Admin console
                 'wrong_ai_reply',   -- "Report wrong reply" in What Anril saw
                 'health_check',     -- a scheduled job failed
                 'ci_failure',       -- the tests failed on main
                 'render_log')),     -- an error in the server log
  title        text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  detail       jsonb NOT NULL DEFAULT '{}'::jsonb,   -- ids and facts only: no customer messages, phone numbers or keys
  tenant_id    uuid REFERENCES public.tenants(id) ON DELETE SET NULL,   -- empty = not about one client
  status       text NOT NULL DEFAULT 'new'
                 CHECK (status IN ('new', 'diagnosing', 'pr_open', 'needs_human', 'merged', 'dismissed')),
  severity     text NOT NULL DEFAULT 'warning' CHECK (severity IN ('critical', 'warning', 'info')),
  pr_url       text CHECK (pr_url ~ '^https://github\.com/'),           -- shown as a link, so GitHub only
  fingerprint  text CHECK (length(fingerprint) BETWEEN 1 AND 200),      -- same error = same text; empty = typed by a person
  occurrences  integer NOT NULL DEFAULT 1 CHECK (occurrences > 0),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now()
);

-- The same error stays one row and its count goes up.
--   dismissed: stays dismissed, only the count moves, so noise does not come back
--   merged:    the fix did not hold, so it starts a new row
CREATE UNIQUE INDEX IF NOT EXISTS bug_reports_one_open_idx
  ON public.bug_reports (fingerprint) WHERE status <> 'merged';
CREATE INDEX IF NOT EXISTS bug_reports_list_idx ON public.bug_reports (status, last_seen_at DESC);
CREATE INDEX IF NOT EXISTS bug_reports_tenant_idx ON public.bug_reports (tenant_id) WHERE tenant_id IS NOT NULL;

CREATE OR REPLACE TRIGGER bug_reports_updated_at
  BEFORE UPDATE ON public.bug_reports
  FOR EACH ROW EXECUTE FUNCTION public.update_updated_at();   -- already in the database

ALTER TABLE public.bug_reports ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.bug_reports FROM PUBLIC, anon, authenticated;
GRANT ALL ON TABLE public.bug_reports TO service_role;

-- Add a bug, or count it again. One step in the database, so two errors at the same moment are both counted.
CREATE OR REPLACE FUNCTION public.record_bug_report(
  p_source text,
  p_title text,
  p_fingerprint text DEFAULT NULL,
  p_detail jsonb DEFAULT '{}'::jsonb,
  p_tenant_id uuid DEFAULT NULL,
  p_severity text DEFAULT 'warning'
) RETURNS uuid
LANGUAGE sql
SET search_path = public, pg_temp
AS $$
  INSERT INTO public.bug_reports (source, title, fingerprint, detail, tenant_id, severity)
  VALUES (p_source, left(p_title, 200), p_fingerprint, COALESCE(p_detail, '{}'::jsonb), p_tenant_id, p_severity)
  ON CONFLICT (fingerprint) WHERE status <> 'merged'
  DO UPDATE SET occurrences = bug_reports.occurrences + 1, last_seen_at = now()
  RETURNING id;
$$;
REVOKE ALL ON FUNCTION public.record_bug_report(text, text, text, jsonb, uuid, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.record_bug_report(text, text, text, jsonb, uuid, text) TO service_role;
