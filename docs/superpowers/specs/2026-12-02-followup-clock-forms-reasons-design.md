# Follow-ups: three clocks, pick instant forms, every skip visible (2026-12-02)

Approved by Keerthi on 2026-12-02 ("yes go ahead") from the summary in chat. Applies to BOTH Lead Reply
follow-ups (`services/lead_reply_followups.py`, spec 2026-11-30) and Campaign follow-ups
(`services/campaign_followups.py`, spec 2026-12-01). Read those two specs first; this one only changes them.

## Why

Keerthi wants one way of choosing when a follow-up's clock starts, the same for both kinds: from the lead's
last reply, from our last message, or both (whichever came last). She wants to follow up specific Instant
forms, not all of them. And nothing the engine does should be invisible: today most reasons a lead gets no
message (already bought, AI replies off, the team took over...) leave no trace, so a lead just never
appears in History.

## Goals

1. **Instant forms → specific forms.** In the Lead sources dropdown, when "Instant forms" is ticked, the
   business's forms (`meta_lead_forms`, names) appear indented under it, each with the round TickMark.
   Nothing ticked under it = every form. Both kinds of follow-up.
2. **Done button always visible**: the dropdown's footer (Done) stays pinned below the scrolling list
   (`MultiPick` in `LeadReplyWho.tsx`), never scrolls out.
3. **Clock starts: three options, both kinds, default "Both"** for new follow-ups:
   - **The lead's last reply** — only leads who wrote; counts from their last message.
   - **Our last message** — only leads who have NOT written since our last message; counts from our last
     message. If they write before the follow-up goes, they get nothing from it (that round is dropped).
   - **Both** — everyone; counts from whichever came last, their last message or our last message.
