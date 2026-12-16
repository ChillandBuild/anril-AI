-- Part 2: customers order inside the WhatsApp chat (2026-12-16).
-- Additive only: new nullable columns, nothing else changes and old code ignores them.
--
-- shop_carts.chat_state: where the customer is in the chat order, e.g. {"step": "browse"} while they browse
-- (a typed item name is then searched, without the AI) or {"step": "address"} while Anril waits for a typed
-- address. chat_state_at: when it was set; app/services/shop_chat_menu.py treats an old one as gone.

ALTER TABLE shop_carts ADD COLUMN IF NOT EXISTS chat_state jsonb;
ALTER TABLE shop_carts ADD COLUMN IF NOT EXISTS chat_state_at timestamptz;
