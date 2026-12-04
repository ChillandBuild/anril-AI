# Knowledge Auto-Sort: Cut-Off Answer Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A fact-heavy upload (like kelirsm's `Kelir_Knowledge_Base_v1.9_03-12-26.docx`) sorts successfully instead of failing with "Anril couldn't read the sorting result. Try Re-sort."

**Architecture:** The labelling step sends up to 12,000 characters per call but lets the model answer with only 2,500 tokens (~9,000 characters). For MIXED sections the model copies the facts out word for word, so the answer can be as long as the input and arrives cut off. Two changes in `label_sections`: (1) halve the batch to 6,000 characters so a fully-copied answer fits; (2) when an answer is still unreadable, split that batch in two and label each half, down to one section (a section is at most 1,000 characters, which always fits).

**Tech Stack:** Python 3, FastAPI backend, pytest, Gemini via `ai_reply._llm_chat`.

**Spec:** none. Root cause (found 2026-12-04, systematic debugging):
- Render logs, 3 Dec 16:29 to 22:54 IST: ~24 sort attempts for tenant `f32ea6bd-5e72-4c9d-b581-03b6399bccc2` (kelirsm), nearly all `Expecting ',' delimiter: line 1 column ~8760`, same position on attempt 1 and attempt 2.
- `backend/app/services/knowledge_sort.py:217`: `max_tokens=2_500`; `:39`: `_LABEL_BATCH_CHARS = 12_000`. 2,500 tokens x 3.5 chars = ~8,750 chars.
- Document row `c4c51742-ae0f-47ef-87e8-e5c1292902f8`: 32,286 chars, 5,688 words, `sort_state = failed`, `source_text` intact.
- `_parse_json` on a correct answer cut at 9,300 chars gives the identical error (run locally).
- Not verified: the raw cut-off answer itself (not logged). Task 2 step 1 reproduces it live.

## Global Constraints

- The customer-facing error text stays exactly: `Anril couldn't read the sorting result. Try Re-sort.`
- Customer-facing copy says "Anril", never "Aira".
- Tests: `cd backend && python -m pytest` (never bare `pytest`).
- Never run plain `uvicorn` on the laptop. The dry run in Task 2 imports pure/LLM functions only and writes nothing to the database.
- Commit to `main`, staged by path. Push only when Prem says so.
- No change to the 2,500-token cap or the 30-second request timeout (a bigger cap means longer generation and a timeout risk on slower models).

## Review Focus

- One section alone gives an unreadable answer (model returns garbage): the same error is raised, no endless splitting. Test in Task 1.
- "No AI model is set up" error: must surface after exactly one call, never trigger splitting. Test in Task 1.
- Tamil-heavy MIXED batch (more tokens per character, so 6,000 chars can still overflow): the split path handles it. Covered by the split test in Task 1.
- Section ids stay `s1..sN` and every one gets a label after a split (ids are assigned before batching). Asserted in Task 1.
- Business Kit files: `_label_kit` calls `label_sections`, so it gets the fix with no extra code. No new test.

---

### Task 1: Split an unreadable labelling batch, and halve the batch size

**Files:**
- Modify: `backend/app/services/knowledge_sort.py:39` (`_LABEL_BATCH_CHARS`), `:105-129` (`_llm_json` raise), `:213-228` (`label_sections`)
- Test: `backend/tests/test_knowledge_sort.py`

**Interfaces:**
- Produces: `class UnreadableResultError(SortError)` (same status and message as today); `async def _label_batch(tenant_id: str, batch: list[Section]) -> list` returning the raw `sections` items for that batch; `_LABEL_BATCH_CHARS = 6_000`. `label_sections` keeps its signature and return type.

- [ ] **Step 1: Write the failing tests**

