-- 394: every template message says which template it was (Prem, 2026-12-11).
-- messages gains Anril's template id (primary way to find every send of a template), Meta's id and the
-- name; template_text (350) now holds the exact words for every send path (services/template_log.py).
-- No foreign key: deleting a template must never delete or block its old messages.
-- Backfill: label rows ("[Template: name]", "[Template Broadcast: name]", "[Auto-message: name]") get
-- the ids and name by tenant + name. Their filled-in values were never saved and can't be recovered.

SET LOCAL lock_timeout = '5s';

ALTER TABLE public.messages
  ADD COLUMN IF NOT EXISTS template_id uuid,
  ADD COLUMN IF NOT EXISTS meta_template_id text,
  ADD COLUMN IF NOT EXISTS template_name text;

CREATE INDEX IF NOT EXISTS messages_template_id_idx
  ON public.messages (tenant_id, template_id) WHERE template_id IS NOT NULL;

UPDATE public.messages m
SET template_name = substring(m.content from '^\[(?:Template(?: Broadcast)?|Auto-message): (.+)\]$')
WHERE m.template_name IS NULL
  AND m.content ~ '^\[(?:Template(?: Broadcast)?|Auto-message): .+\]$';

UPDATE public.messages m
SET template_id = t.id, meta_template_id = t.meta_template_id
FROM (
  SELECT DISTINCT ON (tenant_id, name) tenant_id, name, id, meta_template_id
  FROM public.message_templates
  ORDER BY tenant_id, name, (status = 'APPROVED') DESC, submitted_at DESC NULLS LAST
) t
WHERE m.template_id IS NULL AND m.template_name IS NOT NULL
  AND t.tenant_id = m.tenant_id AND t.name = m.template_name;
