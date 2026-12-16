-- Part 2: customers order inside the WhatsApp chat (2026-12-16).
-- Additive only: new nullable columns, nothing else changes and old code ignores them.
--
-- shop_carts.chat_state: where the customer is in the chat order, e.g. {"step": "browse"} while they browse
-- (a typed item name is then searched, without the AI) or {"step": "address"} while Anril waits for a typed
-- address. chat_state_at: when it was set; app/services/shop_chat_menu.py treats an old one as gone.

ALTER TABLE shop_carts ADD COLUMN IF NOT EXISTS chat_state jsonb;
ALTER TABLE shop_carts ADD COLUMN IF NOT EXISTS chat_state_at timestamptz;

-- Accept orders first (app/services/shop_accept.py): a chat order waiting for the owner's Accept / Decline.
-- lines and ship freeze what the owner sees (the cart, pickup or delivery, the address); paying checks the cart
-- still matches. status moves once, by an update that only matches a waiting, in-time row:
-- waiting -> accepted -> placed, or waiting -> declined / expired. accept_by is 15 minutes to 12 hours out.
CREATE TABLE IF NOT EXISTS shop_order_requests (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  lead_id      uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
  lines        jsonb NOT NULL,
  ship         jsonb NOT NULL,
  total_paise  integer NOT NULL CHECK (total_paise >= 0),
  status       text NOT NULL DEFAULT 'waiting'
               CHECK (status IN ('waiting', 'accepted', 'declined', 'expired', 'placed')),
  accept_by    timestamptz NOT NULL,
  decided_at   timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now()
);
-- One waiting order per customer: a second Send order tap can't make another.
CREATE UNIQUE INDEX IF NOT EXISTS shop_order_requests_one_waiting
  ON shop_order_requests (tenant_id, lead_id) WHERE status = 'waiting';
-- The every-minute timeout job and the Orders list.
CREATE INDEX IF NOT EXISTS shop_order_requests_due ON shop_order_requests (accept_by) WHERE status = 'waiting';
CREATE INDEX IF NOT EXISTS shop_order_requests_tenant ON shop_order_requests (tenant_id, status, created_at DESC);

-- RLS on with no policies: service role only, like shop_carts (364). Every query filters tenant_id in code.
ALTER TABLE shop_order_requests ENABLE ROW LEVEL SECURITY;
