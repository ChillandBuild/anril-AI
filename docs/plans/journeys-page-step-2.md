# Journeys page, step 2: the screen

Written 20 Dec 2026. Step 1 (the engine, `docs/plans/journeys-engine-step-1.md`) is committed and pushed (f2c044df).
Design: the whiteboard "Anril customer journey + Journeys engine" (https://claude.ai/artifact/AJVunvaswKzvKCJggmXWrW)
and the scope canvas "Journeys page, step 2: what goes in" (https://claude.ai/artifact/SBRNv1XoD7NoQ3VV3roQgj).

## What Prem has decided (20 Dec)

- **Journeys is its own menu item.** Settings → Automations stays exactly as it is. Today's senders (booking
  reminders, star request, come-back offer) are not listed on the Journeys page in this step.
- **All of it goes in:** the list, the step editor and Test on my number, plus A (report for each journey), B (card in
  the chat panel) and C (ready-made journeys).
- Only what the step 1 engine can do: starts are **Came** and **Didn't come**; steps are "wait, then send" (your
  text with a backup template, or a template). Everything else on the board waits for steps 3–5.

## What step 2 ships, in one paragraph

A Journeys page in the main menu (Engage section, after Auto-Messages) with On / Off / Ready-made tabs, the daily-limit
line, a table of journeys, an editor page for one journey (steps, services, stops, test on my number, report, who's in
it), and a Journeys card in the customer panel next to the chat. Backend: two read endpoints (report, one customer's
journeys), one switch endpoint, and one read-only SQL function (migration 409). Nothing sends until an owner turns a
journey on, same as step 1.

## A. Backend (small; I build it, test first)

### A1. Migration `409_journey_report.sql` (read-only SQL function; check the next free number again before applying)

```sql
CREATE OR REPLACE FUNCTION public.journey_report_counts(p_tenant_id uuid, p_journey_id uuid)
RETURNS TABLE(kind text, step_index int, key text, n bigint)
LANGUAGE sql STABLE SET search_path = public AS $$
  SELECT 'run_status', NULL::int, status, count(*) FROM journey_runs
   WHERE tenant_id = p_tenant_id AND journey_id = p_journey_id AND test_phone IS NULL GROUP BY status
  UNION ALL
  SELECT 'stop_reason', NULL, coalesce(stop_reason, 'unknown'), count(*) FROM journey_runs
   WHERE tenant_id = p_tenant_id AND journey_id = p_journey_id AND test_phone IS NULL AND status = 'stopped'
   GROUP BY stop_reason
  UNION ALL
  SELECT 'step_status', s.step_index, s.status, count(*) FROM journey_sends s
   WHERE s.tenant_id = p_tenant_id AND s.journey_id = p_journey_id AND s.lead_id IS NOT NULL
     AND s.status <> 'waiting' GROUP BY s.step_index, s.status
  UNION ALL
  SELECT 'waiting_reason', NULL, coalesce(s.reason_code, 'unknown'), count(*) FROM journey_sends s
   JOIN journey_runs r ON r.id = s.run_id AND r.status = 'running'
   WHERE s.tenant_id = p_tenant_id AND s.journey_id = p_journey_id AND s.lead_id IS NOT NULL
     AND s.status = 'waiting' GROUP BY s.reason_code;
$$;
REVOKE ALL ON FUNCTION public.journey_report_counts(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.journey_report_counts(uuid, uuid) FROM anon, authenticated;
GRANT EXECUTE ON FUNCTION public.journey_report_counts(uuid, uuid) TO service_role;
```

