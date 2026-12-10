-- 390: the Auto-Messages send log keeps Meta's message id, so Meta's later delivery result can reach it.
--
-- 10 Dec 2026: form_lead_hello to a website lead was accepted by Meta at 11:44:12 (row marked "sent") and
-- failed at 11:44:14 with 131042 (payment problem on the Meta account). The failure reached only the chat
-- history (messages.meta_message_id); the Activity log and month counts kept saying "sent". Now the row stores
-- the id in the same update that marks it sent, and the webhook flips a still-"sent" row to "failed".
-- Partial index: rows from before this migration (and failed/skipped rows) have no id, so they cost nothing.
-- Additive and nullable: safe to apply before the code that writes it.

ALTER TABLE public.auto_message_sends ADD COLUMN IF NOT EXISTS meta_message_id text;

CREATE INDEX IF NOT EXISTS auto_message_sends_meta_message_id_idx
  ON public.auto_message_sends (meta_message_id)
  WHERE meta_message_id IS NOT NULL;
