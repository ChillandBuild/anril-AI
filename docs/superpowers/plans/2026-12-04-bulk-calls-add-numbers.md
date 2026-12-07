# Bulk Calls: Add Numbers + Copy Settings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A client can add more numbers to an existing Bulk Calls campaign (one combined results list, filterable by batch) and start a new campaign pre-filled with an old campaign's settings.

**Architecture:** A new `voice_campaign_batches` table records every list of people that entered a campaign (the first list too); each `voice_campaign_calls` row points at its batch. Two new routes preview and add numbers, moving a done/stopped campaign back to running or scheduled. The frontend adds an Add-numbers screen, a "Start from: copy an old campaign" card in the existing wizard, and a batch dropdown on Results. Copy needs no backend: `GET /{id}` already returns every setting.

**Tech Stack:** FastAPI + supabase-py (backend/app/routes/voice_campaigns.py), Postgres migration, Next.js + React + Tailwind (frontend/components/call-iq), vitest, pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-bulk-calls-add-numbers-design.md` · clickable mockup `mockup-bulk-calls-add-numbers.html` (root, untracked).

## Global Constraints

- Customer-facing copy says "Anril", never "Aira". Plain short sentences, same voice as the existing Bulk Calls screens.
- Phones in `voice_campaign_calls` are bare digits (`normalize_phone`); never compare them with `leads.phone` (has a leading +) without `phone_forms`.
- Per add: at most `MAX_PEOPLE` = 5,000 people after de-duplication. No cap on a campaign's total.
- Anyone already in the campaign (any status or result) is skipped, never re-called.
- Stopped campaign: only the new people are called; rows cancelled by Stop stay `cancelled`.
- Permission: add = `bulk_calls.manage` (`require_manage`), preview = `require_view`. No new permission.
- Migration number: 369 (origin/main tops at 368 on 2026-12-04; re-list `backend/supabase/migrations` on origin/main before writing it). Ship with `undo/369_..._undo.sql`. Run the migration before the backend deploys (subsystem-notes trap: list/results routes fail otherwise).
- Backend tests: `cd backend && python -m pytest`. Frontend: `cd frontend && npm run typecheck && npm run lint && npm test`.
- Commit to `main`, stage by path (shared tree: other sessions' untracked files are not ours). Never push without Prem saying so.
- Migrations, and anything touching the dispatcher's state changes, are done by the planner, not delegated down.

## Review Focus

1. **Add lands while the dispatcher closes the campaign.** A running campaign with 0 queued is marked `done` by `_review_one` in the same second the add inserts rows → the new people must still be called (add re-opens it). Test in Task 3.
2. **Stopped by the monthly limit, not by the client.** Re-opening a campaign whose `stop_reason='monthly_cap'` while the cap is still reached would make the dispatcher stop it again and cancel the new people → refuse with a plain sentence. Test in Task 3.
3. **Same phone twice in one paste, plus already in the campaign.** `98406 71232` and `+91 9840671232` in one list, also already a row → counted once, as "already in this campaign", never inserted. Test in Task 3.
4. **Copying an old campaign whose recording is gone.** 3 of 9 prod campaigns have no `recording_id` (fresh uploads before the library); others may point at a deleted recording → wizard shows "The old recording was deleted, pick one", never a broken pick. Test in Task 5 (helper) and checked in the Task 9 browser pass.
5. **Start later outside calling hours / AI switched off.** Adding to a done campaign with a 11 pm start, or to an AI campaign after AI was switched off → same 400 / 403 sentences as Start and "Call again". Test in Task 3.

---

## File map

| File | Change |
|---|---|
| `backend/supabase/migrations/369_bulk_calls_batches.sql` + `undo/369_bulk_calls_batches_undo.sql` | create |
| `backend/app/services/voice_campaign_common.py` | add `BATCHES = "voice_campaign_batches"` |
| `backend/app/routes/voice_campaigns.py` | batch row on create/again; add-numbers routes; batches + `?batch=` on get |
| `backend/tests/test_voice_campaigns_routes.py` | FakeDB learns the new table + rpc; new tests |
| `backend/tests/test_voice_campaign_add_numbers.py` | create (add-numbers tests; imports the FakeDB/env from the routes test module) |
| `frontend/lib/voiceCampaigns.ts` | types + `addNumbersPreview`, `addNumbers`, `get(..., {batch})`, `create` gets `source`/`source_name` |
| `frontend/lib/voiceCampaignsCopy.ts` + `.test.ts` | create: `wizardFromCampaign()` pure prefill helper |
| `frontend/components/call-iq/BulkCallsAddNumbers.tsx` | create: the Add-numbers screen |
| `frontend/components/call-iq/BulkCallsHome.tsx` | row buttons "+ Add numbers" and ⋯ "Copy settings into a new campaign" |
| `frontend/components/call-iq/BulkCallsSteps.tsx` | "Start from" card on step 1 |
| `frontend/components/call-iq/BulkCallsRecordingStep.tsx` | "Copied" tag + deleted-recording notice |
| `frontend/components/call-iq/BulkCallsResults.tsx` | batch dropdown, batch-aware tiles, "Added" column, two new buttons |
| `frontend/components/call-iq/BulkCallsTab.tsx` | step 5 = add numbers; copy prefill wiring |
| `.agents/context/subsystem-notes.md`, `.agents/decisions/log.md` | batches + traps, migration 369 |

### Task 1: Migration 369 — batches table, batch_id, backfill, batch counts

**Files:**
- Create: `backend/supabase/migrations/369_bulk_calls_batches.sql`, `backend/supabase/migrations/undo/369_bulk_calls_batches_undo.sql`
- Modify: `backend/app/services/voice_campaign_common.py` (constant `BATCHES = "voice_campaign_batches"`)

**Interfaces:**
- Produces table `voice_campaign_batches(id uuid pk default gen_random_uuid(), campaign_id uuid not null references voice_campaigns on delete cascade, tenant_id uuid not null references tenants on delete cascade, source_kind text not null check in ('first','group','csv','paste','again'), source_name text check length <= 120, added_count int not null default 0 check >= 0, skipped_already int not null default 0, skipped_do_not_call int not null default 0, skipped_invalid int not null default 0, created_by uuid, created_at timestamptz not null default now())`, index `(campaign_id, created_at)`, RLS enabled (service role only, like 357).
- Produces column `voice_campaign_calls.batch_id uuid references voice_campaign_batches(id) on delete set null`, index `(campaign_id, batch_id)`.
- Produces function `voice_campaign_batch_counts(p_tenant_id uuid, p_campaign_id uuid) returns table(batch_id uuid, status text, result text, people bigint, rupees numeric)`, `STABLE`, `SET search_path = public, pg_temp`, revoked from PUBLIC/anon/authenticated, granted to service_role. `rupees` = `sum(coalesce(cost_inr,0) + coalesce(connect_cost_inr,0))` (same sum as `voice_campaign_costs`, migration 361).

- [ ] **Step 1:** `git fetch && git ls-tree --name-only origin/main backend/supabase/migrations/ | tail -3`. If 369 is taken, use the next free number everywhere in this plan.
- [ ] **Step 2: Write the migration.** Same header style as 361 (`SET LOCAL lock_timeout = '5s'`, `IF NOT EXISTS`). Backfill: one `source_kind='first'` batch per existing campaign (`added_count = total_count`, `created_at = campaign.created_at`, `created_by = campaign.created_by`), then `UPDATE voice_campaign_calls c SET batch_id = b.id FROM voice_campaign_batches b WHERE b.campaign_id = c.campaign_id AND c.batch_id IS NULL`. Campaigns named `% (again)` get `source_kind='again'` instead. Undo drops the function, the column, the table.
- [ ] **Step 3: Apply on Supabase** (`apply_migration`), then verify:
  `select count(*) from voice_campaign_calls where batch_id is null;` → `0`
  `select count(*) from voice_campaign_batches;` → equals `select count(*) from voice_campaigns;`
  `select * from voice_campaign_batch_counts('<a real tenant>', '<one of its campaigns>');` → one row per (batch, status, result).
- [ ] **Step 4: Commit** `feat(bulk-calls): batches table, batch_id on calls, batch counts (migration 369)` (stage the two sql files + voice_campaign_common.py by path).

### Task 2: Every new campaign writes its first batch

**Files:**
- Modify: `backend/app/routes/voice_campaigns.py` (`AudienceIn`, `_create_draft`, `_insert_calls`, `create_campaign`, `call_no_answers_again`)
- Modify: `backend/tests/test_voice_campaigns_routes.py` (FakeDB: `BATCHES` table in `env`, rpc `voice_campaign_batch_counts`)

**Interfaces:**
- `AudienceIn` gains `source: Literal["csv", "paste"] | None = None` and `source_name: str | None = Field(default=None, max_length=120)`. `source` is ignored when `group_id` is set (kind is then `"group"`).
- `def _source_of(body: AudienceIn) -> tuple[str, str | None]` → `("group", name)` / `("csv", name)` / `("paste", None)`; contacts without `source` count as `"paste"`.
- `def _new_batch(db, ctx: dict, campaign_id: str, kind: str, name: str | None, added: int, audience: _Audience, skipped_already: int = 0) -> str` inserts one `BATCHES` row, returns its id.
- `_insert_calls(db, tenant_id, campaign_id, people, batch_id: str)` puts `batch_id` on every row.
- `_create_draft(..., source_kind: str = "first", source_name: str | None = None)` creates the batch right after the campaign row and before the calls; the existing "remove the empty draft" cleanup also deletes the batch (cascade covers it).
- `call_no_answers_again` passes `source_kind="again"`, `source_name=old["name"]`.

- [ ] **Step 1: Failing tests** in `test_voice_campaigns_routes.py`:
  - `test_create_writes_one_first_batch`: `_create(env, [{"phone": "9840671232"}, {"phone": "9360855863"}], source="csv", source_name="chennai-dec.csv")` → exactly one row in `env.db.tables[BATCHES]` with `source_kind == "csv"`, `source_name == "chennai-dec.csv"`, `added_count == 2`; both call rows carry that batch's id.
  - `test_group_campaign_batch_kind_is_group`: group audience (reuse the `reach_audience.resolve_group` monkeypatch from `test_group_audience_counts_people_who_said_stop`) with `source_name="Chennai leads"` → `source_kind == "group"`.
  - `test_again_campaign_batch_kind_is_again`: after `call-no-answers-again`, the new campaign's batch has `source_kind == "again"`, `source_name == "New year offer"`.
- [ ] **Step 2:** `cd backend && python -m pytest tests/test_voice_campaigns_routes.py -k batch -q` → FAIL (no `BATCHES` rows).
- [ ] **Step 3: Implement** the interfaces above. Note: the batch's name for a group comes from the client's `source_name` (a display label; never used in a query).
- [ ] **Step 4:** whole file `python -m pytest tests/test_voice_campaigns_routes.py -q` → all PASS (existing tests must not need edits beyond the FakeDB table/rpc).
- [ ] **Step 5: Commit** `feat(bulk-calls): each campaign records its first list as a batch`.

### Task 3: Add numbers — preview and add routes (planner does this one: it changes campaign states)

**Files:**
- Modify: `backend/app/routes/voice_campaigns.py`
- Create: `backend/tests/test_voice_campaign_add_numbers.py` (import `FakeDB`, `env`, `_campaign`, `_call`, `_lead` from `tests.test_voice_campaigns_routes`; register `env` via `from tests.test_voice_campaigns_routes import env  # noqa: F401`)

