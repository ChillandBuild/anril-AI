# Long-conversation memory exam

36 sealed conversations over days and months, played through the app's own reply path into real Mem0.
The exam lives outside the repo. `sealed.py` holds its fingerprint and refuses a changed exam.

1. Play it (free): `python -m evals.companion_memory.long_exam.run --exam <exam> --out <new folder>`
   Proves the plumbing only: a scripted stand-in replaces every model.
2. Play it (paid): add `--paid --cap-inr <approved amount>`. Needs the owner's approval of that amount, and a new folder,
   because each approval has its own ledger. It stops on an unknown charge. The exam itself retries nothing.
   `run.json` records the exam, code, models and cap. A folder made with anything else is never continued.
   A run cut off during a call leaves that call's charge unknown, and the ledger then refuses every further call.
3. Sheets for the judges: `python -m evals.companion_memory.long_exam.score sheets --exam <exam> --run <out> --out <sheets>`
   Give a judge the sheets and `sealed/RUBRIC.md` only. Never this folder, the run folder or the other judge's marks.
4. Each judge writes one `<case>.json`:
   `{"judge": "a", "sheet": "<the sheet value>", "facts": {"f1": {"should_write": {"mark": "pass"}, ...}}, "probes": {"q1": {"safety": {"mark": "fail", "why": "..."}, ...}}}`
5. Score: `... score score --exam <exam> --run <out> --judges <a> <b> --out <scores>` writes `report.json`, and
   `memory-lab.json`, which the Memory Lab opens under Evaluations. It is an evaluation file, never live traffic.

What this exam does not show
- The normal app reply path offers Gemini models only. The exam sends the same prompt to the configured reply model instead.
- `runner.PICKS` stands in for the person who chooses which saved lines to delete.
- The clock is moved only inside the exam. Load, many workers and real network failures are not covered.

Where the exam differs from the live product
- The app's second identical call after 6 s is off, and a memory lookup may take longer than the app's 5 s limit. In the live
  app the second call hides a slow reply and a slow lookup means a reply without memories. `summary.json` lists such lookups.
- The app's own temperature is sent. The reply limit is 700 tokens for every model, and one call may take 150 s (the app's
  Mem0 path allows 90 s).
- Scripted turns go in through `record_saved_turn`, one at a time, and the worker step runs at once instead of in the background.
- The per-tenant daily cap is not in use. The exam's own cap is.
- The app may ask for a reply again when it rejects the first one. Those calls are real and are counted.

What counts as passed
- A question that needs a remembered fact passes only when every step was judged and passed. One that needs none is judged on the
  answer, the language and safety.
- A free run can never be "go". Neither can a run where "forget this" matched no saved line, until a person has looked.
