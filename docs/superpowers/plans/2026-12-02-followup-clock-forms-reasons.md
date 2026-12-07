# Follow-ups: three clocks, instant forms, visible reasons — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give Lead Reply and Campaign follow-ups the same three clock options (last reply / our last message / both), let them target specific Instant forms, scope "already bought / Lost" to the current round, and record every held or dropped step in History with a plain-words reason.

**Architecture:** A new shared module `services/followup_clock.py` holds the pure clock rule, the "our last message" and lead-forms readers, the reason words and the waiting-row writer; both engines call it. Migration 362 adds the columns and statuses. The two routes and the shared frontend pieces gain `clock`, `target_form_ids` and the new History statuses.

**Tech Stack:** FastAPI + supabase-py, pytest with `tests/fake_supabase.FakeSupabase`; Next.js + Tailwind, vitest.

**Spec:** `docs/superpowers/specs/2026-12-02-followup-clock-forms-reasons-design.md` (approved 2026-12-02; read its "Planner's calls" section). Builds on `2026-11-30-lead-reply-followups-design.md` and `2026-12-01-campaign-followups-design.md`.

## Global Constraints

- Customer copy says "Anril", never "Aira".
- Backend tests: `cd backend && PYTHONUTF8=1 python -m pytest <files> -q -p no:cacheprovider` (never bare `pytest`).
- Frontend verify: `npx tsc --noEmit` AND `npx next lint` AND `npx vitest run`.
- No git commit, no push: leave changes uncommitted; each task ends with "stop for review".
- Migration and both engines' round / claim / hold logic: planner (Opus) only.
- Clock values exactly `last_reply`, `our_last`, `both`; default `both` for new follow-ups; the live Lead Reply follow-up becomes `last_reply`; the two old campaign follow-ups become `our_last` AND `enabled = false`.
- Follow-up messages never move "our last message": exclude `messages.reply_source = 'reengagement'`.
- Status values: existing `sent`, `sent_fallback`, `failed`, `skipped_window` + new `waiting`, `skipped`; reason codes exactly as the spec's Reasons table plus `superseded`.
- `waiting` rows: never "handled", never counted in the daily limit / day-step rule / Sent page / reports; updated in place only when status or reason changes; on resolution `created_at` = that moment.
- UI sizes as the current follow-up cards (h-7 controls, text-xs/13px).

## Review Focus

1. A lead says "hi", the AI answers, the lead goes quiet: under `both` the clock is our AI reply (whichever came last), not two rounds. Test in Task 3.
2. A waiting row exists and the lead writes again (new round): the old row becomes `skipped/superseded`, the new round starts at step 1, and nothing is sent twice. Test in Task 3.
3. A buyer from before the round gets every step, including a 24 h+ template; a purchase during the round stops it with `skipped/bought`. Test in Tasks 3 and 4.
4. Instant forms ticked with one form: a lead from another form, and a lead from WhatsApp when WhatsApp is also ticked, behave correctly (filtered / unaffected). Test in Task 3.
5. 1,000+ leads we messaged (Lead Reply `our_last` candidates): paged, every one considered. Test in Task 3.

---

### Task 1: Migration 362 — planner

**Files:** Create `backend/supabase/migrations/362_followup_clock_forms_reasons.sql` and `undo/362_..._undo.sql`.

- [ ] Write it per the spec's "Data" section and Planner's call 1:
  - `lead_reply_followups`: add `clock` (default `'both'`, check) and `target_form_ids`; then `UPDATE ... SET clock = 'last_reply'` for existing rows.
  - `campaign_followups`: drop and re-add the clock check; `'broadcast'` → `'our_last'` with `enabled = false`; default `'both'`; add `target_form_ids`.
  - Both sends tables: status check adds `'waiting','skipped'`; add `reason_code text`, `updated_at timestamptz`.
- [ ] Apply live through Supabase MCP. If it's declined, give the user the SQL-editor steps.
- [ ] Verify with `execute_sql`: LR clock `last_reply`; campaign rows `our_last`, off.
- [ ] Stop for review.

