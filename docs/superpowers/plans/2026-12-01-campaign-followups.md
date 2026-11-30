# Campaign Follow-ups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the flat Campaign Follow-up steps with named campaign follow-ups (one broadcast each, a clock, a 1-5 step ladder, History with reasons) run by their own engine, which wins over Lead Reply follow-ups.

**Architecture:** New tables `campaign_followups` + `campaign_followup_sends` (migration 358) and a new engine `services/campaign_followups.py` that reuses the Lead Reply engine's gates, sender and logger. It runs inside the every-minute `reengagement-rules` job before the Lead Reply engine, and the Lead Reply engine skips leads the campaign engine holds. New route `/api/v1/campaign-followups`. The frontend reuses the Lead Reply card pieces with a few new props.

**Tech Stack:** FastAPI + supabase-py (PostgREST), Procrastinate job, pytest with `tests/fake_supabase.FakeSupabase`; Next.js App Router + Tailwind, vitest.

**Spec:** `docs/superpowers/specs/2026-12-01-campaign-followups-design.md` (approved 2026-12-01). Mockup: https://claude.ai/artifact/7RubnyV918LBtndGFcK1J3. Lead Reply spec it builds on: `docs/superpowers/specs/2026-11-30-lead-reply-followups-design.md`.

## Global Constraints

- Customer-facing copy says "Anril", never "Aira".
- Backend tests: `cd backend && PYTHONUTF8=1 python -m pytest` (never bare `pytest`; no xdist installed, run files directly while iterating).
- Frontend verify = `npx tsc --noEmit` AND `npx next lint` AND `npx vitest run` (all three).
- No git commit and no push: leave every change uncommitted; the user commits. Each task's last step is "stop for review", not a commit.
- Migrations, and the engine's hold/claim logic, are done by the planner (Opus), never delegated.
- "Within 24 hours (any text)" (silence nudge) and "Campaign reply, no order" keep their behaviour. Only shared helpers they call may change, and only as stated below.
- Quiet hours and daily limit reuse the existing keys `lead_reply_quiet_enabled`, `lead_reply_quiet_start`, `lead_reply_quiet_end`, `lead_reply_daily_cap`. No new setting keys.
- Limits: 1-5 steps; each wait 1 minute to 30 days (`MAX_DELAY_MINUTES = 43200`); a step whose total from the clock start is ≥ 1440 minutes must be a template; switch-on/expiry slack = 2 days (`SLACK`).
- UI sizes match the current Lead Reply card: card header `px-3.5 py-1.5`, `SwitchPill size="sm"`, name `text-sm`, header buttons `h-7 px-2.5 text-[13px]`, "+ New follow-up" `h-8 px-3 text-xs`.
- History has NO Type and NO Source column.

## Review Focus

1. A broadcast to more than 1,000 people: every recipient past row 1,000 is followed up (recipients are paged). Test in Task 4.
2. A lead who got two broadcasts, each with a follow-up, while the older ladder is mid-way: the older one keeps her. A new follow-up on an old broadcast steals nobody and sends nothing. Test in Task 4.
3. A lead replies during a "broadcast"-clock ladder. Lead Reply sends nothing while it runs, and afterwards it doesn't chase that reply, only her next message. Test in Task 5.
4. Changing an enabled follow-up's broadcast to one from last month, or switching an old follow-up back on: nobody gets a message. Tests in Tasks 3 and 6.
5. WhatsApp accepts a template, then the chat-row insert fails ("Server disconnected"): History says sent and it is never sent twice. Test in Task 2.

---

### Task 1: Migration 358 (tables + copy) — planner

**Files:**
- Create: `backend/supabase/migrations/358_campaign_followups.sql`
- Create: `backend/supabase/migrations/undo/358_campaign_followups_undo.sql`

