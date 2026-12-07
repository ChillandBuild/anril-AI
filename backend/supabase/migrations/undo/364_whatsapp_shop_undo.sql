-- Undo 364_whatsapp_shop.sql. Deletes every shop link, cart and saved address.
DROP INDEX IF EXISTS deals_cod_waiting;
ALTER TABLE deals
  DROP COLUMN IF EXISTS cod_confirmed_at,
  DROP COLUMN IF EXISTS cod_confirm_by,
  DROP COLUMN IF EXISTS shop_payment,
  DROP COLUMN IF EXISTS ship_to;
DROP TABLE IF EXISTS customer_addresses;
DROP TABLE IF EXISTS shop_carts;
DROP TABLE IF EXISTS shop_links;
