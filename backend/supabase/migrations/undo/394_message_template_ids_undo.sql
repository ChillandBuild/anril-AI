-- Undo 394. Drops the template id columns (the backfilled ids and names go with them).
SET LOCAL lock_timeout = '5s';
DROP INDEX IF EXISTS public.messages_template_id_idx;
ALTER TABLE public.messages
  DROP COLUMN IF EXISTS template_name,
  DROP COLUMN IF EXISTS meta_template_id,
  DROP COLUMN IF EXISTS template_id;
