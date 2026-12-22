# Aira AI — Stack, Configuration, & Invariants

## Technology Stack
| Layer | Tech | Location |
|---|---|---|
| Backend | FastAPI, Python 3.11+, Pydantic v2 | backend/app/ |
| DB | Supabase (PostgreSQL + Realtime) | — |
| Frontend | Next.js 14 App Router, TypeScript, Tailwind | frontend/app/dashboard/ |
| AI | Gemini only (2026-11-10). Replies: per-tenant `ai_reply_model`, one of `google/gemini-3.1-flash-lite` (default) or `google/gemini-3.5-flash-lite`, with one retry on the other model when Google fails; Gemini 3.1 Flash-Lite for STT, doc digitization, call analysis, scoring, compaction, tuning; Gemini TTS for voice replies; Jina for knowledge-search embeddings | services/ai_reply.py, services/gemini_client.py, services/embeddings.py |
| WhatsApp | Meta Cloud API Direct | — |
| Voice | TeleCMI click-to-call + recording | services/telecmi_client.py |
| Payments | Razorpay Payment Links API | services/payment_razorpay.py |
| Scheduler | Procrastinate 3.10 task queue (Postgres schema `procrastinate`, worker inside the web process) | app/queue/ (tasks.py, safety.py, status.py), app/main.py lifespan |
| Cache | In-process prompt cache (60s TTL) | ai_reply.py:_prompt_cache |

## Provider Decisions (Locked)
- **WhatsApp**: Meta Cloud API Direct.
- **Voice**: TeleCMI (click-to-call + recording).
- **AI providers (updated 2026-11-10)**: Gemini is the only LLM provider; the Sarvam, OpenAI and Groq chat clients were deleted. WhatsApp and companion replies run on the tenant's `ai_reply_model`: `google/gemini-3.1-flash-lite` (`DEFAULT_REPLY_MODEL`, used when none or a removed model is stored) or `google/gemini-3.5-flash-lite`. On a 429, 5xx or network error the call is retried once on the other model with the same key (`ai_reply._gemini_call`); a 4xx (bad key, bad request) is not retried, and a Playground model pick never falls back. Both settings PATCH routes reject any other model id. STT, doc digitization, call evaluation, scoring, compaction and tuning run on Gemini 3.1 Flash-Lite; voice-reply TTS on Gemini; knowledge embeddings on Jina. Every provider key is strictly per-tenant (see subsystem-notes) — never add a platform-key fallback. Old `sarvam_api_key` / `openai_api_key` / `groq_api_key` rows may still sit in `app_settings` (unused, still masked as secrets).
- **Payments**: Razorpay (Payment Links API — no SDK, direct httpx/httpx-async calls).
  Two ways a tenant connects (added 2026-10-30): pasted keys (`razorpay_key_id/_secret/_webhook_secret`,
  webhook `/api/v1/intake/razorpay-webhook`) or **Connect with Razorpay** OAuth
  (`services/razorpay_oauth.py`, tokens in `razorpay_oauth_*` rows, OAuth wins when both exist).
  OAuth uses one partner app for every tenant, like Meta: Render env `RAZORPAY_OAUTH_CLIENT_ID`,
  `_CLIENT_SECRET`, `_REDIRECT_URI` (frontend `/dashboard/settings/razorpay-callback`),
  `_WEBHOOK_SECRET`, `_MODE` (test|live). The app's single webhook is
  `/api/v1/intake/razorpay-oauth-webhook`, routed by payload `account_id`. Plan: docs/plans/2026-10-30-razorpay-oauth.md.

