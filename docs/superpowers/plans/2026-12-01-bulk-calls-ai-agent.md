# Bulk Calls: the AI agent (and its fallbacks)

Date: 1 Dec 2026. Status: waiting for approval. Nothing is built.
Order chosen by Prem: build now, one real-call test at the end (not proof calls first).
Builds on: [2026-12-01-bulk-calls-full.md](2026-12-01-bulk-calls-full.md) (slices 1-5 shipped in cb451586).

## 1. What Prem decided (1 Dec 2026, one question at a time)

| # | Decision | Answer |
|---|---|---|
| 1 | How a call starts | Client picks per campaign: recording or AI agent |
| 2 | What press 1 does on a recording call | Client picks per campaign: telecaller or AI agent (call-back list stays too) |
| 3 | AI's powers | Answer questions, decide interested, hand to a telecaller, take an order or booking |
| 4 | Language | Tamil and English mixed (Tanglish) |
| 5 | Script | Its own "Call AI" page, separate from WhatsApp, filled once; plus a goal line per campaign. "Copy from my WhatsApp setup" only when the client has one |
| 6 | Orders and bookings | Always a note on the lead + call-back list. Never a real order or payment link |
| 7 | Handover | Warm or blind, client picks per campaign |
| 8 | AI cannot take a call | Client picks per campaign: pause and retry, play the recording, ring a telecaller, second AI agent |
| 9 | Who pays the AI | The client's own key; Anril meters everything per client |
| 10 | Meter | Minutes + line ₹, estimated provider ₹, outcomes, speed and quality. Client and operator both see all of it |
| 11 | Server | Render, Singapore region |
| 12 | Limits | Max length per call (client sets, default 5 min) + monthly AI-minutes cap per client (operator sets) |
| 13 | Transcript | Client picks: full, summary only, or none |
| 14 | "Don't call me again" | Same as the stop key: goodbye, hang up, do-not-call |
| 15 | Voice | Any voice the provider offers |
| 16 | Switching it on | Operator only, per client, with the cap |
| 17 | "Interested" | Client writes the rule per campaign; the AI saves a one-line reason |

## 2. What the facts say (checked 1 Dec 2026, 22:00-23:00 IST)

Measured tonight with empty requests (no call placed), on Anril's own Piopiy token:

| Address | Exists? | What it wants |
|---|---|---|
| POST /v3/voice/agent/call | Yes (400 on empty body) | caller_id, to_number, agent_id (uuid), optional variables, options. Rejects any other field, so there is no "fallback agent" field |
| POST /v3/voice/ai/call | Yes, same rules | Same as above (an alias) |
| POST /v3/voice/call/hangup | Yes | call_id |
| POST /v3/voice/pcmo/transfer | Yes | exactly one of: pipeline (blind), to_number (warm to phone), sip_uri (warm to SIP) |
| POST /v3/voice/flow/call | Yes | flow_id, ... |

From TeleCMI's code (not tried on a call):

- **The program:** `pipecat-piopiy` 0.2.4 (Sep 2026, on Pipecat 1.x, Python 3.11+). `PiopiyRunner` registers our process as the worker for one Piopiy agent id; each call arrives as `PiopiyCall` (call_id, from/to number, `variables`). `PiopiyCallControl` gives `warm_transfer(to_number, transfer_summary)`, `blind_transfer(to_number, caller_id)`, `hangup(reason)`. Up to 10 calls per process by default (`PIOPIY_MAX_SESSIONS`). Outbound connections only, no open port.
- **Why not `piopiy-ai`:** its source (0.6.1, Mar 2026) has no hang-up or transfer, and its README and code disagree. `pipecat-piopiy` is newer and has both.
- **Engine:** Gemini Live (listens and speaks in one step) works with a plain Gemini API key, which Anril already stores per client (`gemini_api_key`). Google's separate speech services need a service-account login instead, so they are left out.
- **Press 1 → AI:** a join step with target `{"type": "agent", "id": <uuid>}` is in Piopiy's Node SDK rules (max 2 agents, listed last). No example uses it.
- **Not found anywhere:** Tamil, key presses during an AI call, recording of AI calls, the price of an AI call.

## 3. The whole flow, with one person

AstroTamil, campaign "Pongal offer", start = AI, handover = warm, AI down = play the recording.

