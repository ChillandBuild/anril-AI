# Journeys engine, step 1: the engine core (backend only)

Written 20 Dec 2026. The design and mockups are on the whiteboard "Anril customer journey + Journeys engine"
(https://claude.ai/artifact/AJVunvaswKzvKCJggmXWrW). This file is step 1 of the build order there.

## What Prem has decided

- **Option A:** a new Journeys page in place of today's Automations list. The page itself is step 2.
- **Journeys have their own daily limit per customer** (20 Dec; follow-ups keep theirs unchanged). Each
  business sets the number, default 3. Only journey steps are held by it.
- **Message hours:** journeys use the existing "Messages go out" setting (`services/message_hours.py`).
  No new quiet-hours setting.
- **Who can edit:** by role, with new `journeys.view` / `journeys.manage` permissions.
- **Not in this step:** "asked the price" is customizable and comes in step 4. The birthday date comes
  from staff, an import or the AI asking, also step 4.

## What step 1 ships, in one paragraph

Three tables, one every-minute job, a daily limit for journeys, two booking hooks (Came and Didn't come),
and the API that step 2's screen will use. Nothing reaches a customer until an owner creates a journey and
turns it on, and with no screen yet, only the API can do that. So deploying step 1 changes nothing for
customers. Today's follow-ups and their limit stay exactly as they are (Prem, 20 Dec).

## How it's built: grow the follow-up engine Anril already has

Anril already runs two step engines: Lead Reply follow-ups (`services/lead_reply_followups.py`,
migration 355) and campaign follow-ups (`services/campaign_followups.py`). Their shared pieces are in
`services/followup_clock.py`. Between them they already have the following:

- 1–5 steps, each with a wait;
- text, AI or template messages, with a fallback template outside the 24-hour window (`_deliver`);
- the number picked through `reengagement_service.send_followup_template`;
- the message-hours check;
- a daily cap (`lead_reply_daily_cap`, default 3);
- the "team has taken over" check (`_team_has_it`);
- the do-not-message check (`automation_guards.lead_blocks_automated_outbound`);
- plain words for every reason (`followup_clock.reason_words`).

Journeys reuse all of that. What's new is a journey's starts (events, not "the lead went quiet"), the
per-customer run that remembers where each person is, and the version snapshot.

## A. Migration `408_journeys.sql` (and `undo/408_journeys_undo.sql`)

408 is free on origin/main and live: 404 and 405 are used live by another session's companion work, and
407 is Set up templates. Check again right before applying. The migration is add-only, with RLS on and no
policies (service key only, like 355).

```sql
journeys (
  id uuid pk default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  name text not null check (char_length(name) between 1 and 80),
  trigger text not null check (trigger in ('booking_came','booking_no_show')),
  trigger_filter jsonb not null default '{}',      -- {"service_ids": [...]} ; empty = all
  steps jsonb not null default '[]',               -- 1-5 steps, shape below, validated by the API
  stop_on_reply boolean not null default false,    -- off by default: "All good" must not end an after-visit journey
  stop_on_booked boolean not null default true,
  enabled boolean not null default false,
  version int not null default 1,
  created_by uuid, created_at timestamptz default now(), updated_at timestamptz default now(),
  unique (tenant_id, name)
)
journey_runs (
  id uuid pk, tenant_id uuid not null (fk tenants, cascade),
  journey_id uuid not null references journeys(id) on delete cascade,
  journey_version int not null,
  steps jsonb not null,                            -- the steps as they were when this run started
  lead_id uuid references leads(id) on delete cascade,   -- null only for a test run
  ref_id uuid,                                     -- the booking that started it
  test_phone text,                                 -- set only for a test run
  started_at timestamptz not null, next_index int not null default 0,
  next_at timestamptz,                             -- when the next step is due (never moved by a hold)
  hold_until timestamptz,                          -- daily limit / message hours: don't look again before this
  status text not null check (status in ('running','finished','stopped')),
  stop_reason text, created_at, updated_at
)
unique index journey_runs_once on journey_runs (journey_id, lead_id, ref_id) where test_phone is null
index journey_runs_due on journey_runs (next_at) where status = 'running'
journey_sends (
  id uuid pk, tenant_id, run_id uuid not null references journey_runs(id) on delete cascade,
  journey_id uuid, lead_id uuid, step_index int not null,
  status text check (status in ('sent','sent_fallback','failed','skipped','waiting')),
  reason_code text, reason text, what text, meta_message_id text,
  created_at, updated_at, unique (run_id, step_index)
)
```

**Step shape:** the same keys as a Lead Reply follow-up step, so the existing delivery code works
unchanged, plus three new keys:

```json
{"wait_minutes": 1440, "message_type": "text|template|ai", "message_content": "...",
 "template_name": "...", "template_variables": [], "fallback_template_name": "...",
 "fallback_template_variables": [], "can_wait": true,
 "skip_if_sent": {"template_name": "feedback_ask", "hours": 48}}
```

- The first step's wait counts from the trigger; each later wait counts from the step before. The
  longest wait is 400 days, so a 6-month recall fits.
- `can_wait: false` marks a time-critical step (before an appointment). It ignores message hours and the
  daily limit, but still counts towards the limit.

## B. `backend/app/services/daily_limit.py`: the journeys' daily limit (new)

Journeys get their own limit, separate from the follow-ups' `lead_reply_daily_cap` (Prem, 20 Dec). Each
business sets its own number. Only journey steps are held by it; nothing else reads it.

```python
CAP_KEY = "journey_daily_cap"      # new setting, read with config_dynamic.get_setting like lead_reply_daily_cap
DEFAULT_CAP, MAX_CAP = 3, 10       # same default and ceiling as the follow-ups' limit

def cap(tenant_id: str) -> int
def set_cap(tenant_id: str, value: int) -> int          # clamps 1..MAX_CAP; PUT /journeys/settings
def ist_day_start(now: datetime) -> datetime
def automatic_sent_today(db, tenant_id: str, lead_id: str, now: datetime) -> int
```

`automatic_sent_today` counts `messages` rows with all of these:
- this tenant and lead;
- `direction='outbound'`;
- `created_at >= ist_day_start`;
- `sent_by_user_id is null`, so not typed by staff (`services/actor.py` sets it);
- `reply_source` null or not in `('ai','knowledge')`, so not the AI answering the customer.

It uses the existing index `idx_messages_lead_outbound_created`. The count includes broadcasts, booking
reminders, order messages, Auto-Messages, follow-ups, the star request and journeys, because each of them
writes a chat row. So a journey step waits for tomorrow when the customer has already had the limit's
worth of automatic messages today from anything. Other senders are never held by it.

**Known gap:** payment messages sent from `services/deals.py` write no chat row, so they aren't counted.

## C. `backend/app/services/journeys.py`: definitions (new)

```python
TRIGGERS = {"booking_came": "A booking is marked Came", "booking_no_show": "A booking is marked Didn't come"}
MAX_STEPS, MAX_WAIT_MINUTES = 5, 400 * 24 * 60

class JourneyError(ValueError)                                   # plain words for the owner
def validate(payload: dict) -> dict                              # cleaned journey, or JourneyError
def list_journeys(db, tenant_id: str) -> list[dict]              # each with running / finished counts
def get_journey(db, tenant_id: str, journey_id: str) -> dict     # 404 if another tenant's
def create_journey(db, tenant_id: str, payload: dict, user_id: str | None) -> dict
def update_journey(db, tenant_id: str, journey_id: str, payload: dict) -> dict   # version+1 only if steps change
def delete_journey(db, tenant_id: str, journey_id: str) -> None  # its runs and history go too
```

## D. Follow-ups: no change (Prem, 20 Dec)

Lead Reply and campaign follow-ups keep their own `lead_reply_daily_cap`, counting follow-ups only, as
today. `lead_reply_followups.wait_reason` is not touched. Moving them to a shared count is a later
decision, not part of this build.

## E. `backend/app/services/journey_runs.py`: runs (new)

```python
SLACK = timedelta(days=2)
def start_for_event(db, tenant_id: str, lead_id: str | None, trigger: str, ref_id: str,
                    service_id: str | None = None, at: datetime | None = None) -> int   # never raises
def start_test(db, tenant_id: str, journey_id: str, phone: str) -> dict
def stop_run(db, tenant_id: str, run_id: str, reason: str = "stopped_by_team") -> bool
async def process_due(db=None, now: datetime | None = None) -> int
def check(db, tenant_id: str, run: dict, lead: dict, step: dict, now: datetime) -> tuple[str, str, datetime | None] | None
    # ("stop"|"wait"|"skip", reason_code, wait_until) or None = send now
```

`check` runs in this order, and the first match wins:

1. The journey is now off or deleted → stop, `journey_off`.
2. `lead_blocks_automated_outbound(lead)` → stop (`opted_out` / `blocked` / `no_phone` / `unreachable`).
3. `ai_replies_allowed_for_lead(db, tenant, "whatsapp", lead_id)` is false → wait, `ai_off`. It works
   out the lead's source and the Meta-ad row for us, and it keeps the auto-reply tripwire test passing.
4. `stop_on_reply` (off unless the journey turns it on) and `leads.last_inbound_at > run.started_at` →
   stop, `replied`.
5. `stop_on_booked` and a booking for this lead created after `started_at` → stop, `booked`.
6. `_team_has_it(db, lead)` returns `"team"` → stop, `taken` (the whiteboard's rule;
   `followup_clock.ROUND_ENDERS` already treats `taken` as an end). It returns `"intake"` (a booking or
   payment is in progress) → wait, `intake`. Never stop a journey because the customer is paying.
7. `skip_if_sent`: a `messages` row with that `template_name` for this lead within N hours → skip this
   step and go on to the next.
8. Due more than SLACK (2 days) ago, measured from `next_at`, which holds never move (for example the
   server was down, or the limit held it two days running) → skip, `expired`, and go on.
9. `can_wait` and `automatic_sent_today >= cap` → hold: `hold_until` = the next IST day start.
10. `can_wait` and not `may_send_now(hours)` → hold: `hold_until` = `next_send_time(hours)`.

The job picks runs with `next_at <= now` and (`hold_until` is null or `<= now`), so a held run isn't
re-checked every minute.

After the checks, delivery reuses `lead_reply_followups._deliver`, renamed to a public `deliver_step`
with the old name kept as an alias. Two small changes go into the shared code:

- It gains a `reply_source` argument, default `"reengagement"` so follow-ups are unchanged. Journeys
  pass `"journey"`, so their chat rows say where they came from and count in the daily limit.
- `reengagement_service.send_followup_template` hardcodes `"reengagement"` today, so it gets the same
  argument.

Delivery writes one `journey_sends` row and moves the run on: next step at "sent time + its wait", or
`finished`, and `hold_until` is cleared. A wait updates the step's `waiting` row in place, through
`followup_clock.record_wait`.

A test run has no customer, so it sends templates with sample values through
`meta_cloud.send_template_message`, the same path as the Auto-Messages preview send
(`auto_messages.py:534`). Every wait becomes 1 minute, and only `test_phone` gets messages. Text steps
are sent only if the 24-hour window is open with that phone; otherwise the step is skipped with that
reason. AI steps are skipped with "AI steps run only for real customers".

**No double sends:** the task uses `_one_at_a_time` (already in `queue/tasks.py`), so only one copy runs.
The `journey_sends` unique (run_id, step_index) is a second lock. As with Auto-Messages, a step that went
out but whose row could not be written is remembered in memory and never sent again.

**Hooks**, each wrapped so a journey problem never blocks the booking:
- `services/bookings.py::mark_came` (async) calls `await asyncio.to_thread(start_for_event, ...,
  "booking_came", booking.id, service_id=booking.service_id)` after `_came_sync`. Nothing else in the code
  sets `came` or `no_show` (checked), so these two hooks catch every case.
- `mark_no_show` calls the same with `"booking_no_show"`.
- A booking with no `lead_id` starts nothing.
- `mark_came` can run twice on one booking (to retry the order), and the unique index makes the second
  start a no-op.

## F. Routes: `backend/app/routes/journeys.py`, prefix `/api/v1/journeys` (new, registered in `main.py`)

The auth dependency is the same as in `routes/auto_messages.py` (`require_permission(...)`), and the
tenant always comes from the session, never the body.

| Method + path | Permission | Does |
|---|---|---|
| GET `` | journeys.view | list with counts |
| GET `/triggers` | journeys.view | the starts and their words |
| POST `` | journeys.manage | create (starts off) |
| PATCH `/{id}` | journeys.manage | edit, turn on or off |
| DELETE `/{id}` | journeys.manage | delete, with its runs |
| POST `/{id}/test` | journeys.manage | test run to a phone; 5 a minute per tenant, 20 a day (audit log, last 4 digits only, as the Auto-Messages preview does) |
| GET `/{id}/runs` | journeys.view | who is in it, where they are, history |
| POST `/runs/{run_id}/stop` | journeys.manage | stop it for one customer |
| GET `/settings` | journeys.view | the journeys' daily limit |
| PUT `/settings` | journeys.manage | change it (1–10) |

`services/rbac.py` gets `journeys.view` / `journeys.manage` in the "Messaging" group. They're given to the
same roles that have the Auto-Messages pair today.

## G. Job: `backend/app/queue/tasks.py`

A new periodic task `journeys`, every minute, on queue `messages`, calling `journey_runs.process_due()`.
The docstring count and `tests/test_queue_tasks.py` (64 → 65) are updated to match.

## H. Tests, each written first and seen failing

- `tests/test_daily_limit.py`
  - `test_counts_broadcast_booking_reminder_and_followup_rows`
  - `test_ignores_staff_typed_and_ai_chat_replies`
  - `test_counts_from_ist_midnight`
  - `test_journey_cap_defaults_to_3_and_clamps_1_to_10`
  - `test_journey_cap_is_separate_from_lead_reply_daily_cap`
- `tests/test_journeys_validate.py`
  - `test_valid_journey_is_cleaned`
  - `test_rejects_unknown_trigger`
  - `test_rejects_zero_or_six_steps`
  - `test_rejects_wait_over_400_days`
  - `test_template_step_needs_template_name`
  - `test_changing_steps_bumps_version_renaming_does_not`
- `tests/test_journey_runs.py` uses the fake Supabase from `tests/test_lead_reply_followups.py`:
  - `test_came_starts_one_run_per_enabled_matching_journey`
  - `test_came_twice_starts_one_run`
  - `test_service_filter_limits_starts`
  - `test_disabled_journey_starts_nothing`
  - `test_booking_without_lead_starts_nothing`
  - `test_start_never_raises_when_db_fails`
  - `test_due_step_sends_and_schedules_next`
  - `test_last_step_finishes_run`
  - `test_run_keeps_its_steps_after_edit`
  - `test_turned_off_journey_stops_runs`
  - `test_opted_out_stops_run`
  - `test_reply_after_start_stops_run_only_when_turned_on`
  - `test_intake_in_progress_waits_not_stops`
  - `test_held_run_is_not_rechecked_before_hold_until`
  - `test_journey_chat_rows_say_journey_and_followups_still_say_reengagement`
  - `test_new_booking_stops_run`
  - `test_team_takeover_stops_run`
  - `test_skip_if_sent_skips_step_and_continues`
  - `test_daily_cap_holds_until_next_ist_day`
  - `test_outside_message_hours_holds`
  - `test_cant_wait_step_ignores_hours_and_cap_but_counts`
  - `test_closed_window_uses_fallback_else_skips`
  - `test_ai_replies_off_waits`
  - `test_expired_step_is_skipped`
  - `test_test_run_shortens_waits_and_sends_only_to_test_phone`
- `tests/test_journeys_routes.py`
  - `test_view_can_list_but_not_create`
  - `test_manage_can_create_edit_delete`
  - `test_other_tenants_journey_is_404`
  - `test_test_send_limited_5_a_minute_20_a_day`
  - `test_stop_run_ends_it`
  - `test_view_can_read_limit_only_manage_can_change_it`
- Existing tripwires must stay green: `test_auto_reply_off.py` (journey_runs calls `ai_replies_allowed`)
  and `test_queue_tasks.py`.

## I. Who builds what, and the checks

- Claude (the planner) writes the migration, RLS, routes and auth, and the hooks, which can't be handed
  down.
- A Sonnet worker could write `journeys.validate` and its tests from this spec, and Claude reviews the
  diff.
- Then `/code-review`, `/simplify`, `/security-review` (new routes that read `tenant_id`, plus RLS) and
  the security checklist.
- Then `PYTHONUTF8=1 python -m pytest` and the frontend checks (no frontend change in this step).
- The migration goes live only on Prem's yes. There's no push until Prem says so.

**Cost:** no paid API calls to build. In use, AI steps use the plan's existing AI quota, and each test send
is one WhatsApp template to the owner's own number (Meta's per-message fee, under ₹1).

## J. Review: how this plan could be wrong, and what changed because of it

1. **The whiteboard said there was no engine, which was wrong.** Lead Reply and campaign follow-ups are
   one. → Reuse their delivery, reasons and waiting rows, with the same step shape, so there's no second
   sender.
2. **The whiteboard said there was no daily cap, which was wrong.** `lead_reply_daily_cap` exists, default
   3, counting follow-ups only. → Follow-ups keep it untouched. Journeys get their own setting with the
   same default of 3, so no live business sees a change.
3. **Send logs can't tell automatic messages apart:** 548 template sends in the last 30 days carry no
   source. → Count chat rows that weren't typed by staff and aren't AI answers. The known gap (payment
   messages) is written down in B.
4. **A can't-wait step blocked by the daily cap would arrive late,** the same problem as message hours. →
   `can_wait: false` skips both checks but still counts.
5. **`mark_came` runs twice when the order is retried,** which would give two runs. → The unique index.
6. **The team takes over:** follow-ups wait, but the whiteboard says stop. → Stop (`taken` is already a
   round-ender). Waiting would send stale messages days later.
7. **A 6-month wait outlives edits.** → Runs keep their own steps (versions). Turning a journey off stops its
   runs at their next due time.
8. **Bookings can have no lead.** → Skip, never crash. The booking action never fails because of a journey.
9. **Deploy risk:** with no screen, nothing sends, and with D dropped nothing live changes on deploy.
10. **"Replied" would have ended long journeys.** With `stop_on_reply` on by default, a customer tapping
    "All good" on step 1 would have cancelled the 6-month recall. → Off by default; a journey such as
    Didn't come turns it on.
11. **"Team has it" also covers "a payment is in progress"** (`_team_has_it` returns `intake`). Stopping
    on that would end the journey just because the customer was paying. → `intake` waits and only `team`
    stops.
12. **A hold that moves the due time never expires,** and re-checking every held run each minute wastes
    work. → A separate `hold_until`; `next_at` stays the true due time, and expiry is measured from it.
13. **Journey messages would have been logged as "reengagement",** because the shared template sender
    hardcodes it. → A `reply_source` argument, default unchanged.
14. **Test runs have no customer, so the follow-up sender can't be used for them.** → The Auto-Messages
    preview path (`send_template_message`).
15. **Two copies of the job could send one step twice.** → `_one_at_a_time`, plus the unique row as a
    second lock.
16. **Still open, not decided here:** deleting a journey deletes its history. A soft "archive" can come in
    step 2 if Prem wants reports kept.