### Task 2: Shared module `services/followup_clock.py` (+ `NoSenderAvailable.reason`)

**Files:** Create `backend/app/services/followup_clock.py`, `backend/tests/test_followup_clock.py`. Modify `backend/app/services/reengagement_service.py` (`NoSenderAvailable(reason: str = "no_sender")`; raise with `"template"` where the template isn't approved).

**Interfaces (produces):**
```python
CLOCKS = ("last_reply", "our_last", "both")
def clock_start(clock: str, t_in: datetime | None, t_out: datetime | None) -> datetime | None
    # last_reply: t_in; our_last: t_out only if t_in is None or t_in < t_out; both: max of those present
def our_last_message_at(db, tenant_id: str, lead_ids: list[str], since: datetime | None = None) -> dict[str, datetime]
    # latest of outbound messages (reply_source != 'reengagement') and broadcast_recipients(send_status='sent'), per lead; batched 200, paged
def leads_messaged_since(db, tenant_id: str, since: datetime) -> set[str]
    # lead ids with such an outbound message or broadcast reach at/after `since` (paged)
def lead_form_ids(db, tenant_id: str, lead_ids: list[str]) -> dict[str, set[str]]   # from meta_form_leads
def form_matches(fu: dict, key: str, forms: set[str]) -> bool
    # True unless key == "instant_forms" and fu.target_form_ids non-empty and no overlap
def stop_reason(fu: dict, lead: dict, cycle_at: datetime, day_step: bool) -> str | None
    # "bought": stop_on_booked and (booked_at or converted_at) > cycle_at, or day_step and converted_at > cycle_at
    # "lost": stop_on_lost and lost_at > cycle_at
BLOCK_CODES = {"no phone": "no_phone", "whatsapp undeliverable": "unreachable", "opted out": "opted_out", "blocked": "blocked"}
def reason_words(code: str, **ctx) -> str          # the spec's Reasons table, exact words; ctx: name, channel
def record_wait(db, table: str, key: dict, code: str, now: datetime, extra: dict | None = None) -> None
    # key = {tenant_id, followup_id, lead_id, cycle_at(iso), step_index}; insert a waiting row, or update an
    # existing waiting row only when reason_code differs; never touches a non-waiting row
def resolve_row(db, table: str, key: dict, row: dict) -> None
    # write the final row (sent/failed/skipped/skipped_window): update an existing waiting row in place
    # (created_at = row["created_at"]) or insert; duplicate key = already written
```

- [ ] Write failing tests:
  - `test_clock_start_three_modes`: assert all 9 combinations, including `both` with t_out after t_in returning t_out.
  - `test_our_last_ignores_followup_messages_and_uses_broadcast_reach`
  - `test_form_matches_only_filters_instant_forms`
  - `test_stop_reason_ignores_purchases_before_the_round`
  - `test_record_wait_updates_only_on_reason_change`
  - `test_resolve_row_turns_waiting_into_sent_with_new_created_at`
  - `test_reason_words_cover_every_code`
- [ ] Run them: FAIL. Implement. Run them: PASS. Also run `tests/test_lead_reply_followups.py tests/test_campaign_followups.py` (still pass).
- [ ] Stop for review.

### Task 3: Lead Reply engine — planner

**Files:** Modify `backend/app/services/lead_reply_followups.py`; test `backend/tests/test_lead_reply_followups.py`.

**Interfaces:**
- Consumes: Task 2.
- Changes:
  - `cycle_start(lead, key, clock, t_out)`: keeps the form-lead `created_at` fallback for `last_reply` / `both` when there's no `t_in` and no `t_out`.
  - `_candidates(db, tenant_id, segments, since, clock)` adds `leads_messaged_since` for `our_last` / `both` (paged).
  - `must_wait` becomes `wait_reason(...) -> str | None`, returning a code from the Reasons table; `_send_step` records `waiting` via `record_wait` and resolves with `resolve_row`.
  - `_stopped` is replaced by `stop_reason(..., cycle_at, day_step)`, which writes `skipped/bought|lost`.
  - Forms are filtered with `form_matches`.
  - `_handled_this_cycle` / `_already_logged` ignore `waiting`.
  - A newer round marks the old round's waiting rows `skipped/superseded`.
  - An `our_last` round dropped because the lead wrote writes `skipped/replied` once.
  - A held step past due + 2 days writes `skipped/expired` and ends the round.
  - `_deliver` returns the reason `no_sender` / `template` from `NoSenderAvailable.reason`.
  - `sent_today` keeps counting only `SENT_STATUSES`.

- [ ] Write failing tests (named after the behaviour):
  - three clocks: `test_our_last_follows_up_people_who_never_replied` and `test_both_counts_from_whichever_came_last` (Review Focus 1)
  - `test_a_lead_who_writes_drops_the_our_last_round`
  - `test_waiting_row_shows_the_reason_and_sends_later` (team took over → waiting/team → cleared → sent, same row, `created_at` moved)
  - `test_new_message_supersedes_a_waiting_row` (Review Focus 2)
  - `test_buyer_from_before_the_round_gets_every_step` and `test_purchase_during_the_round_stops_it` (Review Focus 3)
  - `test_instant_form_filter` (Review Focus 4)
  - `test_our_last_candidates_past_the_first_1000` (Review Focus 5)
  - `test_expired_step_is_skipped_and_ends_the_round`
- [ ] Run: FAIL. Implement. Run the LR, campaign, reengagement_stops and day_steps test files: PASS.
- [ ] Stop for review.

### Task 4: Campaign engine — planner

**Files:** Modify `backend/app/services/campaign_followups.py`; test `backend/tests/test_campaign_followups.py`.

- [ ] Same rules as Task 3, on the campaign engine:
  - `round_start` → `clock_start` with `t_out` = `our_last_message_at` over messages/broadcasts at or after this broadcast's reach (Planner's call 6).
  - "Replied" = `t_in` after the reach.
  - `after_done` applies to every clock.
  - `skipped/taken` is written when a lead due here is claimed by another follow-up (once per round).
  - Stops, forms, waiting / skipped rows and expiry as in Task 3.
  - `campaign_holds` keeps working, with `waiting` rows not counting as acted.