**Interfaces:**
- `class AddNumbersIn(AudienceIn): scheduled_for: datetime | None = None` (only read for done/stopped; `None` = start now).
- `def _new_people(db, tenant_id: str, campaign_id: str, audience: _Audience) -> tuple[list[dict], int]` → (people not yet in the campaign, how many were already in it). One `in_("phone", keys)` read per 100 keys on `CALLS` filtered by campaign + tenant. Keys are already bare digits, so no `phone_forms` here.
- `_filter_people(..., limit_text: str | None = None)`: the too-many sentence becomes `"That is {n:,} people. You can add at most 5,000 at a time. Please split it."` when called from the add routes.
- `POST /{campaign_id}/numbers/preview` (`require_view`, body `AudienceIn`) → `{**_stats(audience), "total": <new people>, "skipped_already": n}`.
- `POST /{campaign_id}/numbers` (`require_manage`, body `AddNumbersIn`) → `{"id", "status", "added", "skipped_already", "skipped_do_not_call", "skipped_invalid", "batch_id", "scheduled_for"}`.

**Rules for `POST /{id}/numbers`, in this order:**
1. `_get_campaign` (404 for another tenant's). `_require_enabled(tenant_id)`.
2. Status `draft` → 409 `"This campaign has not started yet."`.
3. AI campaign (`_uses_ai(mode, on_interested)`) while `config.ai_enabled` is false → 403 `AI_OFF` (same as call-again).
4. Status `stopped` with `stop_reason == "monthly_cap"` while this month's answered calls are still ≥ `config.monthly_answered_cap` (read with the `voice_campaign_month_usage` rpc, as `_usage` does; a failed read allows the add, the dispatcher re-checks every minute) → 409 `"This month's call limit is reached, so we can't start calling again. You can add numbers next month."`. Other stop reasons (`switched_off`, `ai_switched_off`, `ai_monthly_cap`) are already covered by rule 1/3 or the dispatcher; `client` is the normal case.
5. Done/stopped with `scheduled_for` → `_check_start_time` (its 400 sentences unchanged).
6. Build audience (`_build_audience`, 5,000 limit text), drop already-in people (`_new_people`). Zero left → 400 `"Everyone in this list is already in this campaign, or was skipped."`.
7. `_require_telecaller_for_connect` with the campaign's `on_interested` / `key_actions`, but downgrade like call-again instead of refusing (the client can't change the choice here).
8. Insert the batch (`_new_batch`) then the calls (`_insert_calls`). An insert error after the batch row → delete the batch's rows and the batch, 500 `"We could not save the list of people. Nothing was added. Please try again."`. A unique-violation (two adds racing) → same cleanup, 409 `"Someone added numbers to this campaign at the same moment. Please try again."`.
9. `total_count` = exact count of the campaign's call rows (re-counted, never `+=`).
10. State change, each a conditional update (`.eq("status", <old>)`):
    - running → stays running. Then **re-check**: if it is now `done` (the dispatcher closed it between steps 8 and 10), update `done → running`, `finished_at = None`. Kick the dispatcher.
    - scheduled → unchanged.
    - done / stopped, no `scheduled_for` → `running`, `started_at = now`, `finished_at = None`, `stop_reason = None`; kick the dispatcher.
    - done / stopped, `scheduled_for` → `scheduled`, `scheduled_for = when`, `finished_at = None`, `stop_reason = None`.
    - Conditional update lost (Stop pressed at the same instant) → the rows stay; if the campaign is now `stopped`, cancel this batch's still-`queued` rows, and return 409 `"This campaign was stopped while adding. The new numbers were not called."`.

