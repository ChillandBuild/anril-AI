# voice-agent (Bulk Calls AI agent, slice A5)

A Render **background worker**. TeleCMI Piopiy places an outbound "AI agent" call and hands the answered call
to this process. It talks to the person with Gemini Live (speech to speech) and asks Anril's
`/api/v1/voice-ai/*` doors for the script, facts, handover and meter. Outbound connections only, no port.

Run (from this folder): `python main.py`  (Render start command: `cd voice-agent && python main.py`, Python 3.11+)

## Environment variables
| name | what |
|---|---|
| PIOPIY_AGENT_ID, PIOPIY_TOKEN | the Piopiy agent this worker serves, and its token (also used to transfer / hang up) |
| PIOPIY_MAX_SESSIONS | calls at once, default 10 (read by main.py) |
| ANRIL_API_URL | Anril backend base address, no trailing slash needed |
| VOICE_AI_SECRET | sent as `Authorization: Bearer ...` (must match the backend's VOICE_AI_SECRET) |
| VOICE_AGENT_ROLE | `primary` (default) or `second` |
| VOICE_AGENT_MODEL | Gemini Live model id, default `models/gemini-3.8-live` |

The client's Gemini key is NOT an env var: Anril returns it per call.

## Files
- `main.py` registers with Piopiy (`PiopiyRunner`) and hands each call to `session.handle_call`.
- `session.py` one call: get session, run conversation, always post the meter once (even after a crash).
- `bot.py` Pipecat pipeline: Piopiy audio -> VAD -> Gemini Live -> audio; tool schemas; meter observer; wrap-up timer wiring.
- `tools.py` the AI's tools (ask_business, hand_to_person, note_for_team, stop_calling, set_result, end_call).
- `meter.py` reply times, interruptions, cut-off, tokens, transcript (pure logic).
- `timer.py` wrap-up note at max_seconds - 20 s, hang up at max_seconds.
- `anril.py` httpx client (5 s timeout, secret header, 404 = call over). `config.py` env + secret scrubbing.

## Tests
`pip install -r requirements-dev.txt && python -m pytest tests -q` (no network, no phone call).
