-- AstroTamil 8 Dec item 8: each assistant reply keeps the 2 follow-up chips it showed (FU1, FU2) and its reply_format
-- tag, so the Home AI card can take the last real answer's chips ("counted"), never a greeting's.
-- POST /companion-api/followups reads them. Rows without a reply_format leave both null.
alter table public.companion_messages
  add column if not exists chips text[],
  add column if not exists reply_tag text;

-- the followups lookup: one person's newest real answer with one character
create index if not exists companion_messages_answer_chips_idx
  on public.companion_messages (tenant_id, companion_id, end_user_id, created_at desc)
  where role = 'assistant' and reply_tag = 'counted';
