-- 377: Anril Agents can add a public web page to a knowledge collection ("Add from the web").
-- The page's text is saved as a .txt book with source 'web'; source_url keeps the address so the
-- same page is not added to one collection twice (the unique index settles two adds racing).
-- source_url is stored tidied (host lower-case, no #fragment, no trailing slash). Additive: old
-- rows keep source_url NULL.
ALTER TABLE public.companion_kb_documents
  DROP CONSTRAINT IF EXISTS companion_kb_documents_source_check;
ALTER TABLE public.companion_kb_documents
  ADD CONSTRAINT companion_kb_documents_source_check
  CHECK (source IN ('upload', 'sales_copy', 'owner_answers', 'web'));

ALTER TABLE public.companion_kb_documents
  ADD COLUMN IF NOT EXISTS source_url text CHECK (source_url IS NULL OR length(source_url) <= 2000);

CREATE UNIQUE INDEX IF NOT EXISTS companion_kb_documents_web_url_idx
  ON public.companion_kb_documents (tenant_id, collection_id, source_url)
  WHERE source = 'web';
