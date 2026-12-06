> Superseded 2026-12-06 by 2026-12-06-knowledge-three-drawers-design.md — Auto-Sort was removed.

# Knowledge sort gate: design

Date: 2026-12-04. Asked by Prem after the kelirsm failure of 3 Dec ("this should not happen again keep an gate").
Approved in chat: "A file that fails twice in a row with the same error stops, and you get told", plus a big
fact-heavy test file.

## Why

On 3 Dec 2026 `Kelir_Knowledge_Base_v1.9_03-12-26.docx` (kelirsm, 32,286 chars) could never sort: the labelling
answer was cut off at the 2,500-token cap. "Sort again" had no limit, each press cost about Rs 1.40 on the
client's own AI key, the client pressed 24 times (Rs 35.46), and nobody at Anril was told. Prem found out the
next morning from a screenshot. The bug is fixed (commit d92144a3); this is for the next bug nobody predicted.

## Goals

1. The same file failing the same way twice in a row stops spending the client's money.
2. Prem is told at the second failure, with the cause named in plain words.
3. The client is told the truth: retrying will not help, Anril's team knows.
4. A big fact-heavy file that hits the answer cap on every call is part of the test suite.

## Non-goals

- A push to Prem's phone. Anril has no operator push channel today; the alert shows in the Operator Console
  bell and the fleet_alerts connector tool.
- An operator "reopen" button. The gate reopens by itself (below).
- Changing the sort itself.

## Anti-goals

- A gate that can strand a file: it must reopen without anyone touching the database.
- A gate that can break sorting: if its table is missing or a query fails, sorting behaves exactly as today.
- Asking the client to do anything about a failure that is ours.

## The rule

A file is identified by its client and the SHA-256 of its extracted text (so delete + re-upload is the same
file, and an edited file is a new one).

- Counted failures: an unreadable AI answer (`answer_cut_off` or `answer_unreadable`) and any unexpected
  error (`internal:<ExceptionClass>`). Not counted: a failure whose message the client can act on (no AI model
  configured, no text), because no AI call is burned and the fix is theirs.
- The count goes up when the kind and the code version match the last failure; otherwise it restarts at 1.
  A successful sort deletes the record.
- At 2 the gate closes. While closed, no AI call is made for that text: "Sort again" is refused and a
  re-upload of the same text is marked failed at once, at Rs 0.
- The gate reopens when (a) a new backend version is deployed (`RENDER_GIT_COMMIT` differs), or (b) 1 hour has
  passed since the last failure. After (b), one more failure of the same kind closes it again for an hour.

## Approaches considered

1. **Counter on the file's row.** Smallest change, but the row is deleted on "delete and re-upload", which is
   what the kelirsm client did. Rejected: forgets exactly when it matters.
2. **A small table keyed by client + text fingerprint (picked).** Survives delete and re-upload. Costs one
   table, one column and one migration.
3. **Use the `incidents` table as the counter.** No new table, but it turns an alert log into state and needs
   JSON filters on every sort. Rejected.

Reopen rule: "blocked until someone unblocks" needs an operator screen and can strand a client; "time only"
would have made today's fixed re-upload wait. Code version plus a 1-hour cool-off needs neither.

## What people see

Client, under the file (replaces "Try Re-sort"): "Anril couldn't sort this file after 2 tries. Our team has
been told and is looking into it." The "Sort again" button is replaced by a grey "Team notified" note.

Prem, in the Operator Console bell, titled "Knowledge file can't be sorted", for kelirsm:
`"Kelir_Knowledge_Base_v1.9_03-12-26.docx" failed to sort 2 times in a row: the AI's answer was cut off.
Sort again is paused for 1 hour or until the next deploy.` One alert per file per 24 hours.

## Worked example (3 Dec replayed with the gate)

```
4:29 pm  upload, sort fails (answer cut off)        Rs 1.40   count 1   "Try Re-sort" + Sort again
4:30 pm  Sort again, fails the same way             Rs 1.40   count 2   GATE CLOSES, bell alert written
4:31 pm  client deletes the file, uploads it again  Rs 0      same text: refused before any AI call
5:30 pm  cool-off over, client tries once more      Rs 1.40   count 3   closed again for an hour
next day Prem pushes the fix (new code version)     gate is open by itself, the file sorts
Total by 4:31 pm: Rs 2.80 and Prem knows. Actual: Rs 35.46 and Prem knew the next morning.
```

## Known limit

Render deploys on every commit (`autoDeployTrigger: commit`), so the big test file stops a bad change at the
pre-commit test run and turns CI red, but it does not hold back a deploy. Switching Render to "deploy after
CI passes" is Prem's call, and today it would block every deploy because
`tests/test_bell.py::test_money_type_list_matches_the_frontend_money_category` already fails on main.
