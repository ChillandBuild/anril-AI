# Yellow Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build Prem's yellow-list decisions (6–7 Dec 2026) to production grade for 1,000+ tenants, with every change pinned by a test or a QA checklist line that fails if it is wrong.

**Architecture:** Four batches that each ship on their own: (1) counts and the bulk-call hours bug, (2) one shared "messages go out" hours setting, (3) duplicate screens, (4) business fit and phone layout. Logic that decides what a screen shows moves into small pure helpers (`*.ts`) so vitest can pin it; backend counts move into one function per number so every page reads the same one.

**Tech Stack:** Next.js 14 + TypeScript (vitest, node env, `renderToStaticMarkup` for `.test.tsx`), FastAPI + Supabase (`app_settings` key/value store), pytest (`PYTHONUTF8=1 python -m pytest` from `backend/`).

**Spec:** Prem's decisions, recorded here (source: chat 2026-12-06/07 and the before/after page claude.ai/artifact/2i4ZzoXNw7KheU4asxRZYx). Parked items are in `.agents/projects/active-backlog.md` › "Yellow fixes parked by Prem".

| # | Decision |
|---|---|
| P2-14a | Chats "Needs you": the tab and badge show the overall count, and the tab lists **all** handed-over leads, not just the loaded 50 |
| P1-15a (bug) | Bulk AI calls use the same calling-hours setting as callers |
| P2-3 | One shared Test chat / Undo header on every Anril Setup tab |
| P2-4 | Inbound Leads shows only lead numbers; money stays on Orders |
| P2-5 / P1-5 | Full money cards live on Orders; Home keeps one line that links there; Day closing and Reports unchanged |
| P2-8 | "Hide customer numbers" leaves Coming later; show its real state with a link to the switch |
| P2-13 | Closed chat: keep only the warning's "Send one ›"; the bottom bar just says "Reply window closed" |
| P1-4 | Kit and readiness checklist use the description editor's 8 parts + 2 fact parts |
| P1-6 | Show, don't move: Catalogue lists service packages with a Service tag, linking to the package editor |
| P2-14b | "Needs you" means one thing everywhere: leads handed to a person and not resolved. Inbound Leads card gets its own name |
| P2-15 | Every growth number says its period and what it counts; Home compares two equal, aligned weeks |
| P2-17 | "Passed to a person" = one definition everywhere, period always shown; report card shows the full number with the "couldn't answer" part beside it, not subtracted |
| P1-15b | One "Messages go out" setting for automatic messages: owner picks days and times, or turns hours off (send any time). Calls keep the existing calling-hours setting |
| P2-54 | "Do you keep stock?" switch, set by the owner; stock tools show only when on |
| P1-17 | QR form hides the place picker when there is only one place; calls it "Branch" when shown |
| P2-58 | Like / Bad reply appear only on the message you point at (hover, focus, or tap on phone) |
| P2-61 | Phone chat: the name gets the whole top line; chips move under it; details go into ⋯ |
| P2-62 | Phone bar: Today · Chats · Bookings · Orders · More; a business without bookings gets Customers in that slot |
| P2-63 | Phone Home: today's numbers first, then the chats that need you |
| P2-65 | Customers: show Reply (opens the chat) while the 24-hour window is open; Send template only when closed |
| P2-66 | One filter, "Came from" |

Not in this plan (Prem: keep as today): P2-6, P2-7, P1-3, P2-16, P2-56, P2-60. Backlog: P2-11, P2-12, P2-67.

## Global Constraints

- Customer-facing copy says "Anril" / "Anril AI", never "Aira".
- Generic SaaS: no rule may assume one tenant or one business type; every default must be right for a shop, an astrologer, a school and a real-estate agent.
- Settings apply only on Save (no instant-save switches).
- Every tabbed page shows "Page / Active tab" in the header (`HEADER_TABS`).
- Times are IST (`Asia/Kolkata`); no tenant timezone exists. Day boundaries are IST calendar days.
- Total removal: code made dead by a task is deleted in that task, not left as fallback.
- Migrations: list `backend/supabase/migrations` on `origin/main` right before writing one; at plan time the next free number is **372**. Migrations, auth/role filtering and webhooks are done by the planner, never a worker.
- No `git commit` without Prem's explicit OK (standing rule since 2026-10-14). Each task ends at a **checkpoint**: tests green, files listed; Prem commits.
- Frontend checks: `npm run typecheck && npm run lint && npx vitest run`. Backend: `PYTHONUTF8=1 python -m pytest` from `backend/`.