- [ ] **Step 1: Failing tests** (`test_voice_campaign_add_numbers.py`), each with its exact asserts:
  - `test_preview_counts_already_in_campaign`: campaign running with calls for `9840671232`, `9360855863`; preview contacts `["98406 71232", "+91 9840671232", "6383269437", "123"]` → `total == 1`, `skipped_already == 1`, `skipped_invalid == 1`. Review Focus #3.
  - `test_add_to_running_joins_queue`: running campaign → 200, `added == 1`, status stays `running`, the new row is `queued` with the new `batch_id`, `total_count == 3`, `env.dispatched` has one entry.
  - `test_add_to_scheduled_keeps_schedule`: scheduled → status `scheduled`, `scheduled_for` unchanged, dispatcher not kicked.
  - `test_add_to_done_starts_now`: done with `finished_at` set → status `running`, `finished_at is None`, `started_at` set.
  - `test_add_to_done_later_schedules`: done + `scheduled_for` 2 days ahead 10:00 IST → `scheduled`; with 23:00 IST → 400 `"Calls can only start between 9 am and 9 pm"`. Review Focus #5.
  - `test_add_to_stopped_calls_only_new_people`: stopped, one old row `cancelled` → after add: old row still `cancelled`, new row `queued`, `stop_reason is None`, status `running`.
  - `test_stopped_by_monthly_cap_refused_while_cap_reached`: `stop_reason="monthly_cap"`, `env.db.usage = {"answered": 2000, "rupees": 0}` (cap 2000) → 409 and no rows inserted; below cap → 200. Review Focus #2.
  - `test_add_reopens_if_dispatcher_closed_it`: monkeypatch `_insert_calls` wrapper to flip the campaign to `done` right after inserting → final status `running`, `finished_at is None`. Review Focus #1.
  - `test_add_refusals`: draft → 409; another tenant's campaign → 404; everyone already in → 400 with the sentence above; AI campaign with AI off → 403. Review Focus #5.
  - `test_add_limit_is_per_add`: campaign already has 5,000 rows; adding 10 new → 200; adding 5,001 new → 400 `"You can add at most 5,000 at a time"`.