Same pattern as migration 326 (`ai_report_card_counts`). 409 also adds `journey_runs_lead_idx (lead_id, updated_at DESC)` for the chat panel card (408 has no index on lead_id). Undo: `undo/409_journey_report_undo.sql` drops the function.
Why a SQL function and not counting rows in Python: supabase-py returns at most 1,000 rows a call, so counting
in Python would be wrong for a busy journey; grouped counts are one call.
Test runs are left out (`test_phone IS NULL`; a test run's sends have no lead). "Waiting" rows are rewritten when the
step finally goes, so the report can only say who is **held right now**, not how many were held in the past.

### A2. `GET /api/v1/journeys/{journey_id}/report` (journeys.view)

`services/journeys.py`: `report(db, tenant_id, journey_id) -> dict`, calling `get_journey` first (404 for another
business), then the RPC, shaped as:

```json
{"started": 120, "running": 15, "finished": 64, "stopped": 41,
 "steps": [{"index": 0, "what": "Your text", "sent": 118, "sent_fallback": 0, "failed": 2, "skipped": 0}, ...],
 "held_now": [{"code": "hours", "words": "Outside the hours messages go out", "n": 12}, ...],
 "stopped_why": [{"code": "booked", "words": "Booked again after this journey started", "n": 25}, ...]}
```

`steps` has one entry per step of the journey's **current** steps (`what` from the step: "Your text" or the template
name); counts for step indexes past the current length (an older, longer version) are added to a last row
"Earlier versions". Words come from `journey_runs.words(code)`.

### A3. `GET /api/v1/journeys/for-lead/{lead_id}` (journeys.view)

`services/journey_runs.py`: `for_lead(db, tenant_id, lead_id) -> list[dict]`: that customer's runs in this business
(test runs can't match: they have no lead), running first, then the 5 latest finished or stopped. Each:
`{run_id, journey_id, journey_name, status, step: next_index + 1, steps: len(run.steps), next_at, hold_until,
stop_words, finished_at: updated_at}`. Filtered by `tenant_id` and `lead_id`; nothing about the lead itself is
returned. Declared before `/{journey_id}/...` routes; `lead_id: UUID` so a bad id is a 422.

### A4. `POST /api/v1/journeys/{journey_id}/enabled` body `{"on": bool}` (journeys.manage)

`services/journeys.py`: `set_enabled(db, tenant_id, journey_id, on) -> dict`. **Turning off never validates**
(today's PATCH re-validates the whole journey, so a template that lost its approval would make "off" fail; off must
always work). Turning on runs `validate()` on the stored journey and returns its JourneyError words as a 400.
Running customers stop at their next due step with "journey_off" (step 1 already does this).

### A5. Tests (written first, seen failing)

`tests/test_journeys_report.py`
- `test_report_counts_and_words`: fake rpc handler returns rows for each kind → shaped dict, words filled in.
- `test_report_other_business_is_404`: journey of tenant B, caller tenant A → 404, rpc never called.
- `test_report_old_version_steps_fold_into_earlier_versions`: rpc returns step_index 3 for a 2-step journey → a last
  "Earlier versions" row.
- `test_report_migration_text`: 409 file has `test_phone IS NULL`, `lead_id IS NOT NULL`, the REVOKE / GRANT lines,
  and the undo file drops the function.

`tests/test_journeys_routes.py` (add)
- `test_for_lead_lists_running_first_then_five_latest`: 1 running + 7 finished → 6 rows, running first.
- `test_for_lead_other_business_sees_nothing`: runs of tenant B for that lead id → `[]`.
- `test_for_lead_needs_view_permission`: caller without journeys.view → 403.
- `test_enabled_off_skips_validation`: journey whose template is no longer approved → off works (200, enabled false).
- `test_enabled_on_validates`: same journey → on is a 400 with "Step 1: pick an approved template".
- `test_enabled_needs_manage`: view-only caller → 403.

## B. Frontend

All new files under `frontend/app/dashboard/journeys/` unless named. Look: the app's own (teal #038285, existing
`Select`, `SwitchPill`, `ConfirmSheet`, card and button classes), matching the scope canvas.

### B1. `frontend/lib/journeysApi.ts` (+ `journeysApi.test.ts`)

Types `Journey`, `JourneyStep`, `JourneyBody`, `JourneyRun`, `JourneyReport`, `LeadJourney`, `JourneySettings`, and
calls: `list`, `triggers`, `settings`, `saveSettings(dailyCap)`, `create(body)`, `update(id, body)`, `remove(id)`,
`setEnabled(id, on)`, `runs(id)`, `report(id)`, `test(id, phone)`, `stopRun(runId)`, `forLead(leadId)`.
Test: each call hits the right path and method, with the right body (same style as `automationsApi.test.ts`).

