-- 411_offers.sql
-- Offers (docs/plans/offers.md, C): sales (one % off on picked items, start to end), coupon codes and their
-- uses and sends, the last time a customer asked about an item, a deal's coupon, and three journey starts
-- for "offer ending soon". Service key only, like journeys (408).

CREATE TABLE IF NOT EXISTS public.sales (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 60),
  pct int NOT NULL CHECK (pct BETWEEN 1 AND 90),
  item_ids uuid[] NOT NULL CHECK (cardinality(item_ids) BETWEEN 1 AND 500),
  starts_at timestamptz NOT NULL,
  ends_at timestamptz NOT NULL,
  enabled boolean NOT NULL DEFAULT true,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_at > starts_at)
);
CREATE INDEX IF NOT EXISTS sales_tenant_ends ON public.sales (tenant_id, ends_at);

CREATE TABLE IF NOT EXISTS public.coupons (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  code text NOT NULL CHECK (code ~ '^[A-Z0-9]{3,20}$'),        -- stored upper-case
  kind text NOT NULL CHECK (kind IN ('pct', 'flat')),
  value int NOT NULL CHECK (value > 0 AND (kind <> 'pct' OR value <= 90)),   -- % or paise
  min_order_paise int NOT NULL DEFAULT 0 CHECK (min_order_paise >= 0),
  max_uses int CHECK (max_uses IS NULL OR max_uses > 0),       -- NULL = no cap
  once_per_customer boolean NOT NULL DEFAULT true,
  item_ids uuid[],                                             -- NULL = every item
  starts_at timestamptz NOT NULL,
  ends_at timestamptz NOT NULL,
  enabled boolean NOT NULL DEFAULT true,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, code),
  CHECK (ends_at > starts_at)
);

-- One row per order that used a code. once_key = the customer when the code is once per customer, so the
-- database itself refuses a second use even when two orders race.
CREATE TABLE IF NOT EXISTS public.coupon_uses (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  coupon_id uuid NOT NULL REFERENCES public.coupons(id) ON DELETE CASCADE,
  lead_id uuid REFERENCES public.leads(id) ON DELETE SET NULL,
  deal_id uuid NOT NULL UNIQUE REFERENCES public.deals(id) ON DELETE CASCADE,
  discount_paise int NOT NULL CHECK (discount_paise >= 0),
  once_key uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (coupon_id, once_key)
);
CREATE INDEX IF NOT EXISTS coupon_uses_coupon ON public.coupon_uses (coupon_id);

-- Who a code was sent to in a broadcast ("got the code, didn't use it").
CREATE TABLE IF NOT EXISTS public.coupon_sends (
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  coupon_id uuid NOT NULL REFERENCES public.coupons(id) ON DELETE CASCADE,
  lead_id uuid NOT NULL REFERENCES public.leads(id) ON DELETE CASCADE,
  broadcast_id uuid,
  sent_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (coupon_id, lead_id, broadcast_id)
);

-- The last time a customer asked about an item (journey_starts writes it, journey or not).
CREATE TABLE IF NOT EXISTS public.item_asks (
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  lead_id uuid NOT NULL REFERENCES public.leads(id) ON DELETE CASCADE,
  item_id uuid NOT NULL,
  asked_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, lead_id, item_id)
);
CREATE INDEX IF NOT EXISTS item_asks_item ON public.item_asks (tenant_id, item_id, asked_at DESC);

ALTER TABLE public.deals ADD COLUMN IF NOT EXISTS coupon_id uuid REFERENCES public.coupons(id) ON DELETE SET NULL;
-- A scheduled broadcast's coupon (its code and offer links are filled when it fires).
ALTER TABLE public.scheduled_broadcasts ADD COLUMN IF NOT EXISTS coupon_id uuid REFERENCES public.coupons(id) ON DELETE SET NULL;

-- What each order sold, as one array on the order, so the broadcast filter "Bought these items in the last N
-- days" is one database filter (leads -> deals!inner, stage won, won_at, item_ids overlaps) at any size.
-- Kept by a trigger on deal_items; the backfill below leaves updated_at as it was.
ALTER TABLE public.deals ADD COLUMN IF NOT EXISTS item_ids uuid[] NOT NULL DEFAULT '{}';
CREATE OR REPLACE FUNCTION public.deals_keep_item_ids()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
  d uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.deal_id ELSE NEW.deal_id END;
