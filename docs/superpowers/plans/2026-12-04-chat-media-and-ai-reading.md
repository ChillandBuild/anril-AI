# Chat media in the inbox + AI reads photos and short documents — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every photo, video, document and voice note on WhatsApp, Instagram and Facebook is kept, viewable and downloadable in the Anril chat (including what the business sends from the phone/Instagram/Facebook apps), and the AI reads photos and PDFs of up to 3 pages, handing everything else to a person.

**Architecture:** A generalised private store (`media_store`) keeps a copy of each file on arrival, in background tasks. One authenticated endpoint serves any file inline or as a download. A small read step (`media_reader`) turns a photo/short PDF into a one-line note plus "question / for the team"; the note is saved on the message (`messages.media_note`) and fed into the unchanged reply engine through `_recent_thread()`. One shared `inbound_media.handle()` applies the same rules on all three channels.

**Tech Stack:** FastAPI, Supabase (Postgres + Storage), Gemini interactions API (`gemini_read_file`, `gemini_speech_to_text`), pdfplumber, httpx; Next.js + Tailwind + lucide-react.

**Spec:** `docs/superpowers/specs/2026-12-03-chat-media-and-ai-reading-design.md`

## Global Constraints

- Customer-facing copy says "Anril", never "Aira".
- Backend tests: `cd backend && PYTHONUTF8=1 python -m pytest` (never bare `pytest`). Frontend: `cd frontend && npm run typecheck && npm run lint`.
- **No git commit without the user's explicit OK; never push.** The "Commit" steps below mean: stage nothing, list the files for the user's commit at the end of each part. Use explicit pathspecs when the user approves.
- Webhook, endpoint, migration and storage-security code is done by the planner (never delegated down); `/security-review` on Part 1's diff.
- Next migration number on origin/main: **366** (checked 2026-12-04; highest is 365). Re-check before writing it.
- Storage cap: `media_store.MAX_BYTES = 50 * 1024 * 1024` (bucket `file_size_limit` 52428800). Files over it are not copied.
- AI read limits: `MAX_READ_PAGES = 3`, `MAX_READ_BYTES = 10 * 1024 * 1024`, readable MIME = `image/jpeg`, `image/png`, `image/webp`, `application/pdf`.
- Fixed lines (exact copy):
  - `HANDOVER_TEXT = "Got it — the team will go through this and reply here.\nநன்றி — எங்கள் குழு இதைப் பார்த்து இங்கே பதிலளிக்கும்."`
  - `VIDEO_TEXT = "We can't watch videos on this chat — please share it as a photo or type your message.\nஇந்த சாட்டில் வீடியோக்களை பார்க்க முடியாது — தயவுசெய்து படமாக அனுப்பவும் அல்லது உங்கள் செய்தியை தட்டச்சு செய்யவும்."`
- Total removal: `voice_note_store.py`, the `/audio` route and `_MEDIA_ACK_TEXT` are deleted, not kept as aliases.

## Review Focus

1. **Echo arrives before Anril's own row is written** (Anril sends on Instagram, Meta's echo lands within ms) → must not show twice. Pinned in Task 6 (`test_echo_of_anril_send_is_not_duplicated_even_if_row_lands_late`).
2. **A customer sends 4 photos in 3 seconds** → 4 notes, exactly one reply. Pinned in Task 9 (`test_burst_of_photos_gets_one_reply`).
3. **A file name with quotes/newlines/path parts** (`../"a\r\nb.pdf`) → download header stays one safe line. Pinned in Task 3 (`test_download_filename_is_sanitised`).
4. **An HTML/SVG file sent as a "document"** → never rendered inline on our domain. Pinned in Task 3 (`test_non_media_types_are_always_attachments`).
5. **Gemini returns prose / bad JSON / times out** → the chat goes to a person, no crash, no AI reply. Pinned in Task 8 (`test_unreadable_answer_means_for_team`).

---

# Part 1 — Media in the inbox

### Task 1: Migration 366

