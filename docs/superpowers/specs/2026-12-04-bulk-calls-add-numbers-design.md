# Bulk Calls: add numbers to a campaign, copy a campaign's settings

Date: 2026-12-04 · Mockup: `mockup-bulk-calls-add-numbers.html` (project root, untracked)

## Why
A client runs bulk calls again and again. Today every run is a brand-new campaign: the list of people is frozen
at creation, and the only reuse is "Call the N again" (a new "(again)" campaign of the no-answers). Prem wants:
1. **Add numbers** to an existing campaign, so old and new people share ONE results list.
2. **Copy settings** of an old campaign into a new one, so the client does not redo the recording and key steps.

## Decisions (Prem's)
- Both features.
- Anyone already in the campaign is **skipped**, no-answers included ("Call the N again" still covers them).
- By status when numbers are added:
  - running: join the queue, called automatically
  - scheduled: join, called at the scheduled time
  - done: Start now / Start later, campaign goes back to running (or scheduled)
  - stopped: same, with a warning ("stopped on 3 Dec, adding numbers starts calling again"). Only the new people
    are called; people cancelled by Stop stay cancelled.

## Calls I made (Prem said "decide for me" or did not object)
- Results get a **batch filter**: "Added: All / 2 Dec · Group · Chennai leads / 4 Dec · CSV · chennai-dec.csv …".
  Tiles show the picked batch's numbers. Each call row shows its batch.
- **5,000 per add**, no total cap on a campaign.
- Same permission as today (bulk_calls.manage) for add and copy.
- Copy = everything except the name and the people: recording, on_interested, key_actions, mode, ai_settings,
  interested_assign. All editable in the wizard. A deleted recording → "The old recording was deleted, pick one".
- Do-not-call and invalid numbers are filtered on every add, as today.
- Added people's press of 1 goes where the campaign's already goes.

## Approaches considered
- **A. Batches table + batch_id on each call row (picked).** One small new table `voice_campaign_batches`; each add
  (and each create) writes one batch row; results filter by batch_id. Clean counts per list, survives renames.
- B. No table, group results by the call row's created_at date. Rejected: two adds on the same day merge, and a
  CSV's file name is lost, so "which list worked" can't be answered.
- C. Each add makes a hidden child campaign, results sum the children. Rejected: every count, cost, list and
  dispatcher query would need to learn about parents.

## Shape (for the builder)
- Migration 369: `voice_campaign_batches` (id, campaign_id, tenant_id, source_kind group|csv|paste|again|first,
  source_name, added_count, skipped_already, skipped_do_not_call, skipped_invalid, created_by, created_at),
  `voice_campaign_calls.batch_id`, backfill one "first" batch per existing campaign (9 campaigns / 9 calls in prod
  on 2026-12-04), and a `voice_campaign_batch_counts` function (per batch: status, result, people, rupees).
- Routes: `POST /{id}/numbers/preview` and `POST /{id}/numbers`; `GET /{id}` returns `batches` and takes `?batch=`.
- The dispatcher's "done" check can race an add into a running campaign: after inserting, the add re-opens a
  campaign the dispatcher closed in the meantime.
- Frontend: "+ Add numbers" and a ⋯ "Copy settings" on each home row and on Results; an Add-numbers screen; a
  "Start from: Blank / Copy an old campaign" card on wizard step 1; the batch dropdown on Results.

## Non-goals
- Changing a campaign's recording or keys after it starts (copy it instead).
- Re-calling people already in the campaign through Add numbers.
- Picking individual leads (the three sources stay: group, CSV, paste).