**Interfaces:**
- Produces: tables exactly as the spec's "Data" section.
  - `campaign_followups`:
    - `clock text not null check (clock in ('broadcast','last_reply'))`
    - `after_done text not null default 'hand_back' check (after_done in ('hand_back','restart'))`
    - `broadcast_id uuid not null references scheduled_broadcasts(id) on delete cascade`
    - plus the Lead Reply columns.
  - `campaign_followup_sends`:
    - The Lead Reply sends columns, plus `meta_message_id text`.
    - `unique (followup_id, lead_id, cycle_at, step_index)`.
    - Indexes on `(tenant_id, lead_id, created_at)` and `(followup_id, created_at desc)`.
  - RLS on both, no policies.

- [ ] **Step 1:** Write 358, modelled on `355_lead_reply_followups.sql`. The copy block does this:
  - Turn each `reengagement_steps` row with `type='broadcast'` into a follow-up with these values:
    - name `<template_name> · <fire_at::date as 'DD Mon'>`
    - `clock='broadcast'`
    - one step: `delay_minutes = delay_hours*60` and the step's message fields, with `freeform` → `text`
    - the step's segments, sources (`organic`→`whatsapp`, `csv`→`upload`), group, stops
    - `enabled_at = now()`
  - Copy its `reengagement_logs` into sends: `step_index 0`, `cycle_at` = that lead's earliest `broadcast_recipients.created_at` for the broadcast, plus status, reason and `created_at = sent_at`. Use `on conflict do nothing`.
- [ ] **Step 2:** Write the undo (drop both tables).
- [ ] **Step 3:** Apply live with Supabase MCP `apply_migration`. Then check with `execute_sql` that kelirsm has 2 follow-ups and 24 + 33 send rows.
- [ ] **Step 4:** Stop for review.

### Task 2: Shared pieces in the Lead Reply engine (behaviour unchanged for Lead Reply)

**Files:**
- Modify: `backend/app/services/lead_reply_followups.py` (`_deliver`, `_log`, `_already_logged`, `_sent_today`, `_send_step`)
- Modify: `backend/app/services/reengagement_service.py:373-441` (`send_followup_template`)
- Test: `backend/tests/test_lead_reply_followups.py`

**Interfaces:**
- Produces, in `app.services.lead_reply_followups`:
  - `async _deliver(db, tenant_id, lead, step, window_open) -> tuple[str|None, str|None, str|None, str|None]`: (status, reason, what, meta_message_id). The status is None when it must wait.
  - `must_wait(db, tenant_id: str, fu: dict, lead: dict, key: str, day_step: bool, settings: dict, now: datetime) -> bool`: the gates now at the top of `_send_step`, unchanged in meaning (blockers, AI replies off, stopped, converted on a day step, team has it, daily limit / one day-step per IST day).
  - `sent_today(db, tenant_id, lead_id, now) -> list[dict]`: rows `{id, day_step}` from BOTH `lead_reply_followup_sends` and `campaign_followup_sends` with status in `SENT_STATUSES` since the IST day start. It replaces `_sent_today`.
  - `_log(db, row: dict, table: str = "lead_reply_followup_sends") -> None`; `_UNLOGGED` keys become `(table, followup_id, lead_id, cycle_at, step_index)`.
  - `_already_logged(db, followup_id, lead_id, cycle, step_index, table="lead_reply_followup_sends") -> bool`.
- Produces, in `reengagement_service`: `send_followup_template` returns the sid even if the `messages` insert after the send raises. It logs the error and doesn't re-raise.

- [ ] **Step 1: Write the failing tests**
  - `test_template_accepted_then_chat_row_fails_counts_as_sent`: patch `send_template_message` to return `{"messages":[{"id":"wamid.x"}]}`, and make the fake `messages` insert raise `Exception("Server disconnected")`. Assert one `lead_reply_followup_sends` row with `status == "sent"`. A second `process_due` sends nothing more.
  - `test_text_accepted_then_chat_row_fails_counts_as_sent`: the same for a text step through `send_whatsapp`.
  - `test_daily_limit_counts_campaign_sends`: put 3 `campaign_followup_sends` rows (`status "sent"`, today) for the lead, with cap 3. Assert the Lead Reply step doesn't send and writes no row.