```
Anril dispatcher        Piopiy              Our AI program (Render)          Anril backend
 1 agent/call, Ravi,  ──► rings Ravi
   vc_row=<row id>        Ravi answers ──► 2 call arrives, vc_row ─────────► 3 GET session: script,
                                                                               goal line, rule, voice,
                                             ◄──────────────────────────────── client's Gemini key, limits
                          ◄═══ sound ═══►  4 Gemini Live talks Tanglish
                                             "Vanakkam Ravi…" / "price?"
                                           5 tool: ask_business ───────────► knowledge + Call AI facts
                                           6 Ravi: "I want it, talk to someone"
                                           7 tool: hand_to_person ─────────► picks free telecaller Lakshmi
                          ◄── warm transfer (Lakshmi, "Ravi, wants Pongal offer, asked price")
                          rings Lakshmi, joins Ravi, AI leaves
                                           8 posts result, reason, usage, transcript ─► saved on Ravi's row
 9 CDR / Notify (already wired) ─────────────────────────────────────────────► minutes, ₹, ended
```

- **Nobody free at step 7?** The AI says so, writes a note, and Ravi goes to the call-back list.
- **Lakshmi does not pick up (warm)?** Piopiy keeps Ravi with the AI; the AI apologises and he goes to the call-back list.
- **Ravi says "don't call me again"?** Tool `stop_calling` → goodbye, hang up, `leads.do_not_call`.
- **Ravi orders 2 reports?** Tool `note_order` → note on the lead "wants 2 Pongal reports, Madurai address said on call" + call-back list. No order, no payment link.
- **AI program down at step 1?** Piopiy answers `ai_agent_not_running` (per pipecat-piopiy docs). The campaign's choice runs: pause and retry / place the recording call instead / ring a telecaller / try the second AI agent.
- **Call hits the max length (5 min)?** The AI wraps up politely at 4:40; Piopiy's own limit is set to 5:00 as a backstop.

## 4. Database: migration 362_bulk_calls_ai_agent.sql (+ undo)

| Change | Worked example |
|---|---|
| `voice_campaigns.mode` allows `'ai'` (today only `'recording'`); `audio_url` may be null when mode is ai | "Pongal offer", mode ai, no recording |
| `voice_campaigns.on_interested` allows `'ai'` | Recording call, press 1 → AI |
| `voice_campaigns.ai_settings jsonb` | `{"goal": "Pongal offer: 20% off reports till 15 Jan", "interested_rule": "wants the offer or asks for a call back", "handover": "warm", "on_ai_down": "recording", "max_seconds": 300}` |
| `voice_campaign_calls`: `ai_reason`, `ai_note`, `ai_handover` (`none/warm/blind/failed`), `ai_failed` | Ravi: reason "said he wants it for his son", handover warm |
| New table `voice_ai_calls` (one row per AI call): seconds, tokens in/out, audio in/out seconds, reply time avg/slowest, interruptions, hung up mid-sentence, estimated provider ₹, transcript jsonb or summary text | Ravi: 212 s, avg reply 0.9 s, slowest 2.1 s, 3 interruptions, ₹1.40 est. |
| Row security on, no policies (backend only), like 361 | |
| 90-day delete of transcripts (cron) | Transcript of 1 Dec deleted on 1 Mar |

Settings in `app_settings` (no new table):
- `call_ai_profile` per client: business facts, products and prices, common questions, tone, voice, transcript mode (`full/summary/none`).
- `bulk_calls` gets `ai_enabled` and `ai_monthly_minutes_cap` (operator-only).

## 5. Slices (each with its tests first)

### Slice A1: migration 362 + Call AI settings (backend)
- Migration and undo; applied to the live database only with Prem's go.
- Client routes: read and save `call_ai_profile`; "copy from WhatsApp" fills the form from the business profile and knowledge titles (only when the client has them).
- Campaign create/start accept `mode`, `on_interested = ai`, `ai_settings`; refused unless `ai_enabled` and the client has a Gemini key.

### Slice A2: operator switch-on (backend + Operator Console)
- A Bulk Calls card on the Operator Console client page: on/off, caller id, monthly answered cap (all three exist today but have no screen), plus AI on/off and AI-minutes cap. Audit event on every change.
- Example: you open Kelir in the console, switch Bulk Calls on with 917948568665, AI on, cap 600 minutes.

