# Bulk Calls: the fuller page (layout A) and 12 Piopiy features

Date: 1 Dec 2026. Status: waiting for approval. Nothing is built.
Mockup: `bulk-calls-mockup.html` in the project root (layout A, stacked).
Not in this plan: the AI agent and its fallback (the next go), answering call-backs, the operator
switch-on screen.

## 1. What the facts say (checked 1 Dec 2026)

Sources: Piopiy's own SDK code on GitHub (telecmi/piopiy_node, piopiy_python), the old docs site,
and our own measured calls. The docs site only describes the OLD version of the API (v2, a
different login). We use the new one (v3, Bearer token).

| # | Feature | Fact level | Verdict |
|---|---|---|---|
| 1 | Live events (ringing, answered, ended) | MEASURED: we already receive them | Build now |
| 2 | Custom values | MEASURED: `variables` and connect `metadata` come back | Build now |
| 3 | Hang up a live call | Shape documented; reply and which call id unknown | Proof call first |
| 4 | Transfer a live call | Shape documented; which call id unknown | Proof call first |
| 5 | Play a file on its own | Documented, but FAILED once on a real call | Proof call first |
| 6 | Collect digits without a prompt | Documented, never tried | Proof call first |
| 7 | Record the call | Switch documented; where the file link arrives unknown; dashboard said "Recording not enabled" | Proof call first |
| 8 | Play back a recording | Old API only; new API unknown | Depends on 7 |
| 9 | Run a saved flow | Shape documented; reply unknown | Proof call first |
| 10 | Browser softphone | SDK exists; how a v3 call reaches it unknown | Proof call first |
| 11 | Look up a past call | Old API only (other login) | Cannot build as documented; substitute |
| 12 | Count calls in flight | Old API only (other login) | Cannot build as documented; substitute |

Correction to the earlier "22 fully documented" count: for the API version we use, 11, 12 and 8 are
documented only for the old version.

## 2. Order of work

Slices 1 to 5 need nothing from Prem. Then ONE phone session (about 30 minutes, his two phones,
about 16 short calls, roughly Rs 10 to 15). Slices 6 to 11 build only what that session proved.

| Slice | What | Needs proof call |
|---|---|---|
| 1 | Migration 361, recordings library, page in layout A | No |
| 2 | Usage and rupee tiles, cost per campaign, "calls are paused" banner | No |
| 3 | Schedule a campaign for later | No |
| 4 | Live events: "Ringing now / Talking now", faster close of a lost report (substitute for 11) | No |
| 5 | Custom values from the CSV, menu with several keys | No |
| -- | Phone session: proofs P1 to P7 | -- |
| 6 | Stop also hangs up calls that are still playing | P1 |
| 7 | Thank-you message after a key press; ask for a number | P2, P3 |
| 8 | Record the talk and play it back | P4 |
| 9 | Pass a live call to another telecaller | P5 |
| 10 | Campaign that runs a saved flow | P6 |
| 11 | Browser softphone for telecallers | P7 |

Rules for every slice: a failing test first; `/code-review` on the diff; `/security-review` for
anything in `voice_campaign_hooks.py`; one commit per slice, only this session's files; push and
live migration only on Prem's word. Migration, webhooks and the recording storage rules are written
by the planner, never a worker. `CallIqShell.tsx` is not touched (Keerthi changed it on 25 to 29 Nov).

## 3. Database: migration 361_bulk_calls_full.sql (+ undo)

- New table `voice_recordings`: id, tenant_id, name, audio_url, audio_seconds, file_name, created_by,
  created_at, deleted_at. Same access rules as the tables in 357.
- `voice_campaigns` gets: recording_id, scheduled_for, status may be `scheduled`, key_actions (json),
  thanks_audio_url, ask_digits (json), record_talk (bool, default false), mode may be `flow`, flow_id.
- `voice_campaign_calls` gets: live_status, ringing_at, live_ended_at, extra_digits, contact_values
  (json), recording_path, passed_to_caller_id.
- New one-row table `voice_dispatch_health`: blocked_since, reason. The dispatcher writes it.
- New private storage bucket `voice-call-recordings` (talks with customers are never public links).
- New function `voice_campaign_month_usage(tenant)`: answered calls and rupees this month.

## 4. Slices 1 to 5 (no proof call needed)

### Slice 1: recordings library and the page

