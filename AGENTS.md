# Anril AI — Codex Operating Manual

> Kept in step with CLAUDE.md (the primary copy) for the rules that apply to any tool; last synced 2026-12-10.

## Core Commands
- **Backend Dev**: `make dev-backend` (safe mode: scheduler paused, outbound dry-run). No `make` on the Windows machine: run `bash scripts/dev-backend.sh` (same thing). Never plain `uvicorn` on a laptop — it shares the live DB, so the scheduler would message real leads.
- **Backend Build/Deps**: `cd backend && pip install -r requirements.txt`
- **Backend Test**: `cd backend && python -m pytest` (runs tests under `backend/tests/`). Use `python -m pytest`, not bare `pytest` — several test modules import `app.*` without adding the backend dir to `sys.path`, so bare `pytest` fails at collection. On Windows: `PYTHONUTF8=1 python -m pytest`. Why: [stack-and-rules.md § Running the Backend Tests](.agents/context/stack-and-rules.md).
- **Frontend Dev**: `cd frontend && npm run dev`. On Windows PowerShell, the current script's Unix-style `NODE_OPTIONS=...` prefix fails; use `$env:NODE_OPTIONS='--no-experimental-vm-modules'; npx next dev` instead.
- **Frontend Build**: `cd frontend && npm run build`
- **Frontend Typecheck**: `cd frontend && npm run typecheck`
- **Frontend Lint**: `cd frontend && npm run lint`
- **Production Run (Render)**: `uvicorn app.main:app --host 0.0.0.0 --port $PORT` (executed from `backend/` directory)

---

## How to Work Efficiently (low context — this is the DEFAULT, no need to be told)
- The brain is **queried, not loaded**. Never read whole files "to get context."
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

> Still applies: push or deploy only when the user says so, and the pre-commit checks
> (pytest, typecheck, lint) still run as before.

- Bug, error, "it stopped working" → find the root cause before any fix;
  a regression test that fails before the fix and passes after.