- [ ] **Step 2:** Run `PYTHONUTF8=1 python -m pytest tests/test_lead_reply_followups.py -q`. The new tests should FAIL.
- [ ] **Step 3:** Implement the interfaces above. `_send_step` calls `must_wait` and `sent_today`, and ignores the 4th tuple item.
- [ ] **Step 4:** Run the same file plus `tests/test_reengagement_stops.py tests/test_followup_day_steps.py`. All should PASS.
- [ ] **Step 5:** Stop for review.

### Task 3: Campaign engine, pure round planning — planner

**Files:**
- Create: `backend/app/services/campaign_followups.py` (pure part)
- Test: `backend/tests/test_campaign_followups.py`

**Interfaces:**
- Produces:
```python
CLOCKS = ("broadcast", "last_reply"); AFTER_DONE = ("hand_back", "restart")

@dataclass(frozen=True)
class Round:
    cycle_at: datetime
    next_index: int | None       # None = every step handled
    due_at: datetime | None      # when next_index is due
    live: bool                   # counts, not finished, not expired (now <= due_at + SLACK)
    ended_at: datetime | None    # finished: last row's created_at; expired: due_at; else None

def round_start(clock: str, sent_at: datetime, last_inbound_at: datetime | None) -> datetime
def plan_round(fu: dict, sent_at: datetime, last_inbound_at: datetime | None,
               rows: list[dict], now: datetime) -> Round | None
```
- `rows` = this follow-up's send rows for one lead, all rounds: `{step_index, cycle_at, created_at}`.
- `plan_round` returns None when the round doesn't count, or when `clock == "last_reply"`, `after_done == "hand_back"` and an earlier round already has a row for the last step.
- The round counts when `cycle_at + steps[0].delay_minutes >= enabled_at - SLACK`.
- `next_index` = max `step_index` in this round + 1. The step before = `cycle_at` (k = 0), else that row's `created_at`. `due_at` = step before + `steps[k].delay_minutes`.

- [ ] **Step 1: Write the failing tests** (all pure, no DB):
  - `test_broadcast_clock_ignores_replies`: `round_start("broadcast", S, S+1h) == S`.
  - `test_last_reply_clock_uses_the_later_of_broadcast_and_reply`: `round_start("last_reply", S, S+1h) == S+1h`; with `None` == S; with `S-1d` (wrote before the broadcast) == S.
  - `test_step_one_due_its_wait_after_the_clock`: 2-step fu (60, 120 min), no rows → `next_index 0`, `due_at == cycle+60m`, `live`.
  - `test_next_step_waits_from_the_step_before`: one row for step 0 created at T → `next_index 1`, `due_at == T+120m`.
  - `test_all_steps_handled_is_finished`: rows for 0 and 1 → `next_index None`, `live False`, `ended_at` == the last row's `created_at`.
  - `test_old_broadcast_round_does_not_count`: `enabled_at = now`, `sent_at = now-10d`, wait 60 → `None`.
  - `test_round_due_shortly_before_switch_on_counts`: `sent_at = enabled_at - 1d`, wait 60 → a live Round, due already.
  - `test_expired_round_lets_go`: `due_at = now - 3d` → `live False`, `ended_at == due_at`.
  - `test_new_reply_starts_a_new_round_with_restart`: a finished earlier round and a new `last_inbound_at` → `next_index 0`.
  - `test_hand_back_never_starts_a_second_round`: the same with `hand_back` → `None`.