**Files:**
- Create: `backend/supabase/migrations/366_chat_media_all_types.sql`, `backend/supabase/migrations/undo/366_chat_media_all_types_undo.sql`
- Modify: `backend/app/services/entitlements.py:8-12` (add `"ai_read_media"` to `USAGE_METRICS`)

**Interfaces:**
- Produces: `messages.media_note text NULL`, `messages.media_size_bytes bigint NULL`; bucket `chat-media` accepts the types below up to 52428800 bytes; usage metric `ai_read_media`.

- [ ] **Step 1: Write the migration.** Header comment in the house style (why, undo path). Contents:
  - `UPDATE storage.buckets SET file_size_limit = 52428800, allowed_mime_types = ARRAY[...]` where the array is the 353 audio list plus `audio/mp3`, `audio/wav`, `audio/webm`, `audio/x-m4a`, `image/jpeg`, `image/png`, `image/webp`, `image/gif`, `video/mp4`, `video/3gpp`, `video/quicktime`, `application/pdf`, `application/msword`, the four OOXML types and `application/vnd.ms-excel`, `application/vnd.ms-powerpoint` (same list as `routes/media.py:_ALLOWED_MIME_TYPES`), `text/plain`, `text/csv`, `application/octet-stream`.
  - `ALTER TABLE messages ADD COLUMN IF NOT EXISTS media_note text, ADD COLUMN IF NOT EXISTS media_size_bytes bigint;`
  - Re-create `tenant_usage_counters_metric_check` with the live list (`message_sent, ai_reply, call_minute, team_seat_active, storage_gb, ai_call_summary, ai_call_scoring, phone_number, ai_speech_to_text, ai_text_to_speech, private_send_message, agent_reply`) **plus `ai_read_media`**. Track only, no feature_catalog row.