4. **Every lead the follow-up considered shows in History** with a status and the reason in plain words:
   Sent / Delivered / Read / Not sent (as today), plus **Waiting** (it will go later) and **Skipped** (it
   won't go this round). See "Reasons".
5. **A purchase (or Lost) only counts if it happened after the current round started.** Applies to the
   "Skip if Booked or Came / Paid" and "Lost" ticks AND the rule "a step 24 h or more in never goes to
   someone who bought". A buyer from before the round can be followed up; a purchase during the round
   stops the rest of it.
6. Campaign: "When the broadcast was sent" is removed; the two old copied follow-ups (24 / 27 Nov) become
   "Our last message". "After the last step" (One round / Start over each time) shows for all three
   clocks; "One round" = each lead gets the ladder once per follow-up (as `hand_back` today).
7. The live Lead Reply follow-up (kelirsm, Meta Ads, 24 h) is set to **The lead's last reply**, which is
   exactly today's behaviour. New follow-ups default to Both.

## Non-goals

- Lead Reply follow-ups do not get "After the last step" (they keep starting over on every new message).
- Quiet hours write no Waiting lines (already on screen). The switch-on rule (rounds due > 2 days before
  switching on) writes no lines either: it would list every old recipient.
- "Within 24 hours (any text)" and "Campaign reply, no order" are untouched.

## Definitions (per lead, per follow-up)

- **T_in** = `leads.last_inbound_at`.
- **T_out (our last message)** = the latest of: our outbound `messages.created_at` for the lead whose
  `reply_source` is not `reengagement` (follow-up messages never move the clock), and `broadcast_recipients
  .created_at` with `send_status='sent'` for the lead (a broadcast doesn't always leave a chat row: 311 of
  438 did in the 2 weeks to 2026-12-02). Campaign follow-ups count only broadcasts/messages at or after
  their own broadcast reached the lead.
- **Replied** (campaign) = T_in after the broadcast reached the lead. **Replied** (Lead Reply) = T_in exists.
- Round start ("cycle_at"):
  - last_reply: T_in (only if replied).
  - our_last: T_out, only if T_in is empty or before T_out.
  - both: the later of T_in and T_out (whichever exists).
  - Lead Reply keeps today's form-lead rule under last_reply and both: a lead from a form source who never
    wrote and got nothing from us starts at `created_at`. Uploaded-list leads still never start a Lead Reply
    round unless we messaged them (our_last / both) or they wrote.
- Everything else about rounds (switch-on 2-day rule, expiry after due + 2 days, step N+1 waits from step
  N's row, newest follow-up wins, campaign wins over Lead Reply, hand_back counting only rounds where
  something went out) is unchanged.

## Reasons (statuses written to the sends tables)

New statuses `waiting` and `skipped`, plus a `reason_code`; History shows `explain`-style plain words.

| Status | reason_code | Words in History |
|---|---|---|
| waiting | team | Your team has taken over this chat |
| waiting | intake | A booking or payment is in progress |
| waiting | daily_cap | Daily limit reached today |
| waiting | day_step | Already got a day-later follow-up today; goes tomorrow |
| waiting | no_sender | No WhatsApp number free right now |
| waiting | template | The template isn't approved yet |
| waiting | ai_off | AI replies are off for <channel / source> |
| waiting | opted_out / blocked / no_phone / unreachable | Opted out / Blocked / No phone number / Number not on WhatsApp |
| skipped | bought | Bought after this follow-up started |
| skipped | lost | Marked Lost after this follow-up started |
| skipped | expired | Waited over 2 days, dropped (the rest of this round is dropped too) |
| skipped | taken | <other follow-up name> is following up this lead |
| skipped | replied | They replied, so "Our last message" doesn't follow them up (our_last only) |

- One row per (follow-up, lead, round, step), as today (`UNIQUE(followup_id, lead_id, cycle_at,
  step_index)`). A waiting row is updated in place (status, reason_code, `updated_at`) — never one row per
  minute — and becomes sent / failed / skipped when the step finally goes or is dropped. Write only when
  the status or reason changes.
- `waiting` rows never count as handled (the step is retried) and never count toward the daily limit or
  the day-step rule; `skipped` rows do count as handled. A `skipped/expired` row ends the round.
- `skipped/taken` is written once per round, for the step that was due, by the follow-up that lost the
  lead. `skipped/replied` is written once when an our_last round is dropped because the lead wrote.
- Auto-Messages > Sent ignores `waiting` and `skipped` rows (they are not sends).
- Lead Reply History gets the same Why column as Campaign History (status words + reason), keeping its
  existing columns.

## Data (migration 362; 361 is the latest live)

- `lead_reply_followups`: add `clock text not null default 'both' check in ('last_reply','our_last','both')`
  and `target_form_ids jsonb not null default '[]'`; set existing rows to `clock = 'last_reply'`.
- `campaign_followups`: `clock` check becomes `('last_reply','our_last','both')`, existing `'broadcast'`
  rows → `'our_last'`; default `'both'`; add `target_form_ids jsonb not null default '[]'`.
- Both sends tables: status check adds `'waiting','skipped'`; add `reason_code text` and
  `updated_at timestamptz`.
- Forms: a lead's forms = `meta_form_leads.form_id` where `lead_id` = the lead (a lead can have several).
  `target_form_ids` filters only leads whose source key is `instant_forms`; other sources pass.

## API

- Both follow-up bodies/outputs gain `clock` (Lead Reply too) and `target_form_ids: string[]`. Validation:
  form ids must be this tenant's `meta_lead_forms.form_id`; forms only allowed when `instant_forms` is in
  `target_sources` (cleared otherwise).
- `GET /api/v1/lead-reply-followups/forms` → `{"data": [{"form_id","name","status"}]}`, the tenant's forms,
  newest first; both screens use it.
- History rows: `status` gains `waiting` and `skipped`; `why` filled for not_sent / waiting / skipped.

## Screens

- Clock starts: 3-way segmented control ("The lead's last reply" / "Our last message" / "Both") with a
  one-line hint under it, in both editors (Lead Reply's goes under Name). Ladder top line and "after …" text
  follow the clock ("Their last reply", "Our last message", "Their last reply or our last message,
  whichever came last").
- Campaign "After the last step" labels: "One round" / "Start over each time".
- History status colours: Waiting amber, Skipped grey, plus today's.

## Planner's calls after the builder check

1. **The two old copied campaign follow-ups (24 / 27 Nov) are switched OFF by migration 362** (and become
   `our_last`). They are finished, and under `our_last` a later message to those people (e.g. a new
   broadcast on 1 Dec) would start a fresh round and resend their old template. Keeping them on would risk
   surprise sends; off keeps their History. No live campaign follow-up uses `last_reply`, and the live Lead
   Reply follow-up keeps `last_reply`, so no other round changes meaning.
2. **A Waiting row whose round was replaced by a newer one** becomes `skipped / superseded` ("A newer
   message started this follow-up over").
3. **Rows are written only when a step is due and held, or when the lead is dropped** (the reasons table).
   Leads filtered out by type, source, form or group, or still inside a normal wait, get no row.
   Lead Reply `our_last` / `both` deliberately reach everyone we messaged whose source is ticked (Keerthi
   was told this on 2026-12-02); campaign follow-ups still win for the leads they hold.
4. **`skipped_window` stays as is** (it already counts as handled) and shows as **Skipped**, "They hadn't
   written in 24 hours and there's no backup template". The editor's reach note already warns that AI /
   text steps only reach people who wrote in the last 24 hours.
5. **`_already_logged`, `_handled_this_cycle`, `plan_round` and every reader ignore `waiting` rows** (and
   the Sent page, operator reports and daily-limit counts ignore `waiting` and `skipped`). When a Waiting
   row turns into sent / failed / skipped, its `created_at` is set to that moment, since step N+1 waits from
   step N's row.
6. **A later broadcast or message to the lead does move a campaign follow-up's "our last message"**
   (literally our last message). With "Start over each time" that starts a new round; with "One round" it
   doesn't. Usually the newer broadcast's own follow-up (newest wins) claims the lead anyway.

## Change on 2026-12-03

Campaign follow-ups no longer have Lead sources or the Instant-forms list (Keerthi): the broadcast already
picks the people. Lead Reply follow-ups keep both. Migration 363 drops the two campaign columns after the
deploy.

## Left to the builder

Exact batching of the T_out reads (bounded by each follow-up's horizon/`since` window), the reason-code →
words table location (reuse `send_reasons` where it fits), test layout, component split.

## Change on 2026-12-05

The forms moved out of the Lead sources dropdown into their own **Instant forms** field right under it,
shown only while "Instant forms" is ticked ("All forms" plus one row per form). A business with no synced
forms sees a short note linking to Meta Ads › Instant forms instead of an empty list, and a failed forms
request now shows an error instead of failing silently. Item 1 above is superseded on placement only.
