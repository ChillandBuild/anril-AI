# Record Every Bulk Call — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every answered bulk call (the robot message, the key press, and the live telecaller talk after a press of 1) is recorded by Piopiy, copied into Anril's private recordings bucket, playable on the campaign's results list, and — when a telecaller actually talked — shows up in Call reviews with AI scoring.

**Architecture:** One Piopiy `record` step goes FIRST in the call's pipeline (docs: recording runs until hang-up, one file). The recording link arrives in the after-call report we already receive (Piopiy has no separate recording webhook — dashboard checked 2026-12-03: types are only Call Notification / Call Report). A one-minute sweep downloads each link into the `call-recordings` bucket (store path, sign on read — `services/call_recordings.py` rule). A talked-live call also gets a `call_logs` row so the existing AI pipeline scores it.

**Tech Stack:** FastAPI + Supabase (Python), Next.js frontend, Piopiy v3 PCMO API.

**Spec:** this conversation (2026-12-03): Prem chose "record every bulk call" (option B on whiteboard 8KyDSsuN2GV48yZryDducV). Piopiy docs read: doc.piopiy.com/piopiy-voice/docs/pcmo-actions/record, /connect, /play_get_input, /outbound-calls.

## Global Constraints

- Store the bucket PATH in the database, never a public link; every API response signs via `sign_recordings()` (services/call_recordings.py header).
- A kill switch: `settings.piopiy_record_calls` (env `PIOPIY_RECORD_CALLS`), default **False**. Off = call bodies exactly as today.
- Migration number **366** (latest on origin/main is 365). Undo file in `migrations/undo/`.
- Customer copy says "Anril", never "Aira".
- Webhook (CDR route) and migration work is done by the planner, never a worker.
- AI-agent calls (`build_agent_call_body`) are OUT of scope: Piopiy refuses unknown fields there, and they already keep a transcript (`voice_ai_calls`).
- Tests: `cd backend && .venv/bin/python -m pytest`; frontend `npm run typecheck && npm run lint`.

## Review Focus

1. **Report repeated / arrives twice** → link saved once, file fetched once, one `call_logs` row (CAS on `recording_path IS NULL`, `call_log_id IS NULL`).
2. **Link expired or 404 when fetched** → retried by the sweep up to 5 times, then left as "No recording"; never blocks the call's result.
3. **Unanswered call / no link in report** → nothing saved, nothing swept, row shows no player.
4. **Telecaller rung but missed (connect_status missed)** → recording still stored on the bulk row, but NO `call_logs` row (no human talk to score).
5. **Viewer without access** → results route is already gated by `bulk_calls.view`; links are 4-hour signed links, never paths.

---

### Task 1: Record step behind a kill switch + learn the report's field name

**Files:**
- Modify: `backend/app/config.py` (add `piopiy_record_calls: bool = False`)
- Modify: `backend/app/services/piopiy_client.py` (`build_call_body`, `build_telecaller_call_body`)
- Modify: `backend/app/routes/voice_campaign_hooks.py` (`piopiy_call_report`)
- Test: `backend/tests/test_piopiy_client.py`, `backend/tests/test_voice_campaign_hooks.py` (create if absent)

**Interfaces:**
- Produces: `RECORD_STEP = {"action": "record", "format": "mp3", "channels": "dual"}` in piopiy_client; `report_recording_hint(payload: dict) -> dict` in voice_campaign_hooks returning only keys whose name contains `record` or `file` (values cut to 200 chars).

- [ ] **Step 1: failing tests**
  - `test_record_off_keeps_body_unchanged`: flag False → `pipeline[0]["action"] == "play_get_input"` and `options["record"] is False`.
  - `test_record_on_puts_record_step_first`: flag True → `pipeline[0] == RECORD_STEP`, `pipeline[1]["action"] == "play_get_input"`, `"record" not in options`.
  - `test_telecaller_body_record_on`: flag True → `pipeline == [RECORD_STEP, <connect step>]`.
  - `test_report_recording_hint_keeps_only_record_keys`: `{"call_id": "x", "record_url": "https://p/1.mp3", "recording": {"file": "a"}}` → `{"record_url": "https://p/1.mp3", "recording": "{'file': 'a'}"[:200]}`.