### B2. `journeysLogic.ts` (+ `journeysLogic.test.ts`), pure, no React

- `JourneyDraft` / `DraftStep` (`wait`, `unit`, `kind: "text" | "template"`, `text`, `template`, `backup`,
  `canWait`, `skipOn`, `skipTemplate`, `skipHours`).
- `waitToMinutes(wait, unit)`: whole number, **0 allowed**, up to 400 days; else null.
- `draftFromJourney(j)`, `draftToBody(draft, varsFor)`: `varsFor` the same rule as Lead Reply (a template with
  placeholders gets `["name"]`, using `placeholderCount` from `leads/leadReplyLogic.ts`).
- `firstProblem(draft)`: the same rules and words as `journeys.validate` on the server (name, 1–5 steps, wait range,
  text needs a backup template, template picked, skip template and hours).
- `PRESETS`: the ready-made list. Two usable:
  - "Next-day check-in": Came → wait 1 day → your text, backup template to pick, skip if `feedback_ask` (the star
    request) went in the last 24 hours.
  - "Missed you": Didn't come → wait 2 hours → template to pick.
  Seven shown as "Coming later" (6-month recall, abandoned cart, asked the price, birthday, reorder reminder, exchange
  window, offer ending), with no button.
- `nextStepText(run)`: "Step 2 of 3 · next Tue 10 AM" (IST), "Waiting: outside message hours" when held.
- `heldWords`, `statusLabel` for the history list.
Tests: `waitToMinutes` (0 ok, 400 days ok, 401 days null, "1.5" null), `draftToBody` round trip, every
`firstProblem` message, each preset builds a draft that passes `firstProblem` once templates are picked,
`nextStepText` for running / held / finished.

### B3. List page `page.tsx` (`/dashboard/journeys`)

- Header "Journeys", **+ New journey** (manage only).
- Tabs: **On (n)**, **Off (n)**, **Ready-made**.
- Limit line: "Messages go out 9 AM – 9 PM · a journey step waits once a customer has had 3 automatic messages today ·
  Change". The hours part reuses `components/business-details/MessageHoursLink.tsx` (the existing setting, not a
  copy); "Change" opens a small sheet with a 1–10 number (`saveSettings`).
- Table: Journey · Starts when · Steps · In it now · On (`SwitchPill`, `setEnabled`). Turning off asks first when
  someone is in it: "12 customers in it will stop getting it." A row opens the editor.
- Empty state: "No journeys yet" + the two ready-made ones.
- View-only users see everything, no switches or buttons.

### B4. Editor page `[id]/page.tsx` (`/dashboard/journeys/new`, `/dashboard/journeys/<id>`)

Sections, top to bottom (left column on desktop; right column: the WhatsApp preview of the open step):
1. Name.
2. **Starts when**: Came / Didn't come; services: All, or pick (from `GET /journeys/services`, journeys.view, read-only;
   not Bookings' `/setup`, which creates a settings row on first open and needs bookings access).
3. **Steps** (`JourneySteps.tsx`): each "Wait [n] [minutes|hours|days], then send": Your text + backup template, or a
   template (approved ones only in the lists). Per step: "May wait for message hours and the daily limit" (on by
   default) and "Skip if [template] went to them in the last [24] hours". Add step (up to 5), remove step.
   Not reused from the Lead Reply ladder on purpose: that one switches text to a template after 24 hours from a
   reply, has AI steps and a 30-day maximum; journeys have none of those.
4. **Stops when**: books again (on by default), replies (off by default); fixed line "Always: they say STOP, or
   your team takes over the chat (waits until it's handed back)".
5. Buttons: **Save**, **Turn on / Turn off**, **Test on my number**, **Delete** (in a menu).
   - Editing a journey with customers in it shows: "People already in it keep the old steps. New starts get these."
   - Delete asks: "Its history and report go too. To keep them, turn it off instead."
6. Below, on an existing journey: **Report** (`JourneyReport.tsx`, A2) and **Who's in it** (`JourneyRuns.tsx`, the
   runs list with each step's history and **Stop for this customer** for manage users).

### B5. Test on my number (`TestSheet.tsx`)

Sheet with the phone field, the line "Every wait becomes 1 minute. The name in templates shows as \"Test\".", Start
test, then the test run's steps as they happen (polls `runs(id)` every 10 s while that run is running, stops after
10 minutes). Needs a saved journey: with unsaved changes the button says "Save first to test". Shows the server's
words for 429 (5 a minute, 20 a day) and invalid numbers.