## Review Focus

1. **A telecaller and an owner looking at "Needs you" at the same time** — each must see a count equal to the length of their own full list (owner: all; caller: unassigned + theirs). Pinned in Task 1 (`test_count_matches_list_for_caller`).
2. **A tenant with more than 50 pending handovers** — the tab must still list every one (paged), and the count must not stop at 50. Pinned in Task 1 (`test_list_pages_past_50`).
3. **An owner who changed calling hours, then a bulk campaign already waiting** — a waiting campaign's `resumes_at` must move to the tenant's start time, not 9 am. Pinned in Task 3 (`test_waiting_reason_uses_tenant_start`).
4. **Hours that cross midnight or are turned off** — "send 8 pm to 2 am" and "no quiet hours" must both work for every sender wired in Task 7. Pinned in Task 6 (`test_overnight_window`, `test_off_means_always`).
5. **A saved Home layout that still names removed money tiles** — old layouts must load without errors or blank boxes. Pinned in Task 9 (`resolveBoxes drops retired money keys`).

---

## Batch 1 — Counts and the bulk-call hours bug

### Task 1: "Needs you" list and count from one server-side source (P2-14a)

Planner only (role filtering). Run `/security-review` on this diff.

**Files:**
- Modify: `backend/app/routes/chat_handovers.py:25-84`
- Modify: `frontend/components/escalation-panel.tsx:94-98,137`, `frontend/lib/escalations.ts:128-172`, `frontend/app/dashboard/conversations/page.tsx:149`
- Test: `backend/tests/test_chat_handovers_count.py`, `frontend/lib/escalations.test.ts` (create)

**Interfaces:**
- Produces: `visible_pending_query(db, ctx) -> query` in `chat_handovers.py` (tenant + `status='pending'` + caller filter: role `caller` sees `assigned_to is null or assigned_to = ctx caller id`; everyone else sees all). Both routes build from it.
- Produces: `GET /api/v1/chat-handovers/?limit=1..100 (default 50)&offset=0` → `{"data": [...], "total": int}`; `GET /count` → `{"count": int}` = **distinct lead_ids** in `visible_pending_query`.
- Produces (frontend): `fetchAllPendingHandovers(): Promise<Handover[]>` in `lib/escalations.ts`, paging until `data.length < limit`.

- [ ] **Step 1: Write failing backend tests** in `test_chat_handovers_count.py`:
  - `test_count_matches_list_for_caller`: 3 pending handovers (unassigned, assigned to caller A, assigned to caller B); ctx role caller A → `/count == 2` and list ids == {unassigned, A}.
  - `test_count_is_distinct_leads`: two pending handovers for the same lead → count 1.
  - `test_list_pages_past_50`: 60 pending rows; `limit=50&offset=50` returns 10, `total == 60`.
  - `test_owner_sees_all`: owner ctx → count 3.
- [ ] **Step 2:** Run `PYTHONUTF8=1 python -m pytest tests/test_chat_handovers_count.py -v` → FAIL.
- [ ] **Step 3:** Implement `visible_pending_query`, `limit/offset/total` on the list, distinct-lead count. The caller id comes from the same lookup the frontend's `currentCallerId` uses (find it in `escalation-panel.tsx`; resolve server-side from ctx user id).
- [ ] **Step 4:** Tests PASS; run the whole `tests/test_chat_handovers*.py tests/test_brain_handovers.py tests/test_handover_and_optout.py`.
- [ ] **Step 5: Frontend failing test** `lib/escalations.test.ts`: `fetchAllPendingHandovers` with a mocked fetch returning 50 then 10 rows → resolves 60 rows, called with offsets 0 and 50.
- [ ] **Step 6:** Implement; delete the client-side role filter in `escalation-panel.tsx:94-98`; `onCountChange` now reports the server `/count` value (never the list length). Tests PASS.
- [ ] **Step 7: Checkpoint** — files: the 5 above.

