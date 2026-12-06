# "Reads like instructions" check: threshold eval

No AI, no network, no database. Measures `app/services/instruction_check.py`.

    cd backend && .venv/bin/python -m evals.instruction_check.run [CORPUS_DIR]

`CORPUS_DIR` defaults to `fixtures/` (5 synthetic files copied from the old knowledge_sort
eval). To reproduce the real-corpus table below, two steps (client data: the export folder
must be OUTSIDE the repo, `export_corpus.py` refuses a folder inside it):

    cd backend
    .venv/bin/python -m evals.instruction_check.export_corpus /tmp/instr_corpus   # read-only select of knowledge_documents
    .venv/bin/python -m evals.instruction_check.run /tmp/instr_corpus

A folder holding an `index.json` (`[{file, name, kind, chars}]`, written by the export) is
understood by `run.py`: `source_text` = the raw upload, `full_text` = the AI-sorted facts-only
text. Real client files stay outside the repo; only numbers are recorded here.

## Rule

A line is flagged when it contains an instruction word (English on word boundaries; Tamil,
Tanglish and the cross emoji as substrings). A file `looks_like_instructions` when
`lines_flagged >= MIN_LINES (5)` and `lines_flagged / lines_total >= MIN_RATIO (0.10)`.
Flag only; a file is never blocked.

The check mark is NOT a marker. With it, a facts-only text (a client's "✅ Free delivery" bullet
lists) scored 0.34 and looked like a rulebook, while a real rulebook scored 0.13: no threshold
could separate them.

## Fixtures (synthetic mixed files: a few rule lines plus prices/FAQs)

Expected to flag: all 5 (each has 5 "must_be_profile" rule lines in its expected.json).

| file | lines_flagged | lines_total | ratio | flagged? |
|---|---|---|---|---|
| dental_coimbatore.txt | 7 | 19 | 0.37 | True |
| neet_madurai.txt | 8 | 19 | 0.42 | True |
| realestate_chennai.txt | 8 | 19 | 0.42 | True |
| salon.txt | 9 | 20 | 0.45 | True |
| saree_shop_online.txt | 9 | 19 | 0.47 | True |

## Real client files (7 documents, 15 texts; 2026-12-06)

| document | kind | flagged | total | ratio | flagged? | expected |
|---|---|---|---|---|---|---|
| AstroTamil AI Conversation Guidelines- Final (1).docx | source_text | 67 | 345 | 0.19 | True | flag |
| AstroTamil AI Conversation Guidelines- Final (1).docx | full_text | 0 | 1 | 0.00 | False | no |
| AstroTamil_Sudharsana_Homam_Aira_Knowledge_Base.docx | source_text | 0 | 26 | 0.00 | False | no (facts) |
| AstroTamil_Sudharsana_Homam_Aira_Knowledge_Base.docx | full_text | 0 | 7 | 0.00 | False | no |
| Anril - AI chat knowledge base v13 Part 1 of 2 - 6 Dec 2026.txt | source_text | 42 | 323 | 0.13 | True | flag |
| Anril - AI chat knowledge base v13 Part 1 of 2 - 6 Dec 2026.txt | full_text | 7 | 135 | 0.05 | False | no |
| AstroTamil_Refined_KB_v9_Conversation_Fix- Final.docx | source_text | 244 | 1150 | 0.21 | True | flag |
| AstroTamil_Refined_KB_v9_Conversation_Fix- Final.docx | full_text | 4 | 65 | 0.06 | False | no |
| Anril - AI chat knowledge base - 9 Nov 2026.txt | source_text | 32 | 482 | 0.07 | False | unclear (mixed) |
| Anril - AI chat knowledge base - 9 Nov 2026.txt | full_text | 11 | 236 | 0.05 | False | no |
| Kelir_Knowledge_Base_5-12-26_FINAL_v3.docx | source_text | 59 | 406 | 0.15 | True | flag |
| Kelir_Knowledge_Base_5-12-26_FINAL_v3.docx | full_text | 30 | 358 | 0.08 | False | no |
| Anril Pamphlet.jpg | source_text | 1 | 31 | 0.03 | False | no (brochure) |
| reply updated.docx | source_text | 61 | 447 | 0.14 | True | flag |
| reply updated.docx | full_text | 2 | 101 | 0.02 | False | no |

Result: all 5 clear rulebooks flag, all 7 facts-only texts stay unflagged, the brochure
and the facts-only upload stay unflagged. Worst facts-only ratio 0.08 (Kelir, 30 lines of
"we never ..." facts); lowest flagged rulebook 0.13. MIN_RATIO 0.10 sits in that gap.
Known soft spot: the 9 Nov Anril upload (32 rule-ish lines in 482, ratio 0.07) is not flagged;
it cannot be separated from the Kelir facts-only text without false flags there.
The gap is narrow (0.08 vs 0.13), so re-run this eval when a new kind of file shows up.
