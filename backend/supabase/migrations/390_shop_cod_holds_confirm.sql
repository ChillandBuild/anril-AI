-- 390: WhatsApp shop cash on delivery, made safe for 1,000+ businesses (live test on kelirsm, 2026-12-10).
--
-- 1. shop_cod_holds: units promised to confirmed, unpaid COD orders, summed by the database. The app used to
--    read EVERY open COD order of a business and send all their ids back in one in() list: past 1,000 orders
--    PostgREST's row cap made holds silently too low, and long id lists broke the URL (product, cart and order
--    pages). One call, one small answer, whatever the size.
-- 2. shop_cod_confirm: confirm a COD order only if stock still covers it, in ONE transaction. The catalogue
--    rows of the order's lines are locked (FOR UPDATE, in id order so two confirms can't deadlock) before
--    stock minus holds is read, so two customers can never both be promised the last piece. Used by the
--    customer's Confirm tap, staff "Mark COD confirmed" and packing an unconfirmed COD order.
--    Returns {"status": "confirmed" | "short" | "not_open", "short": [line names]}.
--    "not_open": already confirmed, cancelled, paid, or being cancelled by the 2-hour job (which clears
--    cod_confirm_by as its claim; every COD order now has cod_confirm_by from the moment it is made).
-- 3. deals.cod_confirm_via: 'whatsapp' (Confirm buttons/template went out) or 'call' (nothing could go out:
--    staff call, 24 hours, and the customer's page says so). deals.cod_asked_at: claims the WhatsApp ask so a
--    double press asks once (it used to reuse cod_confirm_by, which left an order without a clock if that
--    first write failed).
-- 4. Partial index for the COD lookups above and the 2-hour job.
--
-- Hold rule (unchanged from shop_catalog): a COD order holds its units from confirmation until it is won
-- (cash recorded: mark_won takes the stock) or lost. Shipped-but-unpaid still holds: the stock hasn't moved yet.
-- SECURITY INVOKER, EXECUTE revoked from PUBLIC and the client roles: only the backend's service role calls
-- them, with the tenant_id from the shop token or the signed-in user. Safe to apply before the code.

ALTER TABLE public.deals
  ADD COLUMN IF NOT EXISTS cod_confirm_via text CHECK (cod_confirm_via IN ('whatsapp', 'call')),
  ADD COLUMN IF NOT EXISTS cod_asked_at timestamptz;

CREATE INDEX IF NOT EXISTS deals_shop_cod_open_idx
  ON public.deals (tenant_id, stage, cod_confirm_by)
  WHERE shop_payment = 'cod';

CREATE OR REPLACE FUNCTION public.shop_cod_holds(p_tenant_id uuid, p_item_id uuid DEFAULT NULL)
RETURNS TABLE (catalog_item_id uuid, variant_id uuid, qty bigint)
LANGUAGE sql
STABLE
SET search_path = public
AS $$
  SELECT di.catalog_item_id, di.variant_id, sum(di.qty)::bigint
  FROM deals d
  JOIN deal_items di ON di.deal_id = d.id AND di.tenant_id = d.tenant_id
  WHERE d.tenant_id = p_tenant_id
    AND d.shop_payment = 'cod'
    AND d.stage = 'awaiting_payment'
    AND d.cod_confirmed_at IS NOT NULL
    AND di.catalog_item_id IS NOT NULL
    AND (p_item_id IS NULL OR di.catalog_item_id = p_item_id)
  GROUP BY di.catalog_item_id, di.variant_id;
$$;

CREATE OR REPLACE FUNCTION public.shop_cod_confirm(p_tenant_id uuid, p_deal_id uuid, p_at timestamptz)
RETURNS jsonb
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
  need record;
  stock integer;
  held bigint;
  short text[] := '{}';
BEGIN
  -- Lock the order row first: a second confirm of the same order waits here, then finds it confirmed.
  PERFORM 1 FROM deals
   WHERE id = p_deal_id AND tenant_id = p_tenant_id AND shop_payment = 'cod' AND stage = 'awaiting_payment'
     AND cod_confirmed_at IS NULL AND cod_confirm_by IS NOT NULL
   FOR UPDATE;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('status', 'not_open', 'short', '[]'::jsonb);
  END IF;

  FOR need IN
    SELECT di.catalog_item_id, di.variant_id, sum(di.qty) AS qty, min(di.name) AS name
    FROM deal_items di
    WHERE di.deal_id = p_deal_id AND di.tenant_id = p_tenant_id AND di.catalog_item_id IS NOT NULL
    GROUP BY di.catalog_item_id, di.variant_id
    ORDER BY coalesce(di.variant_id, di.catalog_item_id)
  LOOP
    IF need.variant_id IS NOT NULL THEN
      SELECT v.stock_quantity INTO stock FROM catalog_item_variants v
       WHERE v.id = need.variant_id AND v.tenant_id = p_tenant_id FOR UPDATE;
    ELSE
      SELECT c.stock_quantity INTO stock FROM catalog_items c
       WHERE c.id = need.catalog_item_id AND c.tenant_id = p_tenant_id FOR UPDATE;
    END IF;
    CONTINUE WHEN stock IS NULL;  -- stock not tracked (or the item is gone): nothing to hold
    SELECT coalesce(sum(h.qty), 0) INTO held FROM shop_cod_holds(p_tenant_id, need.catalog_item_id) h
     WHERE h.variant_id IS NOT DISTINCT FROM need.variant_id;
    IF stock - held < need.qty THEN
      short := short || need.name;
    END IF;
  END LOOP;

  IF array_length(short, 1) > 0 THEN
    RETURN jsonb_build_object('status', 'short', 'short', to_jsonb(short));
  END IF;
  UPDATE deals SET cod_confirmed_at = p_at WHERE id = p_deal_id AND tenant_id = p_tenant_id;
  RETURN jsonb_build_object('status', 'confirmed', 'short', '[]'::jsonb);
END;
$$;

REVOKE EXECUTE ON FUNCTION public.shop_cod_holds(uuid, uuid) FROM PUBLIC, anon, authenticated;
REVOKE EXECUTE ON FUNCTION public.shop_cod_confirm(uuid, uuid, timestamptz) FROM PUBLIC, anon, authenticated;

-- WhatsApp shop outcomes the customer is told (orders.TEMPLATE_FOR_KIND): a staff cancel, the COD
-- timeout, and "sold out before you confirmed". Without them the send's log row is refused and a
-- message that went out is reported as failed. tests/test_shop_cod_staff_side.py checks this list.
ALTER TABLE public.deal_messages DROP CONSTRAINT IF EXISTS deal_messages_kind_check;
ALTER TABLE public.deal_messages ADD CONSTRAINT deal_messages_kind_check CHECK (kind = ANY (ARRAY[
  'bill', 'confirmed', 'ready', 'shipped', 'delivered', 'reminder', 'pay_link', 'quote', 'quote_reminder',
  'refund', 'cancelled', 'cod_timeout', 'sold_out']));
