# Plan: remember the 24-hour window per business number

Status: draft. Written 2026-12-15. Untracked; not for commit.

## Problem (evidence)

Meta's free-reply window is per business number: a customer who writes to number A opens a 24-hour window with A only.
Anril stores one pair per lead: `leads.last_inbound_at` (any channel) + `leads.last_inbound_phone_number_id` (latest number only).

- `outbound_router._window_open` (counts templates toward the limit) is true only when the number in the template is the
  lead's latest number. Writing to A then B forgets A → a template from A within 24h is counted though Meta doesn't count it.
- Live (2026-12-15): Astro Tamil - ORG (2 numbers) — 133 of 292 leads with a known number last wrote to the non-default one.
  Every other client has 1 number today; target is 1,000+ clients with 4+ numbers.
- Volume today: ~122 inbound WhatsApp messages/day across all clients. Design target: ~1M/day (≈12/s).

## Design

One small table, one row per (business number, customer), holding the time of that customer's latest message to that number.

### Migration `400_whatsapp_windows.sql` (Claude applies; additive; apply BEFORE deploy)

```sql
CREATE TABLE public.whatsapp_windows (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  meta_phone_number_id text NOT NULL,      -- Meta's id: what every send has in hand
  recipient text NOT NULL,                 -- outbound_router.recipient_key(): "+91…" or a WhatsApp ID
  last_inbound_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, meta_phone_number_id, recipient)
);
CREATE INDEX whatsapp_windows_last_inbound_at ON public.whatsapp_windows (last_inbound_at);  -- prune
ALTER TABLE public.whatsapp_windows ENABLE ROW LEVEL SECURITY;  -- no policies: service role only

-- Upsert that never moves time backwards (Meta retries and delivers out of order).
CREATE FUNCTION public.note_whatsapp_inbound(p_tenant uuid, p_number text, p_recipients text[], p_at timestamptz)
RETURNS void LANGUAGE sql SET search_path = public AS $$
  INSERT INTO whatsapp_windows (tenant_id, meta_phone_number_id, recipient, last_inbound_at)
  SELECT p_tenant, p_number, r, p_at FROM unnest(p_recipients) r WHERE r <> ''
  ON CONFLICT (tenant_id, meta_phone_number_id, recipient)
  DO UPDATE SET last_inbound_at = GREATEST(whatsapp_windows.last_inbound_at, EXCLUDED.last_inbound_at);
$$;
REVOKE ALL ON FUNCTION public.note_whatsapp_inbound(uuid, text, text[], timestamptz) FROM PUBLIC, anon, authenticated;

-- Backfill: windows still open at deploy time (from the one number we remember).
INSERT INTO whatsapp_windows ... SELECT tenant_id, last_inbound_phone_number_id, <normalised phone>, last_inbound_at
FROM leads WHERE last_inbound_phone_number_id IS NOT NULL AND last_inbound_at > now() - interval '24 hours' AND phone IS NOT NULL
ON CONFLICT DO NOTHING;
```

Size: rows live ≤ 2 days (pruned) → at 1M messages/day, at most ~2M rows; one primary-key lookup per check.

### Code

1. `app/services/wa_windows.py` (new)
   - `note_inbound(db, tenant_id, meta_phone_number_id, phone, user_id, at) -> None`: calls the RPC with the
     `recipient_key` of the phone and of the WhatsApp ID (both, when both are known, so a send to either finds it).
     Never raises.
   - `window_open(db, tenant_id, meta_phone_number_id, to_number, now=None) -> bool`: one PK lookup; < 24h → True.
     Unknown or error → False (count it: the safe side).
   - `prune(db) -> None`: delete rows older than 2 days.
2. `app/routes/webhook.py`, inbound `messages` loop: call `note_inbound` right after `msg_type` is read, before any
   `continue`, with Meta's `msg.timestamp` (fallback now). Skip `system`, `reaction`, `unsupported`/`unknown` types
   (under-recording only over-counts; never the reverse).
3. `app/services/outbound_router.py`: `_window_open` → `wa_windows.window_open`. `prune_send_log` also prunes windows.
4. Not changed here (separate follow-up, see Out of scope): free-text sends that read `leads.last_inbound_at`.

### Tests (written first, seen failing)

`tests/test_wa_windows.py`
- `test_writing_to_a_then_b_keeps_both_windows_open` (A 10:00, B 11:00, send from A at 14:00 → open)
- `test_a_window_is_per_number` (wrote to B only → A closed)
- `test_window_closes_after_24_hours` (23h59 open, 24h01 closed)
- `test_unknown_or_db_error_counts_as_closed`
- `test_phone_forms_match` ("+91…", "91…", "98765 43210" → same row)
- `test_whatsapp_id_and_phone_both_recorded`
- `test_note_inbound_never_raises`
`tests/test_webhook_inbound_window.py`
- `test_inbound_text_records_the_window_with_metas_timestamp`
- `test_reaction_and_system_messages_do_not_open_a_window`
`tests/test_outbound_router*` — existing `_window_open` tests updated to the new source.