- [ ] **Step 2:** Run `PYTHONUTF8=1 python -m pytest tests/test_campaign_followups.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement. Import `SLACK`, `_ts` and `offsets` from `lead_reply_followups`.
- [ ] **Step 4:** Run again. Expected: PASS.
- [ ] **Step 5:** Stop for review.

### Task 4: Campaign engine, the run — planner

**Files:**
- Modify: `backend/app/services/campaign_followups.py`
- Test: `backend/tests/test_campaign_followups.py`

**Interfaces:**
- Consumes: Task 2 (`must_wait`, `_deliver`, `_log(table=...)`, `_already_logged(table=...)`, `read_settings`, `in_quiet_hours`, `_window_open`, `_LEAD_COLUMNS`), Task 3 (`plan_round`).
- Produces:
  - `async process_due(db=None) -> int`: enabled follow-ups newest first, grouped by tenant, with a per-tenant try/except as in Lead Reply.
  - `campaign_holds(db, tenant_id: str, now: datetime) -> dict[str, datetime | None]`: lead_id → `None` (held) or `ended_at` (released at). A lead is listed when an enabled follow-up has a counting round for her that matches its filters. A stopped lead (Booked/Lost) gets `ended_at = now`.
  - `_recipients(db, tenant_id, broadcast_id) -> dict[str, datetime]`: lead_id → her earliest `broadcast_recipients.created_at`, with `send_status = 'sent'`, paged.
- Claim rule: per tenant, newest follow-up first. A lead belongs to the first follow-up for which `plan_round(...)` is live and her lead type, source (`lead_sources.source_key`), group and stops match. A lead who is claimed is skipped by older follow-ups.
- Send: when `now >= due_at`, `day_step = offsets(steps)[k] >= WINDOW_MINUTES`; `must_wait(...)` → skip. Then `_already_logged(..., table="campaign_followup_sends")` → skip. Then `_deliver(...)` and `_log(row | {"meta_message_id": sid}, table="campaign_followup_sends")`.

- [ ] **Step 1: Write the failing tests** (FakeSupabase, the patch fixture copied from `test_lead_reply_followups.py`, plus `scheduled_broadcasts` / `broadcast_recipients` rows):
  - `test_broadcast_clock_sends_step_one_its_wait_after_the_broadcast`
  - `test_last_reply_clock_waits_from_the_reply_and_restarts_on_a_new_one`
  - `test_non_replier_gets_backup_or_skipped_window_row` (text step, no reply within 24 h: backup → `sent_fallback`; no backup → `skipped_window`)
  - `test_older_follow_up_keeps_a_lead_mid_ladder` (Review Focus 2)
  - `test_new_follow_up_on_old_broadcast_sends_nothing` (Review Focus 4)
  - `test_reaches_recipients_past_the_first_1000` (1,001 recipients; Review Focus 1)
  - `test_quiet_hours_and_daily_limit_shared_with_lead_reply` (2 Lead Reply sends today + cap 2 → no campaign send)
  - `test_sent_row_stores_the_whatsapp_message_id`
  - `test_holds_lists_live_and_released_leads` (`campaign_holds`: a live lead → None; finished → last row's time; a recipient filtered out by lead type → absent)
- [ ] **Step 2:** Run the file. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the file. Expected: PASS.
- [ ] **Step 5:** Stop for review.

### Task 5: Wiring: the job order, Lead Reply respects holds, old broadcast branch removed — planner

**Files:**
- Modify: `backend/app/services/reengagement_service.py` (`process_due_reengagements`, `_process_due_steps`: delete the `step["type"] == "broadcast"` branch and anything only it used)
- Modify: `backend/app/services/lead_reply_followups.py` (`_run_tenant`)
- Modify: `backend/app/routes/reengagement.py` (create_step accepts only `campaign_reply`)
- Test: `backend/tests/test_campaign_followups.py`, and port the broadcast-step tests in `test_automations_pauses.py`, `test_reengagement_stops.py`, `test_followup_day_steps.py` and `test_customers_batch_h.py`. Move a behaviour that `campaign_reply` shares (stops, pauses, day-step window) to a `campaign_reply` step. Delete a test that only covered broadcast-only behaviour now tested in `test_campaign_followups.py`.

**Interfaces:**
- `process_due_reengagements` order: `_process_due_steps` (campaign_reply), then `campaign_followups.process_due(db)`, then `lead_reply_followups.process_due(db)`.
- `lead_reply_followups._run_tenant` calls `campaign_followups.campaign_holds(db, tenant_id, now)` once. In the claim loop it skips a lead whose hold is `None`, and skips a lead whose cycle is older than her `ended_at`.

- [ ] **Step 1: Write the failing tests**
  - `test_lead_reply_waits_while_a_campaign_holds_the_lead`
  - `test_after_the_campaign_lead_reply_only_answers_newer_messages` (Review Focus 3: a reply during a broadcast-clock ladder → no Lead Reply send after it ends; a new message after the end → Lead Reply step 1 is due)
  - `test_job_runs_campaign_before_lead_reply` (call order through mocks)
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement and port the old tests.
- [ ] **Step 4:** Run the 6 files named above plus `test_lead_reply_followups.py`. Expected: PASS.
- [ ] **Step 5:** Stop for review.

### Task 6: API `/api/v1/campaign-followups`

**Files:**
- Create: `backend/app/routes/campaign_followups.py`; register it in `backend/app/main.py` next to `lead_reply_followups`.
- Modify: `backend/app/routes/lead_reply_followups.py` (`clean_steps(db, tenant_id, steps, origin: str = "the lead's last message")`: origin goes into the 24-hour message only)
- Test: `backend/tests/test_campaign_followups_api.py`

**Interfaces:**
- Consumes: `clean_steps`, `_check_group`, `svc.read_settings`, `send_reasons.explain(raw, code=...) -> {"kind","text"}`.
- Body: `CampaignIn(FollowUpIn)` adds `broadcast_id: str`, `clock: Literal["broadcast","last_reply"]` and `after_done: Literal["hand_back","restart"] = "hand_back"`. The 24-hour origin is "the broadcast" or "their last reply".
- Out: the Lead Reply `_out` keys plus `broadcast_id`, `broadcast_label`, `clock`, `after_done`.
  - `broadcast_label`: `"<template_name> · <d Mon, h:mm AM/PM IST of fire_at>"`, then `" · <N> people"` when `status == 'done'` (N = `result.sent`, `result` being a JSON string), or `" (scheduled)"` otherwise.
- `GET /broadcasts` → `{"data": [{"id","label"}]}`: the tenant's `scheduled_broadcasts` whose status isn't `cancelled` or `failed`, newest `fire_at` first, 100 at most.
- `PUT /{id}`: sets `enabled_at = now` when switched on, or when `broadcast_id` or `clock` changes while enabled.
- `GET /{id}/history?page=` → `{data, total, page, per_page: 25}`.
  - `Row = {id, lead_id, lead_name, lead_phone, step_number, what, status, why, sent_at}`.
  - `status`:
    - `failed` / `skipped_window` → `"not_sent"`, `why = explain(reason)["text"]`
    - `sent` / `sent_fallback` joined to `messages.meta_message_id`:
      - `read` / `delivered` → the same
      - `failed` → `"not_sent"`, `why = explain(delivery_error_title, code=delivery_error_code)["text"]`
      - else `"sent"`, `why None`.
- 400s: "Pick a broadcast" (missing or not yours); the Lead Reply messages for the rest.

- [ ] **Step 1: Write the failing tests:**
  - `test_create_and_list_newest_first_with_label`
  - `test_refuses_missing_or_foreign_broadcast`
  - `test_text_step_past_a_day_says_from_the_broadcast` (detail contains "after the broadcast")
  - `test_changing_broadcast_or_clock_resets_enabled_at`
  - `test_broadcasts_list_skips_cancelled`
  - `test_history_shows_meta_status_and_why` (`read`; Meta `131049` → not_sent with "Meta held it back" text; `skipped_window` → its reason)
  - `test_history_25_a_page`
  - `test_another_businesss_follow_up_is_not_found`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run, plus `test_lead_reply_followups.py`. Expected: PASS.
- [ ] **Step 5:** Stop for review.

### Task 7: Readers that list automations

**Files:**
- Modify: `backend/app/routes/auto_messages_sent.py` (add `_read_campaign_followups(db, tenant_id, since)` next to `_read_lead_reply_followups`, label `"<name> · Step N"`, and register it where the Lead Reply reader is)
- Modify: `backend/app/routes/customer_groups.py` (a group is "in use" when a `campaign_followups.target_group_id` points at it, under "Follow-ups")
- Modify: `backend/app/services/automation_list.py` (`_campaign_followups` entries like `_lead_reply_followups`)
- Modify: `backend/app/services/template_usage.py` (scan `campaign_followups.steps`)
- Modify: `backend/app/routes/operator.py` (`_ALL_TENANT_TABLES`: add `campaign_followup_sends`, `campaign_followups` before `reengagement_*`)
- Test: next to each existing Lead Reply reader test (`grep -rn lead_reply_followups backend/tests` lists them). Add one campaign case each.

- [ ] **Step 1:** Write one failing test per reader, mirroring its Lead Reply test.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Stop for review.

### Task 8: Frontend data layer

**Files:**
- Modify: `frontend/lib/api.ts` (types after `LeadReplyHistoryPage`, `campaignFollowUps` after `leadReplyFollowUps`)
- Create: `frontend/app/dashboard/leads/campaignLogic.ts`
- Test: `frontend/app/dashboard/leads/campaignLogic.test.ts`

**Interfaces:**
```ts
export type CampaignClock = "broadcast" | "last_reply";
export type CampaignAfterDone = "hand_back" | "restart";
export interface CampaignFollowUp extends LeadReplyFollowUp {
  broadcast_id: string; broadcast_label: string; clock: CampaignClock; after_done: CampaignAfterDone; }
