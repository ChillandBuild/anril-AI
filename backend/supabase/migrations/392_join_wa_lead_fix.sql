-- 392: fixes join_wa_lead from 391. Clearing the WhatsApp ID on the phoneless lead left it with no phone and no
-- ID, which leads_needs_identity refused, so every join failed (found testing 391 on live, 2026-12-10, before
-- any code used it). A lead joined into another (joined_into_lead_id set) now counts as identified: it is a
-- hidden pointer to the lead that holds the person now. The ID is cleared in the same UPDATE that sets it.

SET LOCAL lock_timeout = '5s';

ALTER TABLE public.leads DROP CONSTRAINT IF EXISTS leads_needs_identity;
ALTER TABLE public.leads ADD CONSTRAINT leads_needs_identity CHECK (
  phone IS NOT NULL OR ig_user_id IS NOT NULL OR tg_user_id IS NOT NULL
  OR fb_user_id IS NOT NULL OR wa_user_id IS NOT NULL OR joined_into_lead_id IS NOT NULL
);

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
