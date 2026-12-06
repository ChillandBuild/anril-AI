-- Undo 372_three_drawers.sql. Loses: situation embeddings (re-made on the next save), the
-- instruction/truncation flags and notices on knowledge files, and all Situation version history.
-- The backend must be on a commit before the three-drawers work.
SET LOCAL lock_timeout = '5s';

drop index if exists public.idx_knowledge_versions_situation;
delete from public.knowledge_versions where kind = 'situation' or reason = 'delete';
alter table public.knowledge_versions drop constraint if exists knowledge_versions_kind_document_check;
alter table public.knowledge_versions add constraint knowledge_versions_kind_document_check check (
    (kind = 'description' and document_id is null) or (kind = 'facts' and document_id is not null));
alter table public.knowledge_versions drop constraint if exists knowledge_versions_reason_check;
alter table public.knowledge_versions add constraint knowledge_versions_reason_check
  check (reason in ('baseline', 'edit', 'upload', 'delete_document', 'resort', 'restore'));
alter table public.knowledge_versions drop constraint if exists knowledge_versions_kind_check;
alter table public.knowledge_versions add constraint knowledge_versions_kind_check
  check (kind in ('description', 'facts'));
alter table public.knowledge_versions drop column if exists teach_item_id;

alter table public.knowledge_documents drop column if exists notice;
alter table public.knowledge_documents drop column if exists text_truncated;
alter table public.knowledge_documents drop column if exists instruction_lines;
alter table public.knowledge_documents drop column if exists looks_like_instructions;

drop function if exists public.match_situations(text, uuid, int, float, uuid, boolean);
drop function if exists public.set_situation_embedding(uuid, uuid, text);
alter table public.ai_teach_items drop column if exists when_embedding;
