# Aira AI — Projects & Active Backlog

## Known Technical Debt
- **Razorpay OAuth follow-ups (found 2026-10-30, security review of Connect with Razorpay)**:
  (1) no DB uniqueness on `razorpay_oauth_account_id`. `complete()` checks then writes, so two workspaces finishing at the same instant could both link one account, and `tenant_for_account` then returns None and ignores that account's webhooks. Fix: a partial unique index on `app_settings(value) WHERE key='razorpay_oauth_account_id'`, with the conflict mapped to 409.
  (2) OAuth tokens are plain text in `app_settings`, like every other tenant secret. Worth encrypting.
  (3) Not yet run against Razorpay at all. It needs the 5 `RAZORPAY_OAUTH_*` env vars, the callback URL whitelisted on the Development client, and confirmation that the app webhook can subscribe to `payment_link.*` events.
- **Session-close tooling is incomplete on this Windows workspace (found 2026-08-04, `graphify` gap added 2026-08-06)**: `lefthook` is not on PATH, but the git hooks fall back to `node_modules/lefthook-windows-x64/bin/lefthook.exe`, so hooks DO run (re-checked 2026-10-29: a commit ran tenant-audit and backend-syntax; the "hooks are no-ops" reading was a false positive, see "Local tooling" below). `gitleaks` is installed now (winget; re-checked 2026-12-01, the pre-commit secret-scan ran it). `graphify` (needed for `make wiki-refresh`) is also not on PATH and `graphify-out/` doesn't exist in this checkout at all — the wiki has never been built locally on this machine, so any session that changes code cannot refresh it here even though the second-brain-close flow calls for it. Install/expose `graphify` before treating "wiki reflects current code" as true on this machine. **`make` and `gh` are also not on PATH (added 2026-09-05)** — in either the Bash or the PowerShell tool. So `make second-brain-close` / `make wiki-refresh` must be invoked as `python scripts/second_brain_close.py` etc., and CLAUDE.md's "issues live in GitHub Issues, managed via the `gh` CLI" is not actionable from this machine: a failing CI check cannot be read from its run log here, only reproduced locally by running the same commands the workflow runs. **Correction 2026-10-03:** CI logs CAN be read here without `gh`: `TOKEN=$(printf 'protocol=https ✅ The `graphify` part closed 2026-11-28: graphify and the wiki were removed from the workflow (decisions/log.md); the `gitleaks` gap stays open.
host=github.com

' | git credential fill | sed -n 's/^password=//p')`, then `curl -H "Authorization: Bearer $TOKEN" https://api.github.com/repos/ChillandBuild/anril-AI/actions/jobs/<JOB_ID>/logs` (run lists work unauthenticated; job logs need the token). Also **lefthook DOES run** on commit — it's installed at `node_modules/.bin/lefthook` and `.git/hooks/pre-commit` calls it (all three 2026-10-03 commits ran `tenant-audit` + `backend-syntax`); `second_brain_close.py`'s "lefthook not on PATH, hooks no-op" is a false positive because it only checks PATH.
- **Orphaned Database Tables**: Bot Flow Builder tables (`automations`, `automation_flow_runs`, `bot_flows`) still exist in the Supabase schema, although the backend and frontend engine code has been deleted.
- **Stale Wiki References**: ✅ Cleared 2026-06-24. The graph carried 183 ghost nodes for deleted bot-flow modules because `graphify update` refuses to shrink the graph without `--force`. Ran `graphify update . --force` (4285 nodes, ghosts pruned) + `make wiki` (182 articles). `make wiki-refresh` now uses `--force` permanently, so deletions self-prune going forward.
- **Worktrees need manual per-worktree setup** — `backend/venv`, `frontend/node_modules`, and `backend/.env` are all gitignored and NOT shared across `git worktree` checkouts (each worktree is a separate directory). Also, the native `EnterWorktree` tool's default "fresh" mode branches from `origin/<default-branch>`, which will silently miss any local-`main` commits not yet pushed to origin — if local main is ahead of origin (check `git log --oneline -1 origin/main` vs `main` first), create the worktree manually via `git worktree add <path> -b <branch>` (branches from local HEAD) and register it with `EnterWorktree --path <path>` instead of `--name`.
- **`frontend/.env.local` is also gitignored and not shared into worktrees** (found 2026-08-06, alongside the `backend/.env` gap above) — needs at minimum `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY` (the **anon/public** key from Supabase Settings → API — never the `service_role` key from `backend/.env`; `NEXT_PUBLIC_*` vars get inlined into the client-side JS bundle, so a service_role key there is a real credential leak, not just sloppy config) and `NEXT_PUBLIC_API_URL=http://localhost:8000` to point at a local backend instead of the production Render URL it falls back to. Without it, `middleware.ts` throws `Your project's URL and Key are required` on every dashboard route (500, not a clean redirect) before any page component runs.

## Active Backlog

