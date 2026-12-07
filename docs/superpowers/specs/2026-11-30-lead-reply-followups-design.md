# Lead Reply Follow-ups: separate follow-ups with step ladders (2026-11-30)

Approved by Keerthi on 2026-11-30 from the clickable mockup
(https://claude.ai/artifact/FHMuKvyqTr8hzwqUmuno4D, `Main.dc.html` v6), with one last change:
the step editor's buttons are small and compact.

## Why

"Lead Reply Follow-up" (the `inbound` follow-up step) and "Within 24 hours (any text)" (the silence
nudge) did almost the same thing. The useful parts of the 24-hour section (an AI-written message,
step after step, quiet hours, a daily limit per lead) now live in Lead Reply Follow-up. The business can
make several follow-ups, each for its own lead sources, e.g. Instant forms: 2 messages 2 hours
apart; Meta Ads: 3 reminders 1 hour apart.

## Goals / non-goals

- Goal: several named follow-ups, newest first; each has who (lead types, sources, group, skip if
  Booked/Lost) and 1-5 steps in a ladder. Step 1 waits from the lead's last message, each next step
  from the step before. If the lead writes again, the ladder starts over.
- Goal: each step is AI-written, the business's own text, or an approved template. A step 24 hours
  or more after the lead's last message can only be a template.
- Goal: sends any day of the week; only quiet hours (on/off, IST) hold a step back. A daily limit per
  lead across these follow-ups.
- Goal: History per follow-up: one line per send, Open chat, 25 per page.
- Goal: Settings > Auto-Reply gets a "Meta Ads" lead-source row (AI replies only).
- Non-goal: "Within 24 hours (any text)" (silence nudge) is NOT touched in any way.
- Non-goal: Campaign Follow-up and Campaign reply, no order keep their current engine and UI.

## Engine rules (the old rules stay; only the flow changes)

Kept from the old Lead Reply engine (`reengagement_service._send_reengagement`):
- No phone / WhatsApp undeliverable / opted out / blocked, or AI replies off for the channel or the
  lead's source (Settings > Auto-Reply): nothing sent, nothing recorded, tried again next minute.
- Text or AI past the 24-hour window: the step's backup template, else a `skipped_window` row.
- Templates only from a healthy number within its limits (SenderPicker, lead's own number first);
  none free = try again in 10 minutes, no row. A template that isn't APPROVED waits.
- A step 24 hours or more in never goes to someone who already bought (`converted_at`), and at most
  one such step reaches a lead per IST day.
- Skip if Booked (booked_at or converted_at) / Lost (lost_at), per follow-up: no row, the ladder
  just stops for that cycle.

Changed, as asked: no 10 AM-8 PM Mon-Sat window (any day; quiet hours only); starts over when the
lead writes; ladder per follow-up.

Copied from the 24-hour section: daily limit per lead (IST day, sent + backup-sent rows across all
lead-reply follow-ups); never while the team has taken over (`ai_enabled` false,
`needs_human_attention`, or an open `chat_handovers` row with status `pending`) or while an intake
(booking/payment) is in progress. These hold: no row, tried again later.

My calls (stated to the user):
- A lead matching several follow-ups gets only the newest one (top of the list).
- A ladder "cycle" starts at the lead's `last_inbound_at`. A lead who never wrote starts at
  `created_at`, but only for form sources (Instant forms, JustDial, IndiaMART, Website / API), so
  uploading a list never starts follow-ups by itself.
- Only cycles that start after the follow-up was switched on count (`enabled_at`), so switching one
  on never chases old leads.
- AI-written steps reuse `generate_silence_nudge` with the Business hours block added
  (`include_open_hours=True`; the silence nudge itself keeps calling it without).

## Lead sources (11 keys)

`whatsapp` (WhatsApp chat, no ad), `meta_ads` (chat from a Meta ad: `ad_campaign_id` whose
`ad_campaigns.platform` is not `google`), `google_ads` (platform `google`), `instant_forms`
(`meta_form`), `instagram`, `facebook`, `telegram`, `justdial`, `indiamart`, `website`
(`website`, `api`, `store`), `upload`. Anything else (manual, qr) is only matched by "every source"
(empty list). Ad wins over channel, as before.

## Data (migration 355)

- `lead_reply_followups`: id, tenant_id, name, enabled, enabled_at, target_segments jsonb,
  target_sources jsonb, target_group_id (customer_groups, ON DELETE SET NULL), stop_on_booked,
  stop_on_lost, steps jsonb, created_at, updated_at. RLS on, no policies (service role only).
- `lead_reply_followup_sends`: id, tenant_id, followup_id (ON DELETE CASCADE), lead_id (ON DELETE
  CASCADE), step_index, cycle_at, status (sent / sent_fallback / failed / skipped_window), reason,
  what, day_step, created_at.
- The one live `inbound` step (kelirsm, 24 h, Meta Ads, template) becomes a follow-up with one step;
  `inbound` steps are deleted and `inbound` leaves `reengagement_steps_type_check`.
- Settings in `app_settings`: `lead_reply_quiet_enabled` (true), `lead_reply_quiet_start` (21:00),
  `lead_reply_quiet_end` (09:00), `lead_reply_daily_cap` (3, 1-10).

The engine runs inside the existing every-minute `reengagement-rules` job (no new job).

## API contract (`/api/v1/lead-reply-followups`)

GET `/` (leads.view) -> `{"data": [FollowUp], "settings": Settings}`, newest first.

```
FollowUp = {id, name, enabled, target_segments: ("A"|"B"|"C"|"D")[], target_sources: SourceKey[],
            target_group_id: string|null, stop_on_booked: bool, stop_on_lost: bool,
            steps: Step[], sent_count: int, created_at: iso}
Step     = {delay_minutes: int, message_type: "ai"|"text"|"template", message_content: string|null,
            template_name: string|null, template_variables: string[]|null,
            fallback_template_name: string|null, fallback_template_variables: string[]|null}
Settings = {quiet_enabled: bool, quiet_start: "HH:MM", quiet_end: "HH:MM", daily_cap: int}
```

POST `/` and PUT `/{id}` (leads.manage), body = FollowUp without id/sent_count/created_at ->
FollowUp. DELETE `/{id}` -> `{"deleted": true}`. PUT `/settings` body Settings -> Settings.
GET `/{id}/history?page=1` (leads.view) ->
`{"data": [Row], "total": int, "page": int, "per_page": 25}`, newest first, where
`Row = {id, lead_id, lead_name, lead_phone, lead_segment, source_label, step_number, what, status,
reason, sent_at}`.

400 `detail` messages are plain words: name missing; 1-5 steps; each wait 1 minute to 30 days;
"Step N goes 24 hours or more after the lead's last message, so it needs an approved template";
"Step N needs a message"; "Step N: pick an approved template"; "Pick at least one lead type";
unknown source; group not yours.

## Left to the builder

Exact component split, the dropdown component, Open chat link target, test layout.
