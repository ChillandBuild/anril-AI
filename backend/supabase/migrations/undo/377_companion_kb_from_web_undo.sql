-- Undo 377. Web books must go first, or the narrower check fails. Their .txt files stay in the
-- companion-kb-documents bucket under <tenant>/<document id>/: remove those folders by hand if needed.
DELETE FROM public.companion_kb_documents WHERE source = 'web';
DROP INDEX IF EXISTS public.companion_kb_documents_web_url_idx;
ALTER TABLE public.companion_kb_documents DROP COLUMN IF EXISTS source_url;
ALTER TABLE public.companion_kb_documents
  DROP CONSTRAINT IF EXISTS companion_kb_documents_source_check;
ALTER TABLE public.companion_kb_documents
  ADD CONSTRAINT companion_kb_documents_source_check
  CHECK (source IN ('upload', 'sales_copy', 'owner_answers'));