- Backend: `GET/POST/PATCH/DELETE /voice-campaigns/recordings` in `routes/voice_campaigns.py`. Upload
  reuses today's checks (.wav/.mp3, 5 MB, WAV up to 120 s). Delete only hides the row; the file stays,
  so old campaigns still show what was played.
- A campaign may be created with `recording_id` instead of a fresh upload; the address is copied on
  to the campaign as today.
- Frontend: new `BulkCallsHome.tsx` (tiles, campaigns, recordings, "How Bulk Calls works" on a first
  visit), `BulkCallsRecordings.tsx`; `BulkCallsTab.tsx` shows Home first and the 3 steps after
  "New campaign"; step 1 gets the line "Make one in Customers > Groups"; step 2 picks from the library.
- Example: AstroTamil uploads "Pongal offer (Tamil)" once on Monday. On Tuesday and Friday it starts
  two campaigns and picks that recording from the list both times. No second upload.

### Slice 2: usage, rupees, paused banner

- `/config` also returns answered calls this month, the monthly limit, rupees this month and the
  calling number. Results and the campaign list show rupees per campaign (call cost + telecaller side).
- Step 3 shows "Costs at most": people x Rs 0.39 x 2 for a connect campaign, x 1 otherwise.
- The dispatcher writes `voice_dispatch_health` when a pass ends on a broken setting, and clears it on
  the next good pass. Blocked for over 2 minutes: every client's page shows "Calls are paused".
- Example: the token breaks at 10:00. At 10:03 AstroTamil's page shows the banner instead of a
  campaign stuck at 138 of 240 with no explanation. At 10:20 it is fixed; the banner goes by 10:21.

### Slice 3: schedule for later

- Step 3: "Start now" or "Schedule for later" (a day and time, India time, inside 9 am to 9 pm).
- The dispatcher, each minute, starts any `scheduled` campaign whose time has come. A scheduled
  campaign can be cancelled before it starts.
- Example: on Friday evening AstroTamil schedules "Pongal offer" for Monday 10:00. On Monday at 10:00
  the calls begin with nobody at the desk.

### Slice 4: live events

- `/hooks/<secret>/notify` stops ignoring messages. For the person's side only it saves ringing,
  answered, ended and Piopiy's call id (needed later for hang up and transfer). The tenant still comes
  from our own row and the phone number must match, as with every other message.
- Results page: rows show "Ringing now" or "Talking now".
- Substitute for "look up a past call": if "ended" arrived but the report did not, the call is closed
  2 minutes later instead of 5, using the key press we already hold.
- Example: Ravi's phone rings at 10:02:10. The row shows "Ringing now". At 10:02:18 he picks up:
  "Talking now". The report is lost in the network; at 10:05 the row closes as Interested because he
  pressed 1, and he goes to the call-back list.

### Slice 5: custom values and a menu with several keys

- CSV upload keeps up to 5 extra columns per person (for example name, city, amount). They show on
  the results row and in the call-back note the telecaller reads. They also travel to Piopiy as
  `variables`, which we measured coming back on every report.
- Menu: each campaign may map more keys. Allowed actions: ring a telecaller, call-back list, stop
  calling this number (adds it to the do-not-call list), nothing. Key 1 stays as today by default.
- Example: the recording says "press 1 for the offer, 2 to be called later, 9 to stop these calls."
  Ravi presses 1 and talks to Lakshmi. Meena presses 2 and lands in the call-back list with the note
  "city: Madurai, amount: 1,200". Arun presses 9 and is never phoned again.
- To know: "stop calling" sets the lead's existing do-not-call flag (`leads.do_not_call`, the one
  `is_blocked` reads). That flag also stops telecallers and follow-up calls, not only campaigns.

## 5. The phone session (proof calls)

Run from the Mac with a small script, the same way the earlier trials ran. The token is read from its
file by reference and never printed. Each proof ends in "works, here is the exact shape" or "does not
work on this account". A feature whose proof fails is reported, not built on a guess.

| Proof | Question it answers | Calls |
|---|---|---|
| P1 | Does hang up work, with which call id, and what comes back? | 2 |
| P2 | Does a `play` step play when sent as the reply to a key press? | 3 |
| P3 | Does an `input` step collect several digits and send them to us? | 2 |
| P4 | With recording on for the telecaller side: which message carries the file, in what form? | 3 |
| P5 | Does transfer move a live call to a second phone, with which call id? | 2 |
| P6 | Does a flow drawn in the dashboard start, and what reports does it send? | 1 to 2 |
| P7 | Can a v3 call ring a browser softphone logged in with a telecaller's TeleCMI login? | 2 to 3 |

