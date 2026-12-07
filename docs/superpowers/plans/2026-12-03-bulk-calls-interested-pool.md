# Bulk Calls › Interested (shared pool + auto-give) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give telecallers one place, Bulk Calls › Interested, where every person who pressed 1 on a bulk call waits, with first-tap-wins Take, and let each campaign choose on Step 3 whether pressed-1 people go to that shared list or straight to a free telecaller.

**Architecture:** Each pressed-1 person is still one pending `follow_up_jobs` callback row, now tagged with `voice_campaign_id` and `pressed_one_at`. Ownership stays `leads.assigned_to`, so the Take button reuses the existing `/leads/{id}/takeover` compare-and-set. A new list endpoint groups the tagged rows into Waiting / Mine / Taken by others / Done today. A new per-minute alert pass, independent of the "Telecalling Assignment" switch, tells telecallers about them. The rest of Call IQ ignores tagged rows.

**Tech Stack:** FastAPI + supabase-py (backend), Next.js App Router + TypeScript (frontend), Postgres migration on Supabase, procrastinate periodic task.

**Spec:** This conversation's decisions (2026-12-03). The visual source is the mockup `mockup-bulk-calls-interested.html`, artifact https://claude.ai/artifact/FuxbPScuuuxJ5r4bmLRYJn:
- Placement: Bulk Calls › Interested.
- Per-campaign choice on Step 3.
- Number masked until taken.
- Others may take over after 15 min uncalled.
- Owner nudge after 10 min untaken.
- Alerts batched to at most one per minute.
- Pressed-1 people are not mixed into the rest of Call IQ.

## Global Constraints

- Customer-facing copy says "Anril", never "Aira".
- Values for the new campaign column are `shared` (the default) and `auto`. Labels: "Shared list: any telecaller takes them", "Give to a free telecaller automatically".
- Next migration number is 365, checked on origin/main on 2026-12-03. Include an undo file at `backend/supabase/migrations/undo/365_..._undo.sql`.
- Migrations are applied by the planner, never by a worker.
- Backend tests: `cd backend && python -m pytest`. Never bare `pytest`.
- Frontend checks: `cd frontend && npm run typecheck && npm run lint`.
- Commit to `main`, staging by path. Never push without Prem saying so.
- Owner-first window = 15 minutes. Owner nudge = 10 minutes untaken.
- Free telecaller = `voice_campaign_connect.pick_free_telecaller`, the same rule live connect uses: status `active`, inside shift, not ringing on a bulk call, not on a dashboard call, has a mobile. "On break" never counts as free.

## Review Focus

1. **The person who already had a pending call-back presses 1.** Today that press is swallowed. Expected: the existing row is pulled to now, tagged, and shown in Interested, with no duplicate row. Test in Task 3.
2. **Two telecallers tap Take on Ravi in the same second.** Expected: one wins and the other gets "Already taken by Kumar". Test in Task 4. It reuses the takeover compare-and-set (CAS).
3. **Take over while the owner is mid-call.** Expected: refused, so the call isn't stolen. Test in Task 4 (guard in `takeover_lead`, tagged rows only).
4. **"Give automatically" when nobody is free** (night, everyone on break or busy). Expected: Ravi lands in Waiting, not lost. Test in Task 3.
5. **Client's general auto-assign switch is ON and the campaign says Shared.** Expected: the campaign wins, so nobody is auto-assigned. Test in Task 3. The old `maybe_assign_lead` call is removed for pressed-1.

---

## File map

