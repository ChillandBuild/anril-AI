# Knowledge Sort Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A file whose sort fails the same way twice in a row stops spending the client's AI money, and Prem is told with the cause named.

**Architecture:** A small table remembers failures per client + SHA-256 of the file's text, so delete-and-re-upload cannot reset it. `sort_document` (the one entry point for uploads and re-sorts) asks the gate before calling the model and tells it the outcome after. The gate reopens on a new code version (`RENDER_GIT_COMMIT`) or after 1 hour. Closing the gate writes an `incidents` row, which the existing Operator Console bell already shows.

**Tech Stack:** FastAPI, supabase-py, Postgres (migration 367), Next.js page `frontend/app/dashboard/knowledge/page.tsx`, pytest with `tests/fake_supabase.py`.

**Spec:** `docs/superpowers/specs/2026-12-04-knowledge-sort-gate-design.md`

## Global Constraints

- Gate closes at 2 same-kind failures in a row on the same code version. Cool-off: 1 hour. Alert dedupe: 1 per file per 24 hours.
- Client copy, exact: `Anril couldn't sort this file after 2 tries. Our team has been told and is looking into it.` Button slot, exact: `Team notified`. Customer copy says "Anril", never "Aira".
- Bell title, exact: `Knowledge file can't be sorted`. Incident type, exact: `knowledge_sort_blocked`.
- The gate never breaks sorting: every gate read/write swallows its own errors and logs a warning. With the table missing, behaviour is today's.
- Not counted: any `KnowledgeError` that is not `UnreadableResultError` (its message is one the client can act on).
- Empty or whitespace-only text is never gated.
- Migrations are written and applied by the planner, never a worker. Migration 367 is applied only after Prem says so; code must be safe to deploy before or after it.
- Tests: `cd backend && .venv/bin/python -m pytest`. Frontend: `cd frontend && npm run typecheck && npm run lint`.
- Commit to `main`, stage by path, this plan's files only. No push without Prem's word.

## Review Focus

1. Gate table missing or a gate query raising: the sort must run and end exactly as it does today (Task 3 test `test_a_broken_gate_never_breaks_a_sort`).
2. A fixed deploy: the same file must sort on the first try after `RENDER_GIT_COMMIT` changes (Task 3 `test_a_new_code_version_reopens_the_gate`).
3. Delete then re-upload of the same text: a brand-new row is refused with zero model calls (Task 3 `test_a_reupload_of_a_blocked_file_makes_no_model_call`).
4. Two clients holding the same text: one client's block must not touch the other (Task 2 `test_gate_is_per_client`).
5. A live (indexed) file whose re-sort is blocked keeps `status == "indexed"` and keeps answering leads (Task 3 `test_a_blocked_live_file_stays_live`).

---

### Task 1: Name the cause of an unreadable answer

**Files:**
- Modify: `backend/app/services/knowledge_sort.py` (`UnreadableResultError`, `_llm_json`, new `_looks_cut_off`, new `_fail_kind`)
- Test: `backend/tests/test_knowledge_sort.py`

**Interfaces:**
- Produces: `UnreadableResultError(message=None, *, cut_off: bool = False)` with attribute `.cut_off`;
  `_looks_cut_off(raw: str | None) -> bool`; `_fail_kind(exc: BaseException) -> str | None` returning
  `"answer_cut_off"`, `"answer_unreadable"`, `None` (other `KnowledgeError`), or `"internal:<ClassName>"`.

- [ ] **Step 1: Write the failing tests** (append to `tests/test_knowledge_sort.py`)

