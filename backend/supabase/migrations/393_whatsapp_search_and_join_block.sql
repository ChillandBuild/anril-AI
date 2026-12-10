-- 393: WhatsApp username follow-ups (Prem, 2026-12-10).
-- 1. Chats search (inbox_chat_rows, last changed in 341) also finds a person by WhatsApp @username (with or
--    without the @) and by WhatsApp ID. Same arguments and body otherwise.
-- 2. join_wa_lead (392) keeps a block or a "stop" when the phoneless lead had one: the joined lead is hidden,
--    so its block would otherwise stop counting (blocked_guard reads only leads that are not deleted).

SET LOCAL lock_timeout = '5s';

CREATE OR REPLACE FUNCTION public.inbox_chat_rows(
  p_tenant_id uuid,
  p_caller_id uuid,
  p_search text,
  p_ai_master boolean,
  p_segments text[],
  p_results text[],
  p_came_from text[],
  p_handled_by text[],
  p_waiting text[],
  p_since timestamptz,
  p_tag_id uuid
)
RETURNS TABLE(
  lead_id uuid,
  folder text,
  inbox_group smallint,
  channel text,
  pinned_at timestamptz,
  last_reply_at timestamptz,
  last_message_content text,
  waiting_since timestamptz
)
LANGUAGE sql
STABLE
SET search_path TO 'public', 'pg_temp'
AS $function$
  with conversation_leads as (
    select
      m.lead_id,
      max(m.created_at) as last_reply_at,
      (select m2.content from messages m2 where m2.lead_id = m.lead_id and m2.tenant_id = p_tenant_id order by m2.created_at desc limit 1) as last_message_content
    from messages m
    where m.tenant_id = p_tenant_id
      and m.lead_id is not null
      and exists (
        select 1 from messages mx
        where mx.lead_id = m.lead_id
          and mx.tenant_id = p_tenant_id
          and (
            mx.direction = 'inbound'
            or (mx.direction = 'outbound' and mx.content not like '[Template:%]')
          )
      )
    group by m.lead_id
  ),
  pinned_leads as (
    select l.id as lead_id
    from leads l
    where l.tenant_id = p_tenant_id
      and l.pinned_at is not null
      and l.opted_out is not true
      and l.deleted_at is null
  ),
  -- FULL OUTER JOIN, never UNION: one row per lead (see subsystem-notes, Conversations UI).
  combined as (
    select coalesce(cl.lead_id, pl.lead_id) as lead_id, cl.last_reply_at, cl.last_message_content
    from pinned_leads pl
    full outer join conversation_leads cl on cl.lead_id = pl.lead_id
  ),
  flagged as (
    select
      c.lead_id,
      c.last_reply_at,
      c.last_message_content,
      l.pinned_at,
      l.segment,
      l.assigned_to,
      case
        when l.blocked_at is not null then 'blocked'
        when l.archived_at is not null then 'archived'
        else 'chats'
      end as folder,
      case when l.source in ('instagram', 'telegram', 'facebook') then l.source else 'whatsapp' end as channel,
      (coalesce(l.needs_human_attention, false) or coalesce(l.needs_human_intervention, false)) as needs_you,
      (p_ai_master and coalesce(l.ai_enabled, true)) as ai_on,
      case
        when l.converted_at is not null
          or exists (select 1 from deals d where d.lead_id = l.id and d.tenant_id = p_tenant_id and d.stage = 'won')
          then 'paid'
        when l.lost_at is not null then 'lost'
        when l.booked_at is not null then 'booked'
        else 'none'
      end as result,
      case
        when l.ad_campaign_id is not null or l.external_ad_id is not null then 'meta_ads'
        when l.source in ('website', 'indiamart', 'justdial', 'upload', 'manual') then l.source
        else 'direct'
      end as came_from,
      l.last_inbound_at,
      l.team_seen_at
    from combined c
    join leads l on l.id = c.lead_id and l.tenant_id = p_tenant_id
    where l.deleted_at is null
      and (p_caller_id is null or l.assigned_to = p_caller_id or l.needs_human_attention is true)
      and (
        p_search is null or p_search = ''
        or l.name ilike '%' || p_search || '%'
        or l.phone ilike '%' || p_search || '%'
        or l.tg_username ilike '%' || p_search || '%'
        or l.wa_username ilike '%' || ltrim(p_search, '@') || '%'
        or l.wa_user_id ilike '%' || p_search || '%'
      )
      and (p_since is null or c.last_reply_at >= p_since)
      and (p_tag_id is null or exists (
        select 1 from lead_tag_interest t where t.lead_id = l.id and t.tenant_id = p_tenant_id and t.tag_id = p_tag_id
      ))
  )
  select
    f.lead_id,
    f.folder,
    (case when f.needs_you then 0 when f.ai_on then 1 else 2 end)::smallint as inbox_group,
    f.channel,
    f.pinned_at,
    f.last_reply_at,
    f.last_message_content,
    -- The customer is waiting when their message is the latest one.
    case when f.last_inbound_at is not null and f.last_inbound_at >= coalesce(f.last_reply_at, f.last_inbound_at)
      then f.last_inbound_at end as waiting_since
  from flagged f
  where (p_segments is null or cardinality(p_segments) = 0 or f.segment = any(p_segments))
    and (p_results is null or cardinality(p_results) = 0 or f.result = any(p_results))
    and (p_came_from is null or cardinality(p_came_from) = 0 or f.came_from = any(p_came_from))
    and (
      p_handled_by is null or cardinality(p_handled_by) = 0
      or ('ai' = any(p_handled_by) and f.ai_on and not f.needs_you)
      or ('nobody' = any(p_handled_by) and f.assigned_to is null)
      or (f.assigned_to::text = any(p_handled_by))
    )
    and (
      p_waiting is null or cardinality(p_waiting) = 0
      or ('unread' = any(p_waiting) and f.last_inbound_at > coalesce(f.team_seen_at, '-infinity'::timestamptz))
      or ('over_1h' = any(p_waiting) and f.last_inbound_at >= coalesce(f.last_reply_at, f.last_inbound_at)
          and f.last_inbound_at < now() - interval '1 hour')
      or ('payment_pending' = any(p_waiting) and exists (
            select 1 from deals d where d.lead_id = f.lead_id and d.tenant_id = p_tenant_id and d.stage = 'awaiting_payment'))
      or ('order_not_sent' = any(p_waiting) and exists (
            select 1 from deals d where d.lead_id = f.lead_id and d.tenant_id = p_tenant_id and d.stage = 'won'
              and coalesce(d.delivery_status, '') not in ('shipped', 'delivered')
              and d.handover is distinct from 'taken'))
    );