| File | Change | Why |
|---|---|---|
| `backend/supabase/migrations/365_bulk_calls_interested_pool.sql` (+ undo) | Create | campaign choice column; tag columns on follow_up_jobs |
| `backend/app/routes/voice_campaigns.py` | Modify | accept/return `interested_assign`; new `GET /interested`, `GET /interested/count` |
| `backend/app/services/voice_campaign_results.py` | Modify | `put_in_callback_list`: tag, pull-forward, auto-give |
| `backend/app/services/interested_pool.py` | Create | list grouping + phone masking for the page (keeps the route thin) |
| `backend/app/services/interested_alerts.py` | Create | per-minute pool alerts, owner nudge, take-over alerts |
| `backend/app/queue/tasks.py` | Modify | call the new alert pass inside the existing `callback-notifications` task |
| `backend/app/services/callback_notifications.py`, `backend/app/routes/follow_ups.py` | Modify | skip tagged rows (no mixing, no double alerts) |
| `backend/app/routes/leads.py` | Modify | mid-call guard in `takeover_lead` for tagged rows |
| `frontend/lib/voiceCampaigns.ts` | Modify | types + API calls |
| `frontend/components/call-iq/BulkCallsSteps.tsx`, `BulkCallsTab.tsx` | Modify | Step 3 sub-choice |
| `frontend/app/dashboard/call-iq/bulk-calls/interested/page.tsx` + `frontend/components/call-iq/InterestedLeads.tsx` | Create | the page |
| `frontend/components/MoreMenu.tsx`, `BulkCallsHome` | Modify | menu entry with waiting badge; link from Bulk Calls home |
| `frontend/app/dashboard/telecalling/lib/assignmentReason.ts` | Modify | labels for `bulk_call_interested`, `bulk_call_connect` |

---

### Task 1: Migration 365 (planner only)

**Worked example:** Campaign "Diwali offer" saved with `interested_assign='auto'`. Ravi presses 1 at 10:02. His callback row gets `voice_campaign_id=<Diwali id>` and `pressed_one_at=10:02`. Later, after Lakshmi's Take, `scheduled_for` resets to now, but the page still shows "waited 4 min" from `pressed_one_at`.

**Files:** Create `backend/supabase/migrations/365_bulk_calls_interested_pool.sql`, `backend/supabase/migrations/undo/365_bulk_calls_interested_pool_undo.sql`

- [ ] **Step 1: Write the migration**

```sql
alter table voice_campaigns
  add column if not exists interested_assign text not null default 'shared';
alter table voice_campaigns drop constraint if exists voice_campaigns_interested_assign_check;
alter table voice_campaigns add constraint voice_campaigns_interested_assign_check
  check (interested_assign in ('shared','auto'));

alter table follow_up_jobs
  add column if not exists voice_campaign_id uuid references voice_campaigns(id) on delete set null,
  add column if not exists pressed_one_at timestamptz;
create index if not exists follow_up_jobs_interested_idx
  on follow_up_jobs (tenant_id, status, pressed_one_at)
  where voice_campaign_id is not null;
```
Undo: drop the index, the two `follow_up_jobs` columns, the constraint, and the campaign column.

- [ ] **Step 2: Apply on Supabase** with `apply_migration`. Then `execute_sql` to check that `select interested_assign, count(*) from voice_campaigns group by 1` returns only `shared`.
- [ ] **Step 3: Commit** both files: `feat(bulk-calls): migration 365, interested pool columns`.

### Task 2: Campaign carries `interested_assign`

**Worked example:** Prem builds "Diwali offer" and picks "Add to the call-back list › Give to a free telecaller automatically", so the create body has `on_interested:"callback", interested_assign:"auto"`. "Call no-answers again" copies `auto` to the new draft.

**Files:** Modify `backend/app/routes/voice_campaigns.py` (`CampaignIn` :84, `_create_draft` :633/:643, summary :763, call-again :919/:936-945). Test `backend/tests/test_voice_campaigns_routes.py`.

**Interfaces:** Produces campaign field `interested_assign: Literal["shared","auto"]`, which is in the create body and in every campaign summary.

- [ ] **Step 1: Failing tests**
  - `test_create_saves_interested_assign_auto`: posting `interested_assign="auto"` gives the inserted row `interested_assign == "auto"`.
  - `test_create_defaults_interested_assign_shared`: leaving it out gives `"shared"`.
  - `test_call_again_keeps_interested_assign`: the source campaign is `auto`, so the new draft is `auto`.
- [ ] **Step 2: Run** `python -m pytest tests/test_voice_campaigns_routes.py -k interested_assign`. Expect FAIL.
- [ ] **Step 3: Implement.**
  - `CampaignIn.interested_assign: Literal["shared","auto"] = "shared"`.
  - Pass it through `_create_draft(..., interested_assign=...)` into the insert row.
  - Add it to the summary select/output and to the call-again copy.
  - When `on_interested == "ai"`, store `"shared"`. For `callback` and `connect` keep the posted value, because Connect's nobody-free fallback goes through `put_in_callback_list` too. Add test `test_ai_campaign_stores_shared`.
