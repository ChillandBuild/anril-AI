# Anril AI — Agent Operating Manual

## Core Commands
- **Backend Dev**: `make dev-backend` (safe mode: scheduler paused, outbound dry-run). No `make` on the Windows machine: run `bash scripts/dev-backend.sh` (same thing). Never plain `uvicorn` on a laptop — it shares the live DB, so the scheduler would message real leads.
- **Backend Test**: `cd backend && python -m pytest` — never bare `pytest` (dies at collection). On Windows: `PYTHONUTF8=1 python -m pytest`. Why: [stack-and-rules.md § Running the Backend Tests](.agents/context/stack-and-rules.md).
- **Frontend Checks**: `cd frontend && npm run typecheck && npm run lint` — both; CI runs `next lint`, which catches what tsc passes.
- **Production Run (Render)**: `uvicorn app.main:app --host 0.0.0.0 --port $PORT` (executed from `backend/` directory)

---

## How to Work Efficiently (low context — this is the DEFAULT, no need to be told)
- The brain is **queried, not loaded**. Never read whole files "to get context."
- Feature named (Reach, bookings, OTP…)? First grep [feature-map.md](.agents/context/feature-map.md) for the word and read that one block: it ties the names users, menus, URLs and code use to the files. Map and code disagree → code wins; fix the map (`python3 scripts/feature_map.py --write`, then `--check`).
- Lookup order for ANY task: (1) find the exact file:line with a targeted grep for the symbol, UI string or error text, narrowing in steps (which files mention it → where it is defined → who calls it), (2) the ONE relevant `.agents/context/subsystem-notes.md` section, (3) at most 2–3 targeted reads. Full-file reads are the last resort.
- Pull ONLY the `.agents/` file the task scope points to (below) — never preload all of them.
- Searching `.agents/` files: lines there are whole paragraphs, so never print raw hits (measured 2026-11-28: cutting hits saves 56–65%).
  Step 1: `grep -n -i "<word>" <file> | cut -c1-200 | head -40`.
  Step 2: get the smallest heading block around hit line N (prints its heading line and the next one; `##` and `###` both count):
  `awk -v n=N '/^##/{ if (NR>n) {print NR": "$0; exit} h=NR": "$0 } NR==n{print h}' <file> | cut -c1-90`
  Step 3: `sed -n '<start>,<end>p' <file>` for that ONE block. Never guess a line range.
  Don't list every heading (notes ~7k chars, log ~26k). For the log, filter by month: `grep -n "^## 2026-11" .agents/decisions/log.md | cut -c1-80`.
- Writing `.agents/` files: no heading block over 8,000 chars in subsystem-notes.md (add `### ` sub-headings) or 20,000 in the log; `make second-brain-close` checks both.
- **Database/schema work:** use the migration index in [decisions/log.md](.agents/decisions/log.md) + live Supabase `list_tables`/`execute_sql`.
- This runs automatically for every task; the user does NOT have to ask for it.

## How we work — the sprint (every task, no need to be told)

- No process plugin: the `superpowers` plugin is off (Prem, 2026-12-07); never invoke `superpowers:*` skills.
  Run the steps below directly. Built-in skills still used: `/code-review`, `/simplify`, `/security-review`.
  Never `/ship`: the built-in one commits and pushes.