- [ ] **Step 2:** `cd backend && python -m pytest tests/test_voice_campaign_add_numbers.py -q` → FAIL (404 route).
- [ ] **Step 3: Implement** the routes and helpers above, next to `call_no_answers_again`.
- [ ] **Step 4:** `python -m pytest tests/test_voice_campaign_add_numbers.py tests/test_voice_campaigns_routes.py tests/test_voice_campaign_dispatcher.py -q` → all PASS.
- [ ] **Step 5:** `/code-review` on the diff (state changes + concurrency). Fix, re-run step 4.
- [ ] **Step 6: Commit** `feat(bulk-calls): add numbers to an existing campaign (skip people already in it, re-open done/stopped)`.

### Task 4: Results know about batches — `GET /{id}` returns `batches`, takes `?batch=`

**Files:**
- Modify: `backend/app/routes/voice_campaigns.py` (`get_campaign`, `_CALL_COLUMNS`)
- Test: `backend/tests/test_voice_campaign_add_numbers.py`

**Interfaces:**
- `_CALL_COLUMNS` gains `batch_id`.
- `def _batches(db, tenant_id: str, campaign_id: str) -> list[dict]` → oldest first, each `{"id", "created_at", "source_kind", "source_name", "added_count", "counts": {interested, not_interested, no_answer, queued, dialing, cancelled}, "cost_inr": float}`. One `BATCHES` read + one `voice_campaign_batch_counts` rpc. An rpc failure → counts of zero and cost 0 (the page must still load, same rule as `_costs`).
- `get_campaign(..., batch: str | None = None)`: `batch` must be one of this campaign's batch ids, else 400 `"That list is not part of this campaign."`; filters the call page with `.eq("batch_id", batch)`. Response gains `"batches": [...]`. `campaign.counts` / `cost_inr` stay whole-campaign (the frontend picks the batch's own counts for the tiles).