$function$;

REVOKE ALL ON FUNCTION public.inbox_chat_rows(uuid, uuid, text, boolean, text[], text[], text[], text[], text[], timestamptz, uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.inbox_chat_rows(uuid, uuid, text, boolean, text[], text[], text[], text[], text[], timestamptz, uuid) TO service_role;

CREATE OR REPLACE FUNCTION public.join_wa_lead(p_tenant uuid, p_from uuid, p_into uuid)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
DECLARE
  v_from public.leads%ROWTYPE;
  v_into public.leads%ROWTYPE;
  v_tbl text;
  v_has boolean;
  v_left text[] := '{}';
BEGIN
  IF p_from = p_into THEN
    RAISE EXCEPTION 'join_wa_lead: a lead cannot be joined into itself';
  END IF;
  SELECT * INTO v_from FROM public.leads WHERE id = p_from AND tenant_id = p_tenant FOR UPDATE;
  SELECT * INTO v_into FROM public.leads WHERE id = p_into AND tenant_id = p_tenant FOR UPDATE;
  IF v_from.id IS NULL OR v_into.id IS NULL THEN
    RAISE EXCEPTION 'join_wa_lead: both leads must belong to the tenant';
  END IF;
  IF v_from.phone IS NOT NULL OR v_from.joined_into_lead_id IS NOT NULL THEN
    RAISE EXCEPTION 'join_wa_lead: only a lead with no phone, not joined already, can be joined';
  END IF;

  -- The chat side moves.
  UPDATE public.messages                SET lead_id = p_into WHERE lead_id = p_from;
  UPDATE public.conversations           SET lead_id = p_into WHERE lead_id = p_from;
  UPDATE public.lead_notes              SET lead_id = p_into WHERE lead_id = p_from;
  UPDATE public.chat_handovers          SET lead_id = p_into WHERE lead_id = p_from;
  UPDATE public.pending_whatsapp_alerts SET lead_id = p_into WHERE lead_id = p_from;
  UPDATE public.lead_stage_events       SET lead_id = p_into WHERE lead_id = p_from;
  INSERT INTO public.lead_tags (lead_id, tag, tenant_id, created_by, created_at)
    SELECT p_into, t.tag, t.tenant_id, t.created_by, t.created_at FROM public.lead_tags t WHERE t.lead_id = p_from
    ON CONFLICT DO NOTHING;
  DELETE FROM public.lead_tags WHERE lead_id = p_from;
  IF NOT EXISTS (SELECT 1 FROM public.lead_conversation_state WHERE lead_id = p_into) THEN
    UPDATE public.lead_conversation_state SET lead_id = p_into WHERE lead_id = p_from;
  END IF;

  -- The WhatsApp ID moves (cleared on p_from first: it is unique per tenant).
  -- Marked joined and hidden in the same statement that clears its ID: a joined lead counts as identified.
  UPDATE public.leads SET wa_user_id = NULL, joined_into_lead_id = p_into, deleted_at = now() WHERE id = p_from;
  UPDATE public.leads SET
      wa_user_id  = v_from.wa_user_id,
      wa_username = COALESCE(v_from.wa_username, v_into.wa_username),
      name        = COALESCE(NULLIF(v_into.name, ''), v_from.name),
      last_inbound_at = GREATEST(v_into.last_inbound_at, v_from.last_inbound_at),
      last_inbound_phone_number_id = CASE
        WHEN v_from.last_inbound_at IS NOT NULL
         AND (v_into.last_inbound_at IS NULL OR v_from.last_inbound_at > v_into.last_inbound_at)
        THEN COALESCE(v_from.last_inbound_phone_number_id, v_into.last_inbound_phone_number_id)
        ELSE v_into.last_inbound_phone_number_id END,
      -- The same person: a block or a "stop" on either lead holds on the joined one.
      blocked_at      = COALESCE(v_into.blocked_at, v_from.blocked_at),
      blocked_by_name = CASE WHEN v_into.blocked_at IS NULL THEN v_from.blocked_by_name ELSE v_into.blocked_by_name END,
      blocked_reason  = CASE WHEN v_into.blocked_at IS NULL THEN v_from.blocked_reason ELSE v_into.blocked_reason END,
      opted_out       = (COALESCE(v_into.opted_out, false) OR COALESCE(v_from.opted_out, false)),
      deleted_at  = NULL
    WHERE id = p_into;

  -- Everything else stays. Which of the tables the team cares about (orders, bookings, calls, forms...) still
  -- hold rows for p_from, for the team's note. A fixed list, not every table that references leads: this runs
  -- inside an inbound webhook, and several referencing tables have no lead_id index.
  FOREACH v_tbl IN ARRAY ARRAY['deals', 'bookings', 'call_logs', 'voice_campaign_calls', 'intake_sessions',
                               'shop_carts', 'customer_addresses', 'customer_feedback', 'sms_messages',
                               'whatsapp_form_responses', 'whatsapp_form_bookings', 'follow_up_jobs']
  LOOP
    EXECUTE format('SELECT EXISTS (SELECT 1 FROM public.%I WHERE lead_id = $1)', v_tbl) INTO v_has USING p_from;
    IF v_has THEN
      v_left := array_append(v_left, v_tbl);
    END IF;
  END LOOP;

  RETURN jsonb_build_object('left_behind', to_jsonb(v_left));
END;
$$;

REVOKE EXECUTE ON FUNCTION public.join_wa_lead(uuid, uuid, uuid) FROM PUBLIC, anon, authenticated;
