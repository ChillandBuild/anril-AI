# Chat media in the inbox + AI reads photos and short documents — design

Date: 2026-12-03. Status: approved 2026-12-04.

## What the user asked for

1. Messages the business sends **outside Anril** show up in the Anril chat: from the Instagram app,
   from the Facebook Page inbox, and from the WhatsApp Business phone app on coexistence numbers —
   text **and** photos/files.
2. Every voice note, photo, video and document a lead sends on **WhatsApp, Instagram and Facebook**
   can be viewed or played in Anril and **downloaded**, like a WhatsApp chat. They must not expire.
3. The AI reads **photos** and **documents up to 3 pages**:
   - if the file is a question ("is this the right size?", a screenshot of an error) → it answers;
   - if it is something for the team (ID proof, a filled form, a payment screenshot, papers for
     management, like Gayathri's chat) → it says "Got it, the team will go through this" and hands
     the chat to a person.
4. The AI **never reads videos or documents over 3 pages** (cost). Instead:
   - video → fixed reply (below) + hand to a person;
   - document over 3 pages, Word, Excel, PowerPoint → "Got it, the team will go through this" +
     hand to a person, who opens it in Anril.

Approach chosen: **A — read first, then reply** (approved 2026-12-03).

## How it works today (verified)

| Area | Today | File |
|---|---|---|
| WhatsApp inbound media | Saved as a reference `meta:<id>`; WhatsApp deletes it after ~1 week. Only voice notes get a copy (migration 353). | `routes/webhook.py` |
| Showing media | Grey placeholders; the document "Download" icon does nothing. Only voice notes play. | `components/chat-thread.tsx` `MediaBubble` |
| Serving media | Only `GET /{lead}/messages/{id}/audio`. | `routes/media.py:178` |
| Instagram | App-sent messages (`is_echo`) dropped; any message without text (photo, voice, file) dropped. | `routes/instagram.py:162,179` |
| Facebook | Same as Instagram. | `routes/facebook.py:153,179` |
| Coexistence echoes | Text only; media skipped. | `routes/webhook.py` `smb_message_echoes` |
| AI on media | Never reads it. Sends "We can't read files or photos…" (EN + Tamil), once per 6 h. | `routes/webhook.py:36,614-660` |
| Document file name | Not stored for inbound WhatsApp documents. | `routes/webhook.py` media extraction |

## Design

The work ships in **two parts**. Part 1 is useful on its own and part 2 depends on it (the team needs
to open the files the AI hands over).

### Part 1 — Media in the inbox

**1.1 Keep our own copy of every file, on arrival.**
- Generalise `services/voice_note_store.py` into `services/media_store.py`: `save(db, tenant_id,
  key, data, mime)` / `load(...)`. Voice notes keep their existing path `voice/{tenant}/{media_id}`
  so the 25 copies already saved still play; everything else goes to `media/{tenant}/{key}`.
- New migration: widen the private `chat-media` bucket's allowed types to images, video, PDF and
  Office/text documents (the same list `routes/media.py` allows for sending), and raise its size
  limit. **Size cap to confirm at plan time** against the Supabase project's global upload limit
  (50 MB on most plans). Files over the cap are not copied; they stay a WhatsApp reference and show
  "Open within a week" until WhatsApp deletes them.
- Saved **in the background** after the message row is written, so the webhook still answers Meta
  fast. A failed save is logged and the message still shows (falls back to the Meta copy).
- WhatsApp: `media_url` stays `meta:<media_id>` (unchanged), the copy is keyed by media id.
- Instagram / Facebook: their attachment links are short-lived CDN URLs, so the file is downloaded
  straight away. `media_url = "store:<key>"` where key = a hash of the message id + attachment index
  (IG/FB message ids are too long and contain characters the store's key check rejects).

**1.2 One endpoint to view and download any file.**
- `GET /{lead_id}/messages/{message_id}/media` — same access checks as today's audio endpoint
  (`conversations.view`, tenant match, a caller only sees their assigned leads). Serves our copy,
  else falls back to WhatsApp, else 410 "No longer available".
- `?download=1` adds `Content-Disposition: attachment; filename="<real name>"` (name sanitised).
- The old `/audio` route stays as a thin alias so the voice-note player keeps working, then is
  removed in the same change once the frontend uses `/media` (total removal, no leftovers).
- Response headers: `X-Content-Type-Options: nosniff`; images/video/audio served inline, every other
  type (PDF, Office, text) always as an attachment, so a file a customer sent can never run as a
  page on our domain.

**1.3 Store what the bubble needs.** Inbound WhatsApp documents save `media_filename`; IG/FB rows save
`media_type`, `media_mime_type`, `media_filename` (when Meta gives one) and the size. A new column
`media_size_bytes` (nullable) lets the document card show "PDF · 2 pages · 340 KB".

**1.4 The chat bubbles (frontend, `chat-thread.tsx` `MediaBubble`).** Modelled on WhatsApp Web:
- **Photo** — the real thumbnail in the bubble (rounded, max ~260 px wide, keeps its shape), caption
  under it. Click → full-screen viewer (dark backdrop, Esc / click-out to close) with **Download**.
- **Video** — a poster frame with a play button; click plays inline with native controls;
  **Download** in the bubble's corner.
- **Document** — a card: file-type badge (PDF red, Word blue, Excel green, other grey), real file
  name (one line, ellipsis), "PDF · 340 KB", and a **Download** button. PDFs also open in a new tab
  to read.
- **Voice note** — today's player, plus a small **Download**.
- **Sticker** — shown as a small image, no bubble background.
- **Gone** (older than WhatsApp's week, no copy) — the same card shape, muted, "No longer available".
- Loading: a soft shimmer the size of the final bubble, so the chat doesn't jump.
- Files load through the existing authenticated-fetch → object URL pattern (as `VoiceNote.tsx` does),
  only when the bubble scrolls into view, and the object URL is released when it leaves.
- Works for inbound and outbound, on every channel. Phone view: same, full-width viewer.

**1.5 Messages sent from outside Anril show up.**
- **Instagram and Facebook echoes** (`is_echo`): saved as outbound messages (shown like any
  teammate message, as coexistence echoes already are), with any photo/file saved per 1.1. Handled
  5 seconds after arrival and skipped when the message id is already in Anril (Anril sent it) — the
  wait covers an echo that lands before Anril's own row is written. Every Anril IG/FB send path
  stores the returned message id (checked 2026-12-04).
- **Instagram and Facebook inbound attachments** (image, video, audio, file): saved with their media
  instead of being dropped. IG/FB voice notes play in Anril; they go through the same speech-to-text
  as WhatsApp voice notes so the AI can answer them.
- **WhatsApp coexistence echoes**: image, video, audio and document echoes saved as outbound with
  their media (copy per 1.1). `media_placeholder` (history older than 14 days) stays skipped.
- Echoes are never answered by the AI and never move the lead's follow-up clock as an inbound would.

### Part 2 — The AI reads photos and short documents

**2.1 What happens when a lead sends a file** (only when AI replies are on for that lead — today's
master switch, `ai_replies_allowed`, unchanged):

| Lead sends | AI reads it? | What the lead gets | Chat goes to a person? |
|---|---|---|---|
| Photo, "Customer sends a photo → hand to a person" setting **on** | No | Handover line (replaces today's "can't read" line) | Yes (setting unchanged) |
| Photo, setting off | Yes | Question → a normal AI answer. For the team → handover line | Only if for the team |
| PDF, 1–3 pages | Yes | Same as a photo | Only if for the team |
| PDF over 3 pages, Word, Excel, PowerPoint, other files | **No** | Handover line | Yes |
| Video | **No** | Video line | Yes |
| Sticker | No | Nothing | No |
| Voice note | Unchanged (speech-to-text, then normal reply) | — | — |

Fixed lines (English + Tamil, like today's; Tamil to be checked by the user before shipping):
- **Handover line:** "Got it — the team will go through this and reply here.\n
  நன்றி — எங்கள் குழு இதைப் பார்த்து இங்கே பதிலளிக்கும்."
- **Video line:** "We can't watch videos on this chat — please share it as a photo or type your
  message.\nஇந்த சாட்டில் வீடியோக்களை பார்க்க முடியாது — தயவுசெய்து படமாக அனுப்பவும் அல்லது
  உங்கள் செய்தியை தட்டச்சு செய்யவும்."
- Today's "We can't read files or photos…" line is **removed** (total removal) — every case above
  has its own answer now.

**2.2 The read step.** New `services/media_reader.py`:
- Input: file bytes + MIME + caption. Gate first, no AI spend: PDFs are page-counted with
  pdfplumber (already installed); over 3 pages → no read. Files over ~10 MB → no read (handover).
- One Gemini call through the existing `gemini_read_file` (same reader used for supplier bills and
  price lists), on the tenant's reply model, asking for JSON:
  `{"note": "<one or two lines: what it shows, key numbers/names/text>", "kind": "question" | "for_team"}`.
  The business's name and what it sells are in the instruction so "for the team" fits the business.
- If the read fails or returns junk → treated as `for_team` (the safe side: a person looks).
- Metered as a new usage line `ai_read_media` so it shows in AI spend.

**2.3 Where the note goes.**
- New nullable column `messages.media_note` holds the note. `_recent_thread()` in `ai_reply.py`
  appends it to that message's text (`[Photo: …]` / `[PDF: …]`), so this reply **and later replies**
  know what the file showed. This is the only change inside the reply engine.
- `kind = question` → `generate_reply(...)` is called exactly as for a text message, with the caption
  plus the note as the message.
- `kind = for_team` → handover line sent, chat handed over via `_trigger_chat_escalation` with a new
  reason "Customer sent a file for the team" (the photo reason "I" stays for the setting).
- The team sees the note under the file in the chat, muted: "What Anril saw: …" — saves them opening
  every file.

**2.4 A burst of files gets one reply.** Customers often send 3–5 photos in a row. Each file is read
(cheap), but after reading, a file only replies if no newer message from that lead has arrived;
the newest one answers with all the notes in view. Handover lines are sent at most once per 6 hours
per lead (today's dedupe rule, kept).

**2.5 Same on all three channels.** WhatsApp, Instagram and Facebook all call one shared
`handle_inbound_media(...)`; each channel passes its own send function.

## Out of scope

- Reading videos, documents over 3 pages, Word/Excel (decided: cost; a person handles them).
- Backfilling media older than WhatsApp's 1-week window — it is gone at Meta's end.
- Sending media from Anril on Instagram/Facebook (today WhatsApp only; unchanged).
- Changing the "photo → hand to a person" setting or its default.

## Risks and how they are handled

- **Webhook speed:** downloads and AI reads run in background tasks; Meta still gets 200 at once.
- **Storage growth:** every file is copied. Today 842 kB; a busy tenant might add a few GB a year.
  Supabase storage is cheap; the size cap stops single huge files. Recorded in subsystem notes.
- **Security:** private bucket, server-only key, tenant-scoped paths, one endpoint with the same role
  checks as the inbox, non-media types forced to download, sanitised file names, size caps before
  download. `/security-review` runs on the webhook and endpoint changes.
- **Wrong "question vs team" call:** the safe default is "team"; the team sees the note and can reply.
- **Echo duplicates:** skipped by message id after a 5-second wait; a test covers "Anril
  sends, echo arrives" for each channel.

## Testing

- Backend (pytest, regression-first): store save/load and key rules; media endpoint (tenant
  isolation, caller-only-assigned, download header, nosniff, forced attachment for PDF/Office, 410);
  IG/FB attachments saved; IG/FB/coexistence echoes saved once, never duplicated, never answered;
  page-count gate; each row of the 2.1 table; burst → one reply; read failure → handover.
- Frontend: typecheck + lint; UI QA in the built-in browser on a real chat with a photo, video, PDF,
  Word file and voice note — screenshots before showing.
- Live check after deploy (user pushes): send each type from a test phone on WhatsApp and Instagram.