- New feature, idea or behavior change → ask one question at a time until ~95% sure what the user
  wants (glossary of Prem's terms: [.agents/context/prem-glossary.md](.agents/context/prem-glossary.md));
  a fully specified one-liner skips this. Then show the plan (a whiteboard flow plus worked examples in chat; a plan file only when another model
  builds it) and wait for approval → build.
- UI-only change (stays in the frontend) → build directly, no plan round; after building, run a UI QA pass
  signed in as the Astro Tamil - ORG tenant — on the live site, or locally. Local backend ONLY via `make dev-backend`
  (plain uvicorn would run the scheduler and message real leads from the live DB; see
  subsystem-notes.md). Point the local frontend at it with NEXT_PUBLIC_API_URL=http://localhost:8000.
- Auth, webhooks, payments, RLS → also a security review against
  [.agents/context/security-checklist.md](.agents/context/security-checklist.md); never hand these
  (or migrations) to a cheaper helper model. Anything irreversible → stop and double-check first.
- Before any commit → run the checks that fit the change (review the diff, `python -m pytest` for
  backend, typecheck + lint for frontend), without asking. Do NOT repeat a check that already passed on the same
  code: if no code or test file changed since the last passing run, or the change is docs/config only, skip it and
  just commit. Commit to `main`, no branch. Push only when the user says so.
- Commit scope by default: only the files this session changed, staged by path (never `git add -A`, never stash);
  name any excluded files in one line. Other sessions and keerthi-sarav work in the same tree.
- "No need of X" from Prem (tests, UI check, spec, checkpoints) skips X for that task only: don't ask again
  within the task, and the rule above stays the default for the next one.
- Cost first: before any paid API call, eval or bulk run, state the estimated cost in rupees or dollars and
  the number of calls. Cost informs the run; it never decides a design.
- Before finishing → `git fetch`, check `HEAD..origin/main` for teammate commits on the
  same files; if any, rebase and re-run the tests.
- Weekly → a short retro: what shipped, what broke.
- A push to `main` auto-deploys the backend on Render. Push or deploy only when the user says so, every time.

## Agent Routing Instructions
To prevent context dilution, general invariants and rules have been split into modular guides. **Always read these files first based on the scope of your task:**

1.  **Identity, Dev Persona & Code Style Rules**:
    *   Location: [.agents/context/identity.md](.agents/context/identity.md)
    *   Read when: You start a new session or need to review coding styles, formatting preferences, and file/API response conventions.
0.  **Feature Map (where each feature's files are)**:
    *   Location: [.agents/context/feature-map.md](.agents/context/feature-map.md)
    *   Read when: The task names a feature (Reach, bookings, OTP…). Grep it for the word and read that one block; it ties the names users, menus, URLs and code use to the files. Map and code disagree → code wins; fix the map and run `python3 scripts/feature_map.py --check`.
2.  **Invariants, Tech Stack**:
    *   Location: [.agents/context/stack-and-rules.md](.agents/context/stack-and-rules.md)
    *   Read when: Modifying DB calls, working with WhatsApp/TeleCMI webhooks, routing outbound calls, or checking security policies (RLS).
3.  **Historical Decisions & DB Migrations**:
    *   Location: [.agents/decisions/log.md](.agents/decisions/log.md)
    *   Read when: Seeking context on why specific modules (e.g., Bot Flow Builder) were dropped, checking migration histories, or verifying schema structures.
4.  **Active Roadmap & Technical Debt**:
    *   Location: [.agents/projects/active-backlog.md](.agents/projects/active-backlog.md)
    *   Read when: Checking current backlog tasks or reviewing known tech debt (e.g., orphaned tables).
5.  **Subsystem Notes & Load-Bearing Gotchas**:
    *   Location: [.agents/context/subsystem-notes.md](.agents/context/subsystem-notes.md)
    *   Read when: Editing broadcasts/delivery, scoring, call evaluation, knowledge RAG, frontend perf, telecalling, chat escalation, or operator console — holds the *why* and the traps the code can't show.
6.  **Security & Vulnerability Guidance**:
    *   Location: [.agents/context/security-checklist.md](.agents/context/security-checklist.md)
    *   Read when: Touching auth, webhooks, payments (Razorpay), file uploads, RLS policies, or any route reading `tenant_id`.
7.  **AI Reply Master Prompt**:
    *   Location: [docs/whatsapp-master-prompt.md](docs/whatsapp-master-prompt.md)
    *   Read when: Touching `_build_base_prompt()` / `ai_reply.py`'s prompt assembly — this is the canonical text.
8.  **Reference Docs**:
    *   Location: [docs/otp-api.md](docs/otp-api.md), [docs/private-send.md](docs/private-send.md), [docs/meta-leads-app-review.md](docs/meta-leads-app-review.md), [docs/bulk9-api-review.md](docs/bulk9-api-review.md)
    *   Read when: The client OTP API, Private Send (client IT setup), Meta app review for Instant form leads, or the Bulk9 SMS provider.
9.  **Client Broadcast Guides**:
    *   Location: [.agents/context/broadcast-guide-astro-tamil-org.md](.agents/context/broadcast-guide-astro-tamil-org.md), [.agents/context/broadcast-guide-kelirsm.md](.agents/context/broadcast-guide-kelirsm.md)
    *   Read when: Writing a WhatsApp broadcast or template for that business. Both are thin on data (built 2026-12-05).

## Project conventions
- Customer-facing copy says "Anril", never "Aira" (the repo and code still say Aira).
- Anril is a generic SaaS for many businesses: no design, default or UI judgment may assume one tenant
  (AstroTamil included). Test with a second business in mind.
- When these notes (AGENTS.md, CLAUDE.md, .agents/) and the existing code disagree, the code wins. Say so, so the stale note gets fixed.
- Issues: GitHub Issues for `ChillandBuild/anril-AI` via the `gh` CLI. See `docs/agents/issue-tracker.md`.
- Domain docs: single-context layout — `CONTEXT.md` + `docs/adr/` at the repo root (created lazily). See `docs/agents/domain.md`.