- [ ] **Step 2: Write the undo** (bucket back to 353's values, drop the two columns, constraint without `ai_read_media`).
- [ ] **Step 3: Apply** with Supabase `apply_migration` (name `366_chat_media_all_types`). If declined, tell the user and continue (tests use the fake DB; the live code needs it applied before deploy).
- [ ] **Step 4: Verify:** `select file_size_limit, array_length(allowed_mime_types,1) from storage.buckets where id='chat-media'` → 52428800, ≥30; `information_schema.columns` shows both new columns.

### Task 2: `media_store` replaces `voice_note_store`

**Files:**
- Create: `backend/app/services/media_store.py`
- Delete: `backend/app/services/voice_note_store.py`
- Modify: `backend/app/routes/webhook.py:330-341` (`_transcribe_whatsapp_audio` uses `media_store.save(..., media_type="audio")`)
- Test: rename `backend/tests/test_voice_note_copy.py` → `backend/tests/test_media_store.py` (keep its webhook tests, retarget imports)

**Interfaces:**
- Produces:
  - `BUCKET = "chat-media"`, `MAX_BYTES = 50 * 1024 * 1024`
  - `store_key(message_id: str, index: int = 0) -> str` — `sha256(f"{message_id}:{index}").hexdigest()[:40]`
  - `save(db, tenant_id: str, key: str, data: bytes, mime_type: str | None, media_type: str) -> bool`
  - `load(db, tenant_id: str, key: str, media_type: str) -> bytes | None`
  - Path rule: `voice/{tenant}/{key}` when `media_type == "audio"` (keeps the 25 existing copies playable), else `media/{tenant}/{key}`. Same `^[A-Za-z0-9_-]{1,128}$` check on tenant and key. `save` refuses `len(data) > MAX_BYTES`.
  - `async keep_from_meta(db, tenant_id: str, media_id: str, media_type: str) -> tuple[bytes, str] | None` — `download_media_from_meta(media_id, tenant_id=tenant_id)`, then `save`; returns `(bytes, mime)` or None on any failure (logged, never raises).
  - `async keep_from_url(db, tenant_id: str, url: str, key: str, media_type: str) -> tuple[bytes, str] | None` — https only; httpx GET with 30 s timeout, streamed, aborts past `MAX_BYTES`; mime from the response header (stripped of `;…`); then `save`.

- [ ] **Step 1: Failing tests** in `test_media_store.py`:
  - `test_audio_keeps_the_voice_path` — `save(db,T,"M123",b"OggS","audio/ogg","audio")` → file at `voice/t1/M123`; `load(...,"audio") == b"OggS"`.
  - `test_other_media_go_under_media` — image saved at `media/t1/K1`.
  - `test_another_business_cannot_load_it`, `test_odd_ids_are_refused` (keep existing).
  - `test_too_big_is_not_saved` — `b"x" * (MAX_BYTES + 1)` → False, nothing stored.
  - `test_store_key_is_stable_and_safe` — same input → same 40-char hex; index changes it.
  - `test_keep_from_url_refuses_http` — `http://…` → None, no request made.
  - `test_keep_from_url_aborts_past_cap` (httpx MockTransport streaming > cap) → None.
- [ ] **Step 2: Run** `PYTHONUTF8=1 python -m pytest tests/test_media_store.py -q` → FAIL (module missing).
- [ ] **Step 3: Implement** `media_store.py`; delete `voice_note_store.py`; update the two callers (`webhook.py`, `routes/media.py`). `grep -rn voice_note_store backend/` → no hits.
- [ ] **Step 4: Run** the file plus `tests/test_whatsapp_audio_webhook.py` → PASS.

### Task 3: One endpoint to view and download any file

**Files:**
- Modify: `backend/app/routes/media.py:178-205` (replace `voice_note_audio` with `message_media`)
- Test: rename `backend/tests/test_voice_note_audio.py` → `backend/tests/test_message_media.py`

**Interfaces:**
- Consumes: `media_store.load`, `download_media_from_meta`.
- Produces: `GET /api/v1/leads/{lead_id}/messages/{message_id}/media?download=0|1` → bytes. `/audio` is removed.

Rules: same lead/caller checks as today (404 "File not found"). Selects `media_url,media_type,media_mime_type,media_filename`. `media_url` `store:<key>` → `media_store.load(key)` else 410; `meta:<id>` → `load(id)` else Meta, Meta `HTTPException` → 410 "No longer available — WhatsApp keeps files about a week."; other `media_url` values → 404 (public URLs are rendered directly by the frontend). Headers always: `Cache-Control: private, max-age=3600`, `X-Content-Type-Options: nosniff`. `Content-Disposition`: `attachment` when `download=1` **or** the mime is not `image/(jpeg|png|webp|gif)`, `video/*`, `audio/*`; else `inline`. Filename: `_safe_filename(name: str | None, mime: str) -> str` — keep `[A-Za-z0-9 ._()-]`, collapse the rest to `_`, strip leading dots, max 120 chars, default `file` + extension from `mimetypes.guess_extension`; header uses `filename="..."` plus `filename*=UTF-8''<percent-encoded original>`.

- [ ] **Step 1: Failing tests:** `test_plays_kept_voice_note`, `test_serves_kept_image_inline`, `test_download_sets_attachment_with_real_name`, `test_download_filename_is_sanitised` (`../"a\r\nb.pdf` → header has no `"`/CR/LF/`/` inside the quoted name), `test_non_media_types_are_always_attachments` (`text/html`, `image/svg+xml`, `application/pdf` without `download` → attachment), `test_nosniff_on_every_response`, `test_store_url_without_copy_is_410`, `test_meta_gone_is_410`, `test_other_business_gets_404`, `test_caller_sees_only_assigned_lead`, `test_public_url_rows_are_404`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** `message_media(...)` and `_safe_filename(...)`.
- [ ] **Step 4: Run** → PASS.

### Task 4: WhatsApp inbound keeps every file and its name

**Files:**
- Modify: `backend/app/routes/webhook.py` — media extraction (~1131-1141: capture `media_obj.get("filename")` for documents), inbound insert (~1411-1414: add `media_filename`), `_process_inbound_message_background` (~445: new keep step)
- Test: `backend/tests/test_whatsapp_media_keep.py`

**Interfaces:**
- Consumes: `media_store.keep_from_meta`.
- Produces: `_process_inbound_message_background(..., media_filename: str = "")` new kwarg; at start, for `msg_type in ("image","video","document","sticker")` with `meta_media_id`: `kept = await media_store.keep_from_meta(db, tenant_id, meta_media_id, msg_type)`; when kept, update the row (`meta_message_id = meta_message_id`, tenant) with `media_size_bytes=len(bytes)`. `kept` is held in a local for Part 2.

- [ ] **Step 1: Failing tests:** `test_document_name_is_saved`, `test_photo_copy_is_kept_on_arrival` (patched download → file at `media/T/<media_id>`, row has size), `test_failed_copy_still_leaves_the_message`.
- [ ] **Step 2–4:** run → FAIL, implement, run → PASS (plus `tests/test_deal_webhook.py`, `tests/test_whatsapp_audio_webhook.py`).

### Task 5: Coexistence phone-app echoes carry media

**Files:**
- Modify: `backend/app/routes/webhook.py:1010-1040` (`smb_message_echoes`)
- Test: `backend/tests/test_whatsapp_coexistence_echo_webhook.py`

Rule: accept `text, image, video, audio, document, sticker`; others (incl. `media_placeholder`) skipped as now. Media echo row: `content = caption or f"[{type}]"`, `media_url f"meta:{id}"`, `media_type`, `media_mime_type`, `media_filename` (documents), outbound, `is_ai_generated False`. Then `background_tasks.add_task(media_store.keep_from_meta, db, tenant_id, media_id, type)`.

- [ ] **Step 1: Failing tests:** `test_photo_echo_is_recorded_with_media`, `test_document_echo_keeps_its_name`, `test_media_placeholder_still_skipped`, keep the existing duplicate/no-lead tests.
- [ ] **Step 2–4:** FAIL → implement → PASS.

### Task 6: Instagram and Facebook — attachments and app-sent messages

**Files:**
- Create: `backend/app/services/social_media_messages.py`
- Modify: `backend/app/routes/instagram.py:162-276`, `backend/app/routes/facebook.py:150-250`
- Test: `backend/tests/test_social_media_messages.py`, extend `tests/test_instagram.py`, `tests/test_facebook.py`

**Interfaces:**
- Consumes: `media_store.keep_from_url`, `media_store.store_key`, `gemini_speech_to_text`, `generate_reply`.
- Produces:
  - `ID_FIELD = {"instagram": "meta_message_id", "facebook": "fb_message_id"}`; `USER_FIELD = {"instagram": "ig_user_id", "facebook": "fb_user_id"}`
  - `ECHO_SETTLE_SECONDS = 5`
  - `parse_attachments(message: dict) -> list[dict]` — each `{"media_type", "url", "filename"}`; `image`→`image` (→`sticker` when `payload.sticker_id` present), `video`→`video`, `audio`→`audio`, `file`→`document` (filename from `payload.name` or `payload.title` if any); every other type (share, story_mention, ig_reel, reel, template, fallback, location, product) dropped.
  - `message_rows(*, tenant_id, lead_id, channel, mid, text, attachments, direction) -> list[dict]` — one row per attachment (the first uses `mid`, the n-th `f"{mid}#{n}"`), caption/text on the first row, `content = text or f"[{media_type}]"`, `media_url = f"store:{store_key(mid, n)}"`; a text-only message gives one plain row.
  - `async keep_rows(db, tenant_id, rows: list[dict], attachments: list[dict]) -> list[tuple[dict, bytes | None, str]]` — downloads each attachment now (Meta's CDN URLs expire), updates `media_mime_type`/`media_size_bytes` on the row; returns `(row, bytes or None, mime)`.
  - `async record_echo(db, tenant_id, channel: str, recipient_id: str, message: dict) -> None` — `await asyncio.sleep(ECHO_SETTLE_SECONDS)`; skip when a row with `ID_FIELD[channel] == mid` exists (Anril sent it); find lead by `USER_FIELD[channel] == recipient_id` (none → log, drop); insert `message_rows(direction="outbound")`, `is_ai_generated False`; `keep_rows`. Never replies, never touches conversation state.
  - `async handle_inbound_attachments(db, tenant_id, channel, lead_id, sender_id, rows_kept) -> None` — Part 1 behaviour: audio with bytes → `gemini_speech_to_text`, `meter(..., "ai_speech_to_text")`, set row content to the transcript, then (only if `ai_replies_allowed_for_lead`) `generate_reply(lead_id=…, message=transcript, channel=channel, ig_user_id|fb_user_id=sender_id)`. Other media: no reply (Part 2 replaces this).

Route changes: echoes (`is_echo`) no longer `continue`; they schedule `record_echo(…, recipient_id=event["recipient"]["id"], message)` as a background task. Inbound: the skip at `not text` becomes `not text and not parse_attachments(message)`. Media messages insert via `message_rows`, dedupe on the first `mid` as today, then a background task runs `keep_rows` → `handle_inbound_attachments`; text-only path unchanged. Same in both files. Before implementing, `grep -rn "send_instagram\|send_facebook" backend/app` and confirm each send stores its mid in `ID_FIELD` (today: `ai_reply.py:2431/2435→2562`, `leads.py:803/812/1656/1667`); any send that doesn't is fixed in this task.

- [ ] **Step 1: Failing tests:** `test_parse_maps_types_and_drops_shares`, `test_sticker_detected`, `test_two_photos_make_two_rows`, `test_ig_photo_without_text_is_stored_and_kept`, `test_fb_file_keeps_its_name`, `test_ig_voice_note_is_transcribed_and_answered`, `test_ig_app_echo_is_saved_as_outbound`, `test_echo_of_anril_send_is_not_duplicated_even_if_row_lands_late` (row inserted during the settle sleep → no new row), `test_echo_never_triggers_a_reply`, `test_echo_for_unknown_recipient_is_dropped`, `test_expired_cdn_url_still_leaves_the_message`.
- [ ] **Step 2–4:** FAIL → implement → PASS, plus `tests/test_instagram.py tests/test_facebook.py tests/test_meta_shared_webhook.py`.

### Task 7: Chat bubbles — view, play, download

**Files:**
- Create: `frontend/components/chats/MediaBubble.tsx` (moved out of `chat-thread.tsx`, rewritten), `frontend/components/chats/MediaViewer.tsx`, `frontend/lib/useMessageMedia.ts`
- Modify: `frontend/components/chat-thread.tsx:53-126,180-188` (remove old `MediaBubble`, render the new one for every channel/direction), `frontend/components/chats/VoiceNote.tsx` (`/media` URL, Download button), `frontend/lib/api.ts:340-360` (`media_note?: string | null; media_size_bytes?: number | null;`)

**Interfaces:**
- Consumes: Task 3 endpoint.
- Produces:
  - `mediaUrl(leadId: string, messageId: string, download?: boolean): string`
  - `useMessageMedia(leadId, messageId, enabled: boolean): { src: string | null; error: string | null; loading: boolean }` — authenticated fetch → object URL, revoked on unmount; error text from the API `detail`.
  - `downloadMessageMedia(leadId, messageId, filename: string): Promise<void>` — fetch with `download=1`, save via a temporary `<a download>`.
  - `<MediaBubble msg onDark />`, `<MediaViewer src alt filename onClose onDownload />`.

Design (from the spec, section 1.4): photo thumbnail max 260 px wide keeping its ratio, rounded-xl, click → full-screen viewer (black/90 backdrop, Esc + backdrop click close, Download + close buttons top-right, focus trapped); video poster with centred play button, plays inline with native controls, Download icon top-right; document card (type badge PDF red / Word blue / Excel green / other grey, one-line ellipsised name, "PDF · 340 KB", Download button; PDFs also "Open" in a new tab via object URL); sticker 120 px, no bubble background; gone (410) → same card shape muted, "No longer available"; loading shimmer sized like the final bubble. Fetch only when the bubble enters the viewport (`IntersectionObserver`, rootMargin 200px). `media_url` starting `http` (catalogue/bill sends) → used directly as `src`/link, no fetch. `media_note` (Part 2) renders under the file as muted "What Anril saw: …" — wire the slot now, it is empty until Part 2. Phone: viewer full-screen, Download stays reachable.

- [ ] **Step 1:** Implement the hook and helpers, then the components.
- [ ] **Step 2: Run** `cd frontend && npm run typecheck && npm run lint` → 0 errors.
- [ ] **Step 3: UI QA** in the built-in browser against `bash scripts/dev-backend.sh` + frontend with `NEXT_PUBLIC_API_URL=http://localhost:8000`, on a kelirsm chat with a photo, PDF, voice note and an expired file: screenshots desktop + mobile preset; check console clean, Download saves the real name.

### Task 7b: Buttons and banner pictures Anril sends show in the chat (added 2026-12-04 at the user's request)

Today the shop welcome (banner photo + View catalogue / My orders / Talk to us), "Here's our shop" (Open shop link) and every other button/list message are saved as plain text only — `messages` has no place for buttons, and ~10 callers insert their own rows after `meta_cloud` sends. Fix centrally, no caller changes:

**Files:**
- Migration 366 (Task 1) also creates `whatsapp_sent_cards (meta_message_id text PRIMARY KEY, tenant_id uuid NOT NULL, card jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now())`, RLS on, no policies (server only), index on `(tenant_id, created_at)`.
- Modify: `backend/app/services/meta_cloud.py` — `_remember_card(tenant_id: str | None, resp: dict, card: dict) -> None` (best effort, never raises; skips when no tenant or no wamid) called after a successful `send_interactive_buttons`, `send_cta_url_message`, `send_list_message`, `send_flow_message`, `send_catalog_message`.
- Modify: `backend/app/routes/leads.py` — both message-list reads (`get_lead_messages` ~1294 and the conversation read ~1306) attach `card` to outbound rows via `attach_cards(db, tenant_id, rows) -> list[dict]` (new, in `backend/app/services/sent_cards.py`, one `in_` query per 200 ids).
- Modify: `frontend/lib/api.ts` (`card?: SentCard | null`), create `frontend/components/chats/SentCard.tsx`, render it in `MessageBubble`.
- Test: `backend/tests/test_sent_cards.py`.

Card shape: `{"kind": "buttons"|"cta"|"list"|"flow"|"catalog", "header_image": url|None, "header_text": str|None, "footer": str|None, "buttons": [title, ...], "list_button": str|None, "rows": [title, ...], "cta_label": str|None}` — no URLs other than the header image (the shop link carries the customer's token; the inbox shows the label only, not a clickable link).

UI (WhatsApp-like, inside the same bubble): header picture on top, full bubble width, rounded top corners, max-h 220 px object-cover; text; footer muted; then each button as its own full-width row under a hairline, centred label in the bubble's accent colour (reply buttons with a ↩ icon, CTA with an external-link icon, list with a ☰ icon and "N options" that expands to the row titles). Not clickable. Older messages (before this change) stay text-only — nothing to backfill.

- [ ] **Step 1: Failing tests:** `test_buttons_send_remembers_card_with_banner`, `test_cta_card_has_label_not_url`, `test_list_card_keeps_row_titles`, `test_failed_send_remembers_nothing`, `test_no_tenant_remembers_nothing`, `test_attach_cards_only_same_tenant`.
- [ ] **Step 2–4:** FAIL → implement → PASS; frontend typecheck + lint; UI QA on Keerthi's kelirsm chat after sending "Hi" from a test phone (shop welcome shows banner + 3 buttons).

### Part 1 close

- [ ] Full backend suite `PYTHONUTF8=1 python -m pytest -q` → green; `/code-review` on the diff; `/simplify`; `/security-review` (webhooks + endpoint + storage); update `.agents/context/subsystem-notes.md` "WhatsApp Business App Coexistence" (media now echoed) and add a short "Chat media" block (store paths, 50 MB cap, endpoint rules, echo settle). Show the file list; wait for the user's commit OK.

---

# Part 2 — The AI reads photos and short documents

### Task 8: `media_reader`

**Files:**
- Create: `backend/app/services/media_reader.py`
- Test: `backend/tests/test_media_reader.py`

**Interfaces:**
- Consumes: `gemini_read_file`, `ai_reply._resolve_reply_model`, `entitlements.meter`.
- Produces:
  - Constants `HANDOVER_TEXT`, `VIDEO_TEXT` (exact copy above), `MAX_READ_PAGES`, `MAX_READ_BYTES`, `READABLE_MIME`.
  - `pdf_pages(data: bytes) -> int | None` (pdfplumber; None when unreadable)
  - `decide(media_type: str, mime: str, data: bytes | None, photo_handover_on: bool) -> Literal["read", "handover", "video", "ignore"]`:
    sticker → ignore; video → video; image with `photo_handover_on` → handover; no bytes → handover; `len(data) > MAX_READ_BYTES` → handover; mime not in `READABLE_MIME` → handover; PDF with `pdf_pages` None or > 3 → handover; else read.
  - `@dataclass MediaRead: note: str; kind: Literal["question", "for_team"]`
  - `async read(db, tenant_id: str, data: bytes, mime: str, caption: str, business: str) -> MediaRead` — one `gemini_read_file(..., model=_provider_and_native_model(_resolve_reply_model(tenant_id))[1], purpose="read_chat_media", max_tokens=400)` (native name, e.g. `gemini-3.1-flash-lite`); instruction asks for JSON `{"note": "...", "kind": "question"|"for_team"}`, note ≤ 200 chars, names `business` and explains the two kinds with the spec's examples (question: a screenshot of an error, "is this the right size?"; for the team: ID proof, filled form, payment screenshot, papers for management). `meter(db, tenant_id, "ai_read_media")`. Any exception / no JSON / bad `kind` → `MediaRead(note="", kind="for_team")`. Note trimmed to 200 chars.

- [ ] **Step 1: Failing tests:** `test_decide_table` (one assert per row of spec 2.1, incl. 4-page PDF → handover, 3-page → read, docx → handover, 11 MB photo → handover), `test_pdf_pages_counts` (a tiny hand-written N-page PDF builder in the test file — pypdf is not installed; garbage bytes → None), `test_read_parses_json`, `test_unreadable_answer_means_for_team` (prose, bad kind, raised exception), `test_read_meters_once`.
- [ ] **Step 2–4:** FAIL → implement → PASS.

### Task 9: `inbound_media.handle` and the note in the thread

**Files:**
- Create: `backend/app/services/inbound_media.py`
- Modify: `backend/app/services/ai_reply.py:455-465` (`_recent_thread`), `backend/app/services/handover_triggers.py:15-19`
- Test: `backend/tests/test_inbound_media.py`, `backend/tests/test_recent_thread_media_note.py`

**Interfaces:**
- Consumes: Task 8; `_trigger_chat_escalation`, `get_inbox_config`, `first_owner`, `REASONS`.
- Produces:
  - `REASONS["J"] = "Customer sent a file for the team"`; `file_handover_allowed(cfg: dict, channel: str) -> bool` — `cfg.get("enabled") and channel in cfg.get("channels", [])` (no trigger tick needed: the owner asked for every such file to reach a person).
  - `_recent_thread` selects `media_note,media_type` too and, when `media_note` is set, returns content `f"{content}\n[{label}: {media_note}]"` with label `Photo` for image, `PDF` for document.
  - `async handle(db, tenant_id: str, lead_id: str, channel: str, row_id: str, media_type: str, mime: str, data: bytes | None, caption: str, send_text: Callable[[str], Awaitable[str | None]], reply: Callable[[str], Awaitable[None]]) -> None`:
    1. `note_lead_message(db, tenant_id, lead_id)`.
    2. If not `ai_replies_allowed_for_lead(db, tenant_id, channel, lead_id)` → only the photo-setting handover (today's `_photo_handover` rule) and stop.
    3. `photo_on = should_escalate_to_inbox(cfg, "I", channel)`; `action = media_reader.decide(...)`.
    4. `ignore` → stop. `video` → send `VIDEO_TEXT` (6 h dedupe), hand over (J). `handover` → hand over (`I` if it's the photo setting, else J), send `HANDOVER_TEXT` (6 h dedupe).
    5. `read` → `r = await media_reader.read(...)`; save `media_note = r.note` on the row; **burst rule**: if a newer inbound row exists for the lead (`created_at` > this row's) → stop (the newest one answers). `for_team` → hand over (J) + `HANDOVER_TEXT` (dedupe). `question` → `await reply((caption + "\n" if caption else "") + f"[{label}: {r.note}]")`.
    - Sent fixed lines are inserted as outbound rows, `reply_source "automation"`, `is_ai_generated False`, dedupe = same content to that lead in the last 6 h (as today).

- [ ] **Step 1: Failing tests:** one per action path (`test_sticker_gets_nothing`, `test_video_gets_video_line_and_handover`, `test_long_pdf_gets_handover_line_not_read` (reader not called), `test_word_file_not_read`, `test_photo_setting_on_hands_over_without_reading`, `test_question_photo_is_answered_with_note`, `test_for_team_photo_hands_over`, `test_ai_off_sends_nothing`, `test_handover_line_once_per_6h`, `test_burst_of_photos_gets_one_reply` (3 rows, only the newest calls `reply`), `test_note_saved_on_row`), plus `test_recent_thread_appends_note`.
- [ ] **Step 2–4:** FAIL → implement → PASS.

### Task 10: Wire all three channels; remove the old ack

**Files:**
- Modify: `backend/app/routes/webhook.py` — delete `_MEDIA_ACK_TEXT`/`_MEDIA_ACK_DEDUPE_HOURS` and the `elif msg_type in ("image","document","video","sticker")` branch (~625-660); route image/document/video/sticker **with or without caption** (remove them from the text-like tuple at ~513) to `inbound_media.handle` using the bytes kept in Task 4 (if not kept, `data=None` → handover); `_photo_handover` folded into `handle` and deleted.
- Modify: `backend/app/services/social_media_messages.py` — `handle_inbound_attachments` calls `inbound_media.handle` for non-audio rows.
- Test: update `tests/test_deal_webhook.py` / any test asserting the old ack (grep `can't read files`), extend `tests/test_social_media_messages.py`.

`send_text`: WhatsApp → `send_whatsapp(phone, text, tenant_id, phone_number_id)`; Instagram → `send_instagram(sender_id, text, tenant_id)`; Facebook → `send_facebook(...)`. `reply`: the channel's existing `generate_reply(...)` call with `message=` the passed text (WhatsApp keeps `inbound_media_type`, `meta_message_id`).

- [ ] **Step 1: Failing tests:** `test_wa_captioned_photo_is_read_not_sent_as_text`, `test_wa_video_gets_video_line`, `test_ig_photo_question_answered`, `test_fb_long_pdf_handed_over`; `grep -rn "can't read files" backend/` → no hits.
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite green.

### Task 11: "What Anril saw" + close

**Files:** `frontend/components/chats/MediaBubble.tsx` (note slot from Task 7 shows `msg.media_note`), `.agents/context/subsystem-notes.md` (Chat media block: read rules, 3-page gate, burst rule, reason J), `docs/whatsapp-master-prompt.md` only if `_recent_thread` change needs a line there.

- [ ] typecheck + lint; UI QA screenshot of a read photo with its note; `/code-review`, `/simplify`, `/security-review` on Part 2; `superpowers:verification-before-completion`; `git fetch` + `HEAD..origin/main` check on touched files; show the file list and wait for the user's commit OK.