```python
def _sections(n, chars=900):
    return [Section(id=f"s{i}", text=f"Section {i}. " + "x" * chars) for i in range(1, n + 1)]


@pytest.mark.asyncio
async def test_unreadable_label_answer_splits_the_batch(monkeypatch):
    """The model runs out of room when a batch has more than 3 sections (kelirsm, 2026-12-03)."""
    calls = []

    async def cramped(system, user, *, tenant_id, max_tokens):
        ids = re.findall(r"<<(s\d+)>>", user)
        calls.append(ids)
        if len(ids) > 3:
            raise ks.UnreadableResultError()
        return {"sections": [{"id": i, "label": "FACT", "facts": []} for i in ids]}

    monkeypatch.setattr(ks, "_llm_json", cramped)
    labels = await ks.label_sections(T, _sections(6))
    assert sorted(labels) == ["s1", "s2", "s3", "s4", "s5", "s6"]
    assert calls == [["s1", "s2", "s3", "s4", "s5", "s6"], ["s1", "s2", "s3"], ["s4", "s5", "s6"]]


@pytest.mark.asyncio
async def test_one_unreadable_section_still_fails_plainly(monkeypatch):
    async def garbage(system, user, *, tenant_id, max_tokens):
        raise ks.UnreadableResultError()

    monkeypatch.setattr(ks, "_llm_json", garbage)
    with pytest.raises(ks.SortError, match="couldn't read the sorting result"):
        await ks.label_sections(T, _sections(1))


@pytest.mark.asyncio
async def test_missing_model_never_splits(monkeypatch):
    calls = []

    async def no_model(system, user, *, tenant_id, max_tokens):
        calls.append(1)
        raise ks.SortError(ks.NO_MODEL_MESSAGE)

    monkeypatch.setattr(ks, "_llm_json", no_model)
    with pytest.raises(ks.SortError, match="no AI model is set up"):
        await ks.label_sections(T, _sections(6))
    assert len(calls) == 1


def test_label_batches_hold_six_thousand_chars():
    batches = list(ks._batches(_sections(13, chars=980), ks._LABEL_BATCH_CHARS, size=lambda s: len(s.text)))
    assert [len(b) for b in batches] == [6, 6, 1]
```

- [ ] **Step 2: Run them, confirm they fail**

Run: `cd backend && python -m pytest tests/test_knowledge_sort.py -k "splits_the_batch or unreadable_section or never_splits or six_thousand" -v`
Expected: 4 FAIL (`AttributeError: ... has no attribute 'UnreadableResultError'`; batch sizes `[12, 1]`).

- [ ] **Step 3: Implement**

- `UnreadableResultError(SortError)` with `message = "Anril couldn't read the sorting result. Try Re-sort."`; `_llm_json` raises it instead of `SortError(...)`.
- `_LABEL_BATCH_CHARS = 6_000`.
- `_label_batch`: one `_llm_json` call for the batch; on `UnreadableResultError` with more than one section, label `batch[:mid]` then `batch[mid:]` (`mid = len(batch) // 2`) and join the results; with one section, re-raise. **Prem writes this except-branch (Learn by Doing, about 5 lines).**
- `label_sections` loops over `_batches(...)` and feeds `_label_batch`'s items into the existing id/label/facts filter.

- [ ] **Step 4: Run the whole file, confirm it passes**

Run: `cd backend && python -m pytest tests/test_knowledge_sort.py -v`
Expected: all PASS, including the existing `test_two_bad_parses_raise_a_sort_error`.

### Task 2: Prove it on the real file and check nothing else got worse

**Files:**
- Create (scratchpad only, not committed): `label_real_doc.py`

- [ ] **Step 1: Before number.** Run this step BEFORE Task 1 step 3, on the unchanged code (no `git stash` in this shared tree). The script reads `source_text` of document `c4c51742-ae0f-47ef-87e8-e5c1292902f8` into the scratchpad, wraps `ai_reply._llm_chat` to print each raw answer's length, and calls `knowledge_sort.label_document(tenant_id, text)`. Expected: `SortError`, raw answer length ~9,000 characters and not ending in `}`. This is the live reproduction.
- [ ] **Step 2: After number.** Same script on the fixed code. Expected: every section labelled, 0 unreadable answers; print sections per label and number of model calls.
- [ ] **Step 3: Regression eval.** `cd backend && python -m evals.knowledge_sort.run_eval` (5 synthetic docs). Expected to match the 2026-09-24 baseline: handover leaks 0, over-limit sections 0, facts lost 0, junk leaks 0.

Cost: steps 1 and 2 make about 10 small calls on kelirsm's own Gemini key (the app looks the key up; nobody sees it). Yesterday's failed attempts made 103. Step 3 uses the eval's usual tenant key.

### Task 3: Record it, check, commit

**Files:**
- Modify: `.agents/context/subsystem-notes.md` (one bullet under "Knowledge Auto-Sort review flow")

- [ ] **Step 1:** Add the bullet: labelling batches are 6,000 chars because a MIXED answer copies its input; an unreadable answer splits the batch; never raise the batch above what the 2,500-token cap can echo.
- [ ] **Step 2:** `/code-review` on the diff, then `cd backend && python -m pytest`. Expected: all pass.
- [ ] **Step 3:** Commit by path:

```bash
git add backend/app/services/knowledge_sort.py backend/tests/test_knowledge_sort.py .agents/context/subsystem-notes.md docs/superpowers/plans/2026-12-04-knowledge-sort-cut-off-answer.md
git commit -m "fix(knowledge): a labelling answer that runs out of room splits the batch instead of failing the sort"
```

- [ ] **Step 4 (only when Prem says push):** push to `main` (Render deploys), then press "Sort again" on the kelirsm file and confirm it reaches review.
