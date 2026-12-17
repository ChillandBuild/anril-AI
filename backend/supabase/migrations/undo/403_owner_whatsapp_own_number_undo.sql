-- Undo 403. The revoked links stay revoked (they pointed at Anril's number, which the code no longer reads).
DROP INDEX IF EXISTS owner_wa_links_one_active_phone_idx;
ALTER TABLE owner_wa_links DROP COLUMN IF EXISTS customer_mode_at;
ALTER TABLE owner_wa_links DROP COLUMN IF EXISTS last_number_id;