- [ ] **Step 4: Run** the same command. Expect PASS. Then run the full `python -m pytest`.
- [ ] **Step 5: Commit** `feat(bulk-calls): per-campaign interested_assign`.

### Task 3: `put_in_callback_list`: tag, pull forward, auto-give

**Worked example (AstroTamil ORG, 10:02 am, campaign `auto`):**

| Telecaller | status | in shift | busy | open leads |
|---|---|---|---|---|
| Lakshmi | active | yes | no | 3 |
| Kumar | active | yes | no | 5 |
| Priya | break | yes | no | 1 |

1. Ravi has no owner. `pick_free_telecaller` returns Lakshmi; Priya is skipped because she's on break.
2. `_assign_to(..., reason="bulk_call_interested", method="free_now", notify=False)` writes `assigned_to=Lakshmi`.
3. `notify_user(Lakshmi.user_id, "bulk_interested_assigned", "Ravi pressed 1", "Ravi pressed 1 on Diwali offer. Call now. [lead_id:…]", push_url="/dashboard/call-iq/bulk-calls/interested")`.
4. At 9:30 pm nobody is free, so no assignment and Ravi waits in the pool.
5. Campaign `shared`: never assign, even if the client's general switch is on.

**Files:** Modify `backend/app/services/voice_campaign_results.py:317-356` (`put_in_callback_list`) and `_CAMPAIGN_FIELDS` :53 if it's used. Test `backend/tests/test_voice_campaign_results.py` (local `FakeDB` fixture).

**Interfaces:**
- Consumes: `pick_free_telecaller(db, tenant_id, *, prefer_caller_id=None, exclude=(), now=None) -> dict | None` (voice_campaign_connect.py:57) and `assignment._assign_to(db, lead_id, tenant_id, caller, *, reason, method, notify) -> str | None` (assignment.py:260).
- Produces: every pressed-1 callback row has `voice_campaign_id` and `pressed_one_at` set. The signature stays `put_in_callback_list(db, row: dict) -> None` and it still never raises.

- [ ] **Step 1: Failing tests**
  - `test_pressed_one_row_is_tagged`: the inserted job has `voice_campaign_id == row["campaign_id"]` and a non-null `pressed_one_at`.
  - `test_existing_pending_callback_is_pulled_forward_and_tagged`: replaces `test_existing_pending_callback_is_not_duplicated`.
    - Setup: a pending callback exists, scheduled for tomorrow.
    - Expect still exactly 1 pending row, `scheduled_for == pressed_one_at == now`, tagged, `message_preview` starting with "Pressed 1 on the bulk call", and `due_notified_at`, `claimable_notified_at`, `late_alerted_at` all `None`.
  - `test_auto_gives_to_free_telecaller`: campaign `auto` and the stub picker returns Lakshmi, so `leads.assigned_to == LAKSHMI` and one notify call with type `bulk_interested_assigned`.
  - `test_auto_with_nobody_free_leaves_unowned`: the picker returns `None`, so `assigned_to` stays `None` and the row is tagged.
  - `test_shared_never_assigns_even_with_switch_on`: campaign `shared` and `maybe_assign_lead` is patched to fail if called, so `assigned_to` stays `None`.
  - `test_auto_keeps_existing_owner`: the lead is already owned by Kumar, so the picker is not called and the owner is unchanged.
- [ ] **Step 2: Run** `python -m pytest tests/test_voice_campaign_results.py`. Expect the new tests to FAIL.
- [ ] **Step 3: Implement.**
  - Read the campaign's `name, interested_assign` in the same query that reads the name today.
  - If a pending callback exists, update it with `scheduled_for=now`, `pressed_one_at=now`, `voice_campaign_id`, `message_preview`, and the three notified columns set to null. Otherwise insert with the two new columns.
  - Delete the `maybe_assign_lead(...)` call. When `interested_assign == "auto"` and the lead has no owner, call the picker, then `_assign_to(..., notify=False)`, then `notify_user` as in the example.
  - Wrap the picker, assign and notify in one try/except, because the function must never raise.
