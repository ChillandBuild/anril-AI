-- 372 Knowledge in three drawers (spec docs/superpowers/specs/2026-12-06-knowledge-three-drawers-design.md).
-- Additive only. Situations = ai_teach_items kind 'answer'; each WHEN line gets an embedding so a
-- big rulebook can be matched per message. Knowledge files get the no-AI instruction flag, a
-- truncation flag and a one-line notice. Version history learns a third kind: 'situation'.
SET LOCAL lock_timeout = '5s';

-- A. Situations: one embedding per WHEN line (Jina v3, 512 dim, like knowledge_chunks).
alter table public.ai_teach_items add column if not exists when_embedding vector(512);

-- Writes go through an RPC so the vector is cast in SQL (same pattern as insert_knowledge_chunk).
create or replace function public.set_situation_embedding(
    p_tenant_id uuid, p_item_id uuid, p_embedding text
) returns void language sql set search_path = public, pg_temp as $$
    update ai_teach_items set when_embedding = p_embedding::vector(512)
    where id = p_item_id and tenant_id = p_tenant_id and kind = 'answer';
$$;

-- match_situations: same business filter as match_knowledge_chunks (369).
-- p_line_id set → that line + Shared. p_shared_only → Shared only. Neither → all.
create or replace function public.match_situations(
    query_embedding text,
    p_tenant_id     uuid,
    match_count     int default 3,
    min_similarity  float default 0,
    p_line_id       uuid default null,
    p_shared_only   boolean default false
) returns table (id uuid, prompt text, reply text, similarity float)
language sql stable set search_path = public, pg_temp as $$
    select t.id, t.prompt, t.reply, 1 - (t.when_embedding <=> query_embedding::vector(512)) as similarity
    from ai_teach_items t
    where t.tenant_id = p_tenant_id
      and t.kind = 'answer'
      and t.when_embedding is not null
      and (not p_shared_only or t.business_line_id is null)
      and (p_line_id is null or t.business_line_id is null or t.business_line_id = p_line_id)
      and 1 - (t.when_embedding <=> query_embedding::vector(512)) >= min_similarity
    order by t.when_embedding <=> query_embedding::vector(512)
    limit match_count;
$$;

revoke all on function public.set_situation_embedding(uuid, uuid, text) from public, anon, authenticated;
revoke all on function public.match_situations(text, uuid, int, float, uuid, boolean) from public, anon, authenticated;
grant execute on function public.set_situation_embedding(uuid, uuid, text) to service_role;
grant execute on function public.match_situations(text, uuid, int, float, uuid, boolean) to service_role;

-- B. Knowledge files: no-AI instruction check, truncation, one-line notice.
alter table public.knowledge_documents add column if not exists looks_like_instructions boolean not null default false;
alter table public.knowledge_documents add column if not exists instruction_lines int;
alter table public.knowledge_documents add column if not exists text_truncated boolean not null default false;
alter table public.knowledge_documents add column if not exists notice text;

-- C. Version history for Situations. No FK on teach_item_id: history must outlive a delete.
alter table public.knowledge_versions add column if not exists teach_item_id uuid;
alter table public.knowledge_versions drop constraint if exists knowledge_versions_kind_check;
alter table public.knowledge_versions add constraint knowledge_versions_kind_check
  check (kind in ('description', 'facts', 'situation'));
alter table public.knowledge_versions drop constraint if exists knowledge_versions_reason_check;
alter table public.knowledge_versions add constraint knowledge_versions_reason_check
  check (reason in ('baseline', 'edit', 'upload', 'delete_document', 'resort', 'restore', 'delete'));
alter table public.knowledge_versions drop constraint if exists knowledge_versions_kind_document_check;
alter table public.knowledge_versions add constraint knowledge_versions_kind_document_check check (
    (kind = 'description' and document_id is null)
    or (kind = 'facts' and document_id is not null)
    or (kind = 'situation' and document_id is null and teach_item_id is not null)
);
create index if not exists idx_knowledge_versions_situation
  on public.knowledge_versions (tenant_id, teach_item_id, created_at desc) where kind = 'situation';