## Production Configs
- **Supabase Project ID**: `ayftynkgmfkaqmmnlmoc`
- **Supabase Region**: `ap-northeast-1`
- **WhatsApp Business Account (WABA) ID**: `meta_waba_id = 994218516456571`
- **Backend Production URL**: `https://aira-ai-5tfr.onrender.com`
- **WhatsApp Webhook URL**: `https://aira-ai-5tfr.onrender.com/webhook/whatsapp`
- **Instagram Webhook URL**: `https://aira-ai-5tfr.onrender.com/webhook/instagram` (shared — preferred). The legacy `/webhook/instagram/{tenant_id}` form still works but serves only that one tenant.
- **Facebook Webhook URL**: `https://aira-ai-5tfr.onrender.com/webhook/facebook` (shared — preferred). Legacy `/webhook/facebook/{tenant_id}` likewise.

### The Meta app — one app for every client
There is exactly **one** Meta app for all tenants. It belongs to the **Bloom Matrix** account and
holds the approved WhatsApp messaging + management permissions. Its id and secret live **only** in
Render env (`META_APP_ID`, `META_APP_SECRET`, `META_VERIFY_TOKEN`) — never per tenant, never in the
repo.
- **Production Meta App ID**: `2225044871604460` (Bloom Matrix)
- **The callback URL + verify token are app-level and now register themselves.**
  `services/meta_app_webhooks.py` calls `POST /{app-id}/subscriptions` with the shared
  tenant-agnostic URLs; it runs on every channel activation and on demand via
  `POST /api/v1/settings/webhook-subscriptions/sync`. Nothing per-client configures them
  because there is nothing per-client about them — one URL and one token serve every tenant.
  The verify token resolves from `META_VERIFY_TOKEN`, falling back to any tenant's stored
  copy (this deployment has the tenants' copies but not the env var).
- Onboarding a client adds **no** Render env var. Client-specific values (`meta_waba_id`,
  `meta_phone_number_id`, `meta_access_token`, `{facebook,instagram}_page_id`,
  `{facebook,instagram}_access_token`) are written per tenant into `app_settings` by Embedded
  Signup.
- Configuring a channel in any **other** Meta app silently breaks it: Meta signs each payload with
  the App Secret of the app owning the subscription, so every event fails verification and is
  dropped. `activate_channel` now refuses a token whose `debug_token` app id differs from
  `META_APP_ID`, and a signature rejection logs the secret's fingerprint — see
  [subsystem-notes](subsystem-notes.md#meta-webhook-signature-verification--which-apps-secret-signs-what-2026-08-30).
- **Rotating `META_APP_SECRET` does not reach existing tenants.** `_save_shared_meta_app_credentials()`
  copies it into `app_settings` only at connect time, and `get_setting` has no env fallback. Rotating
  it requires re-writing every tenant's row or every already-onboarded client breaks.
- **Telegram Webhook URL**: `https://aira-ai-5tfr.onrender.com/webhook/telegram/{tenant_id}`
- **One shared Gemini key, live + testing (2026-11-19).** Every tenant's `app_settings.gemini_api_key` is the same prepaid key (AI Studio key "anril AI", project `gen-lang-client-0456244094`, auto-reload off, no spend cap). Live replies and companion/eval testing bill to it: in Nov 2026 testing was ~87% of spend, the balance went negative on 2026-11-18 (~20:47 IST) and every live AI reply failed with 402 until a top-up. Before a heavy eval, check the balance and estimate the spend. `tenant_token_usage` undercounts (embeddings in `memory_embed.py` aren't logged; `eval_companion.py` logs as `companion_reply`), so treat it as a floor. Prem declined a separate testing key (2026-11-19).

## Hard Invariants (Never Break)
1. **Lead Score**: Always an integer 0–10 (0 = "Not Interested" / segment D floor, migration 164). Was 1–10 before 2026-08; corrected 2026-09-22 to match the live DB CHECK and `scoring_engine.py` — see AUDIT-2026-09.md finding C1.
2. **Segments**: A=Hot, B=Warm, C=Cold, D=Disqualified. Labels are immutable.
3. **WhatsApp Window**: 24h session window — approved templates only outside window.
4. **Segment Export**: All segment list routes must resolve: `GET /api/v1/leads?segment=A&format=csv`.
5. **Call Recordings**: Uploaded to Supabase Storage only, never saved to local disk.
6. **Multi-Tenancy & Security**: Isolation enforced at DB level (RLS policies) and app-layer (`get_tenant_and_role()`). All public tables have RLS enabled (migration 114). `anon` role EXECUTE privilege is revoked on definer functions.
7. **Broadcast Gate**: Bulk-send endpoint rejects leads with null `opt_in_source`.
8. **Template Submissions**: Meta API template submissions must use `meta_waba_id` (not `meta_phone_number_id`).
9. **Signature Checks**: WhatsApp webhooks must verify `X-Hub-Signature-256` before processing (returns 200 but drops invalid signature calls).
10. **Pipeline Independence**: `call_status` (telecalling outcomes) is orthogonal to lead `segment`. Voice outcomes do NOT write segment labels.
11. **DNC/Opt-Out**: DNC is lead-level (`do_not_call`), NOT a `call_logs.outcome` constraint. Voice opt-out sets `do_not_call`. Text opt-out sets `opted_out`.
12. **Admin Exclusion**: Owner/Admin filtered from all telecaller metrics (attendance, shift tracking, leaderboards, timeline metrics). Frontend Leaderboard filters admin via `callerIds` set. Profile page resolves admin card using `useAuthRole()`.

## Core Configuration Panels
- **InboxConfigPanel**: Chat escalation toggle on/off per behavioral triggers (A/B/C/D/F). Escales are trigger-only; handovers land `UNASSIGNED` in a shared pool.
- **TelecallingConfigPanel**: Auto-assign, per-segment routing (A/B/C/D), channels, contact recycling configurations, and shift hour limits.

## File Map & Routing Guidelines
- WhatsApp/Meta: [routes/webhook.py](../../backend/app/routes/webhook.py), [services/meta_cloud.py](../../backend/app/services/meta_cloud.py), [services/outbound_router.py](../../backend/app/services/outbound_router.py)
- Voice/Telecalling: [routes/calls.py](../../backend/app/routes/calls.py), [services/telecmi_client.py](../../backend/app/services/telecmi_client.py), [services/call_ai_pipeline.py](../../backend/app/services/call_ai_pipeline.py), [services/call_wrapup.py](../../backend/app/services/call_wrapup.py)
- Reassignment/Round-Robin: [services/assignment.py](../../backend/app/services/assignment.py), [routes/assignment_log.py](../../backend/app/routes/assignment_log.py), [main.py (scheduler sweeps)](../../backend/app/main.py)
- Upload/Scripts/Recycler: [routes/telecalling_upload.py](../../backend/app/routes/telecalling_upload.py), [routes/call_scripts.py](../../backend/app/routes/call_scripts.py), [services/contact_recycler.py](../../backend/app/services/contact_recycler.py)
- Leads & Scoring: [routes/leads.py](../../backend/app/routes/leads.py), [services/scoring_engine.py](../../backend/app/services/scoring_engine.py)
- Incidents: [routes/numbers.py](../../backend/app/routes/numbers.py), [services/failover.py](../../backend/app/services/failover.py), [routes/incidents.py](../../backend/app/routes/incidents.py)
- Broadcasts/Templates: [routes/upload.py](../../backend/app/routes/upload.py), [services/broadcast_executor.py](../../backend/app/services/broadcast_executor.py), [routes/templates.py](../../backend/app/routes/templates.py)
- Settings & Health: [routes/app_settings.py](../../backend/app/routes/app_settings.py)

## Running the Backend Tests
- `cd backend && python -m pytest`, run from `backend/`, not the repo root. 4403 tests as of 2026-10-17.
- Bare `pytest` fails at collection with `ModuleNotFoundError: No module named 'app'`: several test modules import `app.*` without adding the backend dir to `sys.path`. `python -m` puts the cwd on `sys.path`.
- Windows: run `PYTHONUTF8=1 python -m pytest`. `test_anril_rename_copy` reads every backend file and fails under the default cp1252 encoding.
- Splitting the run into parallel parts: never pass long lists of test files. pytest rescans the whole `tests` folder for each name, so ~195 names sat 14 minutes on Windows without starting (2026-12-21). Pass `tests` once and drop the other parts' files in a `pytest_ignore_collect` plugin.
- Windows baseline (checked 2026-12-01 on untouched HEAD and again after `6c4226c7`): the full run is not fully green on this machine and none of it is app code. 6 errors in `test_business_bills.py::test_bad_pictures_are_refused` and `test_voice_campaigns_routes.py::test_bad_recordings_refused` (parametrize ids hold raw file bytes; `PYTEST_CURRENT_TEST` passes Windows' 32,767-char env limit). 3 failures in `test_companion_kb_filetypes` (CRLF round-trip). Flaky, pass when run alone: `test_companion_kb_helper` hung-call kill (psutil), `test_companion_app_data_log`, `test_team_leader_scope`, `test_bill_upi_qr`. With the repo-root `.venv`, also 13 collection errors in `tests/*mcp*` (`No module named 'mcp'`; add `--ignore-glob="tests/*mcp*"`). A worktree has no `backend/.env`: pass `SUPABASE_URL=https://example.supabase.co SUPABASE_SERVICE_KEY=test`. Anything beyond this list is real.
- Tests cannot reach the network (2026-11-26): `conftest._no_real_network` refuses every real httpx call at once and zeroes both retry waits (ours in `db/supabase.py` and postgrest's own). `httpx.ConnectError: tests never reach the network: fake this call` in a new test means it reached the real Supabase client or an outside API: patch that call with a fake. Why: 301 tests read `app_settings` through the real client; on CI each read retried against `dummy.supabase.co` and the run took 4.5 hours (10 minutes until supabase/postgrest 2.34.0 on 2026-11-03 started retrying failed GETs with 1 s + 2 s + 4 s sleeps; CI installs the newest, the Mac venv had 2.31.0, so the Mac never showed it), and on a laptop they reached the live database. Full suite: about 70 s on the Mac.
- **The live server is Python 3.11.9 (`render.yaml`, `backend/.python-version`); GitHub tests on 3.13, the Windows venv is 3.12.** Newer f-strings (the same quote or a backslash inside `{...}`) pass every test and then stop the live server from starting: a deploy failed on 2026-12-22, the old version kept running. Before pushing backend code, compile `app/` with 3.11: `py -3.11 -m compileall -q -f backend/app`.
- GitHub runs the tests on Python 3.13 with the newest packages; the Mac venv is Python 3.11 with older ones (2026-11-27). A test that is red only on GitHub: copy GitHub's setup before guessing. `uv venv --python 3.13 <dir>`, then `uv pip install --python <dir>/bin/python -r requirements.txt pytest pytest-mock pytest-asyncio`, and run `<dir>/bin/python -m pytest` from `backend/` with `SUPABASE_URL=https://dummy.supabase.co SUPABASE_SERVICE_KEY=dummy`. Known difference: on 3.13 `await asyncio.to_thread(...)` gives other tasks no turn when the thread job has already finished (3.11 always gave one). With an instant fake database a side task started with `asyncio.create_task` can then be cancelled before it starts; the `test_companion_kb_search.py` fixture gives that turn with `await asyncio.sleep(0)`. The live app should not be affected (reasoned, not measured): a real database call takes milliseconds, so it is not already finished when it is awaited.
- Mac venv (2026-11-27): `backend/.venv` is made by uv (Python 3.11) and has no pip, and bare `python` is not on PATH. Install with `cd backend && uv pip install --python .venv/bin/python -r requirements.txt` (`--dry-run` first); run tests with `.venv/bin/python -m pytest` (~65 s). A `ModuleNotFoundError` only on the Mac is usually venv drift from requirements.txt (fpdf2 was missing once): dry-run the install before suspecting the code. A failure on 100% of GitHub runs is a version difference, not a timing race; a simulated stand-in for 3.13 is not proof.