BEGIN
  UPDATE deals SET item_ids = coalesce(
    (SELECT array_agg(DISTINCT catalog_item_id) FROM deal_items WHERE deal_id = d AND catalog_item_id IS NOT NULL),
    '{}')
  WHERE id = d;
  RETURN NULL;
END;
$$;
DROP TRIGGER IF EXISTS deal_items_keep_item_ids ON public.deal_items;
CREATE TRIGGER deal_items_keep_item_ids AFTER INSERT OR DELETE OR UPDATE OF catalog_item_id, deal_id
  ON public.deal_items FOR EACH ROW EXECUTE FUNCTION public.deals_keep_item_ids();
ALTER TABLE public.deals DISABLE TRIGGER deals_updated_at;
UPDATE public.deals d SET item_ids = s.ids
  FROM (SELECT deal_id, array_agg(DISTINCT catalog_item_id) AS ids FROM public.deal_items
        WHERE catalog_item_id IS NOT NULL GROUP BY deal_id) s
  WHERE s.deal_id = d.id;
ALTER TABLE public.deals ENABLE TRIGGER deals_updated_at;
CREATE INDEX IF NOT EXISTS deals_won_item_ids ON public.deals USING gin (item_ids) WHERE stage = 'won';

ALTER TABLE public.journeys DROP CONSTRAINT IF EXISTS journeys_trigger_check;
ALTER TABLE public.journeys ADD CONSTRAINT journeys_trigger_check CHECK (trigger IN (
  'booking_came', 'booking_no_show', 'booking_paid', 'order_paid', 'order_delivered', 'order_date_moved',
  'item_asked', 'cart_left', 'birthday', 'sale_ending_cart', 'sale_ending_asked', 'coupon_unused'));

-- One use of a code for one order, all or nothing: the code row is locked, so two orders at once can't both
-- take the last use, and the once-per-customer index refuses a second use by the same customer.
-- Returns 'ok', 'missing', 'run_out' or 'used'. SECURITY INVOKER, called by the backend's service role only.
CREATE OR REPLACE FUNCTION public.redeem_coupon(p_tenant_id uuid, p_coupon_id uuid, p_lead_id uuid,
                                                p_deal_id uuid, p_discount_paise int)
RETURNS text
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
  c coupons%ROWTYPE;
  used int;
BEGIN
  SELECT * INTO c FROM coupons WHERE id = p_coupon_id AND tenant_id = p_tenant_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'missing';
  END IF;
  IF c.max_uses IS NOT NULL THEN
    SELECT count(*) INTO used FROM coupon_uses WHERE coupon_id = p_coupon_id;
    IF used >= c.max_uses THEN
      RETURN 'run_out';
    END IF;
  END IF;
  INSERT INTO coupon_uses (tenant_id, coupon_id, lead_id, deal_id, discount_paise, once_key)
  VALUES (p_tenant_id, p_coupon_id, p_lead_id, p_deal_id, p_discount_paise,
          CASE WHEN c.once_per_customer THEN p_lead_id END);
  RETURN 'ok';
EXCEPTION WHEN unique_violation THEN
  RETURN 'used';
END;
$$;
REVOKE EXECUTE ON FUNCTION public.redeem_coupon(uuid, uuid, uuid, uuid, int) FROM PUBLIC, anon, authenticated;

ALTER TABLE public.sales ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.coupons ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.coupon_uses ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.coupon_sends ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.item_asks ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE public.sales IS 'Offers: one % off on picked items, start to end. Service key only.';
COMMENT ON TABLE public.coupons IS 'Offers: coupon codes. Service key only.';
COMMENT ON TABLE public.coupon_uses IS 'One row per order that used a coupon. Service key only.';
COMMENT ON TABLE public.coupon_sends IS 'Who a coupon was sent to in a broadcast. Service key only.';
COMMENT ON TABLE public.item_asks IS 'The last time a customer asked about an item. Service key only.';