- [ ] **Step 4: Run** the file, then the full `python -m pytest`. Expect PASS.
- [ ] **Step 5: Commit** `feat(bulk-calls): tag pressed-1 callbacks, pull forward, auto-give`.

### Task 4: The list API + takeover mid-call guard

**Worked example (Lakshmi opens the page at 10:06):**

| job | lead | owner | called? | Lakshmi sees |
|---|---|---|---|---|
| J1 | Ravi | none | no | **Waiting** · 98•••••210 · "Pressed 1 · 4 min" · Take |
| J2 | Meena | Lakshmi | no | **Mine** · 9840011223 in full · Call |
| J3 | Arun | Kumar (took 10:01) | no | **Taken by others** · masked · "Take over at 10:16" |
| J4 | Selvi | Kumar | done 9:40 | **Done today** · "Connected · Kumar" |

**Files:**
- Create `backend/app/services/interested_pool.py`.
- Modify `backend/app/routes/voice_campaigns.py`. Declare the new GETs before any `/{campaign_id}` GET route.
- Modify `backend/app/routes/leads.py` `takeover_lead` (:2087).
- Tests: create `backend/tests/test_interested_pool.py` (shared `tests/fake_supabase.py` `FakeSupabase`) and extend `backend/tests/test_callback_claim.py`.

**Interfaces:**
- Produces `interested_pool.list_interested(db, tenant_id: str, ctx: dict, now: datetime) -> dict`, returning `{"waiting": [Item], "mine": [Item], "others": [Item], "done_today": [Item]}`.
- Produces `interested_pool.waiting_count(db, tenant_id) -> int`.
- `Item` = `{job_id, lead_id, name, phone, campaign_name, pressed_one_at, owner_caller_id, owner_name, can_take: bool, take_over_at: str|None, called: bool, last_call: dict|None}`.
- Routes:
  - `GET /api/v1/voice-campaigns/interested` returns that dict.
  - `GET /api/v1/voice-campaigns/interested/count` returns `{"waiting": n}`.
  - Both use `require_any_permission("bulk_calls.view", "telecalling.dialer")`, from `dependencies/tenant.py:140`. Every telecaller already has `telecalling.dialer`, so no role migration is needed.

Rules (decided here, test-pinned):
- **Rows.** Rows are `follow_up_jobs` with `voice_campaign_id is not null`.
- **Pending rows** are grouped by `leads.assigned_to`:
  - null → waiting
  - my `ctx["caller_id"]` → mine
  - anyone else → others
- **Done today.** Status is not pending and `updated_at` is on or after today's IST midnight.
- **Order and caps.** Waiting is sorted oldest press first; the other lists newest first. Each list is capped at 200 rows, and the cap is noted in the response as `"truncated": true`.
- **Phone.**
  - Full when the row is mine, or the viewer is owner or has `bulk_calls.manage`. Otherwise `call_rules.mask_phone`.
  - Then, if `call_rules.hides_numbers(db, tenant_id, ctx)` is true, it is always masked.
- **`called`** is true when a `call_logs` row with `follow_up_job_id == job_id`, or with this `lead_id` and `created_at >= scheduled_for`, exists. `last_call` is the newest such row (`status`, `outcome` fields as the callbacks board selects them).
- **`take_over_at`.** It is `scheduled_for + 15 min` for rows in `others` that are not called. `can_take` is true for waiting rows, and for others rows once `now >= take_over_at`, and only when `ctx["caller_id"]` exists.

- [ ] **Step 1: Failing tests** in `test_interested_pool.py`:
  - `test_groups_waiting_mine_others_done`: the 4-row example above lands in the 4 lists.
  - `test_untagged_callbacks_are_not_listed`: an ordinary callback row is not in any list.
  - `test_phone_masked_until_mine`: J1 and J3 phones equal `mask_phone(phone)` and J2 is full.
  - `test_owner_sees_full_numbers`: with ctx role owner, all phones are full.
  - `test_hide_numbers_rule_masks_even_mine`: patch `hides_numbers` to True and J2 is masked.
  - `test_take_over_at_and_can_take`: at 10:06 J3 has `can_take False` and `take_over_at` 10:16; at 10:17 it has `can_take True`.
  - `test_called_row_never_offers_take_over`: J3 has a call_log after scheduled_for, so `can_take False` at 10:30.
  - `test_waiting_count`: returns 1.

  In `test_callback_claim.py`:
  - `test_takeover_refused_while_owner_called_tagged_row`: tagged job owned by Kumar, scheduled 10:01, call_log by Kumar at 10:10. Lakshmi's takeover at 10:20 returns 409 "Kumar already called this person".
  - `test_takeover_untagged_row_unchanged`: same setup without the tag succeeds, as today.