## Hostile review (checked against source) — and what changed

1. **"Only ever over-counts" was false at the 24-hour edge.** Meta counts a template when it is *delivered* outside the
   window. Sent at 23h59, delivered at 24h01 (phone offline) → Meta counts it, Anril (checking at send time) doesn't:
   the dangerous direction. → The window is treated as closed in its last hour (`SAFETY_MARGIN = 1h`).
2. **The backfill rests on a bad timestamp.** `leads.last_inbound_at` is stamped by the AI reply path
   (`scoring_engine`, after the reply debounce) and the shop path (`webhook.py:459`) — not when the message arrives, and
   not at all when the AI doesn't answer (handover, AI off, intake took the turn). So backfilled times run late
   (window looks open longer than Meta's) or are missing. → Backfill kept (missing rows only over-count, for 24h);
   the 1-hour margin absorbs the reply lag. The new table is stamped at receipt with Meta's own timestamp, which also
   fixes the lag going forward.
3. **"Skip system/reaction/unsupported" is a deny-list: any new Meta type would open a window.** If Meta adds a type that
   doesn't open the window, Anril under-counts. → Allow-list instead: only the types the webhook already treats as a
   customer message (text, button, interactive, audio, image, document, video, sticker, location, contacts, order).

Held up: prune is already scheduled (`queue/tasks.py:271`), so extending it covers the new table; template counting
already passes the real sending number (`meta_cloud.py:1103`, resolved `pid`); keys are customer addresses, not lead
ids, so lead merges and partner sends to non-leads still match; the PK includes tenant_id, so a number moving between
clients can't leak windows.

## Out of scope (found while mapping; separate follow-up)

~10 automatic free-text senders (bookings, orders, courses, purchases, shop COD, stock asks, property visits, share
product, owner flows…) check `leads.last_inbound_at` (any number, any channel) and send from the default number.
A customer who wrote only to a backup number gets a free text from the main number → Meta error 131047.
Live: 1 such failure in 30 days (the connector, already fixed). Fix: route them through `wa_windows` to a number
whose window is open, else use a template.

## Checks
`/code-review`, `/security-review` (webhook + RLS), full backend pytest, migration applied before deploy.

---

# Part 2: free-text sends go from the number whose window is open (2026-12-15)

## Problem
~15 automatic senders (bookings, orders, bills, courses, purchases, shop COD, stock asks, property visits, product
shares, the connector…) decide "free text or template" from `leads.last_inbound_at` (any number) and then send without
`phone_number_id`, so `meta_cloud._creds` uses the main number. A customer who wrote only to a backup number gets free
text from the main number → Meta error 131047, message lost.

## Fix at the lowest layer (not 15 call sites)
`meta_cloud`: every free-text send (text, buttons, list, CTA link, flow, location, catalog, contact request, media sent
by link) that is given **no** `phone_number_id` asks `wa_windows.open_number_for(db, tenant_id, to_number, default)`:
- the main number's window is open → the main number (no change from today);
- else the number of this business with the most recent open window → that number;
- else None → the main number (today's behaviour; the caller's template fallback still applies).
Callers that already pass a number (inbox, AI replies, connector) are untouched.

## Hostile review (checked against source) → changes
1. **Uploaded media would break.** Several paths upload a file under one number then send its media id
   (`ai_reply.py:856`, `:2654`, `routes/media.py:129`); if the send switched numbers the id may not resolve there.
   → Media sent **by uploaded id** is never re-routed; only media sent by link is.
2. **The counting margin would make routing worse.** `window_open` treats the last hour as closed (counting must
   stop early). Reused here, a customer who wrote to a backup number 23h30 ago would not be routed to it, so the free
   text would go from the main number and fail, though the backup's window is still open. → Routing uses the full
   24 hours (`margin=0`); counting keeps the hour.
3. **Switching numbers when not needed opens a second chat on the customer's phone.** If both the main and a backup
   window are open, picking "most recent" would move the conversation. → The main number wins whenever its window is
   open; another number is used only when the main number's message would be refused.

## Tests
`tests/test_wa_windows.py`: `open_number_for` — main open → main; main closed, B open → B; none → None; archived or
other business's number ignored; 23h30 still open (no margin). `tests/test_meta_cloud_session_routing.py`: text with no
number goes from B; explicit number kept; no tenant → main; media by id not re-routed; media by link re-routed.