### Task 2: "Needs you" means one thing everywhere (P2-14b)

**Files:**
- Modify: `backend/app/services/home_today.py:414-426` (`_needs_you_count`)
- Modify: `frontend/app/dashboard/inbound-leads/InboundLeadsClient.tsx:810`
- Test: `backend/tests/test_home_today.py`

**Interfaces:**
- Consumes: `visible_pending_query` (Task 1).
- Produces: `_needs_you_count(db, ctx) -> int` = same distinct-lead count as `/chat-handovers/count` for that ctx.

- [ ] **Step 1: Failing test** `test_home_needs_you_equals_handover_count`: seed 2 leads with pending handovers and 1 lead flagged `needs_human_attention` with no handover → home `needs_you == 2`, and equals `/chat-handovers/count` for the same ctx.
- [ ] **Step 2:** Run → FAIL (today returns 3 via `get_inbox_counts`).
- [ ] **Step 3:** Implement `_needs_you_count` on `visible_pending_query`. The waiting list (`_waiting_list`) keeps its own rows but its header total uses the same count.
- [ ] **Step 4:** Rename the Inbound Leads card "Waiting for your reply" → "Wrote last, not answered". Grep the old string in tests and update.
- [ ] **Step 5:** PASS + `tests/test_home_today.py` whole file. **Checkpoint.**

### Task 3: Bulk AI calls follow the tenant's calling hours (P1-15a bug)

**Files:**
- Modify: `backend/app/services/voice_campaign_common.py:104-105,203-230`, `backend/app/services/voice_campaign_dispatcher.py:51,148,255`, `backend/app/routes/voice_campaigns.py:407,853-854`
- Test: `backend/tests/test_voice_campaign_common.py`, `test_voice_campaign_dispatcher.py`, `test_voice_campaigns_routes.py`

**Interfaces:**
- Consumes: `call_rules.get_rules(db, tenant_id) -> dict`, `call_rules.within_calling_hours(rules, now=None) -> bool`.
- Produces: `within_calling_hours(rules: dict, now=None) -> bool`, `next_calling_start(rules: dict, now) -> datetime`, `pick_waiting_reason(..., rules: dict)` in `voice_campaign_common.py`; constants `CALLING_HOURS_START/END` deleted.
- Produces: `calling_hours_label(rules) -> str` (e.g. "10 am to 6 pm") used by the route at :407 and the 400 at :854.

- [ ] **Step 1: Failing tests:**
  - `test_window_uses_tenant_hours`: rules 10:00–18:00, now 18:30 IST → False; 17:59 → True.
  - `test_waiting_reason_uses_tenant_start`: rules start 10:00, now 07:00 → `resumes_at` = today 10:00 IST.
  - `test_hours_off_means_always`: `calling_hours_on=False` → True at 03:00.
  - Dispatcher: `test_dispatch_skips_tenant_outside_its_hours` — two tenants, A 9–21, B 10–18, now 19:00 → only A's campaign dials. (The global `_pass` check at :51 becomes per-tenant.)
  - Route: `test_start_time_rejected_with_tenant_label` → 400 text names "10 am to 6 pm"; `calling_hours` field = tenant label.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement; read rules once per tenant per dispatcher pass (no per-lead DB read).
- [ ] **Step 4:** PASS + all `tests/test_voice_campaign*.py tests/test_call_rules.py`. **Checkpoint.**

### Task 4: Growth numbers say their period; Home weeks align (P2-15)

**Files:**
- Modify: `backend/app/routes/analytics.py:1122-1162,1387`
- Modify: `frontend/app/dashboard/home/MoreDetails.tsx:46-50`, `frontend/app/dashboard/analytics/reportsUi.tsx:116-126`
- Create: `frontend/app/dashboard/home/growthLabel.ts` + `growthLabel.test.ts`
- Test: `backend/tests/test_analytics_overview.py`

**Interfaces:**
- Produces: previous window = the 7 IST calendar days before the current 7 (days −13..−7), counted over the **same set** as the shown number (fresh + returning ad leads, or fresh only for both — pick fresh+returning so the number and the % describe the same thing).
- Produces: `growthLabel(count: number, pct: number | null, period: "7d" | "30d") -> string`.