- [ ] **Step 2: Run** `python -m pytest tests/test_interested_pool.py tests/test_callback_claim.py`. Expect FAIL.
- [ ] **Step 3: Implement** the two service functions, the two routes, and the guard. In `takeover_lead`, after loading the pending job: if `job.voice_campaign_id` and the lead is owned and a call_log for the lead by the current owner exists with `created_at >= job.scheduled_for`, raise 409 with the message above. Read the owner name from callers.
- [ ] **Step 4: Run** the two files, then the full `python -m pytest`. Expect PASS.
- [ ] **Step 5: Commit** `feat(bulk-calls): interested list API, take-over guard`.

### Task 5: Alerts that don't depend on the switch, plus no mixing

**Worked example (minute by minute, AstroTamil ORG, campaign `shared`):**
- **10:02:00.** Ravi and Meena press 1.
- **10:03:00.** The task runs. Every active telecaller and the owner get ONE bell and push: "2 people pressed 1 on Bulk Calls. Tap to take.", linking to the Interested page. Both rows get `claimable_notified_at`.
- **10:12.** Ravi is still untaken. The business owner gets "Ravi pressed 1 10 min ago and nobody has taken him." and the row gets `late_alerted_at`.
- **10:20.** Kumar took Meena at 10:04 and hasn't called. Telecallers other than Kumar get "Meena is free to take over." and the row gets `reminder_notified_at`.

**Files:**
- Create `backend/app/services/interested_alerts.py` and `backend/tests/test_interested_alerts.py`.
- Modify:
  - `backend/app/queue/tasks.py:139`: call `process_interested_alerts()` after `process_callback_notifications()`, each in its own try/except.
  - `backend/app/services/callback_notifications.py`: every job query adds `.is_("voice_campaign_id", "null")`.
  - `backend/app/routes/follow_ups.py`: `/callbacks/today`, `/callbacks/all`, `/callbacks/board`, `/callbacks/stats` and `_team_callbacks` add the same filter.
- Extend `backend/tests/test_callback_notifications.py`.

**Interfaces:**
- Produces `process_interested_alerts(now: datetime | None = None, db=None) -> dict`, with counts `{"pool": n, "nudges": n, "takeovers": n}`.
- Consumes `notify.notify_user` (:39), `notify._enrolled_caller_user_ids` (:171) and `notify._owner_user_id` (:159).
- Notification types (no CHECK on `app_notifications.type`, verified in migrations 098/115/315): `bulk_interested_pool`, `bulk_interested_nudge`, `bulk_interested_takeover`.
- Once-only guard columns:
  - `claimable_notified_at`: pool alert sent
  - `late_alerted_at`: owner nudge sent
  - `reminder_notified_at`: take-over alert sent

- [ ] **Step 1: Failing tests:**
  - `test_one_batched_alert_per_person_for_many_presses`: 2 new pool rows and 3 telecallers give exactly 3+1 notify calls, each with message "2 people pressed 1…", and both rows stamped.
  - `test_runs_when_telecalling_switch_is_off`: the tenant's `telecalling_config.enabled` is False and alerts still go out.
  - `test_second_run_sends_nothing`.
  - `test_owner_nudge_after_10_minutes_once`.
  - `test_takeover_alert_excludes_owner_and_skips_called_rows`.
  - `test_auto_given_row_gets_no_pool_alert`: the owned row is not in the pool batch.
  - `test_blocked_lead_never_alerts`, matching `_assign_to`'s `blocked_at` rule.
  - In `test_callback_notifications.py`, `test_tagged_rows_are_skipped`.