export type CampaignFollowUpBody = Omit<CampaignFollowUp, "id" | "sent_count" | "created_at" | "broadcast_label">;
export interface CampaignHistoryRow { id: string; lead_id: string; lead_name: string | null; lead_phone: string | null;
  step_number: number; what: string | null; status: "sent" | "delivered" | "read" | "not_sent"; why: string | null; sent_at: string; }
export interface CampaignBroadcastOption { id: string; label: string }
api.campaignFollowUps = { list(): {data: CampaignFollowUp[]; settings: LeadReplySettings}, broadcasts(): {data: CampaignBroadcastOption[]},
  create(body), update(id, body), remove(id), history(id, page): {data: CampaignHistoryRow[]; total; page; per_page} }
```
- `campaignLogic.ts`:
  - `interface CampaignDraft extends FollowUpDraft { broadcastId: string; clock: CampaignClock; afterDone: CampaignAfterDone }`
  - `newCampaignDraft(seed?)`: name "New campaign follow-up", clock `last_reply`, afterDone `hand_back`, one step of 2 hours with "AI writes it", lead types A/B/C, stops on.
  - `campaignDraftFrom(fu)`
  - `campaignDraftToBody(draft, varsFor)`
  - `campaignProblem(draft): DraftProblem | null`: "Pick a broadcast" first, then `firstProblem`.
  - `CAMPAIGN_STATUS: Record<CampaignHistoryRow["status"], {label, cls}>`: Read / Delivered → `text-emerald-700`, Sent → `text-ink-secondary`, Not sent → `text-orange-700`.

- [ ] **Step 1:** Write the failing vitest cases:
  - the draft round-trip
  - "Pick a broadcast"
  - a past-24-hour step becomes a template in the body
- [ ] **Step 2:** Run `npx vitest run app/dashboard/leads/campaignLogic.test.ts`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run vitest and `npx tsc --noEmit`. Expected: PASS.
- [ ] **Step 5:** Stop for review.

### Task 9: Shared UI pieces get the props the campaign needs (Lead Reply looks identical)

**Files:**
- Create: `frontend/app/dashboard/leads/FollowUpSettingsStrip.tsx` (moved out of `LeadReplyFollowUps.tsx`)
- Modify: `frontend/app/dashboard/leads/LeadReplyFollowUps.tsx`, `LeadReplyLadder.tsx`, `LeadReplyWho.tsx`

**Interfaces:**
- `FollowUpSettingsStrip({ settings, saved, saving, canManage, onChange, onSave, howItRuns, windowText, capNote, quietTitle })`: the 4-cell strip exactly as it is today. Lead Reply passes its current strings.
- `type LadderOrigin = { top: string; after: string; pillAfter: string; backupLabel: string; reachNote?: string; footer?: string }`, exported from `leadReplyLogic.ts`.
  - `LEAD_REPLY_ORIGIN` = today's strings: top "The lead's last message", after "after the lead's last message", pillAfter "their last message", backupLabel "Backup template if quiet hours push it past 24 h".
  - `ReadLadder({ steps, origin = LEAD_REPLY_ORIGIN })` and `EditLadder({ steps, templates, onChange, origin = LEAD_REPLY_ORIGIN })`.
  - `reachNote` shows under the backup picker on AI/text steps; `footer` shows as the last node of the ladder.
- `EditWho({ ..., extra?: ReactNode })` renders `extra` right after Name. `ReadWho({ ..., extraRows?: {label: string; value: string}[] })` renders those rows first.

- [ ] **Step 1:** Implement (no new behaviour).
- [ ] **Step 2:** Run `npx tsc --noEmit`, `npx next lint` and `npx vitest run`. Expected: clean.
- [ ] **Step 3:** Take a Playwright screenshot of the Lead Reply tab (zzpreview route + `page.route` mocks, channel `chrome`) and compare it with the current one. It should be unchanged. Delete the preview route afterwards.
- [ ] **Step 4:** Stop for review.

### Task 10: Campaign Follow-up screens

**Files:**
- Create: `frontend/app/dashboard/leads/CampaignFollowUps.tsx`, `CampaignCard.tsx`, `CampaignWho.tsx`, `CampaignHistory.tsx`
- Modify: `frontend/app/dashboard/leads/LeadsClient.tsx:974-1007` (the Campaign tab renders `<CampaignFollowUps templates canManage />`; delete its Broadcast dropdown and that `ReengagementBuilder` use)
- Modify: `frontend/app/dashboard/settings/follow-ups/FollowUpStepsSection.tsx` (the broadcast tab renders `CampaignFollowUps`; the Broadcast dropdown stays only for `campaign_reply`)
- Modify: `frontend/app/dashboard/leads/ReengagementBuilder.tsx` (delete the `broadcast` mode entirely; `type` is only `"campaign_reply"`), `frontend/lib/api.ts` (drop `"broadcast"` from `ReengagementStep.type` if nothing else uses it)

**Interfaces:**
- Consumes: Tasks 8 and 9.
- Adds to `campaignLogic.ts`: `originFor(clock: CampaignClock, afterDone: CampaignAfterDone, stepCount: number):
  LadderOrigin`, with a vitest case: `originFor("broadcast", "hand_back", 2).after === "after the broadcast"` and
  its footer `"Ends after step 2. Replies don't restart it."`.
- Copy (exact, from the approved mockup):
  - Strip:
    - How it runs: "Each follow-up picks a broadcast. Step 1 waits from the broadcast or from the lead's last reply, each next step from the one before."
    - 24-hour window: "AI or your text reach only people who wrote in the last 24 h; the rest get the backup template. After 24 h: template only."
    - Cap note: "a day, shared with Lead Reply follow-ups"
    - Quiet title: "Quiet hours (IST) · shared"
  - List header: "Campaign follow-ups · N · newest first".
  - Ladder top: "The broadcast went out" / "Their last reply (or the broadcast, if they never replied)".
  - Ladder footer:
    - "Ends after step N. Replies don't restart it."
    - "After step N: back to Lead Reply follow-ups. If they reply before that, it starts over at step 1."
    - "After step N: waits, and starts over at step 1 every time they write."
  - Backup label: "Backup template for everyone else".
  - Reach note:
    - last reply: "People who replied get this. Anyone who never replied gets the backup, or nothing if there is none."
    - broadcast: "Only people who wrote to you in the last 24 h get this. Everyone else gets the backup, or nothing if there is none."
  - Who panel, editing: Broadcast (Select of `api.campaignFollowUps.broadcasts()`).
    - Clock starts: a 2-way segmented control, "When the broadcast was sent" / "The lead's last reply". Hints:
      - broadcast: "Counts from the moment the broadcast reached each person. Replies don't change it."
      - last reply: "Counts from their latest message. People who never replied count from the broadcast. A new message starts it over."
    - After the last step (only with last reply): "Back to Lead Reply" / "Start over each time". Hints:
      - hand back: "One round. When the last step has gone, their next messages go to your Lead Reply follow-ups."
      - start over: "Every new message starts this ladder again. Lead Reply follow-ups won't reach these people."
  - Read rows: Broadcast, Clock starts, After the last step (last reply only), then the Lead Reply rows.
  - History columns: # · Lead · Phone · Step · What went · Sent · Status · Why · Open chat →. It's one line per row. Why is truncated with the full text in `title`. 25 a page with the shared `Pagination`. "Open chat" goes to `/dashboard/conversations?lead=<id>`.

- [ ] **Step 1:** Implement.
- [ ] **Step 2:** Run tsc, lint and vitest. Expected: clean.
- [ ] **Step 3:** Take Playwright screenshots (desktop 1340 and phone 390) of the list, an open card, edit mode and History, using mocked API. Check them against the mockup, then delete the preview route.
- [ ] **Step 4:** Stop for review.

### Task 11: Cleanup migration (applied only after the deploy) and notes — planner

**Files:**
- Create: `backend/supabase/migrations/359_drop_broadcast_reengagement_steps.sql` and its undo.
  - The migration copies any `reengagement_logs` of broadcast steps not yet in `campaign_followup_sends` (`on conflict do nothing`).
  - It deletes `reengagement_steps` with `type='broadcast'`; their logs cascade.
  - It sets `reengagement_steps_type_check` to `('campaign_reply')`. It must run after 356.
- Modify: `.agents/context/subsystem-notes.md` (a "Campaign follow-ups" section under the Lead Reply one, ≤ 8,000 chars per heading block), `.agents/decisions/log.md` (a "2026-12-01 — Campaign follow-ups" entry, with the 358/359 index rows only if the table has no conflicting edit).

- [ ] **Step 1:** Write 359 and its undo. Do NOT apply it.
- [ ] **Step 2:** Write the notes.
- [ ] **Step 3:** Stop for review.

### Task 12: Whole-change verification — planner

- [ ] Run the full backend suite: `cd backend && PYTHONUTF8=1 python -m pytest -q` (in the background, ~15 min). The known Windows-only failures are companion_kb_filetypes, companion_kb_helper and business_bills.
- [ ] Run frontend `npx tsc --noEmit`, `npx next lint` and `npx vitest run`.
- [ ] Run `/code-review` on the whole diff, fix what it finds, then `/simplify`.
- [ ] `git fetch`; check `HEAD..origin/main` for commits touching the same files; tell the user.
- [ ] Report: what's uncommitted, and that 359 waits for the deploy (after 356).