- Front door: new feature, idea or behavior change → ask one question at a time
  until ~95% sure what the user wants (glossary of Prem's terms: `.agents/context/prem-glossary.md`).
  Bug → find where and why first (root cause, with evidence), then one recommended fix.
  A fully specified one-liner skips the questions.
- Plan time → last step before writing a multi-file plan: `git fetch`, then
  `git log origin/main --author=keerthi-sarav --oneline --name-only -20` against the plan's files; list the
  migrations folder on origin/main rather than hardcoding the next number (two plans collided on 2026-08-24).
- Flow: show the plan as a PRD flow on a whiteboard artifact plus worked examples in the chat text (no markdown
  plan file, no long plan in chat; Prem, 2026-12-10), wait for approval → build task by task, each test written first and seen failing → `/code-review` → `/simplify` →
  verify: run the tests and look at the result before saying done. Bug fix: a regression test first.
- Another model builds (e.g. Gemini in Antigravity): the plan file sits in the project root, untracked, and must
  stand on its own. Claude reviews every commit. Migrations, live DB changes and pushes stay with Claude and Prem.
- Who does the work: the model running the session plans and allocates. Opus → Sonnet and Haiku
  workers; Sonnet → Haiku workers. Haiku: search, renames, running tests/lint, docs, boilerplate
  from an exact spec. Sonnet: logic changes. Never delegated down (the planner does it itself):
  auth, webhooks, payments, RLS, migrations. The planner runs `/code-review` on every
  worker diff before showing it. Flat only: workers do not spawn workers.
  A worker writing a file over ~100 lines must write it in ~100-line pieces (appending Edits), say almost
  nothing between tool calls, and report in under ~150 words: Sonnet workers die at the 8,192 output-token cap
  and lose the whole run (twice on 2026-11-30).
- UI-only change (stays in the frontend) → build directly, no plan or approval round (Prem, 2026-12-07); a
  placement or layout choice is shown as a clickable mockup first. After building, run a UI QA pass in the
  built-in browser, where Prem stays signed in — on the live site, or locally (backend via `make dev-backend` only, frontend pointed at it
  with NEXT_PUBLIC_API_URL=http://localhost:8000).
- Auth, webhooks, payments, RLS → also `/security-review` + the security-checklist.md;
  anything irreversible → stop and double-check with the user first.
- Before any commit → run the checks that fit the change (`/code-review` on the diff, `python -m pytest` for
  backend, typecheck + lint for frontend), without asking. Do NOT repeat a check that already passed on the same
  code: if no code or test file changed since the last passing run, or the change is docs/config only, skip it and
  just commit. Commit to `main`, no branch.
- Commit scope by default: only the files this session changed, staged by path (never `git add -A`, never stash);
  name any excluded files in one line. Other sessions and keerthi-sarav work in the same tree.
- "No need of X" from Prem (tests, UI check, spec, checkpoints) skips X for that task only: don't ask again
  within the task, and the rule above stays the default for the next one.
- Cost first: before any paid API call, eval or bulk run, state the estimated cost in rupees or dollars and
  the number of calls. Cost informs the run; it never decides a design.
- Before finishing → `git fetch`, check `HEAD..origin/main` for teammate commits on the
  same files; if any, rebase and re-run the tests.
- Weekly → a short retro: what shipped, what broke.
- A push to `main` auto-deploys the backend on Render. Push or deploy only when the user says so, every time;
  the verify step is the go/no-go check, not permission to push.
  After a push, don't check or wait for the Render deploy to go live; only when the user asks.

## Agent Routing Instructions
Read ONLY the file your task's scope points to:

1. [.agents/context/identity.md](.agents/context/identity.md) — new session; code style, formatting, file/API response conventions.
2. [.agents/context/stack-and-rules.md](.agents/context/stack-and-rules.md) — DB calls, WhatsApp/TeleCMI webhooks, outbound call routing, RLS, tech stack, running tests. Where each feature lives: .agents/context/feature-map.md.
3. [.agents/decisions/log.md](.agents/decisions/log.md) — why a module was dropped (e.g. Bot Flow Builder), migration history, schema structure.
4. [.agents/projects/active-backlog.md](.agents/projects/active-backlog.md) — backlog tasks, known tech debt (e.g. orphaned tables).
5. [.agents/context/subsystem-notes.md](.agents/context/subsystem-notes.md) — broadcasts/delivery, scoring, call evaluation, knowledge RAG, frontend perf, telecalling, chat escalation, operator console: the *why* and the traps the code can't show.
6. [.agents/context/security-checklist.md](.agents/context/security-checklist.md) — auth, webhooks, payments (Razorpay), file uploads, RLS, any route reading `tenant_id`. New auth/webhook/payment code or RLS changes → run `/security-review` on the diff.
7. [docs/whatsapp-master-prompt.md](docs/whatsapp-master-prompt.md) — `_build_base_prompt()` / `ai_reply.py` prompt assembly, or the `ai_prompts` `master` row. Canonical text; explains why the per-channel rows (`whatsapp_reply` etc.) are dead weight.
8. Reference docs, read only when the task touches them: [docs/otp-api.md](docs/otp-api.md) (client OTP API), [docs/private-send.md](docs/private-send.md) (Private Send setup for client IT), [docs/meta-leads-app-review.md](docs/meta-leads-app-review.md) (Meta app review for Instant form leads), [docs/bulk9-api-review.md](docs/bulk9-api-review.md) (Bulk9 SMS provider review).
9. Writing a WhatsApp broadcast or template for a client → that business's guide: [.agents/context/broadcast-guide-astro-tamil-org.md](.agents/context/broadcast-guide-astro-tamil-org.md) or [.agents/context/broadcast-guide-kelirsm.md](.agents/context/broadcast-guide-kelirsm.md). Both are thin on data (built 2026-12-05); refresh them once more broadcasts have results.

## Project conventions
- Customer-facing copy says "Anril", never "Aira" (the repo and code still say Aira).
- Anril is a generic SaaS for many businesses: no design, default or UI judgment may assume one tenant
  (AstroTamil included). Test with a second business in mind.
- When these notes (CLAUDE.md, .agents/) and the existing code disagree, the code wins. Say so, so the stale note gets fixed.

## Agent skills
- Issues: GitHub Issues for `ChillandBuild/anril-AI` via the `gh` CLI. See `docs/agents/issue-tracker.md`.
- Domain docs: single-context layout — `CONTEXT.md` + `docs/adr/` at the repo root (created lazily). See `docs/agents/domain.md`.

## Applied learning
- When something fails twice, or Prem has to repeat a correction: if code can detect it, write a test that fails
  on it; otherwise add one line below, without asking, and say so.
- One line each, under ~150 characters, newest last. Delete a line once a test or the code enforces it.
