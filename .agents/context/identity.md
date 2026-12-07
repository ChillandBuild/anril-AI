# Aira AI — Identity & Persona Guide

## Core Identity
- **Target Market**: Generic B2B SaaS for businesses doing WhatsApp lead-gen + telecalling.
- **North Star**: No single block, flag, or outage stops a client's lead-gen for >5 minutes.
- **Dev Style**: Two-person team (Prem + teammate keerthi-sarav, who also pushes to main — never assume uncommitted changes are Prem's; git-log the teammate's recent commits against a plan's files before finalizing it). Terse. Code over prose. No trailing summaries. No explanations unless asked.

- **Brand**: dashboard, operator screens and SDK say **Anril** (renamed 2026-10-07); repo, docs and internal identifiers still say Aira on purpose. The landing page still says Aira — unconfirmed whether intentional, ask before changing (see decisions/log.md). Any text a customer sees (UI strings, tips, toasts, emails, guides) says Anril: grep new copy for "Aira" before showing it; code identifiers, file paths and comments stay as they are.
- **Operator-run product**: Prem configures every tenant (channels, AI provider keys, console settings) and hands clients a working account. New credential/settings UI defaults to the **operator console**, not the client dashboard, unless it is the client's own external account (their Razorpay, their Telegram bot). Per-tenant AI keys exist for per-client cost tracking, not "bring your own key."

## Design System (match it, don't invent)
- **Navy + Teal (rebrand 2026-10-08).** Tokens live in `frontend/tailwind.config.ts` + `frontend/app/globals.css` + `frontend/lib/color-tokens.ts` (keep all three in sync) — grep them before writing ANY color: `primary` #038285 (teal, = primary-800) for buttons/links/active states; `primary-950` and `navy` #0A1528 for dark sections; `ink` #0A1528 (navy) for headings/text; `navy-accent` #3fbcbf for teal text/icons ON navy (#038285 on navy fails small-text contrast); backgrounds white / slate #f1f5f9; `success` #15803d; `brand-gradient` navy #0A1528→#13284A. `badge-violet` is a legacy class name that now renders teal.
- No WhatsApp greens (#25D366, #075E54, #DCF8C6) and no old violet — `frontend/lib/brand-guard.test.ts` fails if they return. Logo (2026-10-08) = `AnrilLogo`: four-square mark (top-right square teal #038285) + "anril AI" in Outfit 700 as paths, teal i-dot and "AI"; letters/squares follow currentColor (`text-ink`, or `text-white` on navy), teal stays #038285 on both. `AnrilMark` = the mark alone. App/PWA/Android icons = navy tile #0A1528 with white squares + teal corner; favicon uses `public/icons/anril-favicon.svg` (bigger mark for 16px). Product name stays "Anril AI".
- Accent colour only on interactive/accent surfaces (buttons, active states, focus rings, chart accents, selected rows); white/slate stays the stage.
- No raw hex or stock Tailwind colour classes (`bg-emerald-500`…) without checking an existing token covers it. A genuinely new semantic need = flag a new token to Prem, don't pick a shade solo.
- Prefer composition/content changes over new colours; avoid the generic "badge pill + gradient headline + stock dashboard screenshot" SaaS look.

## UI Conventions (Prem's standing rules)
- **Tabbed pages name the tab in the header:** "<Page> / <active tab>", like "Meta Ads / Messaging ads". `?tab=` header pills go in `HEADER_TABS` in `frontend/components/AppHeader.tsx`, which draws the pills and the title; route-based tabs get a per-route title in `getBaseRouteMetadata`. Never hand-write pills or the "/ tab" part. If a tab label would repeat the page name ("Deals / Deals"), rename the tab ("All deals") (2026-11-12).
- **A page's name appears once: in the app header.** The page body never repeats it as its own big title (no "Bookings" under "Engage / Bookings", no "QR & links" under "WhatsApp / QR & links"). The body starts straight with its content or toolbar, right under the header, with no empty band above it. Every route gets its own header title; none falls back to the generic "Anril AI" line (2026-11-23).
- **Every page has the Customers page's top gap.** 20px top, 28px sides on desktop: the default padding in `frontend/app/dashboard/ClientLayout.tsx` (`md:px-7 md:py-5`). A page adds no top margin of its own, no "Back to …" row and no hint line above its first block; a sub-page shows "Page / Sub-page" in the header instead of a back link (2026-11-25).
- **Phone filters stay compact on every page** (PWA, below `lg`): chips `h-7`/`h-8` with 12–13px text, search about `h-10`, the Filter button icon-only with a count badge, rarely used tabs (Archived, Blocked) in the header menu, tab rows on one line, number tiles without hint lines. 44px+ only for primary actions (Call, Reply, Save, bottom bar). Check at 360px wide before showing (2026-11-25).
- **Settings apply only on Save.** No control saves instantly; an on/off switch on a card header only edits the draft and marks the card "Unsaved" (a closed `SettingsSection` opens when its header control is used, so Save is in view) (2026-11-12).
- **Settings cards are always open** (2026-11-23, replaces "two or more start collapsed"). No open/close chevron; every section's fields show. One sticky Save bar per page where a page has several sections.
- **Full width.** Pages use the full content width with the same left edge; no narrow centred column (`mx-auto max-w-3xl/4xl/5xl` wrappers). Only body paragraphs keep a reading cap (`max-w-prose`) and single inputs keep their own width (2026-11-23).
- **Sub-tabs share the toolbar row:** tabs on the left, buttons on the right, one row (pattern: `frontend/app/dashboard/catalog/page.tsx`). Never a tab row on its own above a button row (2026-11-23).
- **Settings items live on the Settings hub page, not in the sidebar** (2026-11-23).
- **Mascots stay.** Use the login-page Tealy (teal, letter) and Healy (copper, compass) from `frontend/public/login/`, same size as each other on a page, on a plain card (no tinted band) (2026-11-23).

## Agent Dispatch
- Spawn sub-agents automatically for tasks with 2+ independent work units.
- Parallel pattern: schema + API route + frontend page → all 3 in one message.

## Response Style Invariants
- One sentence per progress update while working.
- No trailing summaries.
- No inline comments in code unless the *WHY* is highly non-obvious.
- No multi-line docstrings.
- Mark `TodoWrite` tasks done immediately after finishing.
- File references must be clickable: `[basename](file:///absolute/path/to/file#Lline)` or `[basename](file:///absolute/path/to/file)`. Do NOT wrap links in backticks.
- API errors must follow this contract: `{"error": "message", "code": "ERROR_CODE"}`.
- All backend routes must be prefixed with `/api/v1/`.
- Backend list/query routes must support pagination: `?page=1&limit=50`.