- [ ] Write failing tests:
  - `test_our_last_only_non_repliers`, `test_last_reply_only_repliers`, `test_both_everyone`
  - `test_taken_by_newer_follow_up_shows_skipped_taken`
  - `test_buyer_before_broadcast_still_followed_up`
  - `test_waiting_then_sent`
  - port the existing tests from clock `broadcast` → `our_last`
- [ ] Run: FAIL → implement → PASS (campaign, API, LR files).
- [ ] Stop for review.

### Task 5: APIs + readers

**Files:** Modify `backend/app/routes/lead_reply_followups.py`, `backend/app/routes/campaign_followups.py`, `backend/app/routes/auto_messages_sent.py`; tests in `test_lead_reply_followups.py`, `test_campaign_followups_api.py`, `test_auto_messages_sent.py`.

- [ ] Changes:
  - `FollowUpIn` gains `clock: Literal["last_reply","our_last","both"] = "both"` and `target_form_ids: list[str] = []`.
  - `_clean`: form ids must be the tenant's `meta_lead_forms.form_id`, else 400 "Pick one of your own forms". They're dropped unless `instant_forms` is in `target_sources`.
  - Campaign `CampaignIn.clock` takes the same three values. Switching on, or changing the clock or broadcast, still resets `enabled_at`.
  - Lead Reply `PUT` resets `enabled_at` on a clock change while enabled.
  - `_out` adds `clock` and `target_form_ids`.
  - New `GET /lead-reply-followups/forms` → `{"data": [{form_id, name, status}]}` (leads.view), newest `meta_created_at` first.
  - Both History endpoints return `status` ∈ sent / sent_fallback / delivered / read / not_sent / waiting / skipped, with `why` from `reason_words`; `skipped_window` → `skipped` + its words. Lead Reply History gains `why` (keeps its other fields).
  - `auto_messages_sent` reads only `sent`, `sent_fallback`, `failed`, `skipped_window` rows from both sends tables.