- [ ] **Step 2:** run, see FAIL.
- [ ] **Step 3:** implement. In `piopiy_call_report` log `report_recording_hint(payload)` at INFO next to the existing line 130 log, only when the flag is on.
- [ ] **Step 4:** run the two test files, then the full backend suite. PASS.
- [ ] **Step 5:** commit `feat(bulk-calls): record step behind PIOPIY_RECORD_CALLS, log the report's recording fields`.

### GATE G: one test call (needs Prem: push + phone)

- [ ] Prem says push → push to main (Render deploys).
- [ ] Prem sets `PIOPIY_RECORD_CALLS=true` on Render (check no other client campaign is running first: `select count(*) from voice_campaigns where status='running'`).
- [ ] Prem runs a 1-person campaign to his own phone, "on press 1: connect to a telecaller" with a second phone as the telecaller. He answers, presses 1, talks ~30 s on the second phone, hangs up.
- [ ] Read Render logs for `report side=` lines. Write down in this plan: (a) the field holding the link, on which leg's report; (b) does a plain GET of the link return audio, or does it need `Authorization: Bearer <piopiy_token>`; (c) does ONE file contain the message AND the live talk; (d) format/size.
- [ ] Prem sets `PIOPIY_RECORD_CALLS=false` again until Task 5 ships.
- **Run 1 (2026-12-03 14:54 UTC, "New year", Astro Tamil - ORG): FAILED, account-side.** Answered at 14:54:37.201, cut at .241; report had a new key `application_error`, hangup reason UNKNOWN. Piopiy dashboard call detail: "Recording not enabled". The record step errors when recording is off for the Piopiy account, and Piopiy then stops the whole pipeline. Flag set back to false (deploy dep-dc8p45uc live 16:02 UTC). Blocked on Piopiy enabling recording for the account; then repeat run 1.
- **If (c) fails** (record step ignored, like the old "play before prompt" step in the piopiy_client.py header): switch to `connect.params.options.recording = {"enabled": true, "channels": "dual", "format": "mp3"}` in `build_connect_step` — live talk only — and tell Prem before continuing.

### Task 2: Save the link from the report (migration 366)

**Files:**
- Create: `backend/supabase/migrations/366_bulk_call_recordings.sql`, `undo/366_bulk_call_recordings_undo.sql`
- Modify: `backend/app/services/voice_campaign_results.py` (`_close_with_report`, `record_connect_report`)
- Test: `backend/tests/test_voice_campaign_results.py`

