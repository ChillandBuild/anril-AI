# Companion Gate Replays

Real failures from live chats live under `gate/` as regression tests that run on every push via `backend/tests/test_companion_replays.py`.

## Format

Each file in `gate/` is one `*.json` object:

```json
{
  "id": "2026-12-xx-formal-now-bhukti",
  "source": "live chat, anonymised",
  "app_data": "<the APP DATA text the app sent, birth details removed>",
  "earlier": "<the previous bot reply, or null>",
  "reply": "<the bot's reply exactly as the model wrote it, tags included>",
  "expect": "reject",
  "note": "one line: what was wrong"
}
```

- `expect`: `"reject"` (the gate must flag it) or `"pass"` (a good reply that must not be flagged).

## Rules

- Never delete or edit a replay file to make a test pass. Every real failure stays a test forever.
- `test_gate_replays_never_shrink` enforces a ratchet (`MIN_GATE_REPLAYS`) on the number of replay files in `gate/` so cases cannot be quietly removed.

## Adding a replay

Use Claude's `/fix-live-bug` workflow to pull an anonymised live chat, save a new `*.json` file under `gate/`, watch `test_gate_replays` fail, fix the code, and bump `MIN_GATE_REPLAYS` in `backend/tests/test_companion_replays.py`.