- [ ] **Step 1: Failing backend test** `test_prior_week_is_aligned_ist_days`: leads at IST day −7 23:30 and day −14 00:10 → the first is in "previous", the second in neither; trend uses the same set as `sum`.
- [ ] **Step 2: Failing vitest** `growthLabel`: `(37, 16, "7d")` → `"37 new leads this week · up 16% on last week"`; `(37, null, "7d")` → `"37 new leads this week"`; `(140, -9, "30d")` → `"140 new chats, last 30 days · down 9% on the 30 before"`.
- [ ] **Step 3:** Implement both; Reports "New chats" card subtitle uses `growthLabel(..., "30d")`.
- [ ] **Step 4:** PASS. **Checkpoint.**

### Task 5: "Passed to a person" — one definition (P2-17)

**Files:**
- Modify: `backend/app/services/ai_setup_report.py:397-500`, `backend/app/services/brain/headline.py:53-67`, migration `372_report_card_passed.sql` (replaces `ai_report_card_counts` so `handed_over` = distinct leads with a handover opened in the window, any status — the `reports_team.passed_on_lead_ids` rule)
- Modify: `frontend/lib/aiSetupApi.ts:106-110`, `frontend/app/dashboard/brain/report-card/page.tsx:73,130`, `frontend/components/brain/BrainOverview.tsx:174`, `frontend/app/dashboard/analytics/TeamTab.tsx:53`
- Test: `backend/tests/test_report_card_more.py`, `test_brain_headline.py`, `frontend/lib/aiSetupApi.test.ts`

**Interfaces:**
- Produces: `passed_to_person(db, tenant_id, start, end) -> int` (single backend function; `reports_team`, report card and Brain all call it).
- Produces (frontend): `splitChats(c) -> {alone, person, couldnt}` where `person = passed` (not subtracted) and `couldnt` is shown as "of which N couldn't be answered".

- [ ] **Step 1: Failing backend test** `test_one_passed_number_everywhere`: seed handovers across 30 days → `reports_team.compute(...)["numbers"]["passed_to_person"] == report_card(... days=30)["passed_to_person"] == passed_to_person(...)`; and 7-day Brain value equals `passed_to_person` over 7 days.
- [ ] **Step 2: Failing vitest** `splitChats({passed: 12, couldnt: 4, ...}).person === 12`.
- [ ] **Step 3:** Implement; every label gets its period ("· last 7 days", "· last 30 days"). Planner writes the migration; apply via Supabase MCP after Prem's OK.
- [ ] **Step 4:** PASS. **Checkpoint.**

---

## Batch 2 — One "Messages go out" setting (P1-15b)

### Task 6: Message-hours setting: storage, rule, API, screen

**Files:**
- Create: `backend/app/services/message_hours.py`, `backend/tests/test_message_hours.py`
- Create: migration `373_message_hours.sql` (seed only: for tenants whose `lead_reply_quiet_*` differ from the default, copy them into the new key; no schema change)
- Modify: `backend/app/routes/app_settings.py` (GET/PUT `/api/v1/settings/message-hours`)
- Create: `frontend/lib/messageHours.ts` + `messageHours.test.ts`; screen section in Settings › Business details & bills (Save-to-apply)

**Interfaces:**
- Produces: stored in `app_settings` key `message_hours`, JSON `{"on": bool, "days": [0..6 Mon=0], "start": "HH:MM", "end": "HH:MM"}`. Default `{"on": true, "days": [0..6], "start": "09:00", "end": "21:00"}`.
- Produces: `get_message_hours(db, tenant_id) -> dict`, `may_send_now(hours: dict, now=None) -> bool`, `next_send_time(hours: dict, now) -> datetime` (IST).
- Produces: `validateMessageHours(h) -> string | null` (frontend; start ≠ end, ≥1 day when on).

- [ ] **Step 1: Failing tests** in `test_message_hours.py`:
  - `test_default_window` (09:00 True, 21:00 False, 08:59 False).
  - `test_overnight_window` (start 20:00 end 02:00: 23:00 True, 01:59 True, 02:00 False).
  - `test_day_off` (days without Sunday: Sunday 12:00 False; `next_send_time` → Monday 09:00).
  - `test_off_means_always` (`on: False` → True at 03:00 Sunday).
  - `test_bad_json_falls_back_to_default`.