Needed from Prem before the session: draw one tiny flow in the TeleCMI dashboard (P6), and check
whether recording has to be switched on for the account (the dashboard said "Recording not enabled").

## 6. Slices 6 to 11 (each only if its proof passed)

### Slice 6: Stop also hangs up (P1)

- "Stop" today only stops new calls. It will also hang up calls still ringing or playing the
  recording. A call where the person is already talking to a telecaller is left alone.
- Example: AstroTamil notices the wrong recording at 10:05 and presses Stop. The 4 phones ringing at
  that second go quiet. Ravi, already talking to Lakshmi, is not cut off.

### Slice 7: thank-you message and "ask for a number" (P2, P3)

- A campaign may have a second short recording played after a key press, before the call ends.
- A key may ask for a number: the person types digits and ends with #. We store them on the row.
- Example: Meena presses 2. She hears "Thank you, we will call you tomorrow" instead of silence.
  Arun presses 3 and is asked for his 6-digit pincode; "625001" shows on his row.

### Slice 8: record the talk and play it back (P4)

- Per campaign switch, off by default: "Record the talk with the telecaller". The screen tells the
  client to say in their recording that the call may be recorded.
- When the file arrives we copy it into the private bucket under the client's folder. The results row
  gets a play button. The link is made fresh each time and stops working after 5 minutes. Only people
  with Bulk Calls access for that client can ask for it. Files are deleted after 90 days.
- Example: a customer says Lakshmi promised a discount. The owner opens the campaign, finds Ravi's
  row and listens to the 2-minute talk.

### Slice 9: pass a live call to another telecaller (P5)

- On a "Talking now" row: "Pass to..." with the list of free telecallers. Allowed for the telecaller
  on that call and for anyone who can run Bulk Calls.
- The one-live-call-per-telecaller rule from migration 360 still holds: Priya is claimed first.
- Example: Ravi asks about marriage matching. Lakshmi handles horoscopes, so she clicks "Pass to
  Priya". Priya's mobile rings and Ravi continues with her.

### Slice 10: a campaign that runs a saved flow (P6)

- For flows drawn in the TeleCMI dashboard. Because the dashboard is Anril's, only an Anril operator
  can attach a flow to a client. Results are "answered" or "no answer" only: the flow decides the
  rest, and we cannot see key presses inside it.
- Example: Prem draws a flow "play message, then menu, then forward to the shop". He attaches it to
  Kelir. Kelir picks "Kelir shop flow" instead of a recording and presses Start.

### Slice 11: browser softphone (P7)

- A telecaller may switch on "Take bulk calls in my browser". The page logs in with their existing
  TeleCMI login and shows Answer / Hang up when a press of 1 comes in. Mobile stays the default.
- This is the largest and least certain slice: no softphone exists in Anril today.
- Example: Lakshmi sits at her laptop with a headset. Ravi presses 1; her screen shows "Ravi,
  New year offer" with an Answer button, and her mobile stays silent.

## 7. The two that cannot be built as documented

- **Look up a past call (11)** and **count calls in flight (12)** exist only on Piopiy's old API,
  which uses a different login from ours. Substitutes: slice 4 closes a lost report from the live
  events, and Anril keeps its own count of calls in flight (it already does; slice 2 shows it).
- If Prem wants the real ones, it means asking TeleCMI whether the old login works for our app.

## 8. Risks

- Proofs can fail. Then that feature is reported as not possible on this account, not half built.
- Recording keeps customers' voices. Private storage, short-lived links and the 90-day delete are
  the guard; whether to tell the customer is the client's decision, and the screen says so.
- More messages reach the webhook (live events). The secret word in the address stays the only lock,
  so every new handler keeps the two rules: tenant from our own row, phone number must match.
- The page grows from 3 frontend files to 5. Checks: typecheck, lint, tests; one look in the browser
  as the UI test tenant after slice 1.

## 9. Done means

Each slice: its tests fail first and then pass, the full backend suite passes, typecheck and lint
pass for frontend slices, and for slices 6 to 11 one real call shows the feature working.