- [ ] **Step 1: Failing tests:**
  - `test_get_returns_batches_oldest_first`: campaign with a first batch (2 rows: 1 interested, 1 no_answer) and an added batch (1 row interested, `cost_inr` 1.2) → `batches[0]["source_kind"] == "first"`, `batches[0]["counts"]["interested"] == 1`, `batches[1]["counts"]["interested"] == 1`, `batches[1]["cost_inr"] == 1.2`.
  - `test_get_filters_calls_by_batch`: `?batch=<second>` → `total_calls == 1`; `?batch=<other campaign's batch>` → 400.
  - `test_batches_survive_rpc_failure`: `env.db.fail_rpc = {"voice_campaign_batch_counts"}` → 200, batches listed with zero counts.
- [ ] **Step 2:** run them → FAIL. **Step 3:** implement. **Step 4:** `python -m pytest tests/test_voice_campaign_add_numbers.py tests/test_voice_campaigns_routes.py -q` → PASS.
- [ ] **Step 5: Commit** `feat(bulk-calls): results list the batches and filter calls by batch`.

### Task 5: Frontend API client + copy prefill helper

**Files:**
- Modify: `frontend/lib/voiceCampaigns.ts`
- Create: `frontend/lib/voiceCampaignsCopy.ts`, `frontend/lib/voiceCampaignsCopy.test.ts`

