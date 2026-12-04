-- Undo 368_business_lines.sql. Loses: every business line, each lead's picked business and ask
-- count, and the Business label on knowledge, teach items, offers, catalogue and campaigns
-- (all of those fall back to Shared). Picker chat rows are relabelled 'expert_handoff'.
-- The three knowledge RPCs go back to their 091 signatures; the backend must be on a commit
-- before the business-lines work, or its RPC calls with p_line_id will fail.
SET LOCAL lock_timeout = '5s';

update public.messages set reply_source = 'expert_handoff' where reply_source = 'business_picker';
alter table public.messages drop constraint if exists messages_reply_source_check;
alter table public.messages add constraint messages_reply_source_check
  check (reply_source in (
    'knowledge','ai','automation','reengagement','expert_handoff',
    'silence_nudge','quick_reply_block'
  ));

drop function if exists public.insert_knowledge_chunk(uuid, uuid, int, text, text, uuid, uuid);
create or replace function public.insert_knowledge_chunk(
    p_tenant_id uuid, p_document_id uuid, p_chunk_index int, p_content text, p_embedding text,
    p_campaign_tag_id uuid default null
) returns void language plpgsql set search_path = public, pg_temp as $$
begin
    insert into knowledge_chunks (tenant_id, document_id, chunk_index, content, embedding, campaign_tag_id)
    values (p_tenant_id, p_document_id, p_chunk_index, p_content, p_embedding::vector(512), p_campaign_tag_id);
end;
$$;

drop function if exists public.match_knowledge_chunks(text, uuid, int, uuid, uuid, boolean);
create or replace function public.match_knowledge_chunks(
    query_embedding text, p_tenant_id uuid, match_count int default 5, p_campaign_tag_id uuid default null
) returns table (document_id uuid, content text, similarity float)
language sql stable set search_path = public, pg_temp as $$
    select kc.document_id, kc.content, 1 - (kc.embedding <=> query_embedding::vector(512)) as similarity
    from knowledge_chunks kc
    where kc.tenant_id = p_tenant_id and kc.embedding is not null
      and (p_campaign_tag_id is null or kc.campaign_tag_id = p_campaign_tag_id or kc.campaign_tag_id is null)
    order by kc.embedding <=> query_embedding::vector(512)
    limit match_count;
$$;

drop function if exists public.keyword_match_chunks(text, uuid, int, uuid, uuid, boolean);
create or replace function public.keyword_match_chunks(
    p_query text, p_tenant_id uuid, match_count int default 5, p_campaign_tag_id uuid default null
) returns table (document_id uuid, content text, rank float)
language sql stable set search_path = public, pg_temp as $$
    select kc.document_id, kc.content,
        greatest(ts_rank(kc.content_tsv, websearch_to_tsquery('simple', p_query)),
                 word_similarity(p_query, kc.content))::float as rank
    from knowledge_chunks kc
    where kc.tenant_id = p_tenant_id
      and (kc.content_tsv @@ websearch_to_tsquery('simple', p_query) or p_query <% kc.content)
      and (p_campaign_tag_id is null or kc.campaign_tag_id = p_campaign_tag_id or kc.campaign_tag_id is null)
    order by rank desc
    limit match_count;
$$;

alter table public.broadcast_tags      drop column if exists business_line_id;
alter table public.catalog_items       drop column if exists business_line_id;
alter table public.ai_offers           drop column if exists business_line_id;
alter table public.ai_teach_items      drop column if exists business_line_id;
alter table public.knowledge_chunks    drop column if exists business_line_id;
alter table public.knowledge_documents drop column if exists business_line_id;
alter table public.leads drop column if exists business_line_asks, drop column if exists business_line_id;
drop table if exists public.business_lines;