- [ ] **Step 2:** FAIL → implement → PASS.
- [ ] **Step 3: Failing vitest** `validateMessageHours`: on + no days → "Pick at least one day"; start == end → "Start and end can't be the same"; off → null.
- [ ] **Step 4:** Implement API + section: "Messages go out" with day chips, start/end, and "Send any time (no quiet hours)". Copy: "Automatic follow-ups, reminders and offers wait for these hours. Replies, OTPs and messages you schedule go at once." **Checkpoint.**

### Task 7: Wire every automatic sender to `may_send_now`

**Files (each sender's hardcoded window is deleted, not kept as fallback):**
- `services/lead_reply_followups.py:39-44,94-104` + `campaign_followups.py:311` (delete `lead_reply_quiet_*` reads; route `routes/lead_reply_followups.py:197-206` stops accepting them; frontend `FollowUpSettingsStrip.tsx:96`, `LeadReplyFollowUps.tsx:113`, `CampaignFollowUps.tsx:89` replace the quiet-hour fields with a read-only line "Sends within your message hours · Change ›")
- `services/silence_nudge.py:27-28,105-106,333` (+ `settings/follow-ups/page.tsx:37-50` quiet fields → same read-only line)
- `services/reengagement_service.py:16-17,105-115`, `campaign_reply_followup.py:10`, `comeback_offer.py:26,286`, `customer_feedback.py:35,334`, `orders.py:32,730` (payment reminders), `property_visit_messages.py:44,206`, `courses.py:585,763`, `booking_messages.py:35` (reminders), `broadcast_executor.py:599-613` (`in_daytime` for deferred/carried-over only), `contact_recycler.py:44`; `MarkLostDialog.tsx:89` copy
- Not wired (Prem's scope): replies, OTP, broadcasts/scheduled templates at a chosen time, event auto-messages (`auto_messages.py`), owner notifications, SMS campaigns at a chosen time.
- Test: one test per sender file in its existing test module.

**Interfaces:**
- Consumes: `get_message_hours`, `may_send_now`, `next_send_time` (Task 6). Each sender reads hours **once per tenant per run**.

- [ ] **Step 1: Failing test per sender**, same shape: tenant hours 10:00–18:00 Mon–Fri, now Saturday 12:00 → the sender does not send and (where it reschedules) moves to Monday 10:00; with `on: False` it sends.
- [ ] **Step 2:** Implement sender by sender (Sonnet workers may take one sender each after Task 6 lands; planner reviews each diff).
- [ ] **Step 3:** `grep -rn "IST_OFFSET\|in_daytime\|_in_day_send_window\|SEND_START\|quiet_start" backend/app/services` → only `message_hours.py`, `call_rules.py`, and the not-wired senders remain. Paste the grep in the checkpoint.
- [ ] **Step 4:** Full backend suite PASS. **Checkpoint.**

---

## Batch 3 — Duplicate screens

### Task 8: One Setup header on every Anril Setup tab (P2-3)

**Files:** `components/ai-setup/SetupShell.tsx:8-27`; adopt in `app/dashboard/brain/page.tsx`, `knowledge/` page, `teach/page.tsx:52-57` (delete its own row), Replies & handover page (`settings/auto-reply/page.tsx`); Undo moves from `components/brain/BrainHeaderControls.tsx` into SetupShell (BrainHeaderControls keeps only the AI switch). Create `components/ai-setup/setupShell.test.tsx`.

**Interfaces:** `SetupShell({toolbar?, children})` renders Undo (when `GET /knowledge/undo-last` says `available`) and "Test chat". `SETUP_TABS_WITH_SHELL: string[]` exported from `navSections.ts`-adjacent helper for the test.

- [ ] **Step 1: Failing test** `setupShell.test.tsx`: `renderToStaticMarkup(<SetupShell>x</SetupShell>)` contains "Test chat"; and a source-level test asserts each of the 7 Setup page files imports `SetupShell` (read files with `fs`, regex `from "@/components/ai-setup/SetupShell"`).
- [ ] **Step 2:** FAIL → implement → PASS. QA checklist line Q1. **Checkpoint.**

### Task 9: Money cards only on Orders; Home keeps one line (P2-4, P2-5)

**Files:** delete `MoneyTodayCards` from `inbound-leads/InboundInsights.tsx:99-129` and its render at `InboundLeadsClient.tsx:798`; if `api.inboundLeads.moneyToday` has no other caller, delete it and its backend route. `home/todayLayout.ts:74` retire `money_in_today`, `to_collect` from `BOX_META`; add `MoneyLine` (Home, laptop + phone) "₹X in today · ₹Y still to collect · Orders ›" (owner/`sees_money` only).

**Interfaces:** `resolveBoxes(saved)` drops retired keys; `moneyLine(boxes) -> string | null`.

- [ ] **Step 1: Failing vitest** in `todayLayout.test.ts`: `resolveBoxes(["money_in_today","to_collect","hot_leads"])` returns only `["hot_leads"]`-derived boxes, no throw; `moneyLine({money_in_paise: 1240000, to_collect_paise: 320000})` → `"₹12,400 in today · ₹3,200 still to collect"`; `moneyLine` returns null when the user can't see money.
- [ ] **Step 2:** FAIL → implement → PASS; `grep -rn "moneyToday\|MoneyTodayCards" frontend backend` → no hits. QA Q2. **Checkpoint.**

### Task 10: "Hide customer numbers" shows its real state (P2-8)

**Files:** `settings/telecalling-behavior/CallingOverviewCard.tsx:13-18,138-145`; `callRulesLogic.ts` (+test).

**Interfaces:** `hideNumbersLine(rules: CallRules) -> {label: "Hide customer numbers", state: "On" | "Off", href: "/dashboard/settings/calling-rules"}`.

- [ ] **Step 1: Failing vitest**: `COMING_LATER` does not include "Hide customer numbers"; `hideNumbersLine({hide_numbers_for_callers: true}).state === "On"`.
- [ ] **Step 2:** FAIL → implement → PASS. **Checkpoint.**

### Task 11: Closed chat shows "Send" once (P2-13)

**Files:** `components/chat-thread.tsx:604-616,1004-1044,1232-1243`; create `components/chatWindow.ts` + test.

**Interfaces:** `closedChatActions({replyLocked, isPhone}) -> {bannerLink: boolean, quickButton: boolean, barText: string}`. Locked: desktop `{bannerLink: true, quickButton: false, barText: "Reply window closed"}`; phone shows a one-line compact banner with "Send one ›" (the phone has no other way to send) and the same bar text. Open window: `quickButton: true` (sending a template in an open chat stays possible).

- [ ] **Step 1: Failing vitest** pinning the three cases above.
- [ ] **Step 2:** FAIL → implement → PASS. QA Q3 (desktop and 375px phone, closed and open chat). **Checkpoint.**

### Task 12: Kit uses the editor's 8 parts + 2 facts (P1-4)

**Files:** `backend/app/services/knowledge_kit.py:43-51,74-83,124-138`, `knowledge_sort.py:318` (`split_kit`), `frontend/app/dashboard/knowledge/kitContent.ts:33-42`.

**Interfaces:** `KIT_HEADINGS` = the 8 `business_profile` HEADINGs (same order as `SECTION_KEYS_ORDERED`) + FACT `PRODUCTS, SERVICES AND PRICES`, `CUSTOMER QUESTIONS AND POLICIES`; old Kit headings kept as aliases in `split_kit` so already-written files still sort. `_ITEMS` readiness = the 8 section keys + `prices`, `questions`.

- [ ] **Step 1: Failing pytest** `test_kit_headings_match_profile`: `[h for h in KIT_HEADINGS if kind == RULE] == [s.HEADING for s in business_profile.SECTIONS]`; `test_old_kit_file_still_sorts`: a file with "WHO YOUR CUSTOMERS ARE" lands in section `who`.
- [ ] **Step 2: Failing vitest**: `KIT_AI_PROMPT` contains every `SECTION_KEYS_ORDERED` label.
- [ ] **Step 3:** FAIL → implement → PASS. **Checkpoint.**

### Task 13: Catalogue shows service packages (P1-6, show-don't-move)

**Files:** `app/dashboard/catalog/CatalogueTabs.tsx:26-51`, Products list page; create `lib/catalogueServices.ts` + test. Reads `GET /api/v1/settings/intake-config` packages; no write path.

**Interfaces:** `packagesAsCatalogueRows(cfg) -> {key, name, pricePaise, tag: "Service", href: "/dashboard/services"}[]` (active packages only; nested options shown as "from ₹X").

- [ ] **Step 1: Failing vitest**: inactive packages excluded; a package with options priced 500/800 → "from ₹500"; empty config → [].
- [ ] **Step 2:** FAIL → implement (an "All" chip shows products + service rows; the Services tab stays as the editor). QA Q4. **Checkpoint.**

---

## Batch 4 — Business fit and phone layout

### Task 14: "Do you keep stock?" switch (P2-54)

Planner does the migration.

**Files:** migration `374_keeps_stock.sql` (seed `app_settings.keeps_stock='true'` for tenants with any stock signal: `stock_levels` rows, `purchase_orders`, `stock_batches`, or `catalog_items.stock_quantity is not null`; others get no row → default false); `routes/app_settings.py` GET/PUT `/settings/keeps-stock`; `frontend/components/nav/useNavAccess.ts` adds `keepsStock`; gate: catalog tabs batches/count/places/asked (`catalog/page.tsx:20-29`), "Purchases & suppliers" nav (`navSections.ts:362-370`), barcode labels, `home/LowStockList.tsx`, day-closing "Running low", nav label "Catalogue & stock" → "Catalogue" when off; AI: `ai_reply.py:1420-1436` out-of-stock tool registered only when on. Backend routes stay reachable (UI gating, not a 403).

**Interfaces:** `stockToolsVisible(access) -> boolean`; `catalogueTabs(access) -> TabKey[]`.

- [ ] **Step 1: Failing tests**: vitest `catalogueTabs({keepsStock:false})` has no batches/count/places/asked; nav has no "Purchases & suppliers"; pytest `test_out_of_stock_tool_only_when_keeps_stock`; pytest on the seed SQL logic via a SQL fixture or a Supabase branch dry-run.
- [ ] **Step 2:** FAIL → implement → PASS. Switch lives in Business details & bills: "Do you keep stock of goods?" (Save-to-apply). QA Q5. **Checkpoint.**

### Task 15: QR "Branch" picker only when needed (P1-17)

**Files:** `qr-links/QrForm.tsx:35-37,64-78`; `lib/qrLinks.ts` (+test). **Interface:** `showBranchPicker(options) -> boolean` = `options.length >= 2`. Label "Branch (optional)".
- [ ] Failing vitest (1 place → false, 2 → true, archived place on an existing link counts) → implement → PASS. **Checkpoint.**

### Task 16: Reply feedback on the message you point at (P2-58)

**Files:** `components/chat-thread.tsx:151` (message row gets `group`; feedback row `md:opacity-0 md:group-hover:opacity-100 focus-within:opacity-100`; phone: tap the message toggles `selectedMessageId`). Pure: `feedbackVisible({isPhone, hovered, focused, selected}) -> boolean` in `components/chatWindow.ts`.
- [ ] Failing vitest for the four cases → implement → PASS. QA Q6 (mouse, keyboard Tab, phone tap). **Checkpoint.**

### Task 17: Phone chat header (P2-61)

**Files:** `chat-thread.tsx:676-750`. Name on its own line (no truncation below 2 lines), chips on the second line, details ⓘ moves into the ⋯ menu on phone. No pure logic → QA Q7 at 360px and 375px with the name "Lakshmi Narayanan Subramanian".
- [ ] Implement → QA Q7 screenshot. **Checkpoint.**

### Task 18: Phone bottom bar (P2-62)

**Files:** `components/MobileDashboardNav.tsx:54-78`; create `components/nav/phoneTabs.ts` + test; backend: add `has_booking_services: bool` to the nav-access payload (active `booking_services` row exists).

**Interface:** `phoneTabs(a) -> TabKey[5]`: `["today","chats", a.bookingsOn ? "bookings" : "customers", a.ordersOn ? "orders" : (a.callsOn ? "calls" : "customers"), "more"]`, never a duplicate key (if slot 3 is customers and slot 4 would be customers, slot 4 becomes calls or is dropped and More moves up). `bookingsOn = canAny(bookings.*) && has_booking_services`.
- [ ] Failing vitest: shop with orders, no bookings → today, chats, customers, orders, more; salon with bookings, no orders permission, calls on → today, chats, bookings, calls, more; nothing → today, chats, customers, more (4 tabs, no blank); unsubscribed unchanged (Today + Subscription).
- [ ] Implement → PASS; update `pickActiveTab` tests. QA Q8. **Checkpoint.**

### Task 19: Phone Home order (P2-63)

**Files:** `home/PhoneToday.tsx:72-175`: quick actions → Today tiles + MoneyLine (Task 9) → Needs you → target → lists. Pure: export `PHONE_HOME_ORDER` const and assert it in `todayLayout.test.ts`.
- [ ] Failing vitest (`PHONE_HOME_ORDER.indexOf("tiles") < indexOf("needs_you")`) → implement (render loops over the const) → PASS. QA Q9. **Checkpoint.**

### Task 20: Reply vs Send template on Customers (P2-65)

**Files:** `leads/LeadsClient.tsx:1775-1785,1935-1943`; `lib/customersApi.ts` (+test). **Interface:** `rowAction(lead, now) -> "reply" | "template" | "none"`: `opted_out` → "none"(disabled template as today); `last_inbound_at` within 24h → "reply" (link to the chat); else "template".
- [ ] Failing vitest (23h59m → reply, 24h01m → template, null → template, opted out → none) → implement → PASS. **Checkpoint.**

### Task 21: One "Came from" filter (P2-66)

**Files:** delete `SOURCE_FILTERS` and its UI (`LeadsClient.tsx:158-164,1089-1099,493-495`); "Came from" keeps the campaign/broadcast sub-pickers (`meta_ad` → `ad_campaign_id`, `broadcast` → `broadcast_id`). Backend `leads.py:534-548` `source_filter` deleted if `grep -rn source_filter backend frontend` shows no other caller (MCP tools included).
- [ ] Failing vitest on `buildLeadsQuery({came_from:"meta_ad", ad_campaign_id:"c1"})` → contains both, never `source_filter`; pytest `test_came_from_meta_ad_with_campaign` → FAIL → implement → PASS. **Checkpoint.**

---

## Task 22: Finish — QA checklist, fresh-eyes review, close-out

- [ ] **QA checklist** (built-in browser, local `bash scripts/dev-backend.sh` + frontend on `NEXT_PUBLIC_API_URL`), each line passes or the task reopens:
  - Q1 every Anril Setup tab shows Test chat; Undo appears after a knowledge change and undoes it.
  - Q2 Inbound Leads has no money cards; Home shows the money line linking to Orders; an old saved layout loads.
  - Q3 closed chat, desktop: "Send one ›" once, bar reads "Reply window closed"; phone: one compact Send line; open chat: template button present.
  - Q4 Catalogue › All shows packages tagged Service, linking to the editor.
  - Q5 tenant with stock off: no stock tabs, no Purchases, no low-stock list; switch on + Save → they appear.
  - Q6 feedback appears on hover/focus/tap only.
  - Q7 long name readable at 360px.
  - Q8 phone bar for a shop tenant and a bookings tenant.
  - Q9 phone Home order.
  - Q10 "Needs you" as owner and as a telecaller: badge = tab = list length; >50 pending shows all.
- [ ] Full checks: frontend typecheck + lint + vitest; backend full pytest.
- [ ] `/code-review` on the full diff, `/security-review` on Task 1 and the two settings routes.
- [ ] **Fresh-context review:** one fresh subagent given only the diff and this decisions table, asked for "3 ways this could be wrong in production for 1,000+ tenants"; each finding gets a test or a written reason.
- [ ] `git fetch`; check `HEAD..origin/main` for teammate commits on these files; rebase and re-run if any.
- [ ] Hand to Prem: files per batch, migrations 372–374 to apply, nothing committed.