**Interfaces:**
- Types: `VoiceBatch = { id: string; created_at: string; source_kind: "first" | "group" | "csv" | "paste" | "again"; source_name: string | null; added_count: number; counts: Pick<VoiceCounts, "interested" | "not_interested" | "no_answer" | "queued" | "dialing" | "cancelled">; cost_inr: number }`. `CampaignDetail` gains `batches?: VoiceBatch[]` (missing on an older backend → treat as `[]`). `VoiceCall` gains `batch_id?: string | null`. `VoiceAudienceSource = { source?: "csv" | "paste"; source_name?: string }`.
- `voiceCampaigns.addNumbersPreview(id: string, audience: VoiceAudience & VoiceAudienceSource) → Promise<VoicePreview & { skipped_already: number }>` (POST `/${id}/numbers/preview`).
- `voiceCampaigns.addNumbers(id: string, body: VoiceAudience & VoiceAudienceSource & { scheduled_for?: string }) → Promise<{ id: string; status: VoiceStatus; added: number; skipped_already: number; skipped_do_not_call: number; skipped_invalid: number; batch_id: string; scheduled_for: string | null }>`.
- `voiceCampaigns.get(id, { ..., batch?: string })` adds `batch` to the query string.
- `voiceCampaigns.create` body accepts `source?` / `source_name?`.
- `batchLabel(b: VoiceBatch): string` in `voiceCampaignsCopy.ts` → `"2 Dec · Group · Chennai leads"`, `"4 Dec · CSV · chennai-dec.csv"`, `"6 Dec · Pasted numbers"`, `"30 Nov · First list"`, `"1 Dec · Called again"` (date in India time, `d MMM`).
- `type CopiedSettings = { from: { id: string; name: string }; recordingId: string | null; recordingGone: boolean; onInterested: OnInterested; interestedAssign: InterestedAssign; keyRows: KeyRow[]; ai: AiChoices }`.
- `wizardFromCampaign(c: CampaignSummary, recordings: VoiceRecording[]): CopiedSettings` — `recordingGone` is true when `c.recording_id` is null or not in `recordings`; `keyRows` from `c.key_actions` sorted by key; `ai` = `defaultAiChoices()` overlaid with `c.mode` and `c.ai_settings` (`max_seconds` 300 → `minutes "5"`); missing fields use the same defaults as `CampaignSummary`'s comments ("callback", "shared", "recording").

- [ ] **Step 1: Failing vitest** (`voiceCampaignsCopy.test.ts`):
  - `copies every setting but name and people`: summary with `recording_id "r1"`, `key_actions {"9":"stop","2":"callback"}`, `on_interested "connect"`, `interested_assign "auto"`, `mode "ai"`, `ai_settings {goal:"Pongal offer", interested_rule:"", handover:"blind", on_ai_down:"recording", max_seconds:300}` and recordings `[{id:"r1",...}]` → `recordingId "r1"`, `recordingGone false`, `keyRows [{key:"2",action:"callback"},{key:"9",action:"stop"}]`, `onInterested "connect"`, `interestedAssign "auto"`, `ai.mode "ai"`, `ai.minutes "5"`, `ai.handover "blind"`.
  - `old campaign without a saved recording`: `recording_id null` → `recordingId null`, `recordingGone true`. Review Focus #4.
  - `recording deleted since`: `recording_id "r9"`, recordings `[{id:"r1"}]` → `recordingGone true`. Review Focus #4.
  - `older backend fields missing`: no `on_interested`/`mode`/`interested_assign` → `"callback"`, `"recording"`, `"shared"`.
  - `batchLabel` cases: the five strings above.