```python
@pytest.mark.parametrize("raw, cut", [
    ('{"sections": [{"id": "s1", "label": "FACT", "facts": ["Price is 29', True),
    ('```json\n{"sections": [{"id": "s1"', True),
    ('{"sections": []}', False),
    ("Sorry, I can't help with that.", False),
    ("", False),
    (None, False),
])
def test_looks_cut_off(raw, cut):
    assert ks._looks_cut_off(raw) is cut


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, cut", [('{"sections": [{"id": "s1", "facts": ["Price', True), ("No.", False)])
async def test_unreadable_answer_says_whether_it_was_cut_off(monkeypatch, answer, cut):
    from app.services import ai_reply

    async def model(messages, **kw):
        return answer

    monkeypatch.setattr(ai_reply, "_llm_chat", model)
    with pytest.raises(ks.UnreadableResultError) as e:
        await ks._llm_json("sys", "user", tenant_id=T, max_tokens=100)
    assert e.value.cut_off is cut


def test_fail_kind():
    assert ks._fail_kind(ks.UnreadableResultError(cut_off=True)) == "answer_cut_off"
    assert ks._fail_kind(ks.UnreadableResultError()) == "answer_unreadable"
    assert ks._fail_kind(ks.SortError(ks.NO_MODEL_MESSAGE)) is None
    assert ks._fail_kind(ValueError("x")) == "internal:ValueError"
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_knowledge_sort.py -k "cut_off or fail_kind" -q`
  Expected: FAIL with `AttributeError: ... has no attribute '_looks_cut_off'` (and `_fail_kind`, `cut_off`).

- [ ] **Step 3: Implement.** `_looks_cut_off`: strip whitespace and the same code fences `_parse_json` strips; true when the text contains `{` and does not end with `}`. `_llm_json` keeps the last `raw` and raises `UnreadableResultError(cut_off=_looks_cut_off(raw))`; its warning log line gains `len(raw or "")`. The user-facing `message` of `UnreadableResultError` is unchanged.

- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/test_knowledge_sort.py -q` Expected: all pass (45 existing + 9 new).

- [ ] **Step 5: Commit** `git add backend/app/services/knowledge_sort.py backend/tests/test_knowledge_sort.py` then
  `git commit -m "feat(knowledge): an unreadable sort answer says whether it was cut off"`

---

### Task 2: The gate's memory (table, pure rule, storage helpers)

**Files:**
- Create: `backend/supabase/migrations/367_knowledge_sort_gate.sql`, `backend/supabase/migrations/undo/367_knowledge_sort_gate_undo.sql`
- Create: `backend/app/services/knowledge_sort_gate.py` (imports nothing from `knowledge_sort`)
- Test: `backend/tests/test_knowledge_sort_gate.py`

**Interfaces:**
- Produces, in `knowledge_sort_gate`:
  - constants `GATE_AFTER = 2`, `COOL_OFF = timedelta(hours=1)`, `ALERT_EVERY = timedelta(hours=24)`,
    `TABLE = "knowledge_sort_failures"`, `INCIDENT_TYPE = "knowledge_sort_blocked"`, `BLOCKED_MESSAGE` (Global Constraints copy)
  - `code_version() -> str` — first 12 chars of env `RENDER_GIT_COMMIT`, or `"dev"`
  - `source_hash(text: str) -> str | None` — SHA-256 hex of the text; `None` when `text.strip()` is empty
  - `is_closed(gate: dict | None, *, now: datetime | None = None, version: str | None = None) -> bool`
  - `load(db, tenant_id: str, key: str | None) -> dict | None`
  - `record_failure(db, tenant_id: str, key: str, *, kind: str, document_name: str, gate: dict | None) -> int` — new count, `0` if the write failed
  - `clear(db, tenant_id: str, key: str | None) -> None`
  - `cause_text(kind: str) -> str` — `answer_cut_off` → `the AI's answer was cut off`; `answer_unreadable` → `the AI's answer could not be read`; `internal:X` → `an internal error (X)`
  - `alert_operator(db, tenant_id: str, key: str, *, document_name: str, kind: str, count: int) -> None`
  - `blocked_document_ids(db, tenant_id: str) -> set[str]`
  - Every function taking `db` catches `Exception`, logs `logger.warning`, and returns its empty value.

- [ ] **Step 1: Write the migration and its undo** (planner only)

```sql
-- 367_knowledge_sort_gate.sql   (header comment: why, the kelirsm example, "Service key only (RLS on, no policies)")
SET LOCAL lock_timeout = '5s';
CREATE TABLE IF NOT EXISTS public.knowledge_sort_failures (
  tenant_id      uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  source_hash    text NOT NULL,
  fail_kind      text NOT NULL,
  code_version   text NOT NULL,
  fail_count     integer NOT NULL DEFAULT 1 CHECK (fail_count >= 1),
  document_name  text NOT NULL,
  last_failed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, source_hash)
);
ALTER TABLE public.knowledge_sort_failures ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.knowledge_documents ADD COLUMN IF NOT EXISTS source_hash text;
-- incidents_type_check: the 17 kinds from 263, copied exactly, plus 'knowledge_sort_blocked'
```

Undo: drop the table, drop the column, restore the 17-kind check after
`DELETE FROM incidents WHERE type = 'knowledge_sort_blocked'`. Say what is lost in its header.

- [ ] **Step 2: Write the failing tests** (`tests/test_knowledge_sort_gate.py`; `T`, `FakeSupabase` as in `knowledge_sort_helpers.py`)

```python
NOW = datetime(2026, 12, 3, 11, 0, tzinfo=timezone.utc)
def _gate(count=2, version="abc", minutes_ago=1, kind="answer_cut_off"):
    return {"fail_count": count, "code_version": version, "fail_kind": kind,
            "last_failed_at": (NOW - timedelta(minutes=minutes_ago)).isoformat()}

@pytest.mark.parametrize("gate, closed", [
    (None, False), (_gate(count=1), False), (_gate(), True),
    (_gate(version="old"), False), (_gate(minutes_ago=61), False), (_gate(count=5, minutes_ago=59), True),
])
def test_is_closed(gate, closed):
    assert g.is_closed(gate, now=NOW, version="abc") is closed

def test_source_hash_ignores_nothing_but_emptiness():
    assert g.source_hash("Price 29") == g.source_hash("Price 29") != g.source_hash("Price 30")
    assert g.source_hash("") is None and g.source_hash("  \n") is None

def test_code_version(monkeypatch):
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False); assert g.code_version() == "dev"
    monkeypatch.setenv("RENDER_GIT_COMMIT", "d92144a3" + "0" * 32); assert g.code_version() == "d92144a30000"

def test_failures_count_up_only_for_the_same_kind_and_version(monkeypatch):
    # record cut_off -> 1; again -> 2; then "internal:ValueError" -> 1; then new RENDER_GIT_COMMIT, same kind -> 1
def test_clear_forgets_the_file():           # record, clear, load -> None
def test_gate_is_per_client():               # same key, tenants T and T2: T closed, load(db, T2, key) is None
def test_alert_is_written_once_per_file_per_day():
    # two alert_operator calls -> 1 incidents row, type knowledge_sort_blocked, detail["message"] ==
    # '"Kelir_Knowledge_Base_v1.9_03-12-26.docx" failed to sort 2 times in a row: the AI\'s answer was cut off. '
    # 'Sort again is paused for 1 hour or until the next deploy.'; a second file (other key) -> 2 rows
def test_blocked_document_ids():
    # failed doc with a closed gate -> its id; failed doc with count 1 -> absent; closed gate but doc in review -> absent
def test_a_broken_database_gives_empty_answers():
    # db whose .table() raises: load -> None, record_failure -> 0, blocked_document_ids -> set(), clear/alert do not raise
```

- [ ] **Step 3: Run** `.venv/bin/python -m pytest tests/test_knowledge_sort_gate.py -q` Expected: FAIL, `ModuleNotFoundError: app.services.knowledge_sort_gate`.

- [ ] **Step 4: Implement `knowledge_sort_gate.py`.** `record_failure` upserts with `on_conflict="tenant_id,source_hash"`. `alert_operator` follows `app/companion/alerts.py:24-38` but dedupes on `detail["source_hash"]` (read the tenant's last-24h rows of this type, compare in Python); `detail` = `{"message", "document_name", "fail_kind", "fail_count", "source_hash"}`. `blocked_document_ids`: one query for the tenant's `sort_state = 'failed'` docs (`id,source_hash`), return early if none have a hash, one query for their gate rows, keep the closed ones.

- [ ] **Step 5: Run** the same command. Expected: all pass.

- [ ] **Step 6: Commit** the 2 migration files, the module and the test file:
  `git commit -m "feat(knowledge): sort gate memory - failures per client and file text (migration 367)"`

---

### Task 3: Put the gate in front of the sort

**Files:**
- Modify: `backend/app/services/knowledge_sort.py` (`sort_document`, `prepare_resort`)
- Test: `backend/tests/test_knowledge_sort_gate.py`

**Interfaces:**
- Consumes: everything Task 2 produces; `_fail_kind` from Task 1.
- Produces: `knowledge_documents.source_hash` written by `sort_document`; a blocked file has
  `sort_state == "failed"` and `error_message == gate.BLOCKED_MESSAGE`; `prepare_resort` raises `SortError(gate.BLOCKED_MESSAGE)` for a blocked file.

- [ ] **Step 1: Write the failing tests** (pattern: `tests/test_knowledge_sort_apply.py:158-196`; `cut_off` is a fake `_llm_json` that counts its calls and raises `ks.UnreadableResultError(cut_off=True)`; `NAME = "Kelir_Knowledge_Base_v1.9_03-12-26.docx"`)

```python
async def test_second_same_failure_closes_the_gate_and_tells_the_operator
    # sort twice: after 1st error_message == UnreadableResultError.message, no incidents row;
    # after 2nd error_message == g.BLOCKED_MESSAGE, 1 incidents row naming NAME and "cut off", gate fail_count == 2
async def test_a_blocked_file_makes_no_model_call          # 3rd sort_document: calls stays at 2, still BLOCKED_MESSAGE
async def test_a_reupload_of_a_blocked_file_makes_no_model_call
    # delete the row, add_doc a new row with the same source_text: calls stays at 2; new row is ("failed","failed",BLOCKED_MESSAGE)
async def test_a_changed_file_gets_fresh_tries              # new row, different text: the model is called
async def test_a_new_code_version_reopens_the_gate          # setenv RENDER_GIT_COMMIT -> model called, count restarts at 1
async def test_the_gate_reopens_after_an_hour               # set last_failed_at 61 min back -> model called; that failure re-closes (count 3), still 1 incidents row
async def test_success_forgets_earlier_failures             # fail once, then fake_model success -> no gate row
async def test_a_client_fixable_failure_is_never_counted    # NO_MODEL_MESSAGE x3 -> no gate row, message unchanged, no incident
async def test_an_unexpected_error_is_counted_by_its_class  # ValueError x2 -> blocked; incident says "an internal error (ValueError)"
async def test_a_blocked_live_file_stays_live               # status "indexed" throughout
async def test_empty_text_is_never_gated
async def test_a_broken_gate_never_breaks_a_sort
    # monkeypatch g.load / g.record_failure / g.clear to raise: a failing sort ends as today (SortError.message),
    # a succeeding sort ends ("review_pending", "review")
def test_prepare_resort_refuses_a_blocked_file              # raises ks.SortError, str(e) == g.BLOCKED_MESSAGE, row untouched
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_knowledge_sort_gate.py -q` Expected: the 13 new tests FAIL (second failure still says "Try Re-sort", model still called).

- [ ] **Step 3: Implement in `sort_document`.** Select `name` too. `key = gate.source_hash(source)`; `state = gate.load(...)`. If `gate.is_closed(state)`: write `sort_state="failed"`, `error_message=BLOCKED_MESSAGE`, `source_hash=key` (plus `status="failed"` when not live) and return before `run_sort`. On success: `gate.clear`. On failure: `kind = _fail_kind(e)`; when `kind` and `key`, `count = gate.record_failure(...)`; when `count >= gate.GATE_AFTER`, the message becomes `BLOCKED_MESSAGE` and `gate.alert_operator(...)` runs. `source_hash` is written in the final update only when `key` is set. Wrap each gate call site so an exception from the gate module itself is logged and ignored (the test patches the functions to raise). In `prepare_resort`: after `source` is known, refuse a closed gate before any update.

- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/test_knowledge_sort_gate.py tests/test_knowledge_sort.py tests/test_knowledge_sort_apply.py -q` Expected: all pass.

- [ ] **Step 5: Commit** `git commit -m "feat(knowledge): a file that fails to sort twice the same way stops and alerts the operator"`

---

### Task 4: Tell the client and the operator

**Files:**
- Modify: `backend/app/routes/knowledge.py` (`list_documents`), `backend/app/routes/operator.py` (`_INCIDENT_TITLE`), `backend/app/client_mcp/tools_read_ai.py` (`_DOC_FIELDS`)
- Modify: `frontend/app/dashboard/knowledge/page.tsx` (`KnowledgeDoc`, `renderSortAction`)
- Test: `backend/tests/test_knowledge_sort_gate.py`, `backend/tests/test_operator_alerts.py`

**Interfaces:**
- Consumes: `gate.blocked_document_ids`, `gate.INCIDENT_TYPE`.
- Produces: every row of `GET /api/v1/knowledge/documents` has `sort_blocked: bool`; `_DOC_LIST_COLUMNS` is NOT changed (the column may not exist yet when this deploys).

- [ ] **Step 1: Write the failing tests**

```python
# test_knowledge_sort_gate.py
async def test_documents_list_marks_a_blocked_file(env, monkeypatch):
    # monkeypatch routes.knowledge.get_supabase -> env.db and get_setting -> None; one blocked doc, one indexed doc
    # rows = (await knowledge_routes.list_documents(tenant_id=T))["data"]
    # blocked row: sort_blocked is True; the other: sort_blocked is False
async def test_documents_list_skips_the_gate_when_nothing_failed
    # no failed docs: env.db.rows("knowledge_sort_failures") is never queried (patch g.blocked_document_ids to raise AssertionError)

# test_operator_alerts.py, beside test_unknown_incident_type_defaults_to_warning
def test_blocked_knowledge_file_incident_has_a_plain_title(self):
    # incident type "knowledge_sort_blocked", detail {"message": "m"} ->
    # alert["title"] == "Knowledge file can't be sorted", severity "warning", detail "m", href "/operator/client/<tenant>"
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_knowledge_sort_gate.py tests/test_operator_alerts.py -q` Expected: the 3 new tests FAIL (`KeyError: 'sort_blocked'`; title is `Knowledge sort blocked`).

- [ ] **Step 3: Implement backend.** `list_documents`: call `blocked_document_ids` only when some doc has `sort_state == "failed"`; set `doc["sort_blocked"]` on every row. Add the `_INCIDENT_TITLE` entry. Add `"sort_blocked"` to `_DOC_FIELDS`.

- [ ] **Step 4: Run** the same command. Expected: all pass.

- [ ] **Step 5: Implement frontend.** `KnowledgeDoc` gains `sort_blocked?: boolean`. In `renderSortAction`, inside the `sort_failed | failed` branch and before the button: when `doc.sort_blocked`, return a `<span>` with the grey pill classes already used at `page.tsx:802` (`bg-surface-low text-on-surface-muted text-[11px] font-medium border border-surface-mid`, plus `px-2 py-1 mr-1 rounded-lg`), text `Team notified`, `title="Anril's team is looking at this file"`. The red line needs no change: it prints `error_message`.

- [ ] **Step 6: Run** `cd frontend && npm run typecheck && npm run lint` Expected: both exit 0.

- [ ] **Step 7: UI QA in the built-in browser.** Frontend locally with `NEXT_PUBLIC_API_URL=http://localhost:8000`, backend via `make dev-backend`. Nothing is written to the database: the documents response is stubbed in the browser so one real file reads as `sort_state: "failed"`, `sort_blocked: true`, `error_message: <BLOCKED_MESSAGE>`. Check the table row, the grid card and the phone-width card (375 px): message visible, `Team notified` shown, no `Sort again`. Then the same file with `sort_blocked: false`: `Sort again` is back. Screenshot each.

- [ ] **Step 8: Commit** the 4 source files and 2 test files:
  `git commit -m "feat(knowledge): a blocked file shows 'Team notified' and the operator bell names it"`

---

### Task 5: The big fact-heavy file in the test suite

**Files:**
- Test: `backend/tests/test_knowledge_sort.py`

**Interfaces:**
- Consumes: `ks.label_sections`, `ks._batches`, `ks._LABEL_BATCH_CHARS`, the real `_llm_json` (only `ai_reply._llm_chat` is faked).

- [ ] **Step 1: Write the tests.** A fake model that behaves like a capped one: for every `<<sN>>` section it answers label `MIXED` with every sentence echoed in `facts`, serialises the JSON, then cuts the string at `int(max_tokens * chars_per_token)` characters. The document: 50 sections of 980 chars (49,000 chars, just under the 50,000-char upload cap), each made of short price-list sentences.

```python
@pytest.mark.asyncio
@pytest.mark.parametrize("chars_per_token", [3.6, 1.2])  # 3.6 measured on kelirsm (9,148 chars at 2,500 tokens); 1.2 = a script costing 3x the tokens
async def test_a_big_fact_heavy_file_always_sorts(monkeypatch, chars_per_token):
    labels = await ks.label_sections(T, sections)
    assert len(labels) == 50 and all(l.label == "MIXED" for l in labels.values())

@pytest.mark.asyncio
async def test_a_full_batch_echoed_in_full_fits_the_answer_cap(monkeypatch):
    # chars_per_token 3.6: model calls == number of batches from ks._batches(...), i.e. no batch had to be split.
    # Fails if someone raises _LABEL_BATCH_CHARS or lowers the label max_tokens without the other.
```

- [ ] **Step 2: Prove the tests can fail.** Temporarily set `_LABEL_BATCH_CHARS = 12_000` and run `.venv/bin/python -m pytest tests/test_knowledge_sort.py -k "big_fact_heavy or fits_the_answer_cap" -q`. Expected: `test_a_full_batch_echoed_in_full_fits_the_answer_cap` FAILS (more calls than batches). Then temporarily make `_label_batch` re-raise instead of splitting: `test_a_big_fact_heavy_file_always_sorts[1.2]` FAILS. Restore both; `git diff backend/app` must be empty.

- [ ] **Step 3: Run** the same command. Expected: 3 passed.

- [ ] **Step 4: Commit** `git commit -m "test(knowledge): a 49,000-char fact-heavy file must sort even when every answer hits the cap"`

---

### Task 6: Notes, reviews, full run, hand-over

**Files:**
- Modify: `.agents/context/subsystem-notes.md` (one bullet under "### Business Kit and upload pipeline fixes"), `.agents/decisions/log.md` (migration index line for 367)

- [ ] **Step 1: Write the notes.** The bullet: the rule (2 same-kind failures, per client + text hash, reopens on new `RENDER_GIT_COMMIT` or after 1 hour), why the memory is not on the row (kelirsm deleted and re-uploaded), how to reopen by hand (`DELETE FROM knowledge_sort_failures WHERE tenant_id = ... AND source_hash = ...`), and the trap: adding a new sort failure a client can fix must be a `KnowledgeError`, or the gate counts it. Keep the heading block under 8,000 chars.
- [ ] **Step 2: Reviews.** `/code-review` on the whole diff, fix Critical/Important findings test-first; `/simplify`; `/security-review` plus `.agents/context/security-checklist.md` (new table: RLS on, no policies, service key only; list route still filters by `tenant_id`).
- [ ] **Step 3: Full run.** `cd backend && .venv/bin/python -m pytest` Expected: only the known `tests/test_bell.py::test_money_type_list_matches_the_frontend_money_category` fails. `cd frontend && npm run typecheck && npm run lint` Expected: exit 0.
- [ ] **Step 4:** `git fetch`, check `HEAD..origin/main` for commits on this plan's files; rebase and re-run if any.
- [ ] **Step 5: Commit** the two notes files: `git commit -m "docs(agents): knowledge sort gate - rule, reopen, migration 367"`
- [ ] **Step 6: Stop and report.** Ask Prem for two things, in this order: apply migration 367 to the live database, then push. Do neither before he says so.
