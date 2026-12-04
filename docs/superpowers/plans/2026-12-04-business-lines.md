# Businesses on One Number (Business Lines) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A client running 2–10 businesses on one WhatsApp number can set them up once. A new lead gets a tap-to-pick welcome, the pick is saved on the lead, and the AI then answers from Shared knowledge plus that business's knowledge only.

**Architecture:** There is a new `business_lines` table. Leads, knowledge files and chunks, teach items, offers, catalogue items and campaigns each get a nullable `business_line_id`, where null means Shared. A single `LineScope` per reply decides what the prompt may contain. Knowledge search reuses the campaign-scope pattern from migration 091 with one more condition. The picker is a new inbound handler in the webhook chain. It runs before the shop welcome.

**Tech Stack:** FastAPI + Supabase (Postgres, pgvector RPCs) + Meta WhatsApp Cloud API; Next.js frontend (vitest, `apiFetch`).

**Spec:** Whiteboard "Service Picker Flow", https://claude.ai/artifact/JTU9XDgg9AREKz2JrJHiza (Parts 1–3, decisions table, open-question guesses).

## Global Constraints

- **Naming.** The UI says "Businesses on this number" and a lead's field is "Business". The code and DB say `business_line`. Do not use "service" anywhere: `/dashboard/services` is already the booking-packages page.
- **Off means unchanged.** The feature is active only when the setting `business_lines_enabled` is `"true"` AND there are at least 2 active lines. Otherwise every code path behaves exactly as it does today.
- **Limits.** At most 10 active lines per tenant. Name 1–20 chars (WhatsApp button title limit, `choices.BUTTON_TITLE_MAX`). Blurb 0–72 chars (list row description limit). About text up to 4,000 chars.
- **Replies go from the arrival number.** The picker goes out on the number the lead wrote to (`meta_phone_number_id` from the webhook), never the default number (subsystem-notes: "Inbound replies are the deliberate exception").
- **Ask at most twice.** A lead with no business gets the picker at most 2 times (`business_line_asks`). After that the AI answers from Shared only.
- **Picker before shop welcome.** While the feature is active and the lead has no business, the picker replaces the shop welcome (keerthi-sarav's 3d292a00).
- **Customer-facing copy says "Anril", never "Aira".**
- **Migration number.** List `backend/supabase/migrations` on origin/main right before creating the file. It was 368 on 2026-12-04 (latest 367).
- **Who builds what.** The planner model does Task 1 (migration) and Task 4 (webhook) itself. These are never delegated.
- **Checks.** Backend `cd backend && python -m pytest`. Frontend `cd frontend && npm run typecheck && npm run lint && npx vitest run`. Commit to `main`. Never push without Prem's word.

## Precondition (Task 0, Prem's call)

Local `main` is ahead 14 and behind 12 of origin/main. The knowledge sort-gate commits exist on both sides with different hashes. Settle that (rebase onto origin/main, or reset local to origin/main if the content is identical) before Task 1, with Prem's go-ahead. Do not stash or check out over the uncommitted `consistency.py` changes, which belong to another session.

## Review Focus

1. **A lead taps an old picker after the client archived that business.** Expect: the tap is ignored, the picker is re-sent if asks are left, no crash. Test in Task 4.
2. **3 or more businesses means the tap arrives as `list_reply`.** `webhook._button_payload` ignores `list_reply` (webhook.py:381), so routing must use `interactive_id` from webhook.py:1120-1128. Test in Task 4.
3. **The teach/offers cache is per tenant (ai_teach.py:200).** Lead A's business must never leak into lead B's prompt, so the cache key must include the line. Test in Task 6.
4. **The feature is on but only 1 active line.** Expect: no picker, and no `business_line_id` filter anywhere. Test in Task 2.
5. **A lead from a standby number.** Expect: the picker is sent with that number's `phone_number_id`. Test in Task 4.

## File Map

| File | Responsibility |
|---|---|
| `backend/supabase/migrations/369_business_lines.sql` (create) | Table, columns, RPC rewrites, reply_source value |
| `backend/app/services/business_lines.py` (create) | CRUD, `LineScope`, `scope_for_lead`, `allows`, `filter_packages`, `route_inbound`, `match_by_text` |
| `backend/app/routes/business_lines.py` (create) | Settings API and lead business PATCH |
| `backend/app/services/business_line_picker.py` (create) | Builds and sends the picker, logs it to the chat |
| `backend/app/routes/webhook.py` (modify ~1444-1456) | New handler in the inbound chain, shop suppression |
| `backend/app/services/choices.py` (modify `build_menu` :201) | Optional custom ids |
| `backend/app/services/knowledge_service.py` (modify :180-300) | Line filter on every search path |
| `backend/app/routes/knowledge.py` (modify :153-220) | Upload takes a line, PATCH a document's line |
| `backend/app/services/ai_reply.py` (modify :389, :1699, :1829-2027, :2204-2221) | Scope-aware prompt |
| `backend/app/services/ai_teach.py` (modify :158-200) | Line filter and cache key |
| `backend/app/services/knowledge_sort.py` (modify :1049-1061) | Rules from a line's file go to that line's About |
| `frontend/lib/businessLinesApi.ts` (create) | API helper and types |
| `frontend/app/dashboard/settings/businesses/page.tsx` (create) | Settings screen |
| `frontend/components/settingsNavigation.ts` (modify :61-67, :94) | Settings card |
| `frontend/components/BusinessLineSelect.tsx` (create) | One shared "For which business?" select |
| knowledge, teach, catalogue, packages and chat-header files (modify) | Business label and select |

---

### Task 1: Migration (planner does this)

**Files:** Create `backend/supabase/migrations/369_business_lines.sql`

**Produces:** table `business_lines(id uuid pk, tenant_id uuid not null → tenants on delete cascade, name text 1–20, blurb text ≤72 default '', about text ≤4000 default '', position int default 0, active bool default true, created_at timestamptz default now(), unique(tenant_id, name))`.

Nullable `business_line_id uuid references business_lines(id) on delete set null` on: `leads`, `knowledge_documents`, `knowledge_chunks`, `ai_teach_items`, `ai_offers`, `catalog_items`, `broadcast_tags`.

`leads.business_line_asks smallint not null default 0`.

RPCs recreated with two extra args, `p_line_id uuid default null, p_shared_only boolean default false`: `insert_knowledge_chunk` (stores `p_line_id`), `match_knowledge_chunks`, `keyword_match_chunks`. Drop the old signatures first, as 091 does.

Added filter, ANDed with the existing campaign filter:
```sql
and (not p_shared_only or kc.business_line_id is null)
and (p_line_id is null or kc.business_line_id is null or kc.business_line_id = p_line_id)
```

`messages_reply_source_check` is re-created with the 184 list plus `'business_picker'`.

`ALTER TABLE public.business_lines ENABLE ROW LEVEL SECURITY;` with no policies, like 311:31. Index `(tenant_id, active, position)`.

- [ ] **Step 1:** Write the SQL. Copy the bodies of the three RPCs from 091, then add the lines above.
- [ ] **Step 2:** Show Prem the SQL and wait for his yes. Then apply it with Supabase `apply_migration`.
- [ ] **Step 3:** Verify with `execute_sql`: `select pg_get_function_identity_arguments(oid) from pg_proc where proname in ('match_knowledge_chunks','keyword_match_chunks','insert_knowledge_chunk')`. Expected: each signature ends with `p_line_id uuid, p_shared_only boolean`, and no old signature remains.
- [ ] **Step 4:** Commit `feat(business-lines): table, lead/knowledge/teach/catalogue columns, scoped search RPCs (migration 369)`.

### Task 2: business_lines service (scope, rules)

**Files:** Create `backend/app/services/business_lines.py`, `backend/tests/test_business_lines.py`

**Produces:**
```python
MAX_LINES = 10; MAX_ASKS = 2
class LineScope(NamedTuple):
    active: bool          # feature on AND >= 2 active lines
    line_id: str | None   # the lead's line, None = not picked
    line: dict | None     # the business_lines row (name, about)
def active_lines(db, tenant_id: str) -> list[dict]            # active, ordered by position, name
def is_active(db, tenant_id: str) -> bool
def scope_for_lead(db, tenant_id: str, lead_id: str) -> LineScope
def allows(scope: LineScope, row_line_id: str | None) -> bool  # not active -> True; row None -> True; else equal
def filter_packages(packages: list[dict], scope: LineScope) -> list[dict]  # top-level nodes by "business_line_id"
def match_by_text(lines: list[dict], text: str) -> dict | None # exactly one line name appears as whole words, case-insensitive
def set_lead_line(db, tenant_id: str, lead_id: str, line_id: str | None) -> None  # checks line belongs to tenant, else ValueError
```
Use `FakeSupabase` from `tests/fake_supabase.py`.

- [ ] **Step 1: Failing tests.**
  - `test_inactive_with_one_line`: setting "true" plus 1 active line gives `is_active(...) is False`, and `allows(scope, "x") is True`.
  - `test_allows_shared_and_own`: active scope with `line_id="A"` gives True for `None` and for `"A"`, False for `"B"`.
  - `test_unpicked_sees_shared_only`: active scope with `line_id=None` gives True for `None`, False for `"A"`.
  - `test_match_by_text`: lines "Consultation" and "Astro books". Then `"astro books price?"` gives Astro books, `"hi"` gives None, and `"consultation or astro books"` gives None because it is ambiguous.
  - `test_set_lead_line_rejects_other_tenant`: raises ValueError.
  - `test_filter_packages`: nodes without `business_line_id` are always kept.
- [ ] **Step 2:** `cd backend && python -m pytest tests/test_business_lines.py -v`. Expected: FAIL, the module is missing.
- [ ] **Step 3:** Implement. Read `business_lines_enabled` with `config_dynamic.get_setting(key, tenant_id=...)`.
- [ ] **Step 4:** Run again. Expected: PASS.
- [ ] **Step 5:** Commit `feat(business-lines): scope rules and text match`.

### Task 3: Settings API

**Files:** Create `backend/app/routes/business_lines.py`, `backend/tests/test_business_lines_routes.py`. Modify `backend/app/main.py:517` (register next to reply_settings).

Register with `prefix="/api/v1/business-lines", dependencies=_auth`. Permissions are `require_permission("settings.view")` / `("settings.manage")`, as in reply_settings.py:11-12. Every query filters on `ctx["tenant_id"]`.

**Produces (JSON):**
- `GET /` returns `{enabled: bool, welcome: str, lines: [{id,name,blurb,about,position,active}]}`.
- `PUT /settings` with `{enabled, welcome≤300}`. It saves `business_lines_enabled` and `business_lines_welcome` via `save_setting`.
- `POST /` with `{name, blurb, about}` returns 422 at more than 10 active lines, or on a duplicate name.
- `PATCH /{id}` changes name, blurb, about, position or active. `DELETE /{id}` sets `active=false`.
- `PATCH /api/v1/business-lines/leads/{lead_id}` with `{business_line_id: str|null}` (permission `leads.edit`, the same one the lead-assign route uses; grep it). It calls `set_lead_line`.

Default welcome: `"Welcome! What are you here for?"`.

- [ ] **Step 1: Failing tests** (call the route functions directly with a fake ctx, as in `test_webhook_feedback.py`).
  - `test_eleventh_line_422`
  - `test_duplicate_name_422`
  - `test_name_over_20_422`
  - `test_other_tenant_line_404` on PATCH
  - `test_lead_patch_other_tenant_line_400`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement, using the Task 2 helpers.
- [ ] **Step 4:** Run. Expected: PASS. Run `/security-review` on the diff because the route reads `tenant_id`.
- [ ] **Step 5:** Commit `feat(business-lines): settings and lead API`.

### Task 4: Picker in the inbound chain (planner does this, webhook)

**Files:**
- Create `backend/app/services/business_line_picker.py`, `backend/tests/test_business_line_picker.py`
- Modify `backend/app/services/business_lines.py` (add `route_inbound`)
- Modify `backend/app/services/choices.py:201`
- Modify `backend/app/routes/webhook.py:1444-1456`

**Produces:**
```python
# choices.py: ids, when given, replace "choice:<n>" (same length as options)
def build_menu(options: list[str], list_label: str = "", ids: list[str] | None = None, descriptions: list[str] | None = None) -> dict | None

# business_lines.py
class Route(NamedTuple):
    action: Literal["none", "send_picker", "picked"]
    line: dict | None
    replay_text: str | None
def route_inbound(db, tenant_id: str, lead_id: str, text: str, interactive_id: str | None) -> Route

# business_line_picker.py
async def send_picker(db, tenant_id: str, lead_id: str, phone: str, phone_number_id: str | None) -> bool
```

**Decision order in `route_inbound`:**
1. Not active: `none`.
2. `interactive_id` starts with `"svc:"` and the id is an active line of this tenant: save it, then `picked`. `replay_text` is the latest earlier inbound text of this lead that is not `shop_chat.is_greeting`, or None. An unknown or archived id is treated as no tap and continues to step 3.
3. The lead already has a line: `none`.
4. The lead's latest `lead_tag_interest` tag has `broadcast_tags.business_line_id`: save it, `none`.
5. `match_by_text` finds one line: save it, `none`.
6. `business_line_asks < MAX_ASKS`: increment, `send_picker`.
7. Otherwise `none`, and the AI answers from Shared only.

**`send_picker`:**
- Body is the welcome setting. Options are the line names, ids are `svc:<uuid>`, and list descriptions are the blurbs.
- Send with `deal_turn.send_menu(..., phone_number_id=phone_number_id)`.
- Insert the chat row the way `intake._send_buttons_and_log` does (intake.py:946), with `reply_source="business_picker"`.

**Webhook wiring.** Add `_handle_business_line_message` after `_handle_feedback_message` (1446) and before `_handle_shop_message` (1451):
- On `send_picker`: send it and `continue`. The shop handler never runs, so the shop welcome is suppressed.
- On `picked`: call `_process_inbound_message_background` with `body = replay_text or line["name"]` and `interactive_id=""`.
- On `none`: fall through unchanged.

Use the `interactive_id` from 1120-1128, not `_button_payload`.

- [ ] **Step 1: Failing tests.**
  - `test_first_message_sends_picker_and_counts_ask`
  - `test_third_message_no_picker_after_two_asks`
  - `test_list_reply_tap_saves_line`: 3 lines, the id arrives via `list_reply`.
  - `test_archived_line_tap_resends_picker`
  - `test_tap_replays_earlier_question`: "Saturn book price?" then a tap gives `replay_text == "Saturn book price?"`.
  - `test_tap_after_hi_replays_line_name`
  - `test_campaign_line_skips_picker`
  - `test_picker_uses_arrival_number`: `send_menu` is called with `phone_number_id="standby-123"`.
  - `test_build_menu_custom_ids`
  - `test_inactive_tenant_untouched`: the handler returns False and the shop handler still runs.
- [ ] **Step 2:** `python -m pytest tests/test_business_line_picker.py tests/test_shop_chat.py -v`. Expected: the new tests FAIL and the shop tests PASS.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the same command plus `tests/test_webhook_feedback.py tests/test_webhook_bookings.py`. Expected: all PASS.
- [ ] **Step 5:** `/code-review` the diff, then commit `feat(business-lines): tap-to-pick welcome on the first message, before the shop welcome`.

### Task 5: Knowledge files are scoped

**Files:**
- Modify `backend/app/services/knowledge_service.py:69, 180-191, 218-300`
- Modify `backend/app/routes/knowledge.py:153-220`
- Test `backend/tests/test_knowledge_line_scope.py`

**Consumes:** `LineScope` (Task 2), the RPC args (Task 1).

**Produces:**
- `async def get_knowledge_context(tenant_id: str, query: str | None = None, campaign_tag_id: str | None = None, line_scope: LineScope | None = None)`.
  - Active with a line: pass `p_line_id`.
  - Active without a line: pass `p_shared_only=True`.
  - Not active, or None: pass neither.
  - `_full_text_context` gets the same filter in Python with `allows(...)`.
- Upload takes `business_line_id: Optional[str] = Form(None)`. Validate that it belongs to the tenant (400 if not). Store it on the document, and on every chunk via `p_line_id`.
- `PATCH /api/v1/knowledge/documents/{doc_id}/business-line` with `{business_line_id: str|null}` updates the document and its chunks (`.eq("document_id", doc_id).eq("tenant_id", ...)`). It needs the same write permission as upload.

- [ ] **Step 1: Failing tests.**
  - `test_semantic_passes_line_id`: the RPC args include `p_line_id="A"`.
  - `test_unpicked_passes_shared_only`
  - `test_inactive_passes_neither`: the args are identical to today's.
  - `test_full_text_fallback_filters_other_line`
  - `test_upload_rejects_other_tenant_line`
  - `test_patch_moves_chunks`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run with `tests/test_knowledge*.py`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(business-lines): knowledge search and upload respect the lead's business`.

### Task 6: The prompt only carries Shared plus the lead's business

**Files:**
- Modify `backend/app/services/ai_reply.py`: `generate_reply` near 2204-2221, `build_reply_system_prompt` 1829, `_build_catalog_context` 1699, deal prompt ~1953
- Modify `backend/app/services/ai_teach.py:158-200`
- Modify `backend/app/services/intake.py`: the packages menu near 1228 and `route_intake`
- Test `backend/tests/test_ai_reply_line_scope.py`

**Produces:**
- `generate_reply` computes `scope = business_lines.scope_for_lead(db, tenant_id, lead_id)` once. It passes the scope to `get_knowledge_context`, to `_build_catalog_context(db, tenant_id, message, line_scope=scope)` (drop rows where `allows` is False), and to `build_reply_system_prompt(..., line_scope=scope)`.
- `ai_teach.prompt_block(db, tenant_id, now=None, line_scope: LineScope | None = None)`. It selects `business_line_id` too, and keeps only rows where `allows` is True. The cache key becomes `(tenant_id, today, scope.line_id if scope and scope.active else "*", scope.active if scope else False)`.
- The packages passed to the deal prompt and to the intake menu go through `filter_packages(packages, scope)`.

**Prompt text.** Only when `scope.active`, add this right after the BUSINESS DESCRIPTION block:
  - With a line: `"YOU ARE ANSWERING FOR: {name}\n{about}\nOnly talk about {name}. If the customer asks about another of our businesses, tell them we also offer it and that you can help with it."`
  - Without a line: `"THIS NUMBER SERVES: {names joined with ', '}. The customer has not picked one yet: answer only from the shared details above and ask which one they need."`

- [ ] **Step 1: Failing tests.**
  - `test_prompt_has_only_own_about`: Astro books about is present, Consultation about is absent.
  - `test_unpicked_prompt_lists_names_no_about`
  - `test_inactive_prompt_unchanged`: the prompt string equals today's for the same inputs.
  - `test_teach_cache_does_not_leak`: build for line A, then line B within 60 s. B's prompt lacks A's offer.
  - `test_catalog_filters_other_line`
  - `test_packages_menu_filtered`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the whole suite: `cd backend && python -m pytest`. Expected: PASS, with the same failures as before this work, if any. Record the baseline before Task 1.
- [ ] **Step 5:** Commit `feat(business-lines): reply prompt, offers, catalogue and booking menu scoped to the lead's business`.

### Task 7: Auto-sort rules land in the right place

**Files:**
- Modify `backend/app/services/knowledge_sort.py:1049-1061` (`apply_review`)
- Test `backend/tests/test_knowledge_sort_line.py`

If the document has a `business_line_id`, append the `rule_lines` to that line's `about`, keeping it at 4,000 chars or fewer. If it would overflow, keep the newest lines and log one warning. Do not append to the shared description. Shared documents keep today's path through `versions.save_description`.

- [ ] **Step 1: Failing tests.**
  - `test_line_doc_rules_go_to_line_about`
  - `test_shared_doc_rules_go_to_description`
  - `test_about_capped_at_4000`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run with `tests/test_knowledge_sort*.py`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(business-lines): rules from a business's file go to that business's About`.

### Task 8: Settings screen "Businesses on this number"

**Files:**
- Create `frontend/lib/businessLinesApi.ts`, `frontend/lib/businessLinesApi.test.ts`, `frontend/app/dashboard/settings/businesses/page.tsx`
- Modify `frontend/components/settingsNavigation.ts:61-67` (add `settingsPage("/dashboard/settings/businesses", Store, "Businesses on this number", "My business")`) and the group description at :94

**Produces:**
```ts
export type BusinessLine = { id: string; name: string; blurb: string; about: string; position: number; active: boolean };
export type BusinessLinesState = { enabled: boolean; welcome: string; lines: BusinessLine[] };
export const businessLinesApi = { get, saveSettings, add, update, archive, setLeadLine };  // all via apiFetch (lib/api.ts:1933)
export function lineError(name: string, existing: string[]): string | null; // "" -> "Add a name"; >20 -> "Keep it to 20 letters (WhatsApp button limit)"; dup -> "You already have this one"
```

**Layout.** Copy app/dashboard/settings/business-hours/page.tsx: `PageHeader`, `InShort`, `Card`, `useSettingsForm().canManageSettings`. The screen has:
- A `SwitchPill` labelled "I run more than one business on this number".
- One row per business: name (20), one line (72), and an About textarea (4,000) with a counter.
- "+ Add business", disabled at 10.
- A welcome-line input.
- A live WhatsApp-style preview of the picker. It shows two buttons, or a "Choose" list at 3 or more.
- When there are fewer than 2 businesses, an InShort note: "Add at least 2 businesses to turn this on."
- When it is switched on, an InShort note: "Your Description goes to every customer. Move anything about only one business into that business's About." The shared Description still reaches every lead, and the code can't split a client's own text, so the screen has to say it.

- [ ] **Step 1: Failing vitest.**
  - `lineError` cases: empty, 21 chars, duplicate (case-insensitive), ok.
  - `businessLinesApi.add` posts to `/api/v1/business-lines/`.
- [ ] **Step 2:** `cd frontend && npx vitest run lib/businessLinesApi.test.ts`. Expected: FAIL.
- [ ] **Step 3:** Implement the API helper and the page.
- [ ] **Step 4:** `npx vitest run lib/businessLinesApi.test.ts && npm run typecheck && npm run lint`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(business-lines): settings screen with picker preview`.

### Task 9: One business label across Knowledge, Teach, Catalogue, Packages and the chat header

**Files:**
- Create `frontend/components/BusinessLineSelect.tsx` and `frontend/components/businessLineLabel.test.ts`
- Modify:
  - `frontend/app/dashboard/knowledge/page.tsx`: the upload select at :1067-1084, the badge at :810, the filter at :1284-1296, and a per-file "Business" select that calls the Task 5 PATCH
  - `frontend/lib/api.ts:3588` (`uploadDocument` gets a 4th arg `businessLineId`)
  - `frontend/app/dashboard/teach/OffersCard.tsx:22`, `AnswersCard.tsx:18`
  - The catalogue item form and the `/dashboard/services` top-level package editor (grep for their forms)
  - `frontend/components/chat-thread.tsx:724-786` (a chip next to `SegmentChip`, with a menu that calls `setLeadLine`)
  - The Description tab: a new "About each business" card under `ProfileSectionsEditor` (page.tsx:1698), editing `about` through `businessLinesApi.update`

**Produces:**
```tsx
export function BusinessLineSelect(props: { value: string | null; onChange: (id: string | null) => void; lines: BusinessLine[]; disabled?: boolean }): JSX.Element | null
// renders null when lines.length < 2 or feature off; options: "Shared (all businesses)" = null, then each line
export function businessLineLabel(id: string | null, lines: BusinessLine[]): string  // null -> "Shared"; unknown/archived -> "Shared"
```

Every surface hides the label when the feature is off. That keeps single-business clients unchanged.

- [ ] **Step 1: Failing vitest.** `businessLineLabel` for null, a known id, and an archived id.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement the component, then wire each surface. On the backend, the teach, catalogue and package save routes must accept `business_line_id` and validate it belongs to the tenant. Add one pytest per route (`test_<route>_rejects_other_tenant_line`).
- [ ] **Step 4:** `npx vitest run && npm run typecheck && npm run lint`, then `cd backend && python -m pytest`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(business-lines): business label on knowledge, offers, catalogue, packages and the chat header`.

### Task 10: End-to-end check (go/no-go)

- [ ] **Step 1:** `make dev-backend` (safe mode: outbound is dry-run). Point the frontend at it with `NEXT_PUBLIC_API_URL=http://localhost:8000`.
- [ ] **Step 2:** In the built-in browser, on a test tenant:
  - Add "Consultation" and "Astro books", turn the feature on, and check that the preview shows 2 buttons.
  - Upload one file per business plus one Shared file.
  - Screenshot each screen and look at it.
- [ ] **Step 3:** POST a fake inbound webhook payload, "Saturn book price?", for a new phone. Expected log: a dry-run picker with ids `svc:<uuid>`. Then POST a `button_reply` tap. Expected:
  - The lead row has the Astro books `business_line_id`.
  - The dry-run AI reply prompt contains Astro books' About and not Consultation's.
  - Knowledge RPC args carry `p_line_id`.
- [ ] **Step 4:** Repeat with 3 businesses, so the tap arrives as `list_reply`. Then turn the feature off and confirm a "hi" gets today's shop welcome.
- [ ] **Step 5:** `superpowers:verification-before-completion`. `git fetch`, check `HEAD..origin/main` for teammate commits on these files, rebase if needed, and re-run the tests. Report to Prem. No push without his word.

---

## Later (Plan B, not in this plan)

These parts of the whiteboard are follow-ups. None of them is needed to keep knowledge from leaking:
- The Leads list Business column and filter.
- Reports filtered by business.
- A broadcast's "For which business?" setting, which saves recipients' business.
- The one-time "sort old files" wizard (AI suggests a business per file).
- "Try it as a lead" test chat.
- The AI switching a lead's business mid-chat by itself.
- The "Couldn't answer" list showing the business.
- Ad (`ad_campaign_id`) to business mapping.
- Per-business handover team.