- [ ] **Step 2: Run** `python -m pytest tests/test_interested_alerts.py tests/test_callback_notifications.py`. Expect FAIL.
- [ ] **Step 3: Implement.** Tenants are found from pending tagged rows, not from `telecalling_config`. Stamp a row before sending, as the `_claim` pattern in callback_notifications.py:45 does, so a crash never double-sends.
- [ ] **Step 4: Run** both files, then the full `python -m pytest`. Expect PASS.
- [ ] **Step 5: Commit** `feat(bulk-calls): interested alerts, keep pressed-1 out of the callbacks board`.

### Task 6: Step 3 sub-choice + reason labels

**Worked example (what Prem sees on Step 3):**
```
When someone presses 1:
  ○ Connect to a telecaller right away
  ● Add to the call-back list
       ● Shared list: any telecaller takes them
       ○ Give to a free telecaller automatically
         2 free now: Lakshmi, Kumar        ← same hint line live connect uses
  ○ AI agent
```
The two sub-options show only when "Add to the call-back list" or "Connect" is picked, because Connect's no-one-free fallback is the call-back list. When Connect is picked, the heading is "If nobody is free:".

**Files:**
- `frontend/lib/voiceCampaigns.ts`:
  - `export type InterestedAssign = "shared" | "auto"` next to `OnInterested` :43
  - add `interested_assign` to `CampaignSummary` :127 and the create body :252
- `frontend/components/call-iq/BulkCallsSteps.tsx`: `OnInterestedChoice` :184-240 and `StepConfirm` props :249-250, render :289-295.
- `frontend/components/call-iq/BulkCallsTab.tsx`: state next to `onInterested` :84; send it in `create` :247.
- `frontend/app/dashboard/telecalling/lib/assignmentReason.ts`:
  - `bulk_call_interested` → "Pressed 1 on a bulk call, given automatically"
  - `bulk_call_connect` → "Pressed 1 on a bulk call, connected live"
- Its test file, if one exists next to it; otherwise create `assignmentReason.test.ts` in the repo's existing test style.

- [ ] **Step 1: Failing test:** the `assignmentReason` label test for both codes. The rest is UI, verified in Step 4.
- [ ] **Step 2: Implement.** Add new props `interestedAssign: InterestedAssign` and `onInterestedAssign(v)` on `StepConfirm`/`OnInterestedChoice`, with radio group `name="bulk-calls-interested-assign"`. It is disabled under `choiceLocked` and hidden under `!showChoice`, like its parent. The Results summary line shows "Pressed-1 people: Shared list" or "Pressed-1 people: Given to a free telecaller".
- [ ] **Step 3: Run** `cd frontend && npm run typecheck && npm run lint` and the label test. Expect clean.
- [ ] **Step 4: Built-in browser check** of Step 3. Choose Auto, go back and forward, and confirm the value sticks. Read-only: don't press Start.
- [ ] **Step 5: Commit** `feat(bulk-calls): step 3 shared-or-auto choice, reason labels`.

### Task 7: The Interested page

**Worked example (Lakshmi, phone view):** The menu shows "Bulk Calls › Interested 2", where 2 is the waiting count, polled every 30 s like the bell.

She opens it and sees the Waiting tab: "Ravi · 98•••••210 · Diwali offer · 4 min" (teal chip), [Take].
- **She taps Take and wins.** The card moves to Mine and the full number appears. She taps [Call], TeleCMI rings her mobile, and the wrap-up sheet opens after the call. The row moves to Done today.
- **She loses the race.** A toast says "Kumar took Ravi first". The list refreshes and Ravi is under Taken by others.

The page follows the mockup's layout and colours: tabs Waiting / Mine / Taken by others / Done today. The wait chip is teal under 15 min, amber under 1 h, red after.

