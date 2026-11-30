# Campaign Follow-ups: separate follow-ups with step ladders (2026-12-01)

Approved by Keerthi on 2026-12-01 from the clickable mockup, with History's Type and Source columns
removed. Same look and flow as Lead Reply follow-ups
(`2026-11-30-lead-reply-followups-design.md`), but each follow-up follows one broadcast.

## Why

Campaign Follow-up today is a flat list of steps under a broadcast dropdown: each step fires a set
number of hours after the broadcast went to a person, a reply never restarts it, and steps of a day or
more only go 10 AM-8 PM Mon-Sat. The business wants it to work like the new Lead Reply follow-ups:
named follow-ups with a step ladder, and the choice of counting from the broadcast or from the lead's
last reply, so people who answer the broadcast are chased from their own last message.

## Goals / non-goals / anti-goals

- Goal: several named campaign follow-ups, newest first. Collapsed card = switch + name + History N /
  Edit / Remove (same card as Lead Reply). Open = step ladder + "who gets it" panel.
- Goal: each follow-up picks ONE broadcast, then a clock:
  - **When the broadcast was sent**: step 1 waits from the moment the broadcast went to that person.
    Replies never restart it. (Today's behaviour.)
  - **The lead's last reply**: people who never replied count from the broadcast; people who replied
    count from their latest message; every new message starts the ladder over at step 1.
- Goal: with "last reply", the client also picks what happens after the last step:
  - **Hand back to Lead Reply follow-ups**: one round; once the last step has been handled, this
    follow-up is done with the lead and her later messages are for Lead Reply follow-ups.
  - **Start over every time they write**: every new message starts a new round, with no end.
- Goal: 1-5 steps; each waits 1 minute to 30 days after the step before (step 1: after the clock start).
- Goal: each step is "AI writes it", "Your text" or "Template"; AI/text can have a backup template.
  A step 24 hours or more after the clock start can only be a template.
- Goal: who: lead types (Hot/Warm/Cold/Not interested), lead sources (the 11 Lead Reply keys),
  optional Customers group, skip if Booked / Lost. Same dropdowns with the round TickMark.
- Goal: History per follow-up, one line per lead step, 25 per page, Open chat, and **when it didn't
  go, the reason in plain words on the line itself** (not only on hover). The status follows Meta:
  Sent / Delivered / Read / Not sent, and "Not sent" says why (our reason, or Meta's, e.g. "Meta held
  it back so this person doesn't get too many marketing messages").
- Goal: **a campaign follow-up wins over Lead Reply follow-ups**: while a lead is in a campaign
  follow-up's unfinished ladder, Lead Reply follow-ups don't send to her.
- Goal: quiet hours and the daily limit per lead are ONE setting shared by Lead Reply and Campaign
  follow-ups (same keys), and the daily count adds up both kinds.
- Non-goal: "Campaign reply, no order" is not touched (engine, UI, tab).
- Non-goal: Lead Reply follow-ups keep their engine, table and UI; the only change there is the
  "held by a campaign follow-up" check and counting campaign sends in the daily limit.
- Non-goal: "Within 24 hours (any text)" (silence nudge) is not touched.
- Anti-goal: a lead getting a campaign message and a Lead Reply message for the same conversation.
- Anti-goal: switching a follow-up on (or picking an old broadcast) blasting everyone at once for steps
  that fell due long ago.

## Approaches (the user picked 2)

1. One engine for both: a campaign follow-up is a Lead Reply follow-up with a broadcast attached.
   Cross-cutting rules live in one place; but it changes the Lead Reply code just written.
2. **A second engine next to it (chosen).** Own tables, own History, own engine, built from the Lead
   Reply pieces. Lead Reply stays as it is except for two small checks. Risk: "campaign wins" and the
   shared limit must be checked across the two engines; handled by the rules below.
3. Dropped: keep `reengagement_steps` and paint the new screen on top. Steps there have no name/card
   to group them, and the 10 AM-8 PM rule and clock are baked in.

## Engine rules

Runs inside the existing every-minute `reengagement-rules` job, **before** the Lead Reply engine
(`process_due_reengagements`: campaign_reply steps, then campaign follow-ups, then Lead Reply).

Kept from today's engine (`reengagement_service._send_reengagement`), unchanged in meaning:
- No phone / WhatsApp undeliverable / opted out / blocked, or AI replies off for the channel or the
  lead's source (Settings > Auto-Reply, incl. the Meta Ads row): nothing sent, nothing recorded,
  tried again later.
- AI/text with the 24-hour window closed: the backup template, else a `skipped_window` row.
  Window = the lead wrote within the last 24 hours (Telegram/Instagram/Facebook: always open).
  So someone who never replied to the broadcast only ever gets templates or backups.
- Templates only from a healthy number within its limits (SenderPicker); none free = wait, no row.
  A template that isn't APPROVED waits.
- A step 24 hours or more after the clock start never goes to someone who already bought
  (`converted_at`), and at most one such step reaches a lead per IST day (counted across Lead Reply
  and Campaign follow-ups).

Changed, as asked: no 10 AM-8 PM Mon-Sat window; any day, only the shared quiet hours hold a step.

Copied from Lead Reply follow-ups: daily limit per lead (IST day, sent + backup-sent rows of BOTH
kinds of follow-up); hold while the team has taken over (`ai_enabled` false, `needs_human_attention`,
pending `chat_handovers`) or while an intake is in progress; skip Booked/Lost per follow-up (the
ladder just stops for that round); the History-row retry and `_UNLOGGED` guard against double sends.

### Who is in a follow-up

Recipients = `broadcast_recipients` rows of the follow-up's broadcast with `send_status = 'sent'`
(paged, one per lead), then the lead filters (types, sources, group). A lead matching several campaign
follow-ups (e.g. two broadcasts she received both have one) belongs to the newest follow-up **that
has a live round for her** (it counts under the switch-on rule below and isn't finished), as Lead
Reply claims only live rounds. So a new follow-up on an old broadcast never takes leads away from an
older follow-up mid-ladder.

### Rounds ("cycles")

- Clock "broadcast": one round per lead, `cycle_at` = her `broadcast_recipients.created_at`.
- Clock "last reply": `cycle_at` = the later of her `broadcast_recipients.created_at` and
  `leads.last_inbound_at`. A new message gives a new `cycle_at`, so the ladder starts over.
  - "Hand back": once an earlier round of this broadcast has a History row for the LAST step and at least
    one step in that round actually went out (sent / backup sent), no new rounds start for her. A round
    that only skipped (she never replied, no backup) doesn't use it up. (Changed after the final review.)
  - "Start over": no limit.
- Step k is due at `previous handled step time` (step 1: `cycle_at`) + its wait, like Lead Reply.
- Switch-on rule (my call): `enabled_at` is set when a follow-up is created, switched back on, or
  its broadcast or clock is changed. A lead's round counts only if its step 1 fell due
  (`cycle_at` + step 1's wait) no earlier than 2 days before `enabled_at`. A round that doesn't count
  is dropped whole for that lead: nothing sent, no row, not held. A round that counts runs normally,
  step 1 right away if it's already due, later steps from the step before. So adding a 7-hour step 2
  hours after a broadcast works as today, but picking a broadcast from last month (or switching an old
  one back on) doesn't blast everyone.

### Campaign wins over Lead Reply

A lead is **held** while an enabled campaign follow-up has her in a round whose ladder isn't finished
(a step still to go, including steps waiting on quiet hours, the daily limit, a free number or the
team), and that round isn't stopped (Booked/Lost) or expired (past its last step's due time + 2 days).
A stopped round lets go at the campaign's last act in it; an expired one at its due time + 2 days. Past
its horizon (all waits + 2 days per step) a "broadcast"-clock follow-up isn't read at all, and a "last
reply" one only reads people who wrote within it, so old follow-ups cost nothing per minute.
The Lead Reply engine skips held leads (no row, tried again next minute). When the campaign round
ends (last step handled, stopped, or expired), Lead Reply does NOT chase the messages she wrote
during it: it only counts Lead Reply rounds that start after the campaign round ended, so "back to
Lead Reply" means her next message, as agreed, and the same conversation never gets both kinds. This
holds for both clocks (a reply partway through a "broadcast"-clock ladder is the campaign's too).
The campaign engine exposes `campaign_holds(db, tenant_id, now) -> {lead_id: None (still held) |
ended_at}` for leads with a counting round in the last 30 days; the Lead Reply engine calls it once
per tenant per run, skips `None` leads and drops a Lead Reply cycle older than `ended_at`.

### Not-sent reasons in History

- The send row stores the WhatsApp message id (`meta_message_id`) when one came back. History joins
  `messages` on it to show Delivered / Read, or Not sent + Meta's reason (`delivery_error_code/title`
  through `send_reasons.explain`, as Auto-Messages > Sent does).
- Rows that never went (failed, skipped_window) show their own reason through `explain`.
- A step counts as sent once WhatsApp returned a message id, even if bookkeeping after it fails. (Today
  a "Server disconnected" after a successful send is recorded as failed; the 27 Nov kelirsm lead
  Karthika Devi was shown "Not sent" but had read the message.)

## Data (migration 358; the cleanup in a later migration after the deploy)

- `campaign_followups`: id, tenant_id, name (1-80), enabled, enabled_at, broadcast_id
  (`scheduled_broadcasts.id`, ON DELETE CASCADE), clock (`broadcast` | `last_reply`),
  after_done (`hand_back` | `restart`, used only with last_reply; default hand_back), target_segments
  jsonb, target_sources jsonb, target_group_id (customer_groups, ON DELETE SET NULL), stop_on_booked,
  stop_on_lost, steps jsonb (same Step shape as Lead Reply), created_at, updated_at.
  RLS on, no policies (service role only).
- `campaign_followup_sends`: id, tenant_id, followup_id (ON DELETE CASCADE), lead_id (ON DELETE
  CASCADE), step_index 0-4, cycle_at, status (sent / sent_fallback / failed / skipped_window), reason,
  what, day_step, meta_message_id, created_at, UNIQUE(followup_id, lead_id, cycle_at, step_index).
- Copy: the two live `broadcast` steps (kelirsm: a 2 h template on the 24 Nov broadcast and a 7 h
  template on the 27 Nov one; 24 and 33 log rows) become two follow-ups (clock "broadcast", one step
  each, name "<template> · <date>", enabled_at = migration time) and their `reengagement_logs` rows
  become send rows (step_index 0, cycle_at = the recipient's `created_at`), so History keeps them.
  Their rounds fall under the switch-on rule, so nothing is re-sent and nobody is held.
- After the deploy (like 356): delete `broadcast` steps and their logs' dependency, narrow
  `reengagement_steps_type_check` to `campaign_reply`, remove the broadcast branch from
  `reengagement_service._process_due_steps`.
- Quiet hours / daily limit: the existing `lead_reply_*` keys in `app_settings`, now shared; no new
  keys.

## Screens

- Leads > Follow-ups > "Campaign Follow-up" tab and Settings > Follow-ups > "Campaign Follow-up" tab
  show the same component. The top-level "Broadcast" dropdown goes away for this tab (each card picks
  its broadcast); "Campaign reply, no order" keeps its dropdown.
- Top strip (same as Lead Reply): How it runs, 24-hour window, Daily limit per lead, Quiet hours, with
  a note that the last two are shared with Lead Reply follow-ups.
- Card editor, left: the ladder, whose top node reads "The broadcast went out" or "Their last reply
  (or the broadcast, if they never replied)". Right: Broadcast (dropdown: template name · date ·
  N people, newest first; sent and scheduled ones), Clock starts (2-way switch), After the last step
  (2-way switch, only with last reply), Lead type, Sources, Group, Skip if.
- AI/text steps carry a one-line note: they reach only people who wrote in the last 24 hours; the
  rest get the backup template, or nothing.
- History: # · Lead · Phone · Step · What went · Sent · Status · Why · Open chat (no Type or Source
  column: asked for on 2026-12-01).

## API (`/api/v1/campaign-followups`, leads.view / leads.manage)

Mirrors `/lead-reply-followups`: GET `/` -> `{data: [CampaignFollowUp], settings}`; POST `/`;
PUT `/{id}`; DELETE `/{id}`; GET `/{id}/history?page=`. Quiet hours / limit are saved through the
existing `PUT /lead-reply-followups/settings`.
`CampaignFollowUp` = Lead Reply's FollowUp + `broadcast_id`, `broadcast_label`, `clock`, `after_done`.
History Row = Lead Reply's Row + `why` (plain words or null) and `status` in
sent / sent_fallback / delivered / read / not_sent.
Validation as Lead Reply, plus: broadcast required and yours; clock / after_done from the lists.

Also updated, like Lead Reply: Auto-Messages > Sent (`"<name> · Step N"`), Customers group "in use",
automation list, template usage, operator tenant-table list.

## My calls (to check)

- "AI writes it" stays as a step type, to match Lead Reply.
- Shared quiet hours and daily limit (one setting, one count).
- The switch-on rule (2 days; changing the broadcast or clock counts as switching on).
- Newest campaign follow-up with a live round wins when a lead fits several.
- After a campaign round, Lead Reply only answers messages written after it ended.
- The team-has-it hold is added (today's campaign engine doesn't have it).
- Scheduled (not yet sent) broadcasts can be picked. A drip broadcast shows as one entry per day's
  batch (none were sent in the last 90 days).

Mockup: https://claude.ai/artifact/7RubnyV918LBtndGFcK1J3

## Left to the builder

Component split (reuse LeadReplyCard/Ladder/Who/History with a mode prop, or copies), test layout,
exact paging of recipients, how `held_lead_ids` is cached within a run.