- [ ] **Step 2:** `cd frontend && npx vitest run lib/voiceCampaignsCopy.test.ts` → FAIL. **Step 3:** implement. **Step 4:** same command → PASS; `npm run typecheck` → 0 errors.
- [ ] **Step 5: Commit** `feat(bulk-calls): API client for add numbers and batches, copy-settings helper`.

### Task 6: Add-numbers screen + entry buttons

**Files:**
- Create: `frontend/components/call-iq/BulkCallsAddNumbers.tsx`
- Modify: `BulkCallsTab.tsx` (step `5` = add numbers, holds `addTo: CampaignSummary | null`), `BulkCallsHome.tsx` (`CampaignRow` button), `BulkCallsResults.tsx` (button)

**Interfaces:**
- `BulkCallsAddNumbers({ campaign, recordings, onDone, onBack, onCopy }: { campaign: CampaignSummary; recordings: VoiceRecording[]; onDone: (id: string) => void; onBack: () => void; onCopy: (c: CampaignSummary) => void })`.
- Reuses the audience picker from `BulkCallsSteps.tsx` (group / CSV / paste, its parsing and 5,000 messages) — lift it into an exported `AudiencePicker` there if it is not already one; do not duplicate CSV/paste parsing.
- `CampaignRow` gets `onAdd: () => void`; `BulkCallsHome` gets `onAddNumbers: (c: CampaignSummary) => void`; `BulkCallsResults` gets `onAddNumbers`.