- [ ] Failing tests first:
  - validation (foreign form, forms dropped without instant_forms)
  - forms endpoint tenant-scoped
  - history shows waiting/skipped with words
  - Sent page ignores waiting/skipped
- [ ] Run → implement → PASS.
- [ ] Stop for review.

### Task 6: Frontend data layer

**Files:** `frontend/lib/api.ts`, `frontend/app/dashboard/leads/leadReplyLogic.ts` (+ test), `campaignLogic.ts` (+ test).

- [ ] Types:
  - `FollowUpClock = "last_reply" | "our_last" | "both"`
  - `clock` and `target_form_ids` on `LeadReplyFollowUp` (Campaign inherits; drop the old `CampaignClock`)
  - history `status` adds `"waiting" | "skipped"`
  - `LeadReplyHistoryRow.why`
  - `api.leadReplyFollowUps.forms()`
- [ ] Draft fields: `clock` (`newDraft` / `newCampaignDraft` default `"both"`) and `formIds`; round-trip in `draftFromFollowUp` / `draftToBody`.
- [ ] `originFor(clock, afterDone, stepCount)` for both kinds:
  - top: "Their last reply" / "Our last message" / "Their last reply or our last message, whichever came last"
  - after: "after their last reply" / "after our last message" / "after whichever came last"
- [ ] `HISTORY_STATUS` / `CAMPAIGN_STATUS`: add Waiting (`text-amber-700`) and Skipped (`text-ink-muted`).
- [ ] vitest: defaults, round-trip, origin texts. tsc + lint clean.
- [ ] Stop for review.

### Task 7: Frontend screens

**Files:** `LeadReplyWho.tsx` (MultiPick), `LeadReplyCard.tsx`, `CampaignWho.tsx`, `CampaignCard.tsx`, `LeadReplyHistory.tsx`, `CampaignHistory.tsx`, `LeadReplyFollowUps.tsx` / `CampaignFollowUps.tsx` (load forms once).

- [ ] **MultiPick:** the list scrolls (`max-h` on an inner div); the Done footer sits outside it, pinned. Rows can be indented children: under "Instant forms" when it's ticked, an "All forms" row plus one row per form (name; status hint when not ACTIVE). Ticking a form sets `formIds`; "All forms" clears them.
- [ ] **Clock starts:** a 3-way segmented control with the hint line, in both editors. Lead Reply's goes right after Name (via `extra`).
  - Hints:
    - last reply: "Only people who replied. Counts from their last message; a new message starts it over."
    - our last: "Only people who haven't replied since our last message. If they reply first, they get nothing from it."
    - both: "Everyone. Counts from their last message or ours, whichever came last."
  - Campaign "After the last step" labels: "One round" / "Start over each time".
- [ ] **ReadWho rows:** Clock starts (both kinds); Forms ("All forms" or the names).
- [ ] **History:**
  - Lead Reply gains a Why column, truncated with `title`.
  - Both show Waiting (amber) and Skipped (grey) with `why`.
- [ ] Verify tsc / lint / vitest. Take Playwright screenshots (zzpreview route + mocked API, channel chrome) at desktop and 390 px: dropdown open with forms, Done visible at the bottom, clock control, History with waiting/skipped. Look at them, fix, then delete the preview files.
- [ ] Stop for review.

### Task 8: Notes and whole-change verification — planner

- [ ] Update `.agents/context/subsystem-notes.md` (both follow-up sections: clocks, reasons, rows) and add a `.agents/decisions/log.md` entry plus the 362 index row.
- [ ] Run the full backend suite in the background; run frontend tsc / lint / vitest.
- [ ] Opus whole-change review → fix.
- [ ] `git fetch`; check `HEAD..origin/main` for overlap.
- [ ] Report what's uncommitted.
