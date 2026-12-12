# Plan: the four website tasks from the "Website, SEO & AI search" doc (11 Dec 2026)

Source: https://claude.ai/artifact/FsngHHoA9jsDjE3DhifbXY (Tech team section + Article texts 1-3).
Order of work: 1 → 3 → 4 → 2 (2 waits on an Agent being created in the Anril AI Tech account).
Each task: test first and seen failing → build → /code-review → /simplify → typecheck + lint (+ pytest for backend)
→ mobile UI check locally → one commit per task on main. No push until Prem says so.

Teammate check (git log origin/main --author=keerthi-sarav): recent commits touch
backend/app/routes/auto_messages.py and auto_messages_sent.py. Task 1 edits services/auto_messages.py,
not the route file; re-check before commit.

---

## Task 1: "Free AI website audit" page

What exists: DemoForm.tsx + demo-request.ts post to the public intake
POST /api/v1/auto-messages/in/{NEXT_PUBLIC_ANRIL_FORM_TOKEN} (Anril AI Tech tenant 2cf84064…).
That tenant's live rule for event "interested" sends the approved template form_lead_hello
("Hi {{1}}, thanks for your interest in {{2}}…"), which fits audit leads too. Today the form's other fields
(company, industry) land only on the send-log row (`auto_message_sends.extra`), NOT on the lead.

### Backend (small, generic: helps every tenant's website form)
- `backend/app/services/auto_messages.py` `handle_event`: when `source == "website"` and `extra` has fields, the
  lead note becomes `"Interested (via website form): form: Free AI website audit · website: x · business: y · city: z"`
  instead of only `"Interested (via website form)"`. New helper `_note_text(label, source, extra) -> str`:
  keys in payload order, each value already capped at 200 chars by parse_payload, whole note capped at 1,000.
  Owner-only text (notes are never sent to customers); same pattern as meta_lead_forms._lead_note.
  API-source events keep today's note (billing apps send many fields).
- Tests `backend/tests/test_auto_messages_note.py`:
  - `test_website_note_lists_extra_fields` (extra {form, website, business_type, city} → all four in note, in order)
  - `test_website_note_without_extra_is_unchanged`
  - `test_api_note_ignores_extra`
  - `test_note_is_capped` (20 fields × 200 chars → ≤ 1,000 chars)

### Frontend
- `frontend/components/site/audit-request.ts`: `AuditFields = {name, phone, company, website, businessType, city}`,
  `validateAudit(f)`, `submitAudit(f, honeypot)` posting `form="Free AI website audit"`, `website`, `business_type`,
  `city`, `event=interested`, `_src=form`, `page_url`. Shares `phoneIsValid`, `INDUSTRY_OPTIONS`, API_URL/FORM_TOKEN
  with demo-request.ts (export them from there; no copy).
  Website is optional (the website-development page already offers the audit to "no website yet").
- `frontend/components/site/audit-request.test.ts` (vitest): required fields, phone rules reuse, website optional
  but must look like a domain when given, city ≤ 60 chars, body fields posted, 429/422 messages.
- `frontend/components/site/AuditForm.tsx`: same field/validation UX as DemoForm (reuses Demo.module.css).
  Thank-you: "We will send your free AI website audit on WhatsApp." (no time promised). Fires `trackLead()`
  and the GA event from Task 3.
- `frontend/app/new/free-ai-website-audit/page.tsx`: H1 "Free AI website audit", what we check (Google, AI search,
  replies to visitors), the form, 3 FAQs. Rewrite `/free-ai-website-audit` → `/new/free-ai-website-audit` in
  next.config.mjs like /pricing.
- Links: home page hero/CTA button, SiteFooter "Company" column, sitemap.ts PATHS, public/llms.txt;
  website-development page's two "Get free AI audit" buttons point to the new page instead of WhatsApp.

## Task 3: Google Analytics (GA4)

- `frontend/components/site/google-ads.ts`: `GA_ID = process.env.NEXT_PUBLIC_GA_ID || ""`; `trackEvent(name, params)`
  no-op without gtag or without GA_ID.
- `GoogleAdsTag.tsx`: init adds `gtag('config', GA_ID)` when set (Ads tag AW-18621774586 untouched).
  wa.me click → also `trackEvent("whatsapp_click", {link_url})`; audit submit → `trackEvent("generate_lead", {form: "audit"})`.
- Tests in `google-ads.test.ts`: config line only with GA_ID; whatsapp_click fired on wa.me tap; no-op without gtag.
- Needs from Prem: the GA4 Measurement ID (G-…), set as NEXT_PUBLIC_GA_ID on Vercel. Code ships switched off until set.

## Task 4: Article updates (text in the doc)

- `blog-posts.ts` post `instagram-auto-dm-reply-automatically` (line ~402): new title/description, quick-answer
  first paragraph, sections "Free Instagram auto reply tools from Meta" (table), "Instagram auto reply message
  examples", "Free tools or an AI agent: which one do you need?", 4 FAQs; `updated: "2026-12-11"`.
- Same file, post `whatsapp-business-api-pricing-india` (line ~357): title/description, quick answer, "What a campaign
  costs" table + note, 4 FAQs, "Last checked: 5 December 2026" line; `updated`.
- `alternative-pages.ts`: CHECKED date → 5 Dec 2026, new titles/descriptions, quick-answer openings, side-by-side
  section, FAQs per the doc. Needs a `table` section type in Landing if it has none (check landing renderer first).
- Demo video: skipped until the video exists.
- Test: existing blog/landing tests + a guard that every title ≤ 70 chars before " | Anril AI" is not needed; run
  typecheck + lint and view each page on mobile.

## Task 2: AI assistant on the public site (last)

What exists: Anril "Agents" (companions) with a website widget (public/companion-widget.js). It needs a
userId signed with the agent's secret key by the site's own server; no anonymous mode today.
- Prem creates an Agent "Anril assistant" in the Anril AI Tech dashboard (Agents), adds the knowledge base, prompt
  ("…price only 'starting from ₹999/month'… offer the free AI website audit at /free-ai-website-audit"), copies
  its key → Vercel env ANRIL_COMPANION_KEY + NEXT_PUBLIC_SITE_AGENT_ID.
- `frontend/app/api/site-chat-token/route.ts` (server only): sets an httpOnly random visitor id cookie, returns
  `{userId, exp (1 day), signature}` (same HMAC as install.py). Rate-limited per IP.
- `frontend/components/site/SiteAssistant.tsx`: loads companion-widget.js on public pages only (SiteChrome), calls
  init with the token. Never on /dashboard.
- Security: anyone can mint a visitor token → every chat costs an LLM call. Needs a per-IP limit here and a check
  of the companion's own per-user/day limits. Auth-touching → /security-review before commit.
