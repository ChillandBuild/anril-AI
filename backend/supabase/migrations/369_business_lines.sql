-- 369_business_lines.sql
-- Businesses on one number. A tenant may run 2-10 business lines on one WhatsApp number.
-- A lead, knowledge file/chunk, teach item, offer, catalogue item and campaign may carry a
-- business_line_id; NULL means Shared (all businesses).
--
-- SUPERSET SAFETY: the three knowledge RPCs gain p_line_id and p_shared_only, both defaulting
-- to "no filter", so every existing caller gets exactly the pre-369 rows. The feature is off
-- in code unless business_lines_enabled = 'true' AND >= 2 active lines.
-- Undo: undo/369_business_lines_undo.sql
SET LOCAL lock_timeout = '5s';   -- never queue behind a long transaction holding leads/messages

create table if not exists public.business_lines (
    id         uuid primary key default gen_random_uuid(),
    tenant_id  uuid not null references public.tenants(id) on delete cascade,
    name       text not null check (char_length(name) between 1 and 20),
    blurb      text not null default '' check (char_length(blurb) <= 72),
    about      text not null default '' check (char_length(about) <= 4000),
    position   int  not null default 0,
    active     boolean not null default true,
    created_at timestamptz not null default now(),
    unique (tenant_id, name)
);
create index if not exists business_lines_tenant_active_idx
    on public.business_lines (tenant_id, active, position);
alter table public.business_lines enable row level security;

alter table public.leads
    add column if not exists business_line_id uuid references public.business_lines(id) on delete set null,
    add column if not exists business_line_asks smallint not null default 0;
alter table public.knowledge_documents
    add column if not exists business_line_id uuid references public.business_lines(id) on delete set null;
alter table public.knowledge_chunks
    add column if not exists business_line_id uuid references public.business_lines(id) on delete set null;
alter table public.ai_teach_items
    add column if not exists business_line_id uuid references public.business_lines(id) on delete set null;
alter table public.ai_offers
    add column if not exists business_line_id uuid references public.business_lines(id) on delete set null;
alter table public.catalog_items
    add column if not exists business_line_id uuid references public.business_lines(id) on delete set null;
alter table public.broadcast_tags
    add column if not exists business_line_id uuid references public.business_lines(id) on delete set null;

create index if not exists knowledge_chunks_business_line_idx
    on public.knowledge_chunks (business_line_id) where business_line_id is not null;

-- insert_knowledge_chunk: carry the document's business line onto the chunk.
drop function if exists public.insert_knowledge_chunk(uuid, uuid, int, text, text, uuid);
create or replace function public.insert_knowledge_chunk(
    p_tenant_id       uuid,
    p_document_id     uuid,
    p_chunk_index     int,
    p_content         text,
    p_embedding       text,
    p_campaign_tag_id uuid default null,
    p_line_id         uuid default null
) returns void
language plpgsql
set search_path = public, pg_temp
as $$
begin
    insert into knowledge_chunks (tenant_id, document_id, chunk_index, content, embedding, campaign_tag_id, business_line_id)
    values (p_tenant_id, p_document_id, p_chunk_index, p_content, p_embedding::vector(512), p_campaign_tag_id, p_line_id);
end;
$$;

-- match_knowledge_chunks: campaign- and business-aware cosine match.
-- p_line_id set → that line + Shared. p_shared_only → Shared only. Neither → all (pre-369).
drop function if exists public.match_knowledge_chunks(text, uuid, int, uuid);
create or replace function public.match_knowledge_chunks(
    query_embedding   text,
    p_tenant_id       uuid,
    match_count       int default 5,
    p_campaign_tag_id uuid default null,
    p_line_id         uuid default null,
    p_shared_only     boolean default false
) returns table (
    document_id uuid,
    content     text,
    similarity  float
)
language sql
stable
set search_path = public, pg_temp
as $$
    select
        kc.document_id,
        kc.content,
        1 - (kc.embedding <=> query_embedding::vector(512)) as similarity
    from knowledge_chunks kc
    where kc.tenant_id = p_tenant_id
      and kc.embedding is not null
      and (
        p_campaign_tag_id is null
        or kc.campaign_tag_id = p_campaign_tag_id
        or kc.campaign_tag_id is null
      )
      and (not p_shared_only or kc.business_line_id is null)
      and (p_line_id is null or kc.business_line_id is null or kc.business_line_id = p_line_id)
    order by kc.embedding <=> query_embedding::vector(512)
    limit match_count;
$$;

-- keyword_match_chunks: same business filter as match_knowledge_chunks.
drop function if exists public.keyword_match_chunks(text, uuid, int, uuid);
create or replace function public.keyword_match_chunks(
    p_query           text,
    p_tenant_id       uuid,
    match_count       int default 5,
    p_campaign_tag_id uuid default null,
    p_line_id         uuid default null,
    p_shared_only     boolean default false
) returns table (
    document_id uuid,
    content     text,
    rank        float
)
language sql
stable
set search_path = public, pg_temp
as $$
    select
        kc.document_id,
        kc.content,
        greatest(
            ts_rank(kc.content_tsv, websearch_to_tsquery('simple', p_query)),
            word_similarity(p_query, kc.content)
        )::float as rank
    from knowledge_chunks kc
    where kc.tenant_id = p_tenant_id
      and (
        kc.content_tsv @@ websearch_to_tsquery('simple', p_query)
        or p_query <% kc.content
      )
      and (
        p_campaign_tag_id is null
        or kc.campaign_tag_id = p_campaign_tag_id
        or kc.campaign_tag_id is null
      )
      and (not p_shared_only or kc.business_line_id is null)
      and (p_line_id is null or kc.business_line_id is null or kc.business_line_id = p_line_id)
    order by rank desc
    limit match_count;
$$;

-- The picker's chat row is logged with its own reply_source. NOT VALID and no VALIDATE: new and
-- updated rows are checked at once, and every existing row already passes (the old list is a
-- subset of this one), so a full scan of messages under an exclusive lock buys nothing.
alter table public.messages drop constraint if exists messages_reply_source_check;
alter table public.messages add constraint messages_reply_source_check
  check (reply_source in (
    'knowledge','ai','automation','reengagement','expert_handoff',
    'silence_nudge','quick_reply_block','business_picker'
  )) not valid;