**Screen (match the mockup's "Add numbers" screen):**
- Header `Add numbers to {name}` + status pill; line "They get the same call as everyone else in this campaign."
- Read-only tiles: Recording (name · length, from `recordings`; "Uploaded recording" when none), When they press 1, Pressed-1 people go to, Already in this campaign (`total_count` people). Under them: "These stay the same. Want a different recording? [Copy into a new campaign]" → `onCopy`.
- "Who should get this call?" picker → **Check numbers** calls `addNumbersPreview` → list: Numbers in this list / Already in this campaign: skipped / Asked not to be called: skipped / Not a valid number: skipped / **Will be added N**, then "Up to 5,000 numbers each time you add. A campaign can keep growing."
- By status: running → "This campaign is calling now. The N join the queue after the {queued} still waiting."; scheduled → "This campaign starts {indiaTimeText(scheduled_for)}. The N are called then, along with everyone else."; done/stopped → Start now / Start later (reuse the step-3 time picker + `defaultScheduleValue`) and "Calls only go out between 9 am and 9 pm, India time."; stopped also shows the amber line "This campaign was stopped on {d MMM}. Adding numbers will start calling again. Only the N new people are called. The {cancelled} people cancelled when it was stopped stay cancelled." (omit the last sentence when `counts.cancelled` is 0).
- Button: running/scheduled "Add N numbers"; done/stopped "Add N and start calling" / "Add N and schedule". Success → `onDone(id)` opens Results with the new batch picked. Errors show the server's sentence under the button (`errText`).
- Hidden for campaigns in `draft`. Row button label "+ Add numbers", small style (`SMALL_BTN`).

- [ ] **Step 1:** build the component and wiring; `npm run typecheck && npm run lint` → 0 errors.
- [ ] **Step 2: Commit** `feat(bulk-calls): add-numbers screen and buttons`.

### Task 7: Copy settings into a new campaign

**Files:** `BulkCallsHome.tsx` (⋯ menu per row), `BulkCallsResults.tsx` (button "Copy settings into a new campaign"), `BulkCallsSteps.tsx` (Start-from card), `BulkCallsRecordingStep.tsx`, `BulkCallsTab.tsx`

**Interfaces:**
- Consumes `wizardFromCampaign`, `CopiedSettings` (Task 5).
- `BulkCallsTab`: `startCopy(c: CampaignSummary)` → `reset()`, apply `wizardFromCampaign(c, recordings)` to `recordingId`, `onInterested`, `interestedAssign`, `keyRows`, `ai`; keep `copiedFrom: { id; name } | null` and `recordingGone: boolean`; `name` stays empty; `setStep(1)`.
- Step 1 card "Start from" with radios **Blank** / **Copy an old campaign** + a select of the campaign list (the home list's data, newest 50). Choosing one calls `startCopy`; Blank calls `reset()` but keeps the audience already picked. When copying, the teal note: "Copied from {name}: recording {rec}, pressing 1 → {action}, keys {…}, pressed-1 people → {Shared list|Given to a free telecaller}. You can change any of these in the next steps. Its results stay with {name}."
- Recording step: a "Copied" tag next to the pre-selected recording; when `recordingGone`, the amber row "The old recording was deleted. Pick one below or upload a new one." and nothing pre-selected. Under Campaign name: "Give it a new name: this is a separate campaign with its own results."
- Confirm step: "Copied" tags on the press-1, keys and pressed-1-people lines (all still editable, as today).
- Home row ⋯ (aria-label "More for {name}") opens a one-item menu "Copy settings into a new campaign"; closes on outside click and Escape.

- [ ] **Step 1:** implement; `npm run typecheck && npm run lint && npm test` → 0 errors, all PASS.
- [ ] **Step 2: Commit** `feat(bulk-calls): copy an old campaign's settings into a new one`.

### Task 8: Batch filter on Results

**Files:** `frontend/components/call-iq/BulkCallsResults.tsx`

- Under the header, label "Added" + select: "All batches ({total} people)" then one option per `detail.batches` as `batchLabel(b) · {added_count} people`. Shown only when there are 2+ batches.
- Picked batch → tiles use `batch.counts` and `batch.cost_inr`; a line "Added on {d MMM} from {source}. {added_count} people."; the call list reloads with `get(id, { batch, result, limit, offset })`. "All" → today's behaviour exactly.
- Call table gains an "Added" column (`d MMM · Group|CSV|Pasted|First list|Called again`), hidden below `sm`.
- After an add (`onDone`), Results opens with the new batch picked.

- [ ] **Step 1:** implement; `npm run typecheck && npm run lint && npm test` → PASS.
- [ ] **Step 2: Commit** `feat(bulk-calls): filter results by the list people came from`.

### Task 9: Verify end to end, docs, finish

- [ ] **Step 1: Full checks:** `cd backend && python -m pytest -q` → all PASS; `cd frontend && npm run typecheck && npm run lint && npm test` → 0 errors.
- [ ] **Step 2: `/code-review`** on the whole diff, then `/simplify`. Fix and re-run Step 1.
- [ ] **Step 3: Browser QA** in the built-in browser (Prem signs in if asked): backend via `make dev-backend` only (safe mode: scheduler paused, outbound dry-run), frontend with `NEXT_PUBLIC_API_URL=http://localhost:8000`. On a test campaign: add pasted numbers to a done campaign (Start now + Start later), to a stopped one (warning shows), one with a number already in it (skipped count), the batch dropdown changes tiles, copy a campaign with a deleted recording (amber row). Desktop + phone width. Screenshot each.
- [ ] **Step 4: Docs:** `.agents/context/subsystem-notes.md` Bulk Calls section: batches, "add re-opens done/stopped", the dispatcher race and its re-check, monthly-cap refusal. `.agents/decisions/log.md`: migration 369 in the index.
- [ ] **Step 5:** `git fetch`, check `HEAD..origin/main` for teammate commits on these files; rebase and re-run Step 1 if any. Commit docs. Do not push — ask Prem.