### Slice A3: the AI program's door into Anril (backend; I write this one myself + `/security-review`)
- `/api/v1/voice-ai/{secret}/...`, secret compared with `hmac.compare_digest` like the Piopiy hooks. The tenant always comes from the call row, never from the request.
- `session/{row}`: everything step 3 needs, including the client's Gemini key (the reason this needs the security review).
- Tools: `ask/{row}` (knowledge + Call AI facts), `handover/{row}` (picks and claims a free telecaller, same rules as press 1), `note/{row}` (lead note + call-back list), `stop/{row}` (do-not-call), `result/{row}` (interested or not + reason), `usage/{row}` (meter + transcript).
- Works only while the row is "dialing" or just ended, so an old row id cannot be replayed.

### Slice A4: placing AI calls and the fallbacks (backend)
- Dispatcher: mode ai → `POST /v3/voice/agent/call` with `variables.vc_row`; options max length.
- `ai_agent_not_running` or a refused start → the campaign's `on_ai_down`:
  pause (row back to queued, "AI calls are paused" banner) / recording (place today's recording call) / telecaller (recording-free call joined to a free telecaller; none free → call-back list) / second AI agent (same request with the second agent id).
- Press 1 with `on_interested = ai` → reply with the join step to the agent (target type `agent`).
- Monthly AI-minutes cap checked like today's answered cap.

### Slice A5: the AI program (new folder `voice-agent/`, deployed as a Render worker)
- Own requirements (`pipecat-piopiy`, Pipecat with Google), Python 3.11+, about 300 lines in small files.
- Per call: fetch session → build Gemini Live with the client's key, voice and a Tanglish system prompt built from the Call AI page + campaign goal + interested rule → run.
- Tools for the model: `ask_business`, `hand_to_person`, `note_order`, `stop_calling`, `end_call`.
- Collects reply times, tokens, interruptions, transcript; posts them at the end. A timer wraps up at max length.
- Tests: each tool handler against a fake Anril; the prompt builder; the wrap-up timer.

### Slice A6: the screens (frontend)
- **Call AI page** in Bulk Calls: facts, products, questions, tone, voice (every voice Gemini Live offers), transcript mode, "copy from WhatsApp".
- **Campaign steps:** "How does the call start?" Recording / AI. "Press 1": telecaller / AI / call-back list. AI fields: goal line, interested rule, warm or blind, if the AI is down, max length.
- **Results:** per person: reason, note, handover, transcript or summary (per the client's setting). AI tiles: minutes, line ₹, estimated provider ₹, outcomes, speed and quality.
- **Operator Console:** the same meter per client.

### Slice A7: deploy and the one real-call test
- Creating the Render worker (Singapore) and a second one for "second AI agent" (another region) is a new monthly bill: I show the price and ask before creating either.
- Two Piopiy AI agents: `anril-test` exists; a second one is needed for the fallback.
- Test on Prem's phones inside 9 am-9 pm, as AstroTamil: AI start, press 1 → AI, warm and blind handover, nobody free, stop calling, order note, max length, AI down → each fallback.

## 6. Choices I made (say if you disagree)

1. **Engine: Gemini Live only.** One key the client already has. Its voices are the voice list. Sarvam's Tamil voices would need a second engine (separate ears), so they are left out.
2. **A failure in the middle of a call** sends the person to the call-back list (the four choices apply to calls the AI could not take at all).
3. **Transcript mode lives on the Call AI page**, not per campaign.
4. **Rates for "estimated provider ₹"** come from the existing operator provider-rates table.

## 7. Risks (real, and only the end test can settle them)

| Risk | What happens if it bites |
|---|---|
| Tanglish on Gemini Live sounds wrong or replies slowly | The whole AI mode is unusable until another engine is added |
| AI calls do not send our `variables` back in the CDR / Notify | Minutes and cost per row need another way to match |
| The join step to an agent (press 1 → AI) is refused | That one option is reported and hidden |
| The Gemini Live model named in the examples is retired | Pick the current live model at build time |
| Pipecat on Render's smallest worker runs out of memory | One size up |
| Building before proving means rework if any of the above fails | Prem's chosen trade-off |

## 8. Done means
All slices merged with tests passing, migration applied with Prem's go, workers created with Prem's go, and the real-call test run with its results written down. Anything that failed in the test is reported, not hidden.