### State machine hunt — open bugs (found 2026-12-07, none fixed as of 2026-12-09)
A read-only hunt over the whole app for status fields that can go wrong (double clicks, races, rows stuck forever). Nothing below is built. Line numbers are from 7 Dec; some files changed since (bulk-calls features, security fixes), so re-find by symbol. Paths are under `backend/app/` unless they say frontend.
Live counts (7 Dec, Prem's OK): 3 leads still left out of broadcasts after an opt-out undo (M7); 1 lead needs_human_attention with no pending handover (H9); 115 of 5,039 outbound messages stuck at one tick for over a day (H8, may be real non-delivery). Every other count was 0: the bugs are latent, the code allows them but no data shows them yet.
- **H1 Order refunds**: The refund code reads how much is still held, then inserts the refund without any guard. Where: services/order_refunds.py:165, :242, :245. Fix: Do the held-amount check and the insert in one RPC under FOR UPDATE, with an idempotency key. Close the order only when no refund is still pending.
- **H2 Deal payment link / record payment**: Sending a payment link checks the stage first, then waits for Razorpay. Where: services/deals.py:615, :781, :762-776. Fix: Guard the write with `.in_("stage", open)`. Move "payment makes it won" into one RPC.
- **H3 Subscription request approve/reject**: Approve never checks that the request is still submitted, so approving twice adds the items twice and counts the MRR twice. Where: services/subscription_requests.py:153-266, :271-276. Fix: Compare-and-set `.eq("status","submitted")` and stop if 0 rows change. Reject also resets pending_approval.
- **H4 Broadcast send (scheduled_broadcasts)**: The poller only picks up pending broadcasts. Where: main.py:94; routes/upload.py:1736, :1755, :1148-1154; frontend outbound-leads/page.tsx:974. Fix: Add claimed_at plus a stale-running sweep that finishes the broadcast from its recipient rows. Write recipient rows per send. On screen, give up after a maximum wait and point to History.
- **H5 Broadcast composer double send**: The Send button is only switched off after `await buildListLeads()` finishes, so a fast second click starts a second broadcast. Where: frontend app/dashboard/outbound-leads/page.tsx:1889 vs :1902. Fix: Set a ref guard before the first await and send an idempotency key (copy sms/SendForm.tsx:303-344).
- **H6 Bulk calls: Stop**: Stop cancels only the queued rows. Where: routes/voice_campaigns.py:895-910; services/voice_campaign_dispatcher.py:540-545, :391-395, :404-405. Fix: The hand-back cancels the row if the campaign is no longer running or scheduled.
- **H7 Bulk calls: one client blocks all**: A 401/403 from Piopiy ends the whole pass for every client and sets the account-wide "paused" flag. Where: services/voice_campaign_dispatcher.py:67-69, :402-408. Fix: Skip only that campaign for the pass, the same way the `paused` set already skips a campaign.
- **H8 WhatsApp delivery ticks**: The receipt update is blind, matched only by meta_message_id. Where: routes/webhook.py:752-756, :732-746. Fix: Only move forward: `.in_("delivery_status", lower_ranks)`, reusing the ranking in meta_lead_forms.py:713-722. Clear the error columns on success. Park receipts that match no message.
- **H9 Chat handover / needs-you**: Two pending handovers can exist for one lead, because there is no unique index and inbound messages are handled in parallel. Where: services/ai_reply.py:1315-1343; routes/chat_handovers.py:300-341. Fix: Add a partial unique index on (lead_id) where status is pending. Work out needs_human_attention from that, instead of keeping a second flag. _(agent-reported, re-read first)_
- **H10 Telecalling cockpit**: The screen treats initiated (which means ringing) as connected, and it never reads in_progress (which means answered). Where: frontend app/dashboard/telecalling/lib/useCallingCockpit.ts:319-320; backend routes/calls.py:1037-1040. Fix: Show "Calling…" until in_progress arrives. Block dialing while a call is active. Add a seq guard on the lead fetch.
- **H11 Chat thread**: There is no `key` on ChatThread. Where: frontend app/dashboard/conversations/page.tsx:455; components/chat-thread.tsx:503-509, :590-600. Fix: Add `key={selected.id}` and check the lead id before setMessages.
- **M1 Escalation alerts**: Queuing a stage-change alert cancels every pending alert for the lead, including the "needs a human" alert. Where: services/whatsapp_notify.py:388-391, :449-451. Fix: Add `.eq("alert_type","segment_change")` to the cancel. Make the claim compare-and-set. Add a sweep.
- **M2 TeleCMI call_logs**: A call whose CDR never arrives stays initiated or in_progress forever. Where: routes/calls.py:613; services/assignment.py:886-897. Fix: Sweep old calls to failed, or add an age filter. Refuse a "connected" wrap-up while the call is still initiated. _(agent-reported, re-read first)_
- **M3 Call evaluation**: A completed call with no recording keeps ai_status NULL and shows "processing" forever. Where: routes/calls.py:619-628; services/call_ai_pipeline.py:294. Fix: Set failed with "no recording". Guard writes with ai_attempts. _(agent-reported, re-read first)_
- **M4 Callbacks**: Two pending callbacks per lead are possible, because the unique index leaves callbacks out. Where: migration 024; voice_campaign_results.py:355-374; follow_ups.py:460, :519. Fix: Add a partial unique index. Guard with `.eq("status","pending")`. _(agent-reported, re-read first)_
- **M5 Knowledge documents**: No sweep: a document stays processing forever if a deploy kills the background task. Where: routes/knowledge.py:231; services/knowledge_service.py:71-83, :176-181. Fix: Move to the procrastinate queue, add a stale-processing sweep, and swap chunks in one transaction.
- **M6 Meta form leads**: A lead stays in sending forever if the worker dies. Where: services/meta_lead_forms.py:771, :941-945. Fix: Add a sending_at lease and a sweep. _(agent-reported, re-read first)_
- **M7 Opt-out undo**: Reactivating clears only opted_out. Where: routes/upload.py:2099-2104. Fix: One undo function that clears all four. _(agent-reported, re-read first)_
- **M8 Phone numbers**: A PATCH can set restricted without rested_since, which never recovers. Where: routes/numbers.py; services/number_sync.py:186. Fix: Remove restricted and archived from what PATCH may set. Respect a user's archive. _(agent-reported, re-read first)_
- **M9 Shop COD**: The sweep claims the order and then calls mark_lost. Where: services/shop_cod.py:203-209. Fix: Claim and lose in one write, or release the claim on failure. _(agent-reported, re-read first)_
- **M10 Private Send billing**: meter() reads and then writes, so concurrent reports lose counts. Where: services/entitlements.py:196-214. Fix: Use the existing atomic add_usage RPC. _(agent-reported, re-read first)_
- **M11 Onboarding**: A double submit can create two tenants for one user. Where: routes/onboarding.py:56-72. Fix: Unique on user_id, or upsert. _(agent-reported, re-read first)_
- **M12 Meta WhatsApp signup**: If Meta's message never comes back, the state stays connecting forever and every later Connect click does nothing. Where: frontend settings/connect-channels/useMetaSignup.ts; metaSignupMode.ts:128-160. Fix: Time out after 2 minutes and show an error. _(agent-reported, re-read first)_
- **M13 Re-engagement builder**: Save has no busy flag, so a double click creates two follow-up steps and leads get the message twice. Where: frontend app/dashboard/leads/ReengagementBuilder.tsx:221-277, :585. Fix: Add a saving ref and disable the button. _(agent-reported, re-read first)_
- **M14 Refund dialog**: Escape, the backdrop or X can close the dialog mid-refund, and it can then be reopened and the refund submitted again. Where: frontend app/dashboard/deals/orders/RefundDialog.tsx:36-40, :83, :90. Fix: Ignore closing while busy. (H1 is the backend half.) _(agent-reported, re-read first)_
- **LOW (one line each, not re-read):** bulk calls (reschedule race at voice_campaigns :277, ai_paused never times out, "Unclear Piopiy" closes a maybe-live call, paused banner stays on, key press on a closed row lost); template approved_at drifts and is never cleared; restoring a deleted lead forces ai_enabled; a rejection can unassign a lead blind; auto_message_sends finish is blind and the sweep keys on send_at; blind writes in purchase orders, intake (:1432), OTP not_requested; entitlement rollover race; Meta catalogue sending loop; frontend: numbers-page errors look like empty lists, first-setup wizard resets on a failed load, unknown knowledge docStatus counts as live, unknown campaignBadge status shows "Not started", reach preview loading never clears.

### Bulk Calls call-back — loose ends (built 2026-12-08/09, migration 387, commit 501e4c38)
- Press-the-AI key (`ai`) on an incoming call is treated as `callback`: joining the AI agent to an incoming call is not built.
- Unproven: whether Piopiy echoes `param` data on inbound call reports. If not, the inbound row keeps no cost (a log line says so); the call-back list doesn't depend on it.
- Open with TeleCMI support: incoming calls on 917948568665 drop after one ring even though our Answer URL reply is accepted (200). The support email draft is root telecmi-support-inbound-drop-2026-12-09.md (untracked); commit d79dd157 tests the reply without the param tag step.

### Bulk Calls AI — A7 deferred by Prem (2026-12-02)
Slices A1–A6 are on main (9345cbf2..03a9e11a). Prem: "no need of creating any worker for now", so A7 (deploy `voice-agent/` as a Render worker + the real-call test) waits until Prem asks; a worker is a new monthly bill. Until then the AI is inert in production: `VOICE_AI_SECRET` unset means `/api/v1/voice-ai` answers 404, and `ai_enabled` is off for every client.
- Plan agreed in principle: Render Starter $7/mo background worker in Singapore (same region as the backend), `PIOPIY_MAX_SESSIONS=3`; move to $25 (1 CPU, 2 GB) only if real memory in the test passes ~60%. Measured: program 118 MB loaded, ~11 MB per call voice detector; per-call audio connection unmeasured. No second region (single-region backend: adds latency, not resilience). The second AI agent: same region, created for the test day only, then suspended.
- Missing before calls work: `VOICE_AI_SECRET` + `PIOPIY_AI_AGENT_ID` on the backend; a `provider_model_rates` row for `models/gemini-3.8-live` (Google: $3/1M in, $12/1M out audio, read 2026-12-02); credit on AstroTamil's Gemini key.
- Piopiy facts (payloads, ₹0.39 per started minute per leg, what is unproven, the empty account-wide webhook list): decisions/log.md entries 2026-11-30 "Bulk Calls, Mode A" and 2026-12-01 "Bulk Calls, live connect".

### "Anril AI" vs "AI agent" naming — may flip later, Prem's call (2026-12-05)
Today customer-facing copy says "Anril AI" for the AI that talks to customers (chat replies, handover reasons, and Bulk Calls since 2026-12-05), and "AI agent(s)" only for the Agents product (`/dashboard/agents`, the "Change AI agent" permission, the "AI agent replies" counter on Subscription). Prem may later want "AI agent" instead of "Anril AI"; it depends, no decision yet. If flipped: Bulk Calls copy lives in `frontend/components/BulkCalls*.tsx`, `frontend/lib/voiceCampaigns*.ts` and the error messages in `backend/app/routes/voice_campaigns.py` (tests: `voiceCampaignsCopy.test.ts`, `voiceCampaignsAi.test.ts`, `test_voice_campaign_results.py`, `test_voice_campaign_ai_routes.py`); grep "Anril AI" for the chat side. Decide first how to tell it apart from the Agents product. Left on purpose: the operator console, marketing-site "WhatsApp AI agent" SEO wording, code comments.

### Yellow fixes parked by Prem (2026-12-06; after the yellow and red builds)
Checked against live code 2026-12-05 (before/after page: claude.ai/artifact/2i4ZzoXNw7KheU4asxRZYx).
- **P2-11 Photo and voice-note rule set in two places** — first thing after yellow + red. Teach & offers `MediaRuleCard.tsx` ("Hand to a person" preset) vs Replies & handover "Customer sends a photo" trigger (`lib/replySettingsApi.ts`, `InboxConfigPanel.tsx`). Proposal on the page: one switch in Teach & offers, read-only line + link in Replies & handover.
- **P2-12 Attendance home** — only Team › Attendance exists (callers only); decide that the WhatsApp attendance tab joins it, not a second page.
- **P2-67 Customers has no Add / Import button** — Download is an unlabelled owner-only icon; Import only on the empty first-day screen; no Add. Proposal: three labelled buttons, Download stays owner-only.
Kept as today by Prem: P2-6 two upload screens, P2-7 two said-stop lists, P1-3 two menu names for Replies & handover, P2-16 Chats 218 vs Customers 368, P2-56 "Coming later" lines, P2-60 AI switch label.

### v9.2 — held for later by Prem (2026-11-24; build list items 1–31 go first)
Screen numbers come from the pending page, deleted from the repo on 2026-11-25 (e3673906). To read it again: `git show 39755f99:docs/research/v92-pending-list.html`.
1. Questions & scoring editable: questions table, add, suggest, result %, sample chat, rules per level
2. Knowledge: one table "Comes from", missing items, whole website + weekly re-read
3. Teach: "Suggest common ones"; Undo + AI ON in header on 168/170/171
4. Meta Ads: real cost per lead + cost per hot lead tiles
5. Auto-messages "When something happens": all events, read/replied, 10–8 banner, results
6. Follow-ups: replied counts, In it now, Booked after, Paused switch, empty state
7. One-time sends: replied / booked / came, "Message needs a fix"
8. Edit message: Before the booking, Don't send if, send a test; Mark number wrong
9. Consent asked per list; "Not sure" = only past chatters
10. Campaign: send again to non-readers, funnel, in store / online
11. Top up (how is it paid?), latest list, Blocked tries tile
12. Evaluation: rank, 8-week trend, script %, objections, tone, stars, best calls
13. Team: leave request + approve, leads back, roles, languages, shift
14. Incoming call pop-up
15. Uploads: undo, download taken out, sample, result column
16. Telecaller phone app screens, per-person SIM
17. Alerts: missed call, named people, channel per alert, + New alert, odd OTP, ad money
18. Monthly report on WhatsApp + PDF (bell + push built: `services/reports_monthly.py`, `12ffee03`; WhatsApp send and PDF left)
19. Items: asked-but-missed, fittings came; Campaigns: Meta charges
20. Ads verdict per ad; Team per-person chats / reply time / mis
21. Forgot password: separate email and phone boxes
22. "Stay logged in on this laptop" + staff email note
23. Google sign-in: the button is built behind `NEXT_PUBLIC_GOOGLE_SIGNIN` (`app/(auth)/login/page.tsx`); left: the Google Cloud client + Supabase provider setup, then turn the flag on
Also later: paid GSTIN lookup (name + address from the GST record); the free part (state, PAN, check digit) shipped.
Left from the build list (2026-11-24; #12 settled: Follow-ups stays under Engage; #29 done: an uploaded list can take a group too):
- #13 "In Anril + phone app" column on Numbers: needs Meta's coexistence field verified before the number sync asks for it.
- #20 / #30 WhatsApp copies of the 8 PM "not marked" nudge and the 9 AM campaign summary: both go as bell + push today; WhatsApp needs approved templates.
- #28 Google Ads live connect + sync (spend, clicks): needs a Google Ads API developer token + OAuth app. Spend still comes from the report upload.
- #31 Calling settings (record, keep period, IVR, missed call -> WhatsApp, voicemail, top up): mostly set in TeleCMI; needs a decision on what Anril controls.
- #15 above (Uploads: undo, download taken out, sample) is already built (`2ad92edd`, `7c5e3832`); drop it from this list.

### v9.2 leftovers — decided by Keerthi on 2026-11-28
Code check of the 23 Nov pending list (124 items): 28 built, 37 partly, 25 held above, 3 parked by the pack, 31 not built and not tracked.
The 36 partly built ones went on a decision page (https://claude.ai/artifact/9b99KRxFFkw28tN39qJ9YU, P-numbers from `git show 39755f99:docs/research/v92-pending-list.html`).
29 are being built now. The rest:
- **Later:** P6 first setup step 2 (add items, price list or photo inside the step + added-items list); P10 Home greeting on laptop, "Money in vs yesterday", "Ads ₹ per chat"; P17 Chats filter "Instagram post".
- **Dropped — do not re-propose:** P31 Templates "Sending from" number picker; P67 Reach confirm best-time hint + "Change" links; P94 calling screen mute / hold / transfer / auto-dial next / voice note.
- **Not decided:** P11 "Remind all" on Home's Still to collect (each reminder is a paid WhatsApp message).
- **Not yet shown to anyone:** the 31 items that are not built at all and not tracked (setup steps 4 and "All connected", first-day Home, search chips, "AI is handling N" note, customer page + New bill / Likes, Inbound empty state, Couldn't answer Skip / asker / "AI said", Meta Ads "Why did this happen?", Instant forms Booked + call-back card, Reach steps 3 / 4 / Sent list, 8 Commerce items incl. the Catalogue › Labels 400, Call IQ Scripts / Scheduled calls / Assignment log, Settings home summaries, Automations results, WhatsApp-down page, "Bigger buttons on phone", offline laptop mode).

### v9.2 leftovers wave 1 (P88 dial checks, P34 Excel update, P19 Archived & blocked) — follow-ups (2026-11-28)
- A telecaller with hidden numbers sees a customer's NAME in Manual Dial › Dialled today after actually dialling the number (`/calls/recent` returns `leads(name)`); typing digits alone reveals nothing. Decide whether callers with hidden numbers should see names there.
- `find_lead_for_dial` (services/dial_check.py) doesn't skip soft-deleted leads (`deleted_at`), so a deleted lead can still block or be linked.
- Excel Update mode: Type stays editable though Meta keeps the old type (row note explains); the Send label can be off by one after a failed Skip recheck.

### v9.2 Batches N, O, P — shipped 2026-11-23 (migrations 326, 329, 330 live)
- Migration 330 (Courses tables): its objects went live on 2026-11-23, but apply_migration was declined each time,
  so the ledger row was inserted by hand (version 20261123081813) after checking every table, index, trigger and RLS.
- Our "Order not sent" migration was renumbered 332 → 341 (Prem's 332_setup_help kept 332); ledger name updated too.
- Courses: AI cannot call next_open_batch yet; turning AI Replies off also pauses fee reminders (master switch).
  (Done since: waitlist told when a seat frees `1693cde8`; pay links in fee reminders `7c5e3832`.)
- Properties: units_left set after an order was paid never counts that order.
  (Done since: "liked, thinking → loan help after 2 days" (visit-loan-followup job); units back on cancel `8a63949c`.)
- Bills: app-level types for brand/advance_changes live as casts, not in lib/api.ts.
  (Done since: UPI QR on bills, `bill_files.upi_qr_png`, `6ea1c0c6`.)
- Alerts: WhatsApp owner alerts don't obey the off switch (only "AI needs a person", which is always on); the
  60 s alert-policy cache is per process (the queue worker can send a just-disabled alert for up to a minute).
- Purchases routes still show cost to purchases.view without deals.view (confirm the policy).
- Single-lead page: a telecaller can still open another telecaller's customer by URL (unchanged).
- Call reviews `?call=` deep link opens only for team.manage (telecallers see another page).
- Not visually checked: any of the new pages (Properties, Courses, Password help, Alerts locks, bill brand,
  Payments switch, Finish setup card). (The tab-bar height fix was undone with the tab bars on 2026-11-23.)

- **Inbound leads v2 — later parts (Prem, 2026-11-18).** All built except one: AI details per lead (`services/lead_details.py`, 2026-11-23), the What they want / Why lost tabs and Wants column (2026-11-24), Start a follow-up for the picked people (saved as a group), and customer tags. **Left:** a WhatsApp version of the 8 PM unmarked-bookings check (today a bell + push; needs an approved day-closing template).

- **Meta Ads reporting-column parity — built locally, awaiting deploy and sync (2026-11-10).** All Ads now has Result rate, Results value, Results ROAS, Schedule and Last significant edit; Messaging Ads now has cost per messaging contact/new contact, reply rate, block rate and Meta-to-Anril contact match rate. Both Customize Columns pickers provide hover descriptions for every option. Migration `254_meta_ads_schedule_and_edit_metadata.sql` was applied to live Supabase and verified: `ad_campaigns.meta_updated_at` and `ad_sets.start_time`, `end_time`, `meta_updated_at` now exist. Before rollout: deploy the backend and frontend, then run a Meta Ads sync to populate schedule/edit metadata. Frontend typecheck and production build pass. Focused backend tests cannot collect in this Windows environment because installed Python is missing the declared `phonenumbers` dependency; restore dependencies before the next backend test run.

- **Instant forms (Meta lead ads) wait on Meta approval (built 2026-11-09, see decisions/log.md).** Code and migration 248 are done. **Update 2026-11-10 (live probe, kelir):** kelir's reconnected tokens now carry `leads_retrieval` + `pages_manage_ads` (granted on all Pages; the system user has the Page's MANAGE_LEADS task), forms list fine and Meta reports `leads_count` 109 on form `1141856308490125`, yet `{form}/leads` returns an empty list with NO error on both the Page and system-user token. The one gap: `pages_read_engagement` is on none of kelir's tokens (Page fields answer #100 asking for it), and Meta's lead-retrieval docs list it as required. Next: tick it in config `2226622718102220`, add it to the App Review submission, have kelir reconnect, re-probe. If still empty, the blocker is Advanced Access itself. Lead downloads (built 2026-11-10) read live from Meta and show the "isn't sharing them with Anril yet" message until then. Human steps, in order, in `docs/meta-leads-app-review.md`: subscribe the app's Page webhook to `leadgen`; add both permissions to Login-for-Business config `2226622718102220`; test on an app-admin Page with the Lead Ads Testing Tool; record the screencast; submit for Advanced Access. Needs the Facebook account that **owns** app `2225044871604460` (see the embedded-signup item below), and the app's privacy-policy / terms / data-deletion URLs must load. They may still point at the dead `bloommatrix.in/aira` (next item). After approval, each tenant reconnects Facebook and clicks Turn on. **On hold by the user:** telecaller auto-assign / Assign button for form leads.
- **Re-engagement double-send trap, Anril AI Tech tenant (2026-11-08).** Overlapping every-minute reengagement-rules jobs sent 419 messages to 143 leads (12:15–12:25 UTC) via `cold_leads_reengagement`; lock fix `d0073083` live 14:10 UTC. Prem deleted the step at 14:07 UTC, which cascade-deleted its 433 `reengagement_logs` rows, the only "already sent" marker. **Before any new re-engagement step for this tenant targets those leads:** insert `reengagement_logs` rows for the new step_id, rebuilt from `messages` where `reply_source='reengagement'` and content like `%cold_leads_reengagement%`. Ask Prem first.

- **Companion memory v2 follow-ups (2026-11-11, migration 256 live, code committed but not pushed).** (1) After the deploy, defer `companion-search-backfill` by hand and repeat until its log shows left=0; until then search only covers messages swept after the deploy. (2) Astro Tamil's Gemini key returned 402 Payment Required on 2026-11-11 (that also stops its live replies). Once it has credit, rerun `cd backend && EVAL_CACHE=<dir> .venv/bin/python -m evals.companion_memory.run` to measure the fixed code (the recorded probes ran before the review fixes). (3) Client apps must send `timezone` with chat messages. (4) Astro 16 books + Q&A PDF knowledge fix: assessed in Part 5 of the untracked `MEMORY_V2_PLAN.md`, build in the next batch.

- **Anril Agents dashboard — planned, not built (2026-11-09).** Plan was `tasks/companion-dashboard/` (commit `24c9f39a`; deleted 2026-11-10, in git history): Tasks 1, 1b, 2–11 (product rail, Agents shell, `companions.manage`, Characters, Keys/Install, Playground, Knowledge, Settings, Memories, Overview, Search, model compare, Requests). One-go build prompt in the untracked `anril-agents-build-prompt.md` at the repo root. Migrations 251 (`companions.manage` backfill) and 252 (`companion_request_log`) need Prem's yes; 251 must be applied before the backend deploy that switches companion routes to the new key. Open question: Agents icon for every plan or only tenants with a companion add-on (default: everyone with the key).

- **Old Bloom Matrix URLs are dead after the domain move (found 2026-10-08, not fixed).** `bloommatrix.in/aira` 308s to `/anril`, which now returns 404 (the app lives at `www.anrilaitech.com` root). Check and re-point anything that still holds an old URL: Meta app settings (privacy policy, data-deletion, terms URLs), Embedded Signup redirect/allowed domains, TeleCMI/Razorpay webhook or callback URLs if any used the frontend host, installed PWAs, and the Bloom Matrix `vercel.json` rewrite (a redirect from `/aira*` and `/anril*` to the new host would save old bookmarks). Also update the three `backend/evals/ui/check_*_ui.js|check_dashboard_ia.js` scripts, which still hardcode `https://www.bloommatrix.in/aira` (verified by grep 2026-10-08). Also bump `CACHE_VERSION` in `frontend/public/sw.js` (still `anril-pwa-v2`) so installed workers drop old paths.

- **Deals / Products / marketplace — open items (2026-09-25)**:
  - **JustDial push format is unverified** — no current client uses JustDial; the webhook accepts JSON, form and GET and replies `RECEIVED`, proven only against sample payloads (`tests/test_marketplace_webhook.py`). Verify with the first real JustDial client and adjust `marketplace_leads.parse_enquiry` if their fields differ. IndiaMART follows its documented CRM Push API (`RESPONSE` envelope).
  - **Customer state isn't collected**, so the auditor export assumes intra-state GST (CGST = SGST, IGST column 0). Add a buyer-state field on deals if a client sells inter-state.
  - ~~SIM calling has no "sold" status~~ — **Superseded 2026-09-28 by wrap-up v2**: the "Converted" outcome (SIM and cloud alike) creates the won deal; "Log the sale" is gone.
  - **AI `send_quote` failures leave a `quoted` deal behind** when the Razorpay link can't be created (e.g. tenant has no Razorpay keys). Harmless (staff can send the link or mark it lost) but noisy.


- **No migration creates `broadcast_recipients.meta_message_id` or `leads.whatsapp_undeliverable` (found 2026-09-17)** — both exist in prod (added by hand) and are load-bearing: every accepted broadcast send writes `meta_message_id`, the status webhook keys `fail_detail` on it, and the `template_performance` functions join on it. A database rebuilt from `backend/supabase/migrations/` alone would be missing both, and sends would fail. Fix: an idempotent `ADD COLUMN IF NOT EXISTS` migration for each — a no-op on prod, correct everywhere else.

- **TeleCMI calling WORKS via a logged-in softphone; productising it is deferred (updated 2026-09-17)** — the 2026-09-16 "blocked upstream" framing was wrong: `webrtc:true` click2call always worked, it just had no softphone to ring. Proven in production 2026-09-17 (details in subsystem-notes.md). **User decision 2026-09-17: keep the standalone softphone page for now, do not build it into the Aira dashboard yet.** The page lives OUTSIDE the repo at `~/Documents/telecmi-softphone/` (`start.sh`, `index.html`, TeleCMI's `piopiy.min.js`, README) — no secrets in the files; the app secret is typed once and kept in browser localStorage, and the softphone password is fetched from `/v3/user/get`. When productising: (a) make `initiate_call` send `webrtc:true, followme:false` per tenant (currently hardcoded `followme=True`, which TeleCMI refuses with 420); (b) embed the piopiyjs softphone in the telecalling cockpit, logged in as the caller's `telecmi_agent_id`; (c) serve it over HTTPS so it also works in phone browsers. The Follow-Me support ticket to TeleCMI is now optional — only needed if telecallers must answer on their native dialer rather than a browser.
- **One TeleCMI path still unverified: a call the lead actually answers (updated 2026-09-17)** — verified live on 2026-09-17: both CDR legs arrive and leg B wins (leg A ignored, missed leg B → `no_answer`, nothing metered), and the recording download returns real WAV audio detected correctly. Still unverified because nobody picked up the lead's phone: an answered call → `completed`, real duration, recording stored + transcribed, exactly one `call_minute`. User chose not to run it on 2026-09-17; do it on the first real answered call.
- **Decide what to do about the shared TeleCMI app (2026-09-16)** — Aira receives CDRs for calls it did not place and discards them (`missing/invalid call_log_id, ignoring`). Two real ones exist (2026-09-15, users `5130`/`5122`, 222s and 1164s, both recorded), to numbers absent from `leads` and from users absent from `callers`. Options: leave it (harmless, minor log noise — recommended until calling works), ingest them (gives full visibility into TeleCMI activity but invents caller/lead records for third parties, a privacy call), or ask TeleCMI for an app dedicated to Aira. Low volume — 2 calls in the 30-day log window — so this is smaller than it first looked.
- **`callers.telecmi_agent_password` is stored in plaintext and used by nothing (2026-09-16)** — written in four places (`callers.py`, `rbac.py`, `app_settings.py`, read into a discarded local in `calls.py::initiate_call`) and consumed by no API call. CHUB Admin click2call needs only app secret + `user_id`. It's only required for the softphone/`login-token` path, which this codebase does not implement. Delete-only change; do it next time `callers` is touched, or keep it if the WebRTC softphone is ever built.
- **Rotate `telecmi_secret` (2026-09-16)** — both the old and current app secrets for `33337312`, plus the secret for `33337317`, were pasted into a chat transcript during the audit (at the user's instruction, to place test dials directly). Regenerating in the CHUB dashboard expires the old value immediately, so `app_settings.telecmi_secret` for tenant `eba3ed94-277c-430f-a992-19bbe855e2f4` must be updated in the same window or calls start failing with 407. The settings cache TTL is 60s and there is no env-var fallback.

- **Connectivity Hub redesign is unverified against a real tenant (2026-09-06, commit `b01954f6`, local `main`, not pushed)**: verified only via a throwaway `app/zzpreview` route rendering `EmbeddedSection` with prop fixtures (tsc, `next lint`, `npm run build`, 1560 backend + 18 frontend tests all pass). Never loaded with real settings rows or a real webhook-health payload. Two things to watch on the first real load: (a) **existing tenants show raw IDs** in the account strip until they reconnect, because the five display-name keys are only written on connect — decide whether that warrants a backfill; (b) Meta channels now have **two** Manage entry points — the hub row and the manual `ChannelCard` — both opening the same `ChannelConfigModal`. Intentional (the manual grid was left untouched by request); worth a click-through that both still save.
- **Per-channel Embedded Signup has never run against a real Meta window (2026-09-06)**: three new paths shipped unverified — WhatsApp-only (`1063294086656120` in plain, non-coexistence mode), Page/Instagram (`2226622718102220`), ads-only (`28328955280071486`). The sandbox has no internet, so every backend test mocks Meta. Highest-risk assumptions, in order: (a) that `1063294086656120` really does run ordinary onboarding when the coexistence `extras` are omitted — it has only ever completed a coexistence signup; (b) that the ads-only config's token carries `ads_read` **with `target_ids`** in `granular_scopes`, which is the only way `discover_business_login_assets` can find the account; (c) that a **General** login variation genuinely posts no `WA_EMBEDDED_SIGNUP` message — if it does, `useMetaChannelSignup` ignores it and nothing breaks, but the assumption is untested. Watch the Render log line `Meta signup token type=... granted_assets=...` on each run; it prints exactly what Meta handed over.
- **Commit `dd039293` (per-channel Embedded Signup) is on local `main`, not pushed (2026-09-06)** — user's explicit go-ahead required before push.
- **SUPERSEDED 2026-11-10: do NOT remove `pages_manage_ads` / `pages_read_engagement`.** Instant forms (2026-11-09) reads forms with `pages_manage_ads`, and lead retrieval needs `pages_read_engagement` (see the Instant forms item above). The note below is kept as history only.
  ~~`pages_manage_ads` / `pages_read_engagement` sit in the new Meta configs but were deliberately dropped from the App Review submission on 2026-09-04/05** (see decisions/log.md — audited as unused: nothing creates or edits ads, and `pages_read_engagement` was only ever `ads_management`'s dependency). `kira - only Ads` carries `pages_manage_ads`, and `Mira - Insta - Facebook` carries both. Neither is called by any code — confirmed again 2026-09-06 — so nothing functionally depends on them, but a Page permission sitting in an ads-only configuration invites a reviewer question. Remove both from the configs; `ads_read` is the one the ads flow actually needs.~~
- **Confirm `META_APP_ID` / `META_APP_SECRET` are set on the Render backend before trusting any ads signup (2026-09-06)**: `_debug_token_granular_scopes` returns `{}` and only logs a warning when they are missing, so the operator sees "No ad account was granted" with no cause surfaced. Same silent-failure shape for the Page flow.
- **`send_catalog_message()` (`meta_cloud.py:749`) is dead code with zero callers (found 2026-09-06)**: either wire a WhatsApp product-catalog flow to it or delete it. Its presence caused a real error — the 2026-09-04/05 App Review entry cited it as evidence that `catalog_management` is "genuinely used", which drove config and submission decisions. Catalogue has since been removed from the `Nira - Full` config. Decide deliberately before re-requesting `catalog_management`.
- **Windows workspace: the Bash tool's `/c/...` paths do not work inside the Windows `python` interpreter (found 2026-09-06)** — `grep`/`ls`/`find` accept `/c/Users/...`, but `python -c "open('/c/Users/...')"` raises `FileNotFoundError`; use `C:/Users/...` in any Python passed to `python`. Also `cd <dir> && ...` silently short-circuits the whole chain when the Bash tool's cwd has already persisted into that dir from a previous call — prefer absolute paths over `cd`. Adjacent to the existing `make`/`gh`/`graphify`/`lefthook`/`gitleaks` PATH gaps in Known Technical Debt.

- **Nested-packages confirmation summary doesn't show the price/total before payment (found 2026-08-25)**: `_summary_block()` (`intake.py`) only renders collected field values — the customer's first sight of the actual amount they're about to pay is Razorpay's own checkout page, not the "is this correct?" confirmation step. Now that a leaf's price can be a package-only base or package+addons depending on what was picked, showing the total here (same Python-rendered-fact pattern as the addon offer fix) would close the gap.
- **`change_session_package` doesn't clear `selected_addons` on a staff-triggered package override (found 2026-08-25)**: resets `total_amount_paise` to the new package's base price correctly, but the old package's `selected_addons` array is left untouched — a stale addon list could sit next to a total that no longer includes them. Staff-only dashboard tool (`PATCH /api/v1/intake/sessions/{id}/package`), not part of the customer WhatsApp conversation, so lower stakes than the payment-amount bug fixed the same session.
- **Real Razorpay checkout was never confirmed working on `Astro Tamil` (`eba3ed94-...`) as of 2026-08-25** — Razorpay wasn't configured on that tenant during testing, so `create_payment_link` throwing and falling back to the `payment_delay` message is expected, not evidence the payment-amount fix works end to end. Needs one real successful payment on a tenant with Razorpay configured to close out.
- **Stale `.agents/` references, re-surfaced again by `/second-brain-close` on 2026-09-06 (21 hits, unchanged set); previously 2026-08-25 — same known issue as the 2026-08-23 entry below, not fixed.** Still the same `expert_handoff.py`→`intake.py` rename ghosts plus `broadcast_retry.py`/`intake_brain.py`/`intake/sessions.csv` — the `subsystem-notes.md` hits are false positives (they're intentionally documenting the rename/removal as history, e.g. "services/broadcast_retry.py... is gone end-to-end"), and the `decisions/log.md` hits are correct-as-is per that entry's own reasoning (append-only historical log). No new action; the fix (if ever done) is teaching the checker to skip `decisions/log.md` and to recognize a path mentioned in explicitly historical/rename prose.

- **Settings accordion + shared controls rewrite: never opened in a browser (2026-08-24)**: `typecheck`, `lint` and `build` are green, but no part of it has been seen rendering — the Playwright e2e suite requires a logged-in session and this repo has no auth bypass by design. Highest-risk surfaces, in order: (a) the `grid-template-rows: 0fr -> 1fr` open/close animation and whether any panel's content clips inside the `overflow-hidden` wrapper; (b) the operator console's client config, sidebar and scheduler, which pick up the new `SwitchPill` via `OperatorToggle` and were never re-checked visually; (c) the `PhoneRecipients` blur-commit — type a number and click straight onto Save, which is the exact flow that was broken before. Already committed and pushed by the user mid-session (`2f49d2f9`, `bd92f611`, `9b3ca0c3`), so this ships on the next Render deploy unverified — check it in the browser after that deploy rather than before.

- **Silence nudge: committed + pushed, migration applied, NOT yet verified live (2026-08-23)**: migration 183 was applied to prod during the session. The code was written to be left uncommitted for review, but the user committed and pushed it in parallel as `fcc4f01a "follow up message"` (all 13 files, merged to origin/main via `27dab47f`) — so it will ship on the next Render deploy. Nothing sends until a tenant sets `silence_nudge_enabled=true`, and none has. Still to verify after deploy: (a) confirm the `silence-nudge(1m)` job appears in Render's startup log — the scheduler registration was only verified by source assertion locally, never by an actual server boot; (b) confirm the settings panel renders at `/dashboard/settings?tab=automations` — lint and typecheck pass but it was never opened in a browser; (c) **run one live end-to-end arm→fire cycle** — every backend test uses a mocked Supabase, and this machine cannot reach Supabase (DNS blocked), so no PostgREST filter syntax in `silence_nudge.py` has ever executed against a real database. All 26 columns it references were verified to exist in prod, which rules out the commonest failure but not a malformed filter chain.
- **Silence nudge: decide whether `offer_pending` should really suppress the nudge (2026-08-23)**: the gate currently treats all 6 non-terminal `intake_sessions` statuses as "stay silent", on the literal reading of the user's "it should go silent when a lead is in intake". But `offer_pending` means the AI has offered a paid consultation and the lead hasn't engaged — arguably the single best moment to nudge. Same argument, weaker, for `awaiting_package_choice`. Two-line change to `_ACTIVE_INTAKE_STATUSES` if the user wants those two excluded.
- **Should `_send_reengagement` gate on `ai_enabled` / `converted_at` / `blocked_at`? (found 2026-08-23)**: it currently does not — only `phone`, `whatsapp_undeliverable`, `opted_out`, plus the master switch. That means re-engagement can message a lead whose AI has been manually switched off, or who has already converted. `follow_ups.py`'s `run_due_follow_ups` *does* check all three on its own job path, so the inconsistency is within one codebase. Not changed during the silence-nudge work because the whole point of that extraction was to be behaviour-preserving; flagged rather than fixed. Decide deliberately, then either widen `automation_guards.lead_blocks_automated_outbound` (both callers get it) or leave the asymmetry documented.
- **Stale `.agents/` file references — 21 flagged by session-close, mostly the expert_handoff→intake rename (found 2026-08-23)**: `services/expert_handoff.py` and `routes/expert_handoff.py` are now `services/intake.py` and `routes/intake.py`; also gone are `services/broadcast_retry.py`, `services/intake_brain.py`, `ExpertHandoffConfigPanel.tsx`, the android keystore/apk paths, and `intake/sessions.csv`. **The 7 in `context/subsystem-notes.md` are worth fixing** — that file describes current behaviour, so a dead path actively misleads an agent that greps for it. **The 14 in `decisions/log.md` are arguably correct as-is** — it is an append-only historical log, and an entry describing a decision made when `expert_handoff.py` existed is not wrong just because the file was later renamed. Consider teaching the checker to skip `decisions/log.md`, or accept the noise there permanently.

- **Deploy and verify the 2026-08-23 returning-ad-leads split + IST fixes (commit `a5c5a1ce`)**: migration 182 (`analytics_daily_returning_ad_leads`) was applied directly to Supabase during the session; the backend/frontend code was not yet deployed as of session close. Deploy both, then confirm the dashboard home card actually renders `Fresh N · Returned N` against live data (not just Fresh, which is what it silently falls back to if `returning_ad_leads_daily` is ever missing from the `/overview` response).
- **Backfill `messages.via_ad_referral` for historical Instagram/Facebook/Google-tagged inbound messages (found 2026-08-23)**: the flag is now stamped going forward on all four channels, but past messages on these three channels were never flagged (only Meta CTWA/WhatsApp always was). "Returned" undercounts to 0 for IG/FB/Google until new tagged traffic arrives. Not built — would need a one-off backfill reading `referral`-style signal off historical rows if that's even still recoverable, or may simply be unrecoverable for messages where the raw webhook payload wasn't retained.

- **Pilot coexistence client's contacts/history never backfilled (found 2026-08-11)**: "Astrotamil Wa" was connected via the new WhatsApp Coexistence flow (Approach A) before Approach B's `request_coexistence_sync` trigger existed, so Meta was never actually asked to sync their phone contacts or pre-connection chat history. Live connection works fine (messages both ways flow correctly); this is only about the one-time backfill. Fix: a one-off call to `request_coexistence_sync(phone_number_id, access_token)` (`backend/app/services/meta_cloud.py`) using that tenant's already-saved `meta_phone_number_id`/`meta_access_token`. User was asked whether to do this and hadn't confirmed as of this session's close — check before running it, since it also matters whether the client still wants pre-connection history visible in Aira at all.
- **No Razorpay refund path exists anywhere (found 2026-08-12)**: checked `payment_razorpay.py` and the Razorpay MCP tool set — zero create-refund capability. If an astrologer never follows up and a lead wants their money back, there's no button; it's a manual Razorpay-dashboard operation today. Bump up if this goes to real client volume.
  **Migrated from the standalone `PAID_INTAKE_DIAGNOSIS.md` report (2026-09-09, archived 2026-09-23 — see decisions/log.md), still open**:
  - No `payment_link.expire_by` is sent when creating a Razorpay link (`payment_razorpay.py:56-72`), so links never expire on Razorpay's side.
  - Only `payment_link.paid` is handled on the webhook (`routes/intake.py:247-249`) — `payment_link.expired`, `payment.failed`, and refund events produce zero state change on the session (this is the refund-path gap above, plus the missing expiry/failure handling that would feed it).
  - `callback_url` is sent as `""` on link creation, so a payer gets no redirect back after paying.
  - Needs design before touching the webhook handler: what should happen on expiry/failure — resend, notify staff, auto-cancel the session?
- **No SLA / re-notify if staff ignores a paid-consultation alert (found 2026-08-12)**: `notify_pool` fires once when a lead pays. If everyone's offline or the notification gets missed, nothing re-notifies or escalates — the AI reassurance (see above) buys time but doesn't guarantee a human actually follows up. Worth a "still unresolved after N hours" re-ping before this scales past a pilot.
- **Intake `fields` "Choice" type is still unimplemented (found 2026-08-12, renamed 2026-08-13)**: the panel's field-type dropdown (`IntakeConfigPanel.tsx`, was `ExpertHandoffConfigPanel.tsx`) offers Text/Date/Choice, but Choice has no options-input UI — there's no way to define the actual option values — and even if there were, `extract_fields()`'s LLM extraction prompt (`intake.py`, was `expert_handoff.py`) only injects `key`/`label`/`type`, never `options`, so the model never sees the choice list either way. Picking Choice today does nothing but put the word "(choice)" in the extraction hint with zero choices behind it. **The original motivating example for this item — "which package: Basic/Premium/VIP" — was built 2026-08-13, but as a separate top-level `packages` structure (its own name/price/description, selected before fields are collected), not as a Choice-type field.** The `fields` Choice type itself is still unbuilt and still has no real use case in the current live config (all fields are Text/Date). Build when a tenant needs a genuinely fixed-option *field* (not a priced tier) — add the options-list editor to the panel and thread `options` through to the extraction prompt together.
- **Legacy `/api/v1/expert-handoff` route alias still mounted (added 2026-08-13, blocks nothing yet)**: `main.py` mounts both `/api/v1/intake` and `/api/v1/expert-handoff` on the same routers because Razorpay's dashboard has `/api/v1/expert-handoff/razorpay-webhook` registered as the live payment webhook URL for the tenant(s) using Paid Intake, and switching it isn't something a deploy can do atomically. Remove the two legacy `include_router` calls in `main.py` only after updating that URL in Razorpay's dashboard by hand and confirming a test payment still lands. No urgency — both prefixes work identically today. **Raised stakes since 2026-08-18**: the AstroTamil bridge's reply callback is `/api/v1/expert-handoff/astro-reply` and Django is deployed against that exact path, so removing the alias now breaks inbound astrologer replies while every outbound push keeps working — the dashboard still fills up and nobody notices. Update Django's `AIRA_BRIDGE_URL` first, or keep the alias permanently.
- **~~Astro Tamil astrologer external dashboard delivery~~ — BUILT 2026-08-18, not yet live**: the adapter this item was blocked on now exists (PRs #23/#24/#25, migrations 179+180 — see `.agents/decisions/log.md` 2026-08-18 and the AstroTamil bridge section in `subsystem-notes.md`). The external unknown resolved itself: astrobackmatrimony's own developer wrote the Django half and its wire contract. Paid sessions push to their platform, the astrologer's reply comes back over a signed callback and is delivered to WhatsApp, and follow-up questions ride the same session. **Still not live**: `astro_bridge_url`/`astro_bridge_api_key`/`astro_bridge_secret` are unset for every tenant, so the bridge silently no-ops; nothing has ever run against a real Django instance; and Meta WABA restriction 131031 still blocks the actual WhatsApp send. Do not close this item until a real consultation has round-tripped.
- **Surface stale hot leads (waiting too long for a reply) somewhere real, after removing the Overview "Needs attention" panel (found 2026-08-01)**: the panel was deleted at the client's request — it just listed every result from `GET /analytics/hot-leads-stale` reading "no reply since last message" with no per-lead differentiation, not actionable. The underlying need (know which hot leads are about to go cold from neglect) is still real; a quick check of `/dashboard/conversations` found no "waiting for reply" sort/badge there either, so there's currently no surface for this at all. If rebuilt, put it where the reply action actually happens (Conversations) rather than back in Analytics. See decisions/log.md 2026-08-01.
- **Live-verify the new `tanglish_escalate_tamil` reply mode against a real lead conversation (found 2026-08-01)**: `_resolve_tamil_lock()` and the `leads.tamil_locked` persistence (migration 163, commit `24b30d58`) are covered only by unit tests with a mocked `db` — no real tenant conversation has confirmed the lock actually sticks turn-to-turn, or that a Tanglish message with heavy Tamil vocabulary but Latin script doesn't false-trigger it. See decisions/log.md 2026-08-01.
- **Three dead/parallel delete paths for callers/team members, confirmed unused (found 2026-07-31, re-confirmed 2026-08-08, still not removed — out of scope both times)**: `DELETE /api/v1/team/{user_id}` (`team.py`'s `remove_member`, `api.team.remove` in `api.ts` — no frontend caller), `DELETE /api/v1/callers/{caller_id}` (`callers.py:535`'s `delete_caller` — also no frontend caller, only deactivates), and the operator console's own `DELETE /operator/clients/{tenant_id}/team/{caller_id}`. Roles page's `deleteUser` → `DELETE /api/v1/rbac/users/{user_id}` (`rbac.py`) is the one active, real user-removal path — as of 2026-08-08 it hard-deletes the `callers` row and writes an audit log entry (see decisions/log.md). Verify with a repo-wide search before deleting any of the three dead ones; unifying them into the one real path is a legitimate future cleanup, just never scoped into either session that found them.

- **Re-verify `broadcast_lead_scores` / `lead_tag_interest` post-reply update path (found 2026-07-26, stale docs corrected but underlying mechanism not re-traced)**: subsystem-notes.md's Scoring section previously claimed `compute_score(broadcast_context=...)` writes both the per-broadcast row and rolls up to `lead_tag_interest` — verified false this session (no such parameter exists on `compute_score()` today, no writer found in `ai_reply.py`/`scoring_engine.py`). The table is still seeded at send time (`broadcast_executor.py`/`upload.py`) at the tenant's configured Cold floor, so it's not fully dead, but whatever (if anything) keeps a per-broadcast score in sync with a lead's actual replies was not found. Needs a fresh trace before anyone relies on "per-broadcast scoring" being live — it may be silently frozen at its initial Cold score/segment after send.
- **Deploy and verify the 2026-07-13 dashboard RBAC enforcement slice**: deploy the local frontend/backend changes. Test a view-only role across re-engagement, tags, templates, subscription, team, and conversations; confirm disabled controls stay visible where intended and corresponding mutation requests receive 403. Confirm a role with only `outbound_leads.manage` can still access the Outbound Leads views and send broadcasts. Re-run `frontend npm run build` from a clean Node process state before deployment; the closeout build attempts emitted existing Sentry setup warnings but did not return a final exit result due to overlapping local Next workers.

- **Deploy and verify profile Settings visibility plus dashboard overview retry (created 2026-07-13)**: deploy the local frontend changes in `ProfileMenu.tsx` and `lib/api.ts`. Verify a role with `settings.view` sees Settings in the avatar menu but not the sidebar, and simulate/recheck a transient overview failure to confirm the dashboard retries before rendering its error card.
- **Explicit language-switch request not reliably honored, "tamil-la sollunga" (found 2026-07-13)**: live-tested today, 0/3 — the model did not switch to Tamil script despite an explicit request to, directly contradicting the 2026-07-06 finding of 3/3 on the same nominal scenario (model behavior isn't stable across sessions for this case). `_reply_script_mismatch()` (the working fix for silent switches, see decisions/log.md 2026-07-13) deliberately exempts explicit-request messages via `_is_explicit_language_switch_request()`, so this case currently gets **zero protection** from either fix. Proposed approach: extract the requested language from the regex match and apply the same mismatch-check-and-regen pattern using that as the target, instead of exempting outright. **Must tighten the request-detection regex first** — a naive version would false-positive on sentences that merely mention a language (e.g. "I live in Tamil Nadu" contains "in Tamil") and, unlike today's exemption-only behavior, would then actively force a wrong language switch rather than just skipping a safety net. Not yet built; needs false-positive testing before shipping.
- **Deploy and verify dashboard analytics RBAC fix (created 2026-07-12)**: local code now aligns `/dashboard` with `/api/v1/analytics/overview` by allowing `dashboard.view` or `analytics.view`, and stops retrying 403s as cold-start failures. Deploy the latest backend/frontend changes, then verify a read-only user with `dashboard.view` can load `/dashboard` without `GET /api/v1/analytics/overview 403` loops or the generic "backend may be waking up" screen.
- **Reconcile live Supabase migration ledger drift (created 2026-07-12)**: live project `Aira AI` has the functional schema effects for `135_subscription_request_date_range`, `138_tenant_rbac`, and `139_repair_tenant_rbac_schema_cache`, but `list_migrations` does not show those migration names. Before future clean-replay or branch-merge work, decide whether to create a ledger-only reconciliation, pull/diff from live, or leave documented drift. Do not blindly reapply data/DDL migrations just to make names appear.
- **RBAC read/write enforcement sweep after Roles UI refinement (created 2026-07-12)**: Roles now store distinct read vs write/manage keys and the sidebar shows tabs for read-only roles, but many dashboard pages and backend routes still need a deliberate audit to hide/disable edit controls and reject mutation APIs when the role has only the `*.view` permission. Priority examples: outbound leads, templates, numbers, knowledge, catalog, settings, telecalling upload/scheduled/notes, and any page where a manager should see the same tab as admin but not edit.
- **Deploy and verify backend CORS-on-500 guard (created 2026-07-10)**: `backend/app/main.py` now has middleware that converts unhandled backend exceptions into JSON 500 responses inside the CORS middleware stack, with `test_health_endpoints.py` coverage proving Bloom Matrix receives CORS headers on unexpected errors. Code is committed as `b3e1fcd` (`cors fix`); verify it is live on Render before relying on it. Production template sync is currently unblocked by the Supabase `meta_waba_id` migration, but this guard should still be live to stop future real 500s from looking like CORS failures.
- **Partial embedding coverage can hide catalog items from the AI (found + accepted 2026-07-13, not fixed by design)**: `match_catalog_items` filters `embedding is not null`; the fallback to "list every ready item" only fires when retrieval returns **zero** candidates, not when it returns a partial subset. So a tenant with, say, 10 pre-existing (unembedded) items who then creates or edits just one item (auto-embedded on write) is in the worst state: retrieval returns only that 1 embedded item as "the match," and the AI silently loses visibility into the other 10 — worse than pre-feature behavior. User explicitly chose to accept this risk rather than fix it now (options discussed: mandatory per-tenant `POST /catalog/reindex` at rollout, or a smarter fallback trigger based on embedded-vs-total ready-item ratio). If this bites a real tenant, the fix is either of those two, not a mystery to re-derive.
- **Mixed grouped+ungrouped contention set drops the differentiating attribute (found 2026-07-13, untested edge case)**: `classify_gate` classifies a contention set of `{None, "vg-1"}` as `broad_browse` (lists names only), not `same_group`. If a stray ungrouped item happens to share a name with two real grouped variants (e.g. two "2BHK Apartment" rows under `vg-1` for Coimbatore/Chennai, plus one unrelated ungrouped item also named "2BHK Apartment"), the customer sees the name once with no location prompt — the city-naming directive is lost. Not broken (model still asks something), just a UX degradation with zero test coverage either way.
- **`reindex_catalog_items` docstring says "doesn't have one yet" but re-embeds every ready item unconditionally (found 2026-07-13, cosmetic)**: no `embedding is null` filter in the query. Harmless (idempotent, and arguably useful for the partial-coverage item above), but wastes Jina API calls/cost on every call and the docstring should say "re-embeds all ready items," not imply incremental backfill.
- **Migration numbering cleanup before any fresh DB replay**: there are currently two migration files with prefix `130` (`130_drop_legacy_booking_artifacts.sql` and `130_flat_price_unlimited_catalog.sql`). If the migration runner sorts lexically this may still work locally, but the numbering is ambiguous. Rename/re-number the flat-price migration to the next unused sequence before relying on a clean environment replay. **Related, found 2026-07-06**: a second collision at 131 (`131_pending_whatsapp_alerts.sql` teammate vs. `131_add_ai_voice_reply_setting.sql` local) was found and resolved by renumbering to 132 — see decisions/log.md. While investigating, confirmed via live `list_migrations` that `129_subscription_toggle_sync.sql` and BOTH `130_*.sql` files are still not applied to the live Supabase project (last applied tracked migration is `128_itemized_subscriptions`) — unclear if intentional or an oversight; `129_subscription_toggle_sync.sql` contains `DELETE`s against `feature_catalog`/`tenant_subscription_items`, so don't apply blind — confirm intent with the user first.
- **`maybe_single()` None-guard sweep — still not exhaustive**: 5 confirmed instances fixed across 2026-07-02 and 2026-07-04 (see subsystem-notes.md), all in the itemized-subscriptions code because that's where they kept getting hit by real traffic. `operator.py` has 20+ other `maybe_single()` call sites (mostly `tenants` single-column lookups guarded only by `if not X.data:`) that have **not** been individually verified safe — they're guaranteed non-None only if the referenced row is guaranteed to exist by the time the query runs, which hasn't been checked case-by-case. Recommended: either a full grep-and-verify sweep, or (better, since sweeps keep missing instances) introduce a shared `fetch_one()` helper every call site routes through so the None-check can't be forgotten.
- **QA audit — 20 fixes parked on branches** (`qa/critical` 3, `qa/high` 9, `qa/medium` 4, `qa/low` 2). The full 58-finding audit (2026-06-22) was reverted from main after a fix broke lead creation (the `opt_in_source` CHECK didn't allow the added `"whatsapp"` value); 12 safe fixes + the env-var leak fix were re-applied. Safety tag `pre-revert-backup` preserves the old HEAD. **Merge one branch at a time, test after each** ([[feedback_qa_revert]]).
- **Number spam / blocking — open product problem** (boss-raised 2026-04-21, unsolved). WhatsApp API numbers get Meta-blocked after ~10–20 reports; manual caller numbers get Truecaller/carrier spam-flagged. Naive "swap dead number" isn't seamless. Treat number-health monitoring + multi-number pooling + branded caller-ID (Truecaller for Business, Exotel/Knowlarity) as a first-class subsystem, not an afterthought — it gates the core lead-gen value prop.
- **Shared UI primitives** — no Button/Input/Badge/Tabs components yet; ~50+ buttons / ~20 inputs / ~8 tab groups are inline. Next planned design step. **Example of the cost (2026-07-08)**: the operator client-detail sidebar's fixed width (`220px`, then bumped to `240px`) is hardcoded independently in both `operator/(console)/client/[id]/sidebar.tsx` (the `<aside>`'s `w-[…]`) and `page.tsx` (the content area's `ml-[…]`) with no shared constant — any future resize must touch both files or the content silently overlaps/gaps against the sidebar.
- **Callback-notifications deferred polish** (non-blocking, from 2026-07-01 final review): lazy-load `api.callers.list()` only when `claimable_audience==='specific'` in `NotificationConfigPanel`; remove dead `cfg.events[key] ?? true` fallback; `push_allowed` reads `notification_config` on every `notify_user` (add a short TTL cache if it gets hot); add a tenant-wide "X of Y team members have push enabled" indicator (per-user `push/status` exists, needs a tenant rollup endpoint); push-tag collapse for simultaneous same-type pushes is a known v1 limitation.
- **`feature/scoring-booking-refactor` branch** — unmerged; contains booking state-machine removal + `[COLLECT_DONE]` pattern (migration 072 already applied). Dynamic pricing is already on main; the state-machine removal is NOT. **Conflict note (2026-07-05)**: `main`'s `[COLLECT_DONE]` handling was deliberately removed this same day (see below) — merging this branch later would reintroduce it. Reconcile before merging.
- **Operator console dark mode (DEFERRED by user 2026-07-02)** — approach fully decided + specced in `docs/plans/operator-console-qa-and-features.md` Task 10: migrate tailwind hex tokens → channel-triplet CSS vars (light values byte-identical), `.dark` override scoped to the operator console root only, toggle in operator-sidebar. Ready to execute on request.
- **Operator console deferred polish (from 2026-07-02 final review, updated 2026-07-02 PM after Fleet/impersonation removal)**: (1) **`/alerts` still needs a server-side cache** — the bell polls every 60s from every operator page and re-runs `_build_fleet_rows`'s 2-queries-per-tenant loop (Fleet the PAGE is gone, but this shared helper still powers `/alerts` and still has the N+1 pattern); (2) ~~fleet CSV export formula-injection guard~~ — moot, Fleet page deleted; (3) palette "New Client" navigates to `/operator` but doesn't open the create wizard; (4) bulk action bar + summary pill share `fixed bottom-6 z-40` and can overlap; (5) `action-confirm.tsx` lacks Esc-close/focus-trap (matches confirm-dialog convention); (6) ~~impersonation `/end` audit~~ — moot, impersonation feature deleted entirely; (7) debounced audit search double-fetches when page>1; (8) alert severity "info" is typed but never emitted.
- **Hero section redesign — approved direction, not yet built (2026-07-02)**: brainstormed a "Live Console" hero for the landing page (`app/page.tsx`) to read as a technical product rather than a templated SaaS page — badge pill → mono live-status line (reusing `--success` token), static "dashboard mockup" screenshot → new `app/components/landing/HeroConsole.tsx` (dark terminal card reusing `--accent-gradient`, staggered mono event-log lines via the existing `.reveal`/`.reveal-delay-N` system, no new colors). User approved direction A before a production incident interrupted the session. Ready to implement on request — see the design writeup earlier in that session for exact copy/markup.
- **Replace the temporary shared Jina bridge key with per-client keys (created 2026-07-17)**: Jina embeddings went strictly per-tenant (see decisions/log.md), but the 2 existing tenants (`Astro Tamil`, `Bloom Matrix`) were both bootstrapped onto the same key so nothing broke on deploy. Go into the operator console and paste a distinct Jina key per tenant when convenient — otherwise per-client Jina cost still isn't actually separated, which was the whole point.
- **`app_settings.py`'s `_SECRET_KEYS` set is missing `gemini_api_key`/`openai_api_key`/`jina_api_key` (found 2026-07-17, not fixed)**: a different, separately-in-progress settings-update endpoint in `app_settings.py` (unrelated Facebook Embedded Signup work, mid-edit at the time) has its own `_SECRET_KEYS` allowlist for masking, and it's missing three of the five AI provider keys — if that endpoint is actually used to save those keys, they'd be stored/logged as non-secret. Not touched since the file had unrelated in-flight changes; worth a quick fix once that branch settles.
- **Voice Reply console UX follow-up (created 2026-07-17)**: now that Gemini TTS requires the tenant's own key (see decisions/log.md), the console's Voice Reply enable toggle should be disabled with an explanatory tooltip when no tenant Gemini key exists, instead of silently working today and silently failing once the key requirement landed. Similarly, the Groq key box's helper text should mention it also powers scoring/summaries/tuning/digests/coaching/compaction/briefs, not just reply models — those workloads have no separate model-choice UI, so the Groq box is their only visible on/off switch. Backend-only version of this change already shipped 2026-07-17; this is just the frontend polish.
- **Confirm apex domain `bloommatrix.in` (no www) reaches Aira (2026-07-02)** — the Vercel rewrite + basePath work was verified on `www.bloommatrix.in`. Meta's Tech Provider checklist lists the bare `bloommatrix.in/...` URLs (no www). Confirm the apex domain either redirects to `www` or has the same `/aira` rewrite applied directly — otherwise `bloommatrix.in/aira/privacy-policy` etc. 404 even though the www version works.
- **Confirm Vercel Deployment Protection off at the per-project level for Aira (2026-07-02)** — team-default "Vercel Authentication" was confirmed off (screenshot showed "Unprotected (0)"), which is sufficient for the Bloom Matrix → Aira rewrite proxy to work. Not separately confirmed inside the Aira project's own Settings → Deployment Protection page in case of a per-project override — low risk, quick to check.
- **SIM call tracking — dialing-path double-count (2026-07-02)** — the PWA cockpit's SIM-dial tap creates its own `sim_started` call_logs row; the new Android "Aira Sync" APK also creates its own row from the native call log. If a telecaller uses both (taps "Call" in the cockpit AND has the APK running), the same physical call can produce two rows. Not reconciled in Phase 1 — needs either (a) telling telecallers to dial from the native phone only and hiding the cockpit's SIM-dial button, or (b) matching-by-phone+timestamp reconciliation in `sim-cdr` ingestion so the APK's row updates the cockpit's existing row instead of inserting a new one. See [subsystem-notes.md](../context/subsystem-notes.md) → SIM call tracking.
- **SIM APK test-data cleanup (2026-07-02)** — lead `prem` (`b5a0a551-8c5c-4571-a68d-92035a9e5c9c`, `+919345679286`) was temporarily `assigned_to` the `Admin` caller (`13252cf0-06f8-4d3e-bbd5-277362a4cdde`) purely to end-to-end test the Aira Sync APK's lead-number filter. Unassign (or otherwise resolve) once testing is done — it isn't a real assignment.
- **SIM call tracking Phase 2 (recording upload) — built, reviewed, fixed, then reverted (2026-07-05)**, blocked on a real device constraint, not abandoned by choice alone. Full build exists in git history (`a4e9019`/`080c630`, reverted by `067d09b`) if picked back up. Blocker: whether a phone auto-records depends on which app is the default dialer — Google's Phone app only allows a manual per-number recording whitelist, while OEM native dialers (MIUI's stock Dialer, etc.) auto-record unrestricted. See decisions/log.md (2026-07-05 entry) and subsystem-notes.md → SIM call tracking for the full why. To revive this: needs a per-telecaller onboarding step verifying (a) their phone's default dialer, (b) that dialer's own auto-record setting is on, before assuming any recordings will exist to harvest — not something the app alone can guarantee across a telecaller fleet with mixed phone models.
- **Telegram save fix pushed but NOT confirmed live (2026-07-02)** — see decisions/log.md "Telegram settings save fixed" entry. Commit is on `origin/main`, but `aira-ai-5tfr` has `autoDeploy: no` (see the domain-migration incident entry), so a manual redeploy trigger (`mcp__render__update_environment_variables` no-op touch) + a live `list_deploys` check for status `"live"` on the right commit is still needed before telling the user it's fixed in production.
- **Stale notification deep-link URL (found 2026-07-03, not fixed — out of scope at the time)** — `frontend/hooks/useNotifications.ts:79` links to `/aira/dashboard/conversations?lead_id=...` (with the `/aira` basePath baked into the string), but the real route is `frontend/app/dashboard/conversations` and other call sites (e.g. `NotificationBell.tsx:246`, and the new WhatsApp admin alerts) correctly link to `/dashboard/conversations?lead_id=...` with basePath left for Next.js to apply automatically. Given the 2026-07-02 basePath migration gotcha above (raw `href`s don't get basePath auto-applied, but a *hardcoded* `/aira` prefix would double up if the surrounding `<a>`/router already applies it) — verify which failure mode this actually is before just deleting the `/aira` prefix.
- **Groq → Sarvam → Gemini migration — status (started 2026-07-05, revised 2026-07-18, revised 2026-07-29)**: AI WhatsApp reply generation stays operator-selectable per tenant (`sarvam-30b`/`105b`, Gemini, OpenAI, or Groq options in the operator console) — **superseded 2026-07-18: `sarvam-30b` confirmed deprecated by the operator, no longer the fallback default, see decisions/log.md.** `[COLLECT_DONE]` was separately and fully removed the same day (2026-07-05), unrelated. **Superseded 2026-07-18**: STT (transcription) and knowledge-base doc digitization (image/PDF OCR) moved from Sarvam to **Gemini `gemini-3.1-flash-lite`**; `analyze_call` (scoring + summary) moved from Groq to the same Gemini model — this reverses the 2026-07-05 decision to leave `analyze_call` on Groq. See decisions/log.md 2026-07-18 for the full rationale (Llama 3.3 70B's officially supported languages don't include Tamil) and live-verification detail. **Known limitation now moot**: the old "Sarvam Vision's `language` hardcoded to `en-IN`" note no longer applies — `sarvam_document_intelligence.py` (where that lived) is deleted. **Superseded 2026-07-29**: `scoring_engine.py`'s lead arc-scoring and `conversation_compactor.py` both moved from Groq to the same `gemini-3.1-flash-lite` — these two were the gap left by the 2026-07-18 pass (it only covered STT/OCR/`analyze_call`). Live-verified motivation: identical Tanglish text scoring 6/7/8 across leads on Groq. **Update 2026-09-28**: `call_digest.py`/`call_coach.py` (the last Groq `llama-3.3-70b-versatile` call sites) were deleted 2026-09-24 (`f779b16c`); Groq now only appears as a tenant-selectable reply model.
- **`conversation_compactor.py` has zero test coverage (found 2026-07-29)**: no `test_conversation_compactor.py` exists. Not a regression from the Gemini swap — this gap predates it, just surfaced while touching the file. Add unit tests (mock `gemini_chat_completion`, cover initial vs rolling mode, empty-messages fallback) before next changing this file blind.
- **Two test files can't be collected by a bare `pytest` invocation (found 2026-07-18, not fixed)**: `test_ai_reply_llm_wiring.py` and `test_sarvam_chat_completion.py` are missing the `sys.path.insert(0, str(Path(__file__).resolve().parents[1]))` line most other test files in `backend/tests/` have, so `cd backend && pytest` fails to even collect them (`ModuleNotFoundError: No module named 'app'`) unless `PYTHONPATH=.` is set explicitly. Worked around for this session's verification; if CI doesn't already set `PYTHONPATH`, these two files are silently not running there either. Add the same `sys.path.insert` line both files' peers already use.
- **`sarvam_text_to_speech()` in `sarvam_client.py` is dead code (confirmed unused 2026-07-18)** — fully implemented, nothing calls it (Gemini TTS is the only active voice-reply path, see subsystem-notes.md). Flagged multiple times during the 2026-07-18 Gemini migration work but deliberately left alone since it wasn't in scope. Either wire it in (e.g. as a cheaper TTS alternative worth live-testing against Gemini's) or delete it.
- **Token/usage consumption monitoring for the operator console — designed but not built (2026-07-18)**: a detailed mockup exists (Artifact, not committed to the repo) for a "Token Consumption" card in the client Entitlements view — daily trend chart, per-feature breakdown, per-model table, all backed by real provider `usage` data every LLM client already receives and currently discards. No recording layer exists yet (would need a per-tenant/feature/model counter table + fire-and-forget writes in the wrapper functions). Also identified but not designed: STT minutes, TTS seconds, doc-digitization pages, and embedding tokens all bill in different units than chat tokens and would need their own meters on the same card. No go-ahead was given to build any of this — purely exploratory at this point.

---

## Tooling Follow-ups
- **No DESIGN.md (found 2026-10-07; a stray Linear-copy DESIGN.md was deleted 2026-10-25, gap still open), Auto Messages v2 design review)**: every page re-derives buttons, pills and colours from `tailwind.config.ts` and whatever components it happens to find, so new pages drift (a different "Sent" green, new button shapes). Write one DESIGN.md naming the tokens and the shared components (SwitchPill, CopyButton, primaryBtn/ghostBtn, inputCls, STATUS_STYLE). Not blocking: the Auto Messages v2 plan lists its own components (section 2.4a).
- **Workspace root MUST be `Aira.AI\Aira-Ai` (inner), not the outer `Aira.AI`**: the git repo, `.claude/commands`, `.agents/`, `Makefile`, and all code live in the inner `Aira-Ai`. Opening Claude Code / the IDE at the outer `Aira.AI` makes `/second-brain-close` etc. invisible (Claude scans `<cwd>/.claude/commands`, which doesn't exist at the outer level) and breaks the commands' relative paths. The outer folder has its own separate (near-empty) `.git`/`.agents` — ignore it. Always open at the inner folder.
- **`/aira-status` renamed to `/second-brain-close` (2026-07-15)** — same ritual, now backed by `scripts/second_brain_close.py` (shared with every other project using this pattern) instead of a hand-maintained duplicate per tool. Claude command, Codex skill, and the old `.agents/skills/` copy were consolidated into one. If a saved snippet/muscle-memory still says `/aira-status`, it no longer resolves — use `/second-brain-close`.
- **Local wiki refresh toolchain on Windows**: ✅ Closed 2026-11-28 — graphify and the wiki were removed from the workflow (see decisions/log.md, 2026-11-28), so there is nothing to install. Still true: `/second-brain-close` is a global skill in `~/.claude/skills/` on the Mac, not in the repo — copy that folder to the Windows user's `.claude\skills\` if it is wanted there.
- **`npm run dev` (and any npm script with inline `VAR=value` syntax) fails under this Bash tool on Windows (found 2026-08-01)**: `frontend/package.json`'s `dev` script is `NODE_OPTIONS=--no-experimental-vm-modules next dev` — POSIX inline env-var-prefix syntax. npm always executes package.json scripts through the OS default shell regardless of what invoked `npm run ...`, and on Windows that's `cmd.exe`, which doesn't understand `VAR=value cmd` and fails with `'NODE_OPTIONS' is not recognized...`. This happens even when `npm run dev` itself was invoked from Git Bash (a real POSIX shell) — the outer shell doesn't matter, only npm's internal script-runner does. Workaround: bypass `npm run` for this script and invoke the underlying command directly from Git Bash, which *does* handle the prefix natively: `NODE_OPTIONS=--no-experimental-vm-modules npx next dev`. Also note: locally the app is proxied under `/aira` (see subsystem-notes.md basePath entry) — hitting `http://localhost:3000/dashboard/roles` 404s; use `http://localhost:3000/aira/dashboard/roles`.
- **Backend Python environments on this machine are corrupted beyond individual packages (found 2026-07-31)**: both the global Python 3.13 install (`AppData\Local\Programs\Python\Python313`) and `backend/venv` have site-packages with files silently missing (not version mismatches — the package directories are missing individual submodule files, e.g. `httpx/_client.py`, `groq/_base_client.py`, `pydantic_core/_pydantic_core`, `pip/_vendor/rich/console.py` were each absent on one or the other environment this session). Global `pip` still worked even when the packages it manages were broken; used `python -m pip --python ./venv/Scripts/python.exe install --force-reinstall --no-deps --no-cache-dir <pkg>` to patch the venv package-by-package as each import error surfaced. Pattern (likely cause, unconfirmed): looks like incomplete/corrupted installs rather than a version issue — possibly antivirus quarantine or an interrupted OneDrive sync on this Desktop-located repo path. If `pytest` fails to even collect with a `ModuleNotFoundError` on a submodule (not the top-level package) of a dependency that's clearly installed, suspect this before debugging the test itself — try the other environment (global vs venv) or a targeted `--force-reinstall --no-deps` first.
- **RESOLVED 2026-07-29**: `backend/supabase/migrations/151_conversation_leads_search.sql` appeared to be missing from the repo (existed in live `list_migrations` but no local file) — turned out it existed on `origin/main` in a separate, not-yet-merged session's commit, not actually missing. Arrived via merge later the same day. No longer an issue; see decisions/log.md for the merge/renumbering note (this fix's own migration got bumped to 152 to avoid the number collision).
- **~~`second_brain_close.py`'s stale-claims check can't tell a record of a deletion from a stale claim (found 2026-08-15)~~ — FIXED 2026-09-11, along the exact lines proposed here** — it reports "no longer found in the repo" for any `path/like/this.py` mentioned in `.agents/`, so all 13 hits this session were false positives: `decisions/log.md` correctly recording that `broadcast_retry.py` was deleted and that `expert_handoff.py` → `intake.py` was renamed, `subsystem-notes.md` documenting the same, and `android/keystore/aira-sync-release.jks` which the note itself says is gitignored. A decision log is append-only history — it will always reference files that later disappeared, so this check fires every session and trains readers to skip it. Fix: skip lines whose surrounding text contains removal/rename/gitignore markers (`deleted`, `removed`, `renamed`, `→`, `gitignored`), or exclude `decisions/log.md` from the path check entirely.
- **`calls.py:245-268` inserts `payload.phone` with zero normalization** (the SIM-basic manual-call auto-create-lead path) — every other lead-creation path (`webhook.py`, `upload.py`, `telecalling_upload.py`) normalizes to `+91XXXXXXXXXX` before insert/lookup. Ruled out as the cause of the 2026-07-29 Shared Inbox duplicate-lead report (see decisions/log.md — that bug was a different, RPC-level issue), but this path is still a live latent risk: a telecaller manually dialing a number in a different format than an existing WhatsApp-created lead's stored phone would both miss the lookup and insert a second, differently-formatted row for the same real number. Fix: normalize `payload.phone` the same way `upload.py`'s `_normalize_phone` does before using it for lookup or insert.
- **`second_brain_close.py`'s hook-liveness check only probes PATH, so it false-positives on Windows (found 2026-09-23)**: it reports "lefthook.yml present but `lefthook` binary not on PATH — hooks are silently no-op'ing" even when hooks run fine. Lefthook's generated `.git/hooks/*` shims resolve the binary through several fallbacks before giving up — a hard-coded npx-cache path baked in at `lefthook install` time, then `$repo/node_modules/lefthook-<os>-<arch>/bin/lefthook.exe`, then go/bundle/yarn/pnpm. Verified empirically this session by running `sh .git/hooks/pre-commit`: lefthook v2.1.14 fired and ran both pre-commit jobs. Two things to do: (1) make the check exec the shim (or probe `node_modules`) instead of `command -v lefthook`, so it stops crying wolf every session; (2) note that the npx-cache fallback is fragile — `npm cache clean` would silently break hooks. `npm install` was run at the repo root on 2026-09-23 so the durable `node_modules` fallback now exists on this machine (root `node_modules/` is gitignored; the incidental `package-lock.json` `name` rewrite npm made was reverted).
- **Claude Code video tips left for later (decided by Prem 2026-12-05)**: (39) try Claude Code Projects (beta) on the next big multi-part feature; (21) video/audio checking skipped, Anril isn't video work; (1b) run `/auto-mode setup` only if auto mode starts blocking normal work. Global setup now lives in ~/Documents/OSAI/claude (private repo ChillandBuild/OSAI); Windows setup steps are in its README.

## Session Follow-ups
- **AstroTamil 30 Nov polish follow-ups (2026-11-30, shipped `1956f623`)** — see subsystem-notes "AstroTamil 30 Nov polish list". (1) Chips fall to FLOOR lines late in a long chat once most topics are asked: a wider starter set per character would help. (2) Bubble 3 runs over 110 in ~1 of 5 bubbles (Prem kept all text); bubble 1 is often the verdict line alone. (3) The model bends the person's name in the first reply (Manjari -> மஞ்சுளா): the WHO line could carry a Tamil spelling. (4) Topic words are a hand list; a topic outside it falls back to meaning, which can block different-subject chips at cos >= 0.80.
- **Always-2 chips follow-ups (2026-11-30, shipped `05dab279`, migration 354 live)** — see subsystem-notes "Every reply with a reply_format shows exactly 2 chips". Open: (1) a 503 on `/chat/continue` carries no chips; (2) not checked whether the AstroTamil app sends a tapped chip back as the person's message (the 7-day check relies on it); (3) starter sets exist only for ta / ta-en / en, other languages get the floor lines; (4) LOW: a message that is only birth details makes chip 2 rank against that, not the real question; (5) eval: 7.0 repeats per 100 against the bar of 5, all the known Tamil-script vs Tanglish miss.
- **Auto-Messages follow-ups (2026-10-03, committed `3edc96a3`, NOT pushed at session close)**: (1) **Spam/cost exposure on the public intake link** — anyone who copies it from a client's page can trigger that client's templates to arbitrary numbers (10 per 10 min per IP, 1000/h per tenant). Undecided: a much lower website-source cap, or OTP verification like Ather. (2) **Are `website`/`api`/`store` leads "inbound"?** Not added to `INBOUND_SOURCES` (Inbound Leads page) or `calls._MESSAGE_LEAD_SOURCES` / `queue-priority.ts` (dialer priority) — product call. (3) **Consent/opt-in records** deliberately last (user's call); `opt_in_source` is already stored. (4) **Test data on the UI test tenant**: lead +919000000077, its note, one `auto_message_sends` row and an `auto_messages_ingest_token` setting (MCP is read-only, couldn't delete). (5) Not built: multi-step sequences, IndiaMART/JustDial welcome folded into rules, AI product guessing.
- **Pre-existing, unrelated, seen 2026-10-03:** `CalendarPanel.tsx` logs React "two children with the same key" (weekday letters `T`/`S`) on every dashboard page. `tests/test_returning_eval.py` fails on Windows with `UnicodeDecodeError` (reads a file without `encoding="utf-8"`); passes with `PYTHONUTF8=1`.
- **Call Review follow-ups (2026-10-03, shipped `d9920815`)**: (1) **Telecaller version not built** — telecallers still get the old Call Notes page at `/dashboard/notes` (`NotesGate.tsx`); the user said "admin first", their version is next. (2) **Notes saved before 2026-10-03 have no author** (`lead_notes.caller_id` was never sent by any client); they show "Author not recorded" and never count under a telecaller. Not backfillable reliably. (3) **Never seen with real data** — local login failed (stale `frontend/.env.local` Supabase ref, see subsystem-notes Local dev) and the UI test tenant has no calls; only the HTML mockup was screenshotted. Check it live as an owner with a telecaller picked.
- **Backend test modules are inconsistent about `sys.path`, so the command matters (found 2026-09-23)**: `cd backend && pytest` — the command CLAUDE.md documented until this session — fails at collection with `ModuleNotFoundError: No module named 'app'`, because only some test modules do the `sys.path.insert(0, parents[1])` dance (e.g. `test_numbers_sync_from_meta.py` does, `test_ad_performance.py` doesn't). `cd backend && python -m pytest` works (1829 passed), since `-m` puts the cwd on `sys.path`. Running from the repo root fails differently — pytest picks the root as rootdir and the modules blow up on pydantic Settings validation instead. CLAUDE.md was corrected this session. Proper fix if anyone wants it: a `backend/conftest.py` (or `pythonpath = .` in a pytest config) so any invocation works and the per-file `sys.path` hacks can go.
- **Renaming a WhatsApp sender number in Meta is not buildable end-to-end yet (2026-09-23)**: the dashboard rename was removed and sync made authoritative instead (see decisions/log.md + subsystem-notes.md). If a client asks to change the name customers see, today the honest answer is "do it in WhatsApp Manager, then hit Sync". Building the in-app version needs: the `new_display_name` POST, a `phone_number_name_update` webhook handler (`webhook.py` handles only `phone_number_quality_update` today), a `Pending review` state on the number card, **and a solution for the 2-step PIN** — we generate it randomly and discard it at signup, Meta has no reset API, so the mandatory post-approval re-register can't be automated without collecting the PIN from the client.
- **Two pre-existing frontend CI failures on `main`, surfaced 2026-09-23 and deliberately not fixed**: `npm run typecheck` fails at `frontend/lib/supabase/client.ts:10` (an `experimental` option the installed supabase-js types reject), and `next lint` has two hard errors — unescaped apostrophes in `app/dashboard/catalog/page.tsx:694` and `app/dashboard/settings/connect-channels/MarketplaceLeadsSection.tsx:71`. All three fail CI and all three predate the numbers-page work; left alone to keep that change standalone. Offered to the user, not yet taken up.
- **Two loose ends from the 2026-08-15 template-visibility change** (see decisions/log.md), both deliberately left, neither blocking. (1) **`numbers.py:59` still lists archived numbers to the UI** — WhatsApp disconnect archives the `phone_numbers` row (`status: archived`, `paused_outbound: true`) rather than deleting it, correctly, since call/message history references it, but the list endpoint returns it anyway, so a disconnected tenant still sees their old numbers. Hiding archived rows from the list was designed and then explicitly descoped by the user ("don't touch the numbers just implement this for the templates"). (2) **`frontend/app/dashboard/templates/` has no connection-awareness at all** — with visibility now failing closed, a tenant with no `meta_waba_id` sees the generic empty state, and creating a template surfaces the new 400 as a raw error toast. A "Connect WhatsApp to manage templates" panel would be the honest UI; offered and not yet taken up.
- **Old templates on retired WABAs have unrecoverable approval dates** — the 2026-08-15 sync fix stops `approved_at` drifting to the last sync, but rows approved before it already carry sync-run timestamps, and Meta's API returns no approval timestamp to restore them from. Only affects rows on WABAs those tenants no longer hold (now hidden anyway). Nothing to do; recorded so nobody re-investigates it as a live bug.
- **SIM Basic rollout checklist (Completed)**: The SIM manual analytics/status model, graceful push UX, provider-switch confirmation, provider-aware Live Agent Status, and mobile `tel:` dialer fix have been fully restored, fixed, and pushed to `main` (commit `91abfe2`). Testing issues (unit tests/Windows encoding) are resolved. Migrations `120_calling_provider_and_push.sql` and `121_sim_manual_call_statuses.sql` have been applied to live Supabase (2026-06-29). Mobile backgrounding fixes (keepalive, sync context, lazy call log creation, bottom-sheet modal) pushed to `main`.
- **VAPID keys on Render (Action Required)**: VAPID keys have been generated and added to `backend/.env` locally. To enable push notifications in production, manually add `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, and `VAPID_SUBJECT` to the Render Dashboard environment variables. Also ensure `pywebpush` is in `requirements.txt` and installed on the Render backend.
- **Operator audit — label 2nd developer by email (deferred)**: the global Operator audit log (`/api/v1/operator/audit-logs`) filters `actor_role='system_admin'` (developer/operator activity only; tenant events stay in the per-tenant view). Aira has two owners; when a second `system_admin` id is added, label each developer in the Actor column by **email** (resolve `actor_user_id` via Supabase auth — no schema change; `system_admins` has only user_id + created_at). User chose email over a custom name column.
- **Google Ads attribution — live verification + "big version" (2026-07-05, feature shipped `04375d9`)**: The tag-based Google→WhatsApp attribution is live on `main` but NOT yet verified with a real WhatsApp message to a live tenant. (1) **Live test**: generate a link for `[GADS:test_run]`, send it to an active number, confirm the lead shows `origin=Ad / campaign=test_run` on Inbound Leads (backend logs `Google Ads referral: lead ... (tag=..., gclid=...)`). (2) **Big version — gclid→spend**: `gclid` is already captured+logged but inert; wire a Google Ads API pull to resolve gclid→real campaign/keyword/cost so `ad_campaigns.spend_inr` (and cost-per-lead in `build_ad_performance`) get real Google numbers, matching what Meta can show. (3) FB/IG DM Google-tag parsing not wired (WhatsApp only today) — extend if a client drives Google→IG/FB DM.
- **WhatsApp admin-alert config misconfigured on tenant "Astro Tamil" (found 2026-07-06)**: `notification_config.whatsapp_notifications.recipient_phones` is set to a phone number that is ALSO a live test lead in the same tenant, and `template_id` points at `aira_connect` — a customer-facing "thanks for reaching out" template, not admin-alert copy. Result: admin alerts about other leads' segment changes land in that person's own WhatsApp thread looking like a broken auto-reply loop. Not a code bug — user said they'll reconfigure `recipient_phones` + swap/create a proper internal-facing template themselves; not yet confirmed done as of 2026-07-06.
- **`[COLLECT_DONE]` feature fully removed (2026-07-05)** — including the defensive strip (user verified live, no `ai_prompts` row references `[COLLECT_DONE]` anymore, so the leak risk that justified keeping it doesn't apply). See decisions/log.md for both entries. `leads.collected_data` will stay permanently empty going forward. **Still needs checking**: any tenant's re-engagement template using a custom variable beyond `name`/`phone` (`reengagement_service.py:193`) will now silently render blank instead of the previously-AI-collected value — nobody has checked the live `reengagement_steps`/template config for whether any tenant actually relies on this. **Cross-reference**: the unmerged `feature/scoring-booking-refactor` branch (below) also contains `[COLLECT_DONE]` logic — if that branch ever gets merged, it would reintroduce the pattern this removal just deleted. Flag this conflict before merging that branch.

## Ad-Creative Attribution follow-ups (2026-07-23)
- **Replace lead-level conversion counting with message-level ad attribution events (identified 2026-07-31)**: today `leads.attributed_ad_creative_id` is first-touch-only, so repeat clicks/messages by the same phone are not counted as separate Aira interactions and a later Ad B is missed. Add account-scoped `ad_attribution_events` keyed idempotently by inbound Meta message id, plus per-ad `ad_tracking_codes` as a fallback when `referral.source_id` is absent. Keep one lead record, report both unique leads and attributed ad conversations, use event timestamps for date filters, expose new-vs-returning/code-recovered/unattributed counts, and rename absolute “No Message” to an explicitly unconfirmed/unmatched metric. If both referral and code are absent, retain an unattributed event/manual-assignment path; if the whole webhook fails, only aggregate reconciliation against Meta-reported conversations is possible. Harden webhook ingestion with durable raw-event persistence, retries, and a dead-letter/alert path before claiming exact message counts.
- **`ad_insights_daily` had 0 rows for the live "Astro Tamil" tenant despite everything else verified correct**: migration applied, `meta_ads_access_token`/`meta_ads_account_id` confirmed saved (right lengths, right timestamp), token independently verified live against Meta's Graph API (`ads_read` granted, real `inline_link_clicks`/`spend` returned for the account). Render log search across a live window did not conclusively show whether `ad-insights-sync` had fired with valid credentials yet or hit a silent error. The "Sync Now" button (`POST /inbound-leads/ad-sync-now`) was added specifically to close this loop with an immediate, non-swallowed error message — **use it first** before re-investigating this class of issue, and update this entry with the actual root cause once confirmed.
- **Meta Conversions API** (sending qualified-lead/hot-lead/converted/purchase events back to Meta for ad optimization) — explicitly deferred, not built. Would bolt onto the existing lead-status transitions without changing the attribution design.
- **Lead conversion/revenue tracking does not exist** — needed before the Ad Performance tab's Sales/Revenue/ROAS columns can show real numbers instead of `—`. No `leads.converted_at` or deal-value field currently exists.

## Operator console QA checklist — only partially run (2026-07-29)
- User handed over a 17-point live QA checklist covering the confirm-dialog unification, Team/Management merge, wipe-leads merge, and several dead-code/small fixes (see the commits around `bff098a`/`fd9a2a0`/`b738d5b`/`126cf79`/`cdd6bee`/`952bdf8` in git log for what's being verified). Only the sign-out flow was reached (in progress) before the session got pulled into two side-quests: building custom-date-range support for Analytics "Daily Activity" + scrollable token charts (see decisions/log.md 2026-07-29 entry), then a dashboard alignment bug fix. **Still unverified**: pause-scheduler-job confirm modal, suspend/activate confirm+bulk, reset-password confirm, Data Ops clear-leads (typed-name confirmation + real record counts + the ported `app_settings.broadcast_history` cleanup step), Team tab (owner info/stats/roster/delete-caller), Management tab (down to 2 cards only), TTS/STT labels on Entitlements usage meters, WhatsApp token badge de-duplication on Health tab, Config tab usage-tile removal, Scheduler-vs-Clients system-health-card placement, sticky headers on client-detail tabs, Audit Log/Subscription Requests client-name links.
- Login credentials + a working local stack (backend `venv`, frontend `.env.local` pointed at the live Supabase project) are already set up from this session — see the two new bullets in subsystem-notes.md's "Local dev workspace" section before re-running this.

## Meta channels beyond WhatsApp — blocked on Meta app configuration (2026-08-14)
- **Messenger / Instagram DM / Meta Ads cannot connect via embedded signup until the Login configuration requests their permissions.** The unified config `2026693308738446` currently requests WhatsApp only — verified on three live signup tokens. Add `pages_show_list`, `pages_messaging`, `pages_manage_metadata`, `pages_read_engagement` (Messenger), plus `instagram_basic`, `instagram_manage_messages` (IG DM), plus `ads_read` (ads reporting), in App Dashboard → Facebook Login for Business → Configurations. **Then get Advanced Access via App Review** for `pages_messaging`, `instagram_manage_messages` and `ads_read` — without it they only work for Facebook accounts holding a role on the app, which is fine for testing and useless for customers. **Blocker on the human side**: the AIRA app (`2225044871604460`) is owned by a different Facebook account than the one used for testing — `developers.facebook.com/apps` shows "No apps yet" for the testing account, so it cannot edit the configuration at all. Nothing in the code changes when this lands. No code fix will make these channels connect before it does.
- **App Review status (verified live in the console, 2026-08-23)**: **Approved** — `whatsapp_business_messaging`, `whatsapp_business_management`, `public_profile`. **Rejected twice** (2026-07-14 and 2026-07-28) — `business_management`, under Developer Policy 1.6: *"your app's use case for the requested permission or feature is invalid or is not needed to support its core functionality."* **Meta was right, and it should not be re-requested as-is**: no backend code calls any `business_management`-gated edge (`/businesses`, `client_pages`, `owned_pages`, `system_users` — zero matches repo-wide), and the `business_id` written at `routes/app_settings.py:1091` arrives inside Meta's embedded-signup `postMessage` payload (`useMetaSignup.ts:88`) and is only stored, never fetched. `discover_business_login_assets()` deliberately routes around this permission via `debug_token` granular scopes (see subsystem-notes.md 2026-08-14). Only re-request it after shipping a feature that genuinely calls a gated endpoint.
- **`ads_read` submission in progress (2026-08-23)**: use-case checkbox ("Provide API access to your ad performance data for use in custom dashboards and data analytics") + written description saved in the App Review form. Live test calls made from Graph API Explorer on a user token confirmed to carry `ads_read`, against ad account `act_905982549234446` — `/insights`, `/campaigns`, `/adsets` all returned real Click-to-WhatsApp data (`destination_type: WHATSAPP`, `optimization_goal: CONVERSATIONS`, campaigns `OUTCOME_ENGAGEMENT`). Meta's counter still read `0 of 1 API call(s)` at the time; it documents a lag of up to 24h. **Remaining blocker: the screencast cannot be filmed until `ads_read` is added to Login config `2026693308738446`**, which still requests WhatsApp only. Note `act_905982549234446` is the account with real delivery — `me/adaccounts` returns only `act_643445686801906` ("Vivek T"), which has none.
- **Confirm `META_VERIFY_TOKEN` is set in Render's environment** (Aira-AI → Environment). `_save_shared_meta_app_credentials()` writes it per-tenant at connect time, but silently writes nothing if the env var is empty — in which case Messenger/IG webhook challenges keep 403ing. Value must be byte-identical to what's registered under Webhooks in the Meta app dashboard. Could not be verified from the dev environment (reading `backend/.env` is permission-denied, and the Render MCP tools expose no env-var read).
- **Latent `maybe_single()` null crashes at `routes/calls.py:155` and `routes/calls.py:239`** — same shape as the bug that 500'd Meta signup (`f846bfaf`): `maybe_single().execute()` returns `None`, not a row with `data=None`, so `lead.data` raises `AttributeError` whenever the lead id doesn't match. Fix to the codebase idiom (`if row and row.data`). Not done this session — out of scope, no evidence it has fired live yet.
- **Stale `meta_ads_*` rows on tenant `Astro Tamil`** (`eba3ed94-...`): `meta_ads_currency`, `meta_ads_timezone`, `meta_ads_last_sync_count`, `meta_ads_last_synced_account_id` (`act_4306295769588787`) survive from 2026-07-30 / 08-09, but there is no `meta_ads_access_token`, `meta_ads_account_id` or `meta_ads_status`, so the integration reads as not configured. Inert, but misleading when debugging — note that these date from a **manually-pasted** ads token (which is how the 2026-07-23 `ad_insights_daily` entry above had `ads_read` verified live), not from embedded signup, which has never been able to grant ads access. Decide whether to clear them or re-connect ads properly once the config permissions land.
- **`whatsapp_connection_source` on `Astro Tamil` reads `manual`, not `embedded`** — the 19:04 embedded signup wrote `embedded`, then a manual credentials save at 19:06 (adding the verify token by hand, before `e962cbcc` automated it) overwrote it. Cosmetic only; re-running the embedded flow alone would correct the label.

## Nested packages spec — `button_label` no longer applies (2026-08-24)
- [2026-08-23-nested-packages-and-settings-nav-design.md](../../docs/superpowers/specs/2026-08-23-nested-packages-and-settings-nav-design.md) is still approved and unbuilt. An earlier version of the 2026-08-24 button work added a `button_label` field to `intake_config` package nodes, which would have collided with that spec's recursive node shape. **That work was reverted** — `button_label` does not exist anywhere. The nested-packages plan can be written against the current flat node shape with no coordination needed.
- The settings-nav restructure in that same spec (splitting the Automations tab into `/dashboard/settings/auto-reply`, `/follow-ups`, etc.) now also needs to relocate the new `QuickRepliesPanel`, which currently sits in the Automations tab alongside `IntakeConfigPanel`.

## Dead `animate-in` usages across the frontend (2026-09-05; recounted 17 on 2026-10-08, 18 on 2026-11-12, 14 on 2026-11-23)
- `tailwindcss-animate` was never installed, so every `animate-in` / `fade-in` / `zoom-in-95` / `slide-in-from-*` class in the repo is inert (see the `subsystem-notes.md` entry under Frontend styling conventions for the verification command). 10 files affected: `dashboard/ClientLayout.tsx`, `dashboard/knowledge/page.tsx`, `telecalling/components/CockpitModals.tsx`, `operator/.../alert-bell.tsx`, `operator/.../command-palette.tsx`, `operator/(console)/page.tsx`, `AiraLoader.tsx`, `conversation-list.tsx`, `MoreMenu.tsx`, `NotificationBell.tsx`.
- Nothing is broken — these elements just appear instantly instead of animating in, which is why it went unnoticed. Two ways to close it: add the plugin (`npm i -D tailwindcss-animate` + register it in `tailwind.config.ts`, which makes all 17 start animating at once — worth eyeballing before shipping), or delete the dead classes and hand-roll the few that actually want motion. Not urgent; the cost of leaving it is that the next person also writes `animate-in` expecting it to work.

## Instagram/Messenger for Astro Tamil — wired but unproven, and not review-ready (2026-08-30)
- **State at close**: tenant `Astro Tamil` (`eba3ed94-…`) has `instagram_page_id = 17841442269423222`; `instagram_access_token` and `instagram_app_secret` were written **directly via SQL** (Test Aira's Page token, and Test Aira's app secret `e7da5a94…` / md5 `b1779b33…`) so that the app configured in Meta and the secret the backend verifies against finally match. `meta_app_secret` was deliberately left untouched so WhatsApp keeps working. **No inbound Instagram DM has been observed yet.** The last blocker handed to the user: Test Aira's callback URL points at `/webhook/facebook/9dfe3f53-…` — wrong route *and* wrong tenant — and must become `/webhook/instagram/eba3ed94-277c-430f-a992-19bbe855e2f4` with verify token `aira_super_secret_token_2` and field `messages`.
- **Test Aira (`2915845815438559`) cannot be submitted for App Review**: Basic settings show an empty Privacy policy URL, Terms of Service and User data deletion both pointing at `facebook.com`, no app icon, no category, and App Mode still Development. Either fix all of that, or move the channel config onto the app that runs WhatsApp.
- **Regenerate the Page access token** — it was pasted into a chat transcript this session.
- **Unwind Test Aira properly** if the config moves: clearing a callback URL does not unsubscribe the Page — its `subscribed_apps` entry keeps delivering until the Page is disconnected under Messenger → Generate access tokens.


## Meta channels — verified state at 2026-08-30 close
Routing, diagnostics and webhook self-registration shipped and are live (`da162424`, `80e6b104`).
Two claims in the previous version of this block were **disproved by live logs** and are corrected
here: the AIRA app *does* have the Instagram webhook object, and the sync *has* run.

**Proven working (Render logs, 2026-08-30 12:21):**
- `App webhook subscription live: instagram -> https://aira-ai-5tfr.onrender.com/webhook/instagram`
  — `POST /{app-id}/subscriptions` succeeded against app `2225044871604460`, and the shared
  tenant-agnostic endpoint answered Meta's `hub.challenge`. The manual console step is gone, and
  the Instagram webhook object exists on that app (a missing one could not have been registered).
- The `(#100)` bad-field error is gone; `subscribed_fields` per channel was correct.

**Still open:**
- **Astro Tamil's Instagram token is Test Aira's, and Test Aira lacks the capability.**
  `subscribed_apps` now fails with `(#3) Application does not have the capability to make this API
  call.` Mint a Page access token **inside app `2225044871604460`** and replace
  `instagram_access_token`.
- **`instagram_app_secret` must be cleared.** It currently holds Test Aira's secret
  (`e7da5a94…`). Now that the callback URL is registered on the AIRA app, Meta signs inbound events
  with **AIRA's** secret, so leaving Test Aira's value there fails every signature — the same bug as
  before with the two apps swapped. Blank the field so it falls back to `meta_app_secret`; the
  Panel.tsx fix (`cbe6575d`) made clearing possible.
- **Two Meta apps have near-identical names** — `Test Aira` (`2915845815438559`, Development, no
  privacy policy, not review-ready) and `AIRA` (`2225044871604460`, Published, Bloom Matrix, the one
  the backend trusts). This collision caused real confusion; always cite the app **ID**, not the name.
- **Regenerate the Page access token** once the screencast is done — it was pasted into a chat
  transcript.
- **No inbound Instagram DM has ever been observed.** Everything above stays unproven until one lands.
- **App Review still blocked**: Development mode means only users with an app role can complete the
  embedded-signup popup. Real client onboarding needs Meta approval for Instagram/Messenger
  messaging — the reason for the screencast.


## Meta app secret rotation — pending, do before real client onboarding (2026-09-01)
The app secret was readable in plaintext from Render logs until `da232b80` muted httpx. Anyone who
had log access has it. Rotating is deliberately **three** steps, and skipping the third breaks every
tenant at once:
1. Meta app `2225044871604460` → App settings → Basic → **Reset** the app secret.
2. Update `META_APP_SECRET` in Render.
3. **Rewrite every tenant's stored `meta_app_secret`.** `_save_shared_meta_app_credentials()` only
   runs at connect/save time and `get_setting` has no env fallback, so existing tenants keep the
   stale value and every inbound webhook fails signature verification until the rows are updated.
   One `UPDATE app_settings SET value = … WHERE key = 'meta_app_secret'` covers it.

## Direct database access — three open security items (2026-12-08)
The database has its own public web address, so a signed-in account can ask it for rows without going through
the app. Migration 384 closed `app_settings`, `callers` and `phone_numbers` to everything but the server. Left:

1. **Self-serve sign-up is open** (live setting checked 2026-12-07). Any new account can create a workspace and
   becomes its owner (`routes/onboarding.py`, `create_tenant`). 384 closed the known way from there to the Meta
   app secret; blocking sign-up would be a second lock. Prem's call, not decided.
2. **Teammates can read link tokens**: `deals.bill_token` and `whatsapp_form_responses.flow_token`. Both tables
   still have a team-member read rule (checked live 2026-12-08). Found by searching column names only, so a
   secret kept under another name would be missed.
3. **Other tables still answer direct reads**: 107 of 225 public tables have a rule letting a signed-in account
   read them (counted live 2026-12-08). The website queries no table directly and live updates use only
   `messages` and `chat_handovers` (checked 2026-12-07), so most could be closed. Needs its own plan.

The Meta app secret was also readable this way until 384, and logs cannot show whether it was copied: one more
reason for the rotation above.

## Per-channel Embedded Signup configurations — not created yet (2026-09-01)
The popup forces the client to grant Instagram, Pages, Catalogs **and** Ads before "Next" enables,
because `META_UNIFIED_CONFIG_ID` (`2026693308738446`) requests all of them. Config IDs are what
decide the checkboxes, and a WhatsApp-only one already exists and works
(`META_COEXISTENCE_CONFIG_ID` = `1063294086656120`, though it carries the coexistence
`featureType`). To let a client grant only what they are buying, create in
**Facebook Login for Business → Configurations**:
- a plain WhatsApp-only config (no coexistence `featureType`), and
- an Instagram/Messenger-only config (`pages_show_list`, `pages_messaging`, `pages_manage_metadata`,
  `instagram_basic`, `instagram_manage_messages`).
Then add each as an env var and pick per channel — `buildMetaLoginOptions(configId, mode)` already
takes the config as an argument. **Note** the IG/Pages-only path cannot reuse `MetaSignupCoordinator`:
it only parses `WA_EMBEDDED_SIGNUP` messages and requires a `waba_id`. That path goes through the
existing business-login flow (`complete_meta_business_login` → `discover_business_login_assets`).

## Meta App Review — submission assembled but NOT submitted (2026-09-04/05)
Scoping, the `pages_manage_metadata` API test call, Data Handling and Reviewer instructions are
done — see [decisions log](../decisions/log.md) for what was dropped and why. Remaining before
anyone clicks Submit:
- **`pages_messaging` card**: set the "Select a Page" dropdown to **Bloom Matrix** (the unticked
  box is "provide instructions for how to reproduce"), and paste the reproduce block with real
  credentials.
- **Marketing API Access Tier card**: description text + the comply checkbox.
- **A separate reviewer Facebook account.** Meta's own note on the `pages_messaging` card requires
  a **real** Facebook account granted the **Tester** role — explicitly *not* an App Roles test user,
  which cannot receive bot messages. Do not hand over the owner's personal account (`Vivek T`): it
  admins the Business Manager that owns app `2225044871604460`, and a reviewer login from an
  unfamiliar location can trip Facebook's security checks and lock it. New accounts sometimes get
  restricted, so create it early. Then give it full control of the **Bloom Matrix** Page and accept
  both invites.
- **A dedicated Aira tenant with dummy data.** The reviewer instructions send them to Conversations;
  a tenant holding live customer chats would expose real names and phone numbers to a third party.
- **Link an Instagram Business account** to the Bloom Matrix Page — `instagram_manage_messages` is
  otherwise untestable.
- **App settings → Basic**: Privacy Policy, Terms and the Data Deletion Instructions URL are still
  empty in Meta. The pages already exist (`/privacy-policy`, `/terms-and-conditions`,
  `/data-deletion`); only the dashboard fields need filling. A missing data-deletion URL is a
  routine rejection.
- **Dry run before submitting** — as the new test account, connect the Page through Settings →
  Connect Channels, send a Messenger message, confirm it reaches Conversations and that a reply
  gets back. This is the only step that proves the reviewer can follow the instructions, and it
  doubles as the functional check that Nira's `pages_manage_metadata` fix works.
- **Optional, for `requests-4`**: a one-page policy on handling government/authority requests for
  user data (legality review, challenge provision, minimum disclosure, logging). Without it, only
  "data minimization" can be ticked honestly.

**Cleanup, low priority**: the orphan **Mira** config (`2226622718102220`) still carries
`ads_management` and `pages_manage_ads`, neither of which is in the submission or called by any
code. Uncheck them so the config matches what Meta approves. See
[subsystem-notes](../context/subsystem-notes.md#login-config-asset-scope-is-not-permission-scope--nira-shipped-without-pages_manage_metadata-2026-09-04).

## `POST /api/v1/numbers/` is now an orphaned route (2026-09-08)
- The Numbers page's "Add Number" UI was removed this session, but `numbers.py::create_phone_number`
  is still mounted and still enforces the `numbers_pool` quota. Nothing in the frontend calls it —
  it is reachable only by anyone holding a token with `numbers.manage`.
- Harmless as-is (it inserts a `standby`/`warming` row like any other), and its quota-block
  behaviour differs from `sync-from-meta`, which deliberately lets over-quota numbers land locked
  rather than rejecting them. Decide whether "manual add shouldn't be possible at all" means the
  route goes too; if it stays, it's the only writer left that can create a number Meta doesn't
  know about.


## Text inside images in a mixed PDF is silently dropped (found 2026-09-09)
`extract_text_from_file` (`services/knowledge_service.py:86`) OCRs via Gemini **only** when
`pdfplumber` returns nothing at all (`if not text.strip()`). A PDF holding real text *plus* a
screenshot of a price table extracts the surrounding text, never triggers the fallback, and
loses the table — with no error, because `text.strip()` is non-empty. Same for `.docx`/`.pptx`,
which read paragraphs and shape text only and never OCR embedded images. A fully-scanned file
and a standalone image are both fine (they hit the Gemini path).
- Detection is cheap: pdfplumber 0.11.10 exposes `page.images` and `page.chars`, so "has an
  image but almost no characters" is a per-page test.
- **Not decided**: whether to auto-OCR on that signal (costs a Gemini call per upload, and a
  logo on a cover page looks identical to a pasted table) or just warn on the document row.
  Recommendation was warn first, gather real hit data, then decide. User has not picked.
- The Documents guide copy now warns clients about this shape of file; the pipeline is unchanged.

## Knowledge Auto-Sort — follow-ups after the first live sort (open, 2026-09-18)
Shipped and merged to local `main` (not pushed); migration 190 applied live. See
`decisions/log.md` 2026-09-18 and `docs/superpowers/specs/2026-09-18-knowledge-auto-sort-design.md`.

- **Never live-tested — the sandbox has no network, so no real model call was ever made.**
  The first real sort (Astro Tamil's two files) is the actual test of labelling and compile
  quality. `_LABEL_BATCH_CHARS = 12_000` and `_COMPILE_BATCH_CHARS = 16_000` in
  `services/knowledge_sort.py` are untuned guesses — check them against each provider's
  per-request limit (Groq free-tier TPM is the tight one) before assuming a 46k-char file sorts.
- **Astro Tamil data fix pending, needs the user's go-ahead.** Their `business_description`
  is 2,005 chars of a pasted ChatGPT reply. Paste the drafted ~820-word Description FIRST
  (every current line counts as client-authored, so the sorter would protect the transcript),
  then "Sort this file" on both documents and review.
- **Deferred LOWs from the 2026-09-18 security review** (none exploitable on their own):
  `knowledge.view` can read Description history via `/versions?kind=description` (the live text
  was already member-readable through `app_settings`); change/remove hunks on lines owned by
  *other* documents are pre-ticked, so a crafted upload can land pre-ticked edits an owner may
  click past; no `max_length` on `PUT /ai-tune/description` (every save now also writes a
  version row); no rate limit on `/resort` or `upload-document`.
- **Spec follow-ups not built**: rename the tabs to "How Aira behaves" / "What Aira looks up";
  warn when a pasted AI transcript is saved as the Description; undo a document delete (needs
  soft delete + a `deleted_at` filter in the retrieval RPCs); a per-campaign Description add-on
  for campaign-scoped rules (currently left out and shown to the client).

## Meta Ads — what still blocks the `ads_read` / Marketing API resubmission (open, 2026-09-19)
The scheduler half is fixed (`0e35b2f1`, `7aa8b710`); these three are not, and two of them need the
user, not an agent. Background in [decisions/log.md](../decisions/log.md), 2026-09-19.
- **Both tenants point at `act_905982549234446` ("Astro Tamil Test"), which looks dormant.** Newest
  `ad_insights_daily` row for it is 2026-08-25; stored `meta_ads_last_sync_count` is 10 and 12 rows.
  [decisions/log.md:653](../decisions/log.md) records the *real* live-tested Astro Tamil ad account as
  **`act_1910086849857231`** — a different id. Hourly syncing a dormant account produces well-formed
  calls that all return empty, which may not satisfy Meta's "successfully integrate with the Ads API".
  Confirm which account has live Click-to-WhatsApp spend and repoint before starting the 15-day clock.
- **Unverified: which Meta app the stored System User tokens belong to.** Calls are counted against the
  app selected when the token was created in Business Manager, *not* the app that sent the request — so
  a token made under the wrong app means our reviewed app's counter stayed at zero while the data still
  landed in our database. Could not be checked from the agent sandbox: the Supabase MCP refuses to
  return the token value (auto-mode "Credential Materialization"), and the local-script route died on
  the stale `backend/.env` (see subsystem-notes). **Manual check**: paste the token into
  <https://developers.facebook.com/tools/debug/accesstoken> and compare the **App ID** field against
  `2225044871604460` (production app, "AIRA" / Bloom Matrix).
- **New `ads_read` screencast not yet recorded.** Must show the Meta login flow, the permission being
  granted, and the Ad Performance tab populating — English UI, captions, narrated. Record the embedded
  signup path rather than the pasted-token path, and add a submission note that ad insights are pulled
  server-to-server with a system user token. Independent of call volume; can be resubmitted alone.

**Expect after the next deploy**: a burst of `token_invalid` incidents if any stored Meta token expired
during the week `token-health-check` was starved. The table held 4 such incidents, all dated 2026-09-12
or earlier, so anything newer is genuine and worth acting on.

## Frontend tech debt found 2026-09-20 (knowledge UI session)

- **Other page roots may still break their modal backdrops the same way.** The knowledge page's
  `space-y-6` root was putting a 24px top margin on every `fixed inset-0` overlay. Not audited
  elsewhere: grep for page roots that carry a `space-y-*` class AND render modals as siblings of
  content. Symptom is a thin undimmed strip at the top of the screen, easily mistaken for z-index.
- **Knowledge filter state is not cleared when the document list empties.** Delete every document and
  the (now hidden) toolbar keeps its filters; upload a new file and it can land behind a stale filter.
  Recoverable — the "No documents match your filters" message names the cause — so it was left as-is.

## TeleCMI: the admin's user id is still rejected (open, 2026-09-22)

- **`5141_33337312` (owner Vivek T) returns `404 invalid user_id`; nothing in Aira can fix it.** Proven
  TeleCMI-side: `5140_33337312` succeeded on the same secret/endpoint minutes apart, and the stored
  value is byte-clean (hex-verified). **Next step, not yet run**: `POST https://rest.telecmi.com/v3/user/all`
  with `{appid: 33337312, secret: <app secret>}` to list the ids that actually exist, then put the real
  one on the owner's `callers` row. The user was given a `/v2/user/get` one-id-at-a-time probe from the
  public docs before the v3 note in subsystem-notes was found — **v3 `user/all` is the better command**
  and that correction has not yet been passed on.
- **Follow-Me looks enabled now** (200 instead of 420 on 2026-09-22, real leg-A CDR). If that holds, the
  "make `initiate_call` send `webrtc:true, followme:false` per tenant" item above loses its urgency and
  the optional TeleCMI support ticket can be dropped. Needs one more confirmed call to be sure.

## Local tooling — state on the Windows machine (re-checked 2026-11-25, second-brain audit)

Supersedes the 2026-09-23 Mac notes. Work now happens on Windows (Git Bash + PowerShell).

- **Hooks work.** `lefthook` is not on PATH, but `.git/hooks/{pre-commit,pre-push,post-merge}`
  fall back to `node_modules/lefthook-windows-x64/bin/lefthook.exe` (v2.1.6, from the root
  `package.json` devDependency). `scripts/second_brain_close.py` now finds it there (and finds a winget gitleaks the
  way `scripts/hooks/secret-scan.sh` does), since 2026-11-30; the global audit skill's `detect.sh` still flags it.
- **`graphify` is absent** — ✅ Closed 2026-11-28: no longer wanted. Graphify and the wiki were removed from the
  workflow (decisions/log.md, 2026-11-28); lookup step 1 in CLAUDE.md and AGENTS.md is a targeted grep on every machine.
- **Local UI QA ports** — ✅ Re-checked 2026-11-30: `backend-safe-win` runs on port 8000 (not 8002) and
  `frontend-local` points at it; both ran all day on 2026-11-29/30. The old "8000 is OS-reserved" note is
  stale. `frontend-local-8002` is only for a backend started on 8002 by hand.

## AI reply context — gaps found while building the persona simulator (open, 2026-09-22)
Measured against Astro Tamil (`eba3ed94`) with `backend/scripts/sim/`, which runs the real
`generate_reply` with only the outward edges stubbed. Numbers are from a live read, not an estimate.

- **The assistant has no idea what day it is.** `grep -n "strftime|datetime.now|utcnow" ai_reply.py`
  returns nothing: no date, time, day of week or timezone ever enters the prompt, and
  `get_business_hours` reaches it only through `_escalation_prompt_block`, i.e. only for a lead
  already flagged `needs_human_attention`. First simulated conversation produced
  *"Inaiku date 23rd May 2024"* — a fabricated date 16 months in the past — plus
  *"naanga eppovum active-ah dhaan irukkom"* in answer to "are you open now?". Fix is ~30 tokens
  of tenant-local date + open/closed status in `_build_base_prompt`.
- **The prompt does not vary with the question.** `"How much for the pooja?"`,
  `"Do you do weddings in Chennai on 3rd?"` and `"price?"` each assembled a byte-identical
  27,015-char prompt (~6,753 tokens): master 13,520 (50%), description 6,765 (25%),
  knowledge base 5,692 (21%), catalog 432, language 321, lead context 74.
- **RAG selects nothing for this tenant.** Only 5 `knowledge_chunks` exist and
  `_MATCH_COUNT = 5`, so every query returns all five, re-ranked. The per-reply Jina embedding
  call buys ordering and nothing else. Worth a "chunks < match_count → skip retrieval" short-circuit.
- **Two sibling tenants have no `jina_api_key`, so retrieval throws on every reply.**
  `Astro Tamil - Co` (`9dfe3f53`) and `Astrotamil Pooja` (`82c63194`) log
  `KB retrieval (semantic) failed ... jina_api_key not configured for this client` per reply,
  then fall through to `_full_text_context`. Both also have `status='indexed'` documents with
  **zero** chunks, which would reach the same fallback anyway. Measured prompt floors today:
  Co 4,428 ch, Pooja 15,954 ch, Astro Tamil 26,014 ch. The payload is small only because their
  documents are small -- `_full_text_context` concatenates every document's `full_text` with no
  total cap (`_MAX_TEXT_CHARS = 50_000` is per document), so this scales with the next upload.
  `Astrotamil Pooja` also has no `business_description` at all.
  Nothing surfaces either failure to the operator console.
- **Catalog fallback is uncapped too.** `_build_catalog_context` lists every `status='ready'`
  item with its description when retrieval misses *or* when any one item lacks an embedding.
- **`business_description` has no enforced ceiling.** `SOFT_WORD_LIMIT = 1_200` in
  `knowledge_sort.py` only steers auto-sort proposals; a client typing into the Knowledge page
  hits no limit and the reply path never trims. There is also no `max_length` on
  `PUT /ai-tune/description` (already noted under Knowledge Auto-Sort above).
- **Phone-call context is dead weight.** `_fetch_call_context` / `_call_context_block` assemble a
  PHONE CALL HISTORY block that is always empty, because the SIM Basic path produces no transcript.

## Knowledge Auto-Sort — rules lost when two sorts are applied back to back (open, 2026-09-22)
Astro Tamil's two documents were sorted on 2026-09-20 (`knowledge_reviews` rows at 13:14:31
applied, 13:14:37 discarded, 13:19:34 applied). The second apply rebuilt the Description from a
base that did not carry the first one's result: **9 of the Guidelines document's 43
`proposed_rule_lines` are absent from the live `business_description`.**

Six are independently covered by the master prompt (`kandippa`, the guarantee wording,
"Thank you for contacting", Tanglish preference), so behaviour is mostly intact. Three are gone
from every surface: "never sound like customer support", the free-slot / 24-hour reply line, and
the hesitation-reassurance about astrologer privacy.

Not diagnosed further. The question is whether `apply_review()` rebases onto the current
Description or onto `base_version_id`, and what happens when a second review's base predates a
first review that has already been applied.

## Knowledge / scoring follow-ups after the 2026-09-24 rebuild (open)
- **Astrotamil Pooja (`82c63194-1957-4262-ae7c-a95f05effcb1`)** has no `handover_line` (AI defaults to "a team member will follow up") and its Homam details (date/time/place, member details needed, payment/booking rules, edit-a-booking contact) are unknown — the profile tells the AI never to invent them. Needs the client's answers.
- **Rubric auto-update is Off for all three Astro Tamil tenants**; their saved rubrics were generated when the generator saw ~44% of the profile. Turn on (or regenerate once) — operator's call.
- **Reply eval remaining failures (1/71):** the language-mirroring cases are graded against the operator setting only. Real chats: labels for the scoring eval are Claude's, not yet operator-reviewed (`SCORING_LABELS_REVIEW.md`, gitignored).
- **No unit test for `useAutoGrow`** (vitest runs in `node` env, no jsdom). Add jsdom + testing-library if UI hooks need coverage.
- **Reply-time quality gaps not addressed:** retrieval still ignores conversation context (searches the latest message only) and always returns 5 chunks with no relevance cutoff; the reply model is called once per message so an invented "no" can still slip through (3 known cases now fixed by prompt, not by a check).
- **Separate paying clients need their own Jina key** (Co and Pooja borrow Astro Tamil's).
- **A live UI test account exists** (`Aira UI Test (Claude)`, see subsystem-notes.md) — delete when no longer needed.

## Safe local mode follow-ups (2026-09-29)
- **Allow-list path unproven end-to-end**: `OUTBOUND_ALLOW_TO` real sends are unit-tested only. The UI test tenant has no WhatsApp number, so proving it needs a spare number connected to that tenant.
- **Operator console defaults `NEXT_PUBLIC_API_URL` to `http://localhost:8000`** (`frontend/app/operator/(console)/layout.tsx:15`) while the dashboard falls back to Render — inconsistent; a missing env var silently points the console at nothing.
- **`SENTRY_DSN` still set in Render's dashboard** — harmless (ignored), delete by hand; Render MCP cannot delete a single env var.

## Aira Brain follow-ups (2026-09-30, `95634b21`..`e459d39d`)
- **No audit events for review decisions or conflict dismissals.** Operator "History" currently reads `knowledge_versions`, so dismissals and rejected reviews do not show.
- **`brain_digest` is not in `notification_config` events**, so an owner cannot mute the weekly digest per event.
- **Stuck-approval alert only on the operator clients-list banner**, not the alert bell.
- **Rate limiter is per process** (Test Aira, 20 per 10 min per tenant): resets on restart and is not shared across workers.
- **View-only test user unverified** — the hub hiding customer message text without `conversations.view` has unit tests only.
- **Sandbox catalog prompt mentions tools it cannot call** (`_build_catalog_context` text; the sandbox passes no tools).
- **Playwright QA 2026-09-30 (local, UI test tenant, owner):** hub at 320/768/1440 no overflow; badge = hub count; count-and-link line on Knowledge/Services/Catalog; 8-section Description editor; confirm sheet + Dismiss/Restore (mocked conflicts — tenant has none). Still unverified: operator Aira Brain tab and What Aira saw drawer (no operator login documented), a real Test Aira answer (test tenant has no reply model → 409 shown correctly), custom-manage/view-only users, real approve/fix end to end.
- **Confirm sheet counts items it will skip** ("Fix 2" when one has no suggested wording). Untick or exclude skip-flagged items from the count.

## Deal lifecycle follow-ups (open, 2026-09-30, after R1–R4 shipped)
- **Not yet seen live:** `last_activity_at` updating and `razorpay_payment_link_id` being written. At 16:42 UTC there had been no deal traffic since the 16:30 deploy, so 0 rows had a plink id. Check after the next real customer message or link.
- **Vivek (session 7091a634):** his link expires 2026-10-01 09:52 UTC. Confirm the session stays `awaiting_payment` with the link cleared, and is NOT cancelled.
- **Eval right-actions 80–84% vs the 90% bar.** Misses: a "👍"-only return sometimes skips the continue question; repeat customers who don't name the offering get the menu first. Both harmless; lift if it matters.
- **User-side:** staff login details were pasted into Astrotamil Pooja lead chats. The user must remove them and rotate those credentials; they are not to be read or echoed. The "Place of Birh" typo in that tenant's form.

## Meta reconnect follow-ups (open, 2026-10-02, after `4b7d258e` me/adaccounts fix)
- **`lefthook.yml` `backend-syntax` calls `python3`, which on this Windows machine is only the Microsoft Store alias** → pre-commit fails with "Python syntax error" (exit 49) on any `backend/app/**/*.py` commit. Worked around once with a scratchpad `python3` shim on PATH (hook still ran). Fix: use `python` in lefthook.yml, or disable the `python3` App execution alias. Not changed — user hasn't chosen.
- **`tests/test_returning_eval.py::test_shipped_scenarios_expand_for_every_tenant_and_meet_the_size_and_language_bar` fails on clean `main`** (verified by stash 2026-10-02). Rest of suite: 3428 passed.
- **PIN-mismatch log noise:** `app_settings.py` unified-signup complete logs 133005 as WARNING though `register_phone_number` already treats it as fine. Skip 133005 there.
- **`no tenant for signed payload` warning should log the `phone_number_id`** (`routes/webhook.py` `whatsapp_webhook`) so an unknown source can be identified.
- **Astro intake session `1ae8883a-...` is stuck**: astro_bridge refuses every 5 min (`place_of_birh` key + no gender). Same typo as the deal-lifecycle note above; the session needs a manual fix or close once the form key is corrected.
- **Astro Tamil ads (`act_905982549234446`) have not delivered since 2026-08-25** though two are ACTIVE in Meta — user-side check in Ads Manager (budget/end date/payment). Old account `act_4306295769588787` creatives remain in `ad_creatives` (hidden by account filter; harmless).
- **Render MCP returned `unauthorized` this session** — logs had to be pasted by the user. Re-auth via `/mcp`.

## WhatsApp menu follow-ups (2026-10-04)

- **Real Play Store link missing** — 3 knowledge chunks say "always use {{PLAY_STORE_LINK}}", which nothing fills. Until the real address replaces it, the guard makes the AI say "the team will share the link". Needs the real URL from the user.
- **Review the translated labels** (`choices.LIST_LABELS` / `LINK_LABELS`) with a native Tamil/Hindi/etc. speaker; Latin-script non-English languages get an English link label.
- **Not yet on the new builder:** `intake.py` package/add-on tap handling, auto-messages, broadcasts.
- **`tests/test_returning_eval.py::test_shipped_scenarios_expand...` fails on `main` too** — Windows cp1252 `UnicodeDecodeError` reading a scenario file; open it with `encoding="utf-8"`.

## Template follow-ups (2026-10-05)

- **Escalation WhatsApp alert — fixed-position fill mostly RESOLVED by migration 219 (per-template `variable_map`, 2026-10-07); the gaps below are unverified since then:** (name, phone, reason, link, source in `whatsapp_notify._build_escalation_components`): a template with no variables never sends, 6+ variables is rejected by Meta yet the alert is marked `sent`. Agreed next: per-variable picker (reuse auto-messages' `VariableRow`), send variable-less templates as is, mark Meta rejections `failed`. Same fixed order in the segment-change alert.
- **AI-written handover reason** (`deal_actions._hand_to_human`) reaches `{{3}}` without flattening newlines — one-line fix.
- **Meta submission errors are swallowed:** `create_template` saves the row as `REJECTED` and only logs Meta's message; the client never sees why.
- **Authentication templates:** Meta's body text is fixed, but the builder lets the client type one.
- **Carousel preview** doesn't show sample values (separate preview code).
- **gitleaks isn't installed on this machine** — `second-brain-close` only runs 4 fallback credential patterns.
- **Open design question (2026-10-23, unanswered):** the `impeccable` design hook flags the stats cards on `/dashboard/templates` (Approved/Pending/Rejected row) for `border-accent-on-rounded` — thick colored top border on a `rounded-2xl` card. Pre-existing, already live in production, not touched this session. Asked the user whether to keep it as sanctioned or clean it up; no answer yet. (2026-10-25: impeccable removed from the repo, so nothing flags this anymore — it's a plain style call now.)

## SMS via Bulk9 — open items (module built 2026-10-30 → 11-04; see decisions/log.md + subsystem-notes.md)
- **Prove the real Bulk9 calls.** Run one real Add Entity (name + ID only, no `screenshot_links`) for a tenant with a key; if Bulk9 refuses, Add Entity needs proof files back. Then a first real send once a template is approved and the account has credit. Only reads (wallet, template/sender lists) are proven live (2026-11-04).
- **Browser QA not done** for the 2026-11-04 SMS pages (Dashboard, Send SMS steps + pinned preview, Delivery Reports, Address Book Send SMS buttons, inline forms).
- **Check sticky side effects** of `ClientLayout` `overflow-x-clip`: Call Review header (`sticky top-14`) and Subscriptions cart bar (`sticky bottom-0`) may now actually pin.
- **No contact-id audience:** Address Book contacts outside any group reach Send SMS only as typed numbers, so their saved names don't fill {#var#}; the user has to type values per number ("Type for each number", 2026-11-12).
- **Browser QA not done for the Type numbers table** (2026-11-12): layout, Excel paste in a real browser, red-cell marking. Option discussed but not decided: hide Phone for typed numbers.
- **Anril OTP — shipped 2026-11-14 (commit "anril otp"), open items:** (1) never sent a real WhatsApp OTP (needs an approved authentication template on a tenant) or a real status update to a client URL; (2) set `OTP_SECRET` on Render before a client goes live (else derived from the Supabase service key; rotating that cancels open codes); (3) logged-in UI QA not done — the UI test user lost its tenant membership (screens checked on a mock preview only); (4) `send_code` makes sync Supabase calls on the event loop (like the older SMS routes) — move to threads if OTP volume grows; (5) deferred by the owner: telecaller OTP switches and the WhatsApp bot tool. (6) Bulk9 Smart OTP with a real Smart OTP ID: **not needed, owner's call 2026-11-15** — OTP SMS goes as a normal DLT SMS (proven). Optional someday test, only if the owner brings it up.
- **Smart OTP removed + Anril OTP redesign (2026-11-15):** apply migration `271_drop_sms_otp_log.sql` ONLY after this backend is live on Render (the old backend reads `sms_otp_log` for the SMS dashboard). Logged-in browser QA still not done (screens checked on a mock preview, desktop + 390px). Old Bulk9 "Anril OTP updates" webhooks stay registered on already-connected tenants; harmless.
- `frontend/lib/brand-guard.test.ts` still fails, now on `components/site/HeroInbox.tsx:4` (`#25D366`, since 2026-11-09). `test_companion_kb_filetypes.py` plain-text round-trips fail on Windows only (`
`).

### Research notes (2026-10-22/23, before the build)
- _Moved from personal memory 2026-11-04._ Full API review + Fast2SMS support email table: `docs/bulk9-api-review.md` (read it before any new SMS spec instead of redoing the 118-page docs review). Client panel live at sms.anrilaitech.com since 2026-11-03 (GoDaddy CNAME sms → bulk9.com); Prem administers there by hand.
- Fast2SMS support email (27 Oct 2026) confirmed no API for: client API key retrieval, PE–TM binding, address book, wallet history, low-balance alerts, account settings, webhook replay. `sms_details=1` on a send returns the per-SMS charge. Fast2SMS and Bulk9 keys are not interchangeable. The email's sample `otp_length=1` is invalid (docs: 4–10).

Prem is exploring reselling SMS to Anril tenants under the Anril brand via Fast2SMS's white-label panel "Bulk9" (explored 2026-10-22). _Update: the per-tenant SMS module shipped 2026-11-04 (above); the reseller-API automation below is still not built._

- Reseller API docs (public, noindex): https://bulk9.com/reseller/docs — host bulk9.com/api/reseller/*, key in Authorization header (avoid the GET ?authorization= form; it puts the key in URLs/logs).
- CAN: reseller balance, user balance, list users, create-user (name/username/password/email/mobile), add-credit (channel=sms, no_of_sms, per_sms_cost = client's price, prepaid/postpaid, expiry), debit-credit, enable/disable user, change plan expiry.
- CAN'T: return the new user's sending API key; set DLT details; change SMS price on an existing plan (price is set per add-credit plan instead); send SMS (that's the per-user sending API, docs behind login at bulk9.com/dashboard/dev-api); webhooks.
- DLT: template approval itself happens on the operator DLT portals, never in Fast2SMS/Anril. But the per-user sending API (docs.fast2sms.com) has a DLT Manager API (add/view entity, sender ID, templates) and a "DLT SMS (Manual) API" that takes entity_id + template_id per request with no Fast2SMS approval — wrong text = failed SMS, no refund. Bulk9 sub-users DO get them: client-side docs at https://docs.bulk9.com (index: docs.bulk9.com/llms.txt) mirror Fast2SMS — DLT SMS single/multiple, DLT Manual, DLT Manager (entity/sender/template add+view), delivery reports + SMS/OTP webhooks, SMS logs, OTP send/verify/resend, wallet balance, WhatsApp. bulk9.com/dev/bulkV2 answers 401 (endpoint exists). No API for: fetching a user's API key, RCS sending, contacts/groups, transaction history.
- Panel: reseller logs in at fast2sms.com/reseller; tenants at the CNAME subdomain (planned sms.anrilaitech.com → bulk9.com; Anril's domain is anrilaitech.com). bulk9.com blocks iframes (X-Frame-Options SAMEORIGIN), so no embedding.
- Doc sample code disables TLS verification — don't copy that.
- From Fast2SMS's reseller demo video (youtu.be/CR_yzcSSlDI, transcript read 2026-10-23): client never pays inside the panel — client's Add Credit page just shows a reseller-set "Payment Page Text" (default "Contact support team"); client pays the reseller offline, reseller then does Add Plan. type_of_invoice prepaid/postpaid is only a memo flag (paid already vs pay later). Reseller stock flow: Available → Assigned (on Add Plan) → Consumed (on send); both wallets are debited only when the client sends (e.g. client 25p, reseller 15p), and failed DLT-Manual sends are still charged. Reseller buys stock from Fast2SMS via a payment gateway on the reseller Add Credit page (min 10,000 SMS). Reseller must support own clients; Fast2SMS supports only the reseller.
- Prem's decision 2026-10-23: no client payment in Anril either (no Razorpay recharge) — pending confirmation of the replacement flow.
- Verified 2026-10-23: user balance API returns both sms_balance (₹) and sms_count; client wallet shows ₹. Add Credit = no_of_sms × per_sms_cost (matches the admin "Add Plan" form); SMS plan price can't be changed via API. Create User response has no API key. SMS webhooks: up to 10 per account (/dev/webhook/v2/sms), custom headers allowed (use a secret header — no HMAC signing), payload has request_id, mobile, status, failure_reason (e.g. "Invalid Header" = wrong sender ID), amount_debited, udf1-3 (echo our campaign/recipient ids). SMS Logs API only covers 3-day windows, so Anril must keep its own history. Client panel menu (pink): DLT SMS, DLT Manual, Address Book, Delivery Reports, Transactions, Dev API, Settings — Address Book, Transactions and Dev API key have no API.

## Chats: auto-archive after delivery — waits on order delivery tracking (deferred 2026-11-17)

- The Archived & blocked mockup had two automatic triggers: "30 days with no reply" (built, migration 274) and **"after an order is delivered"**, which needs delivery tracking the app doesn't have yet. Build it alongside delivery tracking.
- How: add an `archived_reason` value such as `'order_delivered'` beside `'idle_30d'`; the `unarchive_on_inbound` trigger already brings an archived chat back when the customer writes. Update the label/export text in `frontend/components/chats/ArchivedBlockedPanel.tsx` (it maps `archived_reason`). The same delivery data also unlocks the "Order not sent" filter left out of the Chats Filter panel.

## Jothidar AI quality — open after the 20 Nov eval
- **Style:** half the replies are written Tamil ("இருக்கிறார்") in long blocks despite rule 3 + persona. Next try: 1–2 sample lines rewritten as short spoken 3-paragraph answers (the model copies samples more than rules).
- **Rule 18 vs AstroTamil's 17 Nov key:** rule 18 lets the 2nd house count for jobs, so a Mercury (2nd lord) bhukti job window passes the rule; AstroTamil's review says Mercury alone is not a job reason. Prem to decide; recommended: AstroTamil's review wins.
- **Timing picks:** property chose Venus bhukti over Sun (4th lord) bhukti; govt job didn't name the Sun bhukti; "wait till 2029" didn't name the Rahu dasa.
- **Eval gaps not built:** rule 27 (no disease names) check; transit-vs-natal method check.
- **Unrelated test failures seen 20 Nov:** `test_companion_memory_card.py::test_day1_example_saves_four_facts` is date-bound (fixture interview "20 Nov 2026" = today; fails on that date); `test_order_bill_files.py` (2 tests) fail on the Mac because `fpdf` isn't installed in the local env.

## v9.2 dashboard redesign — menu, left for last (2026-11-21)
Shipped: Phase 1 (`3bec953a`), Phase 2 (`c9551e3c`), Phase 3 titles + Settings home (`f74a0aa7`), Call IQ reorganised (`c5d93dff`). Dropped by Prem: merging Anril OTP + Anril SMS, and the phone bar Today · Chats · Orders · More — do not re-propose.
- **Step 6 — tab bars on every module: TRIED AND DROPPED by Prem (2026-11-23). Do NOT propose again.** Built as a flat 13-row menu + one tab bar per module under the header (96991d79); after seeing it Prem said "revert this, that would be better", reverted in e4595f58. The fold-out menu stays. The mockup was deleted from the repo on 2026-11-25 (e3673906); it is still in git history: `git show 39755f99:docs/research/v92-tabbars-menu-mockup.html`.
- None of the menu phases has been looked at logged in yet (tests/tsc/lint only). Check: Engage › Auto-Messages chips, Settings home cards, Call IQ › Calling › Dial a number (`/dashboard/telecalling/dial`).
- `lib/brand-guard.test.ts` fails: WhatsApp green `#25D366` in `deals/new-bill/page.tsx` (Keerthi), `conversation-list.tsx`, `site/HeroInbox.tsx`.
- Roles page still says "Audit Log" in its own heading (`app/dashboard/roles/page.tsx`); the tab is now "Activity log".
- Call-alerts badge moved to the Team row: a user with `team.manage` but not `team.view` no longer sees it.

## Jothidar AI — books on every answer, a paid quality option (backlog, 2026-11-23)
Today the 15 books (tier 2) are searched only when the main resource keeps nothing (kb/search.py step B), so a
personal question the Rule Book covers in general ("Sani 7th la irundha kalyanam late aaguma?") never gets a
book's detail. Kept that way on purpose: searching the books every time costs about +$0.0035 (≈ ₹0.30) and
+3 s per reply, almost all of it the book judge (measured on 20 live-path eval replies: $0.0075 / 9.0 s with
books vs $0.0040 / 5.7 s main only) — about ₹300 more per 1,000 messages.
If a client asks for higher quality, offer it as a per-character switch, cheapest first:
- judge only the top 8 book candidates instead of 20 (about half the extra cost)
- search the books too only for chart questions (marriage, job, dasa), not general ones
- always search both, main resource ranked first
Measure first: ~10 questions where the Rule Book has the rule and a book has the detail (≈ ₹5), before/after.

## Jothidar AI — open after the 23 Nov live test
- **Per-profile memory not live:** AstroTamil's app sends no `profile_id` on /chat, so one user's profiles share one memory. Their side: send `profile_id` (and `profile_name`) per chart. Ours is built and tested (`tests/test_companion_profiles.py`).
- **Search failure = silent own answer:** a knowledge search that fails (RemoteProtocolError, 1 in 7 days) answers with no files and logs no gap. Low priority; a single retry in `kb/search.py` would cover it.
- **Test data left on purpose:** the car-colour answer typed in Missing answers during the test is live in "Owner answers" (Prem: keep).

## v9.2 Batches I–M — shipped 2026-11-23 (723d0be2; migrations 321–325 applied). Tab bars (96991d79) were reverted in e4595f58.
Not checked logged in yet (tests/tsc/lint only). Leftovers:
- Call reviews page does not read `?call=<call_log_id>` yet (Call IQ Evaluation "Review call" links just open the page).
- Hidden numbers: applied to next-lead, /initiate (cloud) and the lead list; NOT to lead detail (`GET /leads/{id}` has no ctx) or customer_profile. SIM callers always see numbers (the phone dialer needs them).
- Per-person SIM/cloud: picker HIDDEN (PER_PERSON_MODE=false in components/call-iq-settings/PeopleCard.tsx, Prem 2026-11-23); do it with the telecaller phone app (#22). Then wire effective_calling_mode into callers.py (167, 281, 616, 641), call_review.py, leads.py:1868, analytics.py (only /initiate uses it today).
- Assignment Log needs a label for reason "moved_for_leave".
- Nothing emits a "number_disconnected" alert yet (key reserved in quiet-time allow list).
- Password help: no operator-console screen for `GET /api/v1/password-help/requests` yet; first-login rule uses user_metadata (helper, not a wall); set PASSWORD_HELP_SALT on Render (falls back to the service key).
- Evening summary needs template `anril_evening_summary` approved per business (Automations page has a Submit button).

## Catalogue "Insights" tab — deferred (2026-11-23)
- Every other commerce screen (Shop & godown, batches, barcodes, stock count, expenses, purchases gaps, staff per place, item advance + AI card) is built, live (309–315) and browser-checked. The user said to leave Insights for now. Nothing has been built for it.

## Phone (PWA) fixes — waves 1–4 done, feature follow-ups open (audit 2026-11-25)
- A full phone-view audit found 213 issues in 11 areas (report artifact, private to the owner:
  https://claude.ai/artifact/PZTUr9bMGCAed7Ng4DhDXi). Waves 1–2 shipped in `7a514ed1`
  (plan `docs/superpowers/plans/2026-11-25-phone-ux-fixes.md`): Save bars above the bottom nav,
  z-dialog sweep, phone tab strip (`components/nav/headerTabs.ts`), `AppToaster`, chat Customer sheet.
- **Wave 3 done 2026-11-25 (built, not yet committed when written):** ~35 desktop tables show as
  `components/MobileRecord.tsx` cards below `md` (plan `docs/superpowers/plans/2026-11-25-phone-ux-wave3-cards.md`);
  Roles permissions are "Can see / Can change" chips; the shared Reports `DataTable` renders cards itself;
  Needs-you stat tiles are one compact line on phones (`components/escalations/stat-cards.tsx`). Left as
  tables on purpose: Reports' 4-column metric comparison (fits 360px) and the Intake table (only its first
  column stays pinned below md).
- **Wave 4 done 2026-11-26 (built, not yet committed when written):** sizes and words on phones
  (plan `docs/superpowers/plans/2026-11-25-phone-ux-wave4-sizes-words.md`). Shared: `SwitchPill` and
  `CheckTick` carry invisible `before:` tap areas; `KpiCard` hides its hint below md. Alerts and three
  Payments switches now apply on Save (draft helpers `settings/alerts/alertsDraft.ts`,
  `settings/payments/paymentsDraft.ts`). "AI agent" → Anril on screen; "Disqualified" label → "Not a fit"
  (value unchanged). Trap seen twice: a one-line `overflow-x-auto` chip row inside a grid column with the
  default `min-width:auto` stretches the column (Expenses went 621px wide) — give the column `min-w-0`; and a
  pop-over positioned inside such a row gets clipped — render it `max-md:fixed` as a bottom sheet.
- **Open (features, not fixes):** add/import/edit a customer on phones; "Didn't get it" list in Reach results;
  Save & call next (SIM dialer must open from the tap); Calendar & notes and call Scripts on phones; install
  prompt; customer photos/PDFs in chats (backend); keyboard viewport (`interactiveWidget`, needs a real
  Android phone). Owner's call: AstroTamil "adminweb" line in templates/page.tsx, the chat list's "Select
  chats" mode that does nothing, the Brain header's instant AI switch.
- `CallbackNotifier` is dead code (not mounted).

## Services page removal → Forms only — ON HOLD (2026-11-25)
The user no longer needs the Services page (`/dashboard/services`, intake_config, `services/intake.py`, `intake_sessions`) and wants Forms only; a plan was written, then put on hold. Do not start until the user brings it back, and re-check live usage first.
1. Order forms gain "Questions before payment" (booking forms already ask questions).
2. Move the 3 live users (all Astro Tamil tenants: packages ₹1–₹99, no options/add-ons, 5–6 birth details, Astro Tamil has 18% GST) to Catalogue items + a ready Order form. Show the owner what gets created first.
3. Total removal: Services page, settings/intake-config + settings/packages, nav entries, Services form card, intake routes/service, AI package-selling path, the intake part of the Razorpay webhook, then a migration dropping intake_config rows + `intake_sessions` (check the 1 paid sale has its order first; apply after deploy).
4. Check the AI still sells Catalogue items in chat for them (safe mode), full pytest, security pass on the webhook change.
- Also unapproved from the same day: a paid WhatsApp Booking form that books into the Bookings module (service tick list per form, 15-min hold + one reminder at ~10 min; the form's own diary and `whatsapp_form_bookings` removed). Choices approved, build not approved.

## v9.2 leftovers waves 3–6 — follow-ups (open, 2026-11-29; built uncommitted, ledgers in `.superpowers/sdd/2026-11-29-v92-wave{3..6}/progress.md`)
Security / permissions (highest first)
- RLS: staff can read cost data straight from Supabase with their own login + the anon key — `catalog_items` (FOR ALL member policy: read AND write `cost_price_paise`), and member SELECT on `catalog_item_variants`, `cash_expenses`, `stock_batches`, `stock_counts`, `day_closings`. The P119 switch only guards the API. Fix = migrations tightening those policies; check which frontend screens read those tables directly first.
- PATCH /settings/ (settings.manage) can write owner-only keys that have their own owner routes: `sales_target`, `claude_daily_send_cap` (skips the owner check and the `claude.cap.change` audit row), order/advance settings, probably inbound result labels. Only `cost_privacy` is blocked now. Fix with a deny-list or allow-list.
- `costs_locked` fails open: if app_settings can't be read, staff see costs again.
- `/calls/wrapup-context` and `GET /calls/{id}` are tenant-scoped, not caller-scoped (a telecaller with a call id can read another caller's AI summary/suggestion); `wrapup-context` skips the SIM `strip_evaluation`.
Money / books
- `deals._tag_last_payment` can tag the wrong payment row if `mark_won`'s insert fails silently; P77's "already" check (`_paid_with`) relies on that note.
- P77: a part payment on the order page between the balance check and the claim can over-pay the old order (tiny window); an open Razorpay pay link on the old order stays live after it's settled on a new bill (late payment lands as "over").
- P78: the bill-number audit row's `from` can be off by one under a concurrent sale; a page loaded 31 Mar and saved 1 Apr applies the number to the new year's counter; `test_bill_numbers_route_needs_settings_and_deals_manage` flaked once.
- Tally export (P105 later).
- Catalogue: a brand-new size/colour gets no price-change Activity row; one extra read per product save.
Call IQ / telecalling
- Inactive "from" caller can't have their leads moved from the Live board; leads held by inactive callers or the owner never appear in "Leads to call".
- Move-leads' open filter doesn't exclude archived/lost leads (give-list does); its open read stops at 2×MAX_MOVE rows without saying it capped.
- Owner Results callbacks are business-wide while the people table leaves out the owner; two different "hot not called" numbers on the Live page; "oldest waited" can count a lead already called before today.
- "Forms" list includes Instagram/Facebook chat sources; openness isn't re-checked at the moment of moving.
- Not built (by decision): Listen in (ask TeleCMI), the 8 PM call line, "We tried calling you" WhatsApp, by-language sharing.
Reports / Reach
- Customers counts (lost reasons, warm/cold, gone quiet) stay business-wide for a telecaller while "See who" shows only theirs.
- Overview "Orders waiting" tile repeats the to-do line; Money's payment-split row order changed (now by label).
- Reach: the server guards who gets a message, not whether a marketing template goes to utility-only consent (browser warning only).

## v9.2 redesign — items the user marked "Later" (2026-11-29; partly built, rest deferred)
- **P6 Setup step 2 (Catalogue):** today step 2 is only a link to /dashboard/catalog plus "Let the Anril team do it" (`FirstSetupWizard.tsx` ~57, ~325). Still to build: the catalogue choices inside the step and the list of items added so far (design screens 80, 81).
- **P10 Home Today:** only the phone greeting exists (`DashboardClient.tsx` 24-40). Still to build: the greeting on laptop, "Money in vs yesterday", and "Ads ₹ per chat" on Home (needs backend; screens 57, 58).
- **P17 Chats filters:** IndiaMART / JustDial (`inboxFilters.ts` 54-55) and Save as a group are built. Still to build: an "Instagram post" came-from option (needs backend; screens 110, 111).
- **P11 (not decided yet):** "Remind all" exists on the Orders tab (`deals/OrdersTab.tsx` 113, 260) but not on Home Today's "Still to collect" card. It sends WhatsApp messages (costs money), so the user decides before it is built.

## v9.2 redesign — not built yet, kept for later (2026-11-29; from the 28 Nov code check)
Dropped by the user: P14 ("AI is handling N, you answer N" in Chats), P21 (customer page "+ New bill", city, "Likes" card).
Bug first:
- **P124** Catalogue › Labels returns 400 on load (`/stock/labels/options`, routes/barcodes.py:24). Cause not found from the code; needs a live repro.
Setup / Home
- **P5** Setup step 1: "For a boutique, the AI agent will ask…" line.
- **P7** Setup step 4: "+ Add a person" + 3 default alert switches (today text + link only, FirstSetupWizard.tsx ~336).
- **P8** "All connected" screen after connecting (ConnectStep.tsx ~181 has only "Done, next step").
- **P9** First-day Home: welcome + empty cards (only FinishSetupCard today).
- **P12** Edit Today subtitle "Started from … in setup"; real Renewals box (todayLayout.ts ~94 is a greyed COMING_SOON box).
Search / leads / AI
- **P13** Search filter chips with counts (SearchPanel.tsx, GlobalSearch.tsx).
- **P25** Inbound leads empty state: test it, share link, 3 step cards (InboundLeadsClient.tsx ~867).
- **P43** Couldn't answer: Skip, asker names, "AI said" line (brain/couldnt-answer/page.tsx).
Ads
- **P56** Meta token expired: "Why did this happen?" + "No bookings yet" tile (AdPerformanceTab.tsx ~959).
- **P57** Instant forms: Booked column, what happened to each lead, call-back card.
Reach
- **P65** Step 3 check list: tiles, search, status + Remove, skip Not interested (page.tsx Step 3 is a plain preview table).
- **P66** Step 4: write a new message, waiting-for-Meta state, fixed value into a blank.
- **P69** Sent list: month tiles, In short, follow-up action, scheduled rows with Edit.
Orders / payments / stock
- **P75** Order page: form answers panel, download, correct with a log, balance parts (answers only on FormAnswersTab today).
- **P76** Settings › Payments: refund message on/off; "N items with own rule" count (payments/page.tsx ~289, ~210).
- **P80** Stock count: progress per section, "Done with my section".
- **P82** Scan to bill: keep scanning, beep, torch, count check (ScanBox is single-scan).
- **P83** Expenses: Repair category; "every month" inside the quick-add form.
- **P84** Purchases: count badges on tabs (headerTabs.ts ~63).
Calling
- **P89** Scripts: language, fill-in fields, create from call reviews, undo.
- **P98** Scheduled calls: source chips, telecaller dropdown, Made by.
- **P100** Assignment log: From list, Done by, quick chips.
Settings / app-wide
- **P111** Settings home: one-line summary per row, counts, moved-out footer.
- **P115** Automations: sent this week, fix template, + New, send test, results (AutomationLine.tsx).
- **P117** WhatsApp down: paused counts, fix steps, SMS fallback (WhatsAppDisconnectedBanner.tsx).
- **P120** Developer page: form link, named keys, webhooks per event, activity.
- **P121** Display: "Bigger buttons on phone" (text size only today).
- **P122** Offline on laptop: banner, saved lists, mark results offline, replies waiting.
OTP (the design pack itself parked further OTP changes; kept here at the user's request, 2026-11-29)
- **P86** OTP send & check: message preview, last 3 tests; History: arrived / typed, unblock, place filter (design screens 145, 146). Built already: send a test and check the code; History filters by result / channel / source.
- **P87** OTP setup and misuse rules: only these countries, hide codes from staff, where to ask (screen 147; needs backend).

## Chats media follow-ups (2026-11-29)
- Customer photos/documents are still fetched from WhatsApp only, so they also vanish after about a week; the voice-note copy (migration 353, `services/voice_note_store`) could be widened to them.
- Saved voice notes (`chat-media` bucket) are not removed when a lead or business is deleted; add that to the lead/tenant delete path.
- A voice note whose transcription fails or comes back empty is never saved to the chat at all (`webhook._process_inbound_message_background` returns early); it should still appear as a voice note with no "AI heard" line.

## Boutique QA money bugs — open after the fix (2026-12-01, `6c4226c7`)
Fixed: a failed pay link left a half-made bill that replayed as "Bill saved"; Still to collect missed it; the AI ignored an item's "never offers a discount". Why and how: subsystem-notes "Offline billing" and "AI per item (315)". Glitches 4–11 from the same QA run went to a separate session.
- **Ops, not code: "Astrotamil Pooja" (`82c63194-…`) has live Razorpay keys that Razorpay rejects (401, "Authentication failed").** 0 of its 10 orders ever got a link. Someone with that Razorpay account saves working keys in Settings › Payments; until then New bill › Link shows "Razorpay turned down this shop's keys".
- **Decide: tie Teach & offers offers to items.** Offers are shop-wide free text. The AI only sees an item's NO DISCOUNT / cap when that item is retrieved for the message, so "any offers?" can still repeat "10% off all cotton kurtis". With the default 0% cap a discount offer can never reach a pay link at all. Owner's call: item-scoped offers the link honours, or keep caps as the only rule.
- Not checked in the browser yet: New bill › Link failing, then Cash on the same bill, on the UI test tenant (the pane was on a real client that day).
- Small: a failed link uses up a `D-` number; a link Razorpay made before our timeout stays live 24 h for a deleted order; the 401 text says "keys" to Connect-with-Razorpay shops; no direct test that `create_payment_link` raises `RazorpayKeysRejected` on 401 or `_get_key_id` raises `RazorpayNotSetUp`; if `_drop_unsent_bill`'s own delete fails, that bill's key answers "still being saved" until the page reloads; a cash bill whose `take_payment` fails keeps its quote but no discount log row.

## Brain redesign follow-ups (open, 2026-12-07)

- Look at the live `/dashboard/brain`: controls on the tabs row, and on Test Anril the message field is on screen and the page scrolls with the mouse over the chat. If scrolling is still stuck, check `overscroll-contain` on the transcript in `TestChatShell.tsx`.
- The local Mac frontend (`frontend-local-mac` in `.claude/launch.json`) answers 500: the Supabase URL and key do not reach the middleware, so no local UI check is possible.
- Local backend tests need `backend/.venv/bin/python`; plain `python` on this Mac has no pytest.