### B6. Chat panel card (`frontend/components/chats/CustomerJourneys.tsx`)

In `components/lead-details-panel.tsx`, above `<CustomerFiles>`. Shown only to users with journeys.view; hidden
when the customer has never been in a journey. Running journeys with `nextStepText` and **Stop for {name}**
(journeys.manage, asks first), then "Finished: Missed you, 2 Dec" lines. Loads with SWR on `forLead(lead.id)`.

### B7. Menu, header, roles

- `components/MoreMenu.tsx`: new entry `{ key: "journeys", icon: Route, label: "Journeys", section: "engage",
  pages: [{ href: "/dashboard/journeys", permissionAny: ["journeys.view", "journeys.manage"], feature:
  "outbound_messaging" }] }`, right after Auto-Messages. Plus whatever `components/nav/navSections.ts` and the phone
  tabs need for a new Engage page (checked against their tests during the build).
- `components/AppHeader.tsx`: title "Journeys", description "Messages that go out by themselves after something
  happens, step by step."
- `app/dashboard/roles/page.tsx`: a "Journeys" row in the Messaging group (readKeys journeys.view, writeKeys
  journeys.manage), or owners can't give it to anyone.
- Tests: the existing `MoreMenu.test.ts`, `chipRow.test.ts`, `navSections.test.ts` updated for the new entry.

## C. Order of work

1. A1–A5 backend, test first (me: the migration and RPC are never delegated).
2. B1–B2 api + logic with their tests.
3. B3–B7 screens.
4. `/code-review`, `/simplify`; backend `PYTHONUTF8=1 python -m pytest`; frontend `npm run typecheck && npm run lint
   && npm test`.
5. UI QA in the built-in browser: local backend via `bash scripts/dev-backend.sh` (scheduler paused, sends dry-run),
   frontend on it with `NEXT_PUBLIC_API_URL=http://localhost:8000`, on Anril AI Tech (Education, a WhatsApp number):
   create from a ready-made, edit, turn on/off, test on Prem's number only with Prem's yes, report, chat card, phone
   width.
6. Migration 409 applied live only on Prem's yes. Commit and push only when Prem says.

## D. Review: ways this could be wrong (checked against the code)

1. **"Off" failing** because PATCH re-validates templates → A4, a switch that never validates when turning off.
2. **Report counts wrong past 1,000 rows** (supabase-py page size) → grouped counts in SQL (A1).
3. **"Held" history doesn't exist**: waiting rows are rewritten on send → the report says "held right now" only.
4. **Test runs in the report or the chat card** → excluded by `test_phone IS NULL` / `lead_id IS NOT NULL`; a test
   run has no lead, so `for_lead` can't return one.
5. **Editing a running journey surprises people** → runs keep their own steps (step 1); the editor says so.
6. **Deleting loses the report** (open item 16 in step 1) → the delete sheet says so and offers "turn it off instead".
   A soft archive stays out unless Prem asks.
7. **Staff without bookings.view** can't load services → the picker hides and the saved choice is kept.
8. **Ready-made "Next-day check-in" doubling with the star request** (board note on 19/20) → it skips when
   `feedback_ask` went in the last 24 hours.
9. **Route clash**: `/for-lead/{lead_id}` vs `/{journey_id}/runs` → different segment counts and both typed UUID;
   a route test covers it.
10. **Roles screen hardcodes its groups** → without B7's row nobody but owners could get Journeys.
11. **Message hours link**: the hours live on an existing settings page; the list links there, it doesn't copy them.

## E. Not in step 2

Waiting "until before the next sitting", an "Alert staff" step, AI-written steps, the next-sitting and birthday fields,
replied/booked counts for each step, today's senders on the Journeys page, and the starts the 7 "Coming later" cards
need (board steps 3–5).
