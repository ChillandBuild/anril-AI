-- 367_knowledge_sort_gate.sql
-- The sort gate: a knowledge file whose sort fails the same way twice in a row stops calling the AI,
-- and the operator bell is told (services/knowledge_sort_gate.py).
-- Why: on 3 Dec 2026 kelirsm pressed "Sort again" 24 times on Kelir_Knowledge_Base_v1.9_03-12-26.docx,
-- a file that could never sort (the labelling answer was cut off at its token cap). That spent
-- Rs 35.46 of their AI money and nobody at Anril knew until the next morning.
--
-- knowledge_sort_failures remembers a file by client + the SHA-256 of its extracted text, NOT by its
-- knowledge_documents row: the kelirsm client deleted the file and uploaded it again, which makes a new
-- row. One row per file text; a successful sort deletes it.
--   fail_kind     'answer_cut_off' | 'answer_unreadable' | 'internal:<ExceptionClass>'
--   code_version  first 12 chars of RENDER_GIT_COMMIT when it failed; a new deploy reopens the gate
--   fail_count    same kind + same version in a row; the gate closes at 2 and reopens 1 hour after
--                 last_failed_at
-- Example: kelirsm, hash of that file's 32,286 chars, 'answer_cut_off', 'd92144a30000', 2.
--
-- knowledge_documents.source_hash: the same SHA-256, written by sort_document, so the documents list
-- can tell which failed rows are blocked without reading every file's text.
--
-- Safe to apply before or after the backend that uses it: until it exists every gate read fails, is
-- logged, and sorting runs as it did before.
-- Service key only (RLS on, no policies).
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.knowledge_sort_failures (
  tenant_id      uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  source_hash    text NOT NULL,
  fail_kind      text NOT NULL,
  code_version   text NOT NULL,
  fail_count     integer NOT NULL DEFAULT 1 CHECK (fail_count >= 1),
  document_name  text NOT NULL,
  last_failed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, source_hash)
);

ALTER TABLE public.knowledge_sort_failures ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE public.knowledge_sort_failures IS
  'Knowledge files whose sort keeps failing the same way, by client and SHA-256 of the file text. At 2 in a row the sort gate stops calling the AI for that text. Service key only.';

ALTER TABLE public.knowledge_documents ADD COLUMN IF NOT EXISTS source_hash text;

COMMENT ON COLUMN public.knowledge_documents.source_hash IS
  'SHA-256 of source_text as last sorted; matches knowledge_sort_failures.source_hash.';

-- One more operator-bell kind (same 17 as 263 + 1). The bell reads `incidents`; its type check lists
-- every allowed kind.
ALTER TABLE incidents DROP CONSTRAINT IF EXISTS incidents_type_check;
ALTER TABLE incidents ADD CONSTRAINT incidents_type_check CHECK (type IN (
  'quality_yellow', 'quality_red', 'failover', 'migration_sent', 'appeal_filed', 'standby_promoted',
  'warm_up_complete', 'token_invalid', 'webhook_unhealthy', 'number_recovered',
  'sms_pe_tm_proof', 'sms_credit_request',
  'companion_memory_parked', 'companion_memory_parked_dead', 'companion_memory_cleanup_gave_up',
  'companion_memory_delete_incomplete', 'companion_memory_fact_ceiling',
  'knowledge_sort_blocked'
));