**Files:**
- Create `frontend/app/dashboard/call-iq/bulk-calls/interested/page.tsx`, a thin wrapper like `bulk-calls/page.tsx`. It uses `CallIqGate` with a new `canOpenInterested`, which is `hasView(role, perms, "bulk_calls.view") || has "telecalling.dialer"`, added in `frontend/lib/callIqApi.ts` next to `canOpenBulkCalls` :390.
- Create `frontend/components/call-iq/InterestedLeads.tsx`. If it runs past ~250 lines, split the card into `InterestedCard.tsx`.
- Modify `frontend/lib/voiceCampaigns.ts`: `interested()` and `interestedCount()` calls plus the `InterestedItem` type, mirroring Task 4.
- Modify `frontend/components/MoreMenu.tsx`: a new entry right after `bulk-calls` :186. Its id is `bulk-calls-interested`, label "Interested", `permissionAny ["bulk_calls.view","bulk_calls.manage","telecalling.dialer"]`, `feature:"bulk_calls"`, and badge = waiting count.
- Modify the Bulk Calls home (`BulkCallsHome` in `BulkCallsTab.tsx`): a "People who pressed 1 (n waiting) →" link.

**Interfaces:**
- Consumes Task 4's `Item`.
- Take = `api.leads.takeover(lead_id)`. A 409 gives a toast with the server's message, then a refresh.
- Call = a link to the Dialer with Ravi already selected: `/dashboard/telecalling?lead_id=<lead_id>&callback_job_id=<job_id>`. The Dialer (desktop `CallerView`, phone `PhoneCallerView`) is where the call, script, lead history, the wrap-up popup (`WrapupModal` via `CockpitModals`, opened by the cockpit's 3-second poll) and notes already live. Do NOT build a second wrap-up on the Interested page: verified 2026-12-03, the Scheduled page's call button has no wrap-up of its own, and the wrap-up state lives only in `useCallingCockpit`.
- Dialer change (part of this task): `CallerView.tsx:74-92` and `PhoneCallerView.tsx:135` also read `callback_job_id`, and pass it to the cockpit via a new `pinCallbackJob(leadId, jobId)`. The auto-link effect in `useCallingCockpit.ts:398-405` keeps a pinned job for that lead instead of resetting it to null. Tagged rows are not in `/callbacks/today`. Test it in a pure helper, `pickCallbackJobId(selectedLeadId, pinned, todayCallbacks) -> string | null`, in `frontend/app/dashboard/telecalling/lib/`, with a unit test: pinned for the same lead wins; pinned for another lead is ignored; otherwise the first pending today-callback for the lead, as now.
- After the first wrap-up, `apply_wrapup` marks the tagged row `sent`, and any retry it creates (Not picked +2h, Busy +30m, Switched off next 10:00) is an ordinary untagged callback. So it moves to the Dialer's call-back list and Scheduled calls as a normal follow-up. Interested only holds people not yet called. Done today shows the outcome from `call_logs`.

- [ ] **Step 1: Implement** the API calls and types, then the page, menu entry and home link. Refresh every 30 s and after every Take or Call.
- [ ] **Step 2: Run** `cd frontend && npm run typecheck && npm run lint`. Expect clean.
- [ ] **Step 3: Built-in browser QA**, desktop and phone width. Prem signs in as Trial Telecaller, and as owner for the manager view.
  - Check the tabs, the masked numbers, the badge count and the empty states.
  - Do NOT tap Take or Call on real leads unless Prem says so.
  - Take a screenshot as proof.
- [ ] **Step 4: Commit** `feat(bulk-calls): Interested page and menu entry`.

### Task 8: Docs

- [ ] Add an `### Bulk Calls › Interested` block to `.agents/context/subsystem-notes.md` (under 8,000 chars). It covers:
  - the tag columns
  - why ownership is reused
  - the 15/10-minute rules
  - why alerts ignore the switch
  - why `maybe_assign_lead` was removed for pressed-1
- [ ] Add a `.agents/decisions/log.md` entry dated 2026-12-03 and a migration-index line for 365.
- [ ] Commit `docs(agents): Bulk Calls interested pool`.

## Not in this plan (deliberately)

- **TeleCMI setup for AstroTamil ORG** (App ID, Secret, Caller ID, User IDs). That's Prem's or the client's to do, and Call won't work until it's done.
- **Night-time quiet hours for push alerts.** Alerts fire whenever someone presses 1, and bulk calls already run only in calling hours.
- **The other Call IQ findings** from the 2026-12-03 test: the Live 30-minute window, the Scheduled-calls number leak, the export date range, and the rest.