**Interfaces:**
- Produces columns on `voice_campaign_calls`: `recording_source text` (Piopiy's link), `recording_path text` (our bucket path), `recording_attempts int not null default 0`, `call_log_id uuid references call_logs(id) on delete set null`. Partial index `(created_at) where recording_source is not null and recording_path is null`.
- Also: `call_logs_provider_check` gains `'piopiy'`.
- Produces: `recording_link(payload: dict) -> str | None` (reads the field found at Gate G; `https://` only, ≤ 500 chars, else None).

- [ ] Tests: `test_report_with_link_saves_recording_source`, `test_report_without_link_saves_nothing`, `test_non_https_link_is_ignored`, `test_repeat_report_does_not_overwrite_source` (+ the leg-b case if Gate G found the link on leg b).
- [ ] Implement; apply 366 live (`apply_migration`), confirm with `list_tables`.
- [ ] Full suite PASS; commit `feat(bulk-calls): save the recording link from Piopiy's report (migration 366)`.

### Task 3: Fetch sweep — copy recordings into the private bucket

**Files:**
- Create: `backend/app/services/bulk_call_recordings.py`
- Modify: `backend/app/queue/tasks.py` (run it in the existing per-minute task, try/finally like `process_interested_alerts`)
- Test: `backend/tests/test_bulk_call_recordings.py`

**Interfaces:**
- Produces: `fetch_pending(db, limit: int = 20) -> int` (files stored). Path `bulk/{row_id}.mp3` — the `bulk/` folder is REQUIRED: the nightly `sweep_orphan_recordings` (commit 1e404e56) lists only the bucket root's uuid-named files and deletes any with no `call_logs` row, so a root-level bulk file would be wiped at 03:50 IST. Test: `test_path_is_under_bulk_folder`. Reuses `call_ai_pipeline.is_audio_payload`. Auth per Gate G (b).
- Consumes: Task 2 columns.

- [ ] Tests: `test_fetch_stores_path_and_never_a_link`, `test_404_bumps_attempts_and_keeps_path_null`, `test_gives_up_after_5_attempts`, `test_non_audio_body_is_not_stored`, `test_row_with_path_is_skipped`.
- [ ] Implement (update guarded by `.is_("recording_path","null")`); full suite; commit `feat(bulk-calls): copy call recordings into the private bucket`.

### Task 4: Talked-live calls go to Call reviews + AI scoring

**Files:**
- Modify: `backend/app/services/bulk_call_recordings.py` (`log_live_talk(db, row) -> str | None`)
- Test: `backend/tests/test_bulk_call_recordings.py`

**Interfaces:**
- After a file is stored AND `connect_status == 'answered'` AND `connect_caller_id` AND `lead_id`: insert `call_logs` {tenant_id, lead_id, caller_id: connect_caller_id, provider 'piopiy', direction 'outgoing', status 'completed', disposition 'answered', feedback_source 'automatic', duration_seconds: connect_seconds, recording_url: path, ai_status 'pending', ai_attempts 0, created_at: answered_at}; set `voice_campaign_calls.call_log_id` (CAS on null). `call_group` has no NULL in its check: read its column default live before inserting.
- Before coding: `grep -rn "provider" app/routes/calls.py app/services/call_ai_pipeline.py app/routes/call_reviews*` — any `eq("provider","telecmi")` filter that would hide these rows gets listed here and widened.

- [ ] Tests: `test_answered_connect_creates_one_call_log`, `test_missed_connect_creates_none`, `test_second_run_does_not_duplicate`, `test_call_log_has_path_not_link`.
- [ ] Implement; full suite; commit `feat(bulk-calls): talked-live bulk calls appear in Call reviews and get AI scoring`.

### Task 5: Play button on the results list + consent tip

**Files:**
- Modify: `backend/app/routes/voice_campaigns.py` (results rows ~line 909: add `recording_url` = signed link from `recording_path` via `sign_recordings`)
- Modify: `frontend/lib/voiceCampaigns.ts` (`VoiceCall.recording_url?: string | null`)
- Modify: `frontend/components/call-iq/BulkCallsResults.tsx` (row: `<audio controls preload="none">` under the sub-line when present)
- Modify: `frontend/components/call-iq/BulkCallsRecordingStep.tsx` (one line: "Tip: start your message with 'This call may be recorded.'")
- Test: `backend/tests/test_call_recordings.py` guard must still pass (route signs); route test `test_results_rows_carry_signed_recording_url`.

- [ ] Backend test → implement → full suite. Frontend typecheck + lint.
- [ ] UI QA in the built-in browser on the Gate G campaign's results page; screenshot.
- [ ] Commit `feat(bulk-calls): play each bulk call's recording on the results list`.

### Task 6: Docs, then switch on

- [ ] `.agents/context/subsystem-notes.md` Bulk Calls block: record step, link field (Gate G), sweep, call_logs for talked-live, kill switch.
- [ ] `.agents/decisions/log.md`: 2026-12-03 entry, migration 366, why B over A.
- [ ] Extend `sweep_orphan_recordings` (services/call_recordings.py) to also list `bulk/` and keep a file when a `voice_campaign_calls.recording_path` points at it; test that a bulk file with a row survives and one without is removed.
- [ ] `/code-review` on the whole diff → `/simplify` → verification-before-completion. Push only on Prem's word; Prem sets `PIOPIY_RECORD_CALLS=true`.
