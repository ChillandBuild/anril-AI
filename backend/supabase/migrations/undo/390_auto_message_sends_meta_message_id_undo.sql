-- Undo 390_auto_message_sends_meta_message_id.sql. Run only together with reverting the backend that writes
-- auto_message_sends.meta_message_id (auto_messages._finish, partner_events.log_partner_send): their updates fail without it.

DROP INDEX IF EXISTS public.auto_message_sends_meta_message_id_idx;
ALTER TABLE public.auto_message_sends DROP COLUMN IF EXISTS meta_message_id;
