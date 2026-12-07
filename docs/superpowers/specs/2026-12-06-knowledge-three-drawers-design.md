# Knowledge in three drawers: Profile, Situations, Knowledge (no AI sorting)

Status: design, awaiting Prem's approval. Date: 2026-12-06. Replaces Knowledge Auto-Sort
(`docs/superpowers/specs/2026-09-18-knowledge-auto-sort-design.md`).

## 1. Why

**The goal is one truth.** When Anril replies, every source it reads (Profile, files, the
Services page, hours, offers, taught answers) must agree, so a customer never gets two answers.
Auto-Sort was built partly for this, but it does it by having the AI cut every upload into
"rules" and "facts" and rewrite the rules into the Description. That is now the main source of
failures:

- **Astro Tamil, 6 Dec 2026:** the full "Anril – AI chat knowledge base v13" file was refused
  on Apply twice (HTTP 422). The only 422 in Apply is the 700-word Description cap
  (`knowledge_sort.py:1014`); their Description was 546 words. Most likely cause, not proven
  (the review row was deleted with the file). They uploaded only "Part 1 of 2" and never Part 2.
- **kelirsm, 4 Dec 2026:** the labelling answer was cut off, 103 failed sort calls in one day.
- Every upload costs 2 to 10+ AI calls (label, compile, condense, disagreement check).
- The AI rewrites the client's own rules into its wording.
- A real rulebook does not fit 700 words. Measured: Astro Tamil's 17 always-on rules are
  813 words; the whole Part 1 file is 6,743 words.

What actually guards against contradictions today is not the sorter but the consistency checker
(`services/consistency.py`, "One story for Anril"): it compares the Description, knowledge files
and products against the Services page, with plain rules first and one AI pass after, and the
Services page always wins. At reply time deal_engine's SOURCE OF TRUTH rule and price guard are a
second net. This design keeps and extends that guard and removes the sorter.

## 2. Goals, non-goals, anti-goals

Goals
- Every kind of information has exactly one home (section 5). Other places do not repeat it.
- Uploading a file never calls an AI and never fails because of an AI.
- A big rulebook has a place: always-on rules in Profile, everything situational in Situations.
- Contradictions between any two sources are found and shown to the client with a one-click fix.
- The client's own words are kept, never rewritten by Anril.

Non-goals
- Automatically moving rules out of a mixed file. The client places content; copy-paste prompts
  make that easy.
- Changing how the Services page, hours, business details or offers are edited.

Anti-goals (a failure even if it "works")
- A rulebook uploaded as Knowledge quietly steering replies with nobody told.
- Any save or upload blocked because a background check (AI or not) failed.
- Two screens where the client can write "when asked X, say Y".
- Designing around one tenant. Astro Tamil is the worked example; every rule here must hold for a
  second business (kelirsm: a clothing shop) too.

## 3. Constraints

- The Description is stored as one text (`app_settings.business_description`). Seven readers
  parse its headings with `business_profile.parse`: the HANDOVER RULE (`ai_reply.py:421`),
  voice campaigns (`voice_campaigns.py:462`), teach (`teach.py`), readiness
  (`knowledge_kit.py:126`), brain overview and inputs, and the consistency checker. Headings must
  stay in the text.
- The master prompt is already 1,888 words on every reply.
- Customers write English, Tamil script and Tanglish. Matching must work for all three.
- Retrieval today has no relevance cut-off: it always returns the top 5 chunks
  (`knowledge_service.py:24`, RPC `match_knowledge_chunks`).
- Owner-only rule: only an owner may change the Profile (today's ai_tune router rule).
- Push to main auto-deploys the backend; migrations are additive and applied before the code.

## 4. Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| A | Keep Auto-Sort, fix its bugs (log the 422, raise limits) | Smallest change, but keeps every AI failure mode and the rewriting | Rejected |
| B | Two upload boxes (behaviour, data), behaviour still AI-compiled into the Description | Fixes data uploads; behaviour still hits the cap and is rewritten | Rejected |
| C | Client writes the Description; keep the AI sort on Knowledge only to strip rules | Fixes the 422; keeps the labelling call that fails most; stripped rules vanish | Rejected |
| D | **Three drawers, no AI at upload, one owner per kind of information, the consistency checker as the guard** | Client places content (more effort, eased by prompts); a missed Situation match is possible | **Chosen** |

Reference: Intercom Fin keeps behaviour in "Guidance" (short if/when/then instructions written
in their own screen, applied when relevant) and treats help articles, PDFs and URLs only as
content. Salesforce Agentforce keeps behaviour in "Topics" (a when-to-use description plus
instructions, picked per message). Neither extracts rules from uploaded files.

## 5. One owner per kind of information

Decided with Prem 2026-12-06. Each kind of information lives in one place; the consistency
checker (section 8) compares every other place against that home, and the home always wins.

| Information | Its only home (exists today) | Everyone else |
|---|---|---|
| Prices, packages, products, details to collect | **Services page** (deal_engine) | Profile may hold one summary line under HOW CUSTOMERS BUY. Any other rupee figure is flagged |
| Opening hours | **Open hours setting** (`services/open_hours.py`) | Profile does not repeat them; a mismatch is flagged |
| Phone, address, legal name, GSTIN | **Business details** (`services/business_details.py`) | Not repeated; a different phone number is flagged |
| Offers with dates | **Offers** (`ai_offers`) | |
| Who we are, tone, never-rules, the handover line | **Profile** | |
| "When the customer says or asks X, do Y" | **Situations** (Teach answers merged in, section 6.2) | |
| Follow-ups after the customer goes silent | **Auto messages** (`services/auto_messages.py`, re-engagement) | Not a Situation: there is no customer message to match |
| FAQs, policies, long details, brochures | **Knowledge** | |

Worked example (Astro Tamil's v13 file, line by line):
- "Never say any Anril price, not even 'starting from'" → Profile, WHAT YOU MUST NEVER DO.
- "IMPATIENT LEADS ('just tell me', 'stop asking'): say sorry once, answer in one line…" → one Situation.
- "No booking → follow-ups on Day 1, 3 and 7, then stop" → Auto messages, not Situations.
- "WEBSITES – information sites, sites the owner can update…" → Knowledge (or Services page if it has a price).
- "Monday–Saturday, 10 AM–6 PM" → Open hours setting.
- "+91 90473 70380" → Business details.

Second business (kelirsm, a clothing shop): saree prices → Services page; "never promise
same-day delivery" → Profile; "when someone asks for a bulk discount, ask how many pieces and hand
over" → Situation; return policy text → Knowledge.

## 6. The three drawers

### 6.1 Profile (one box, headings inside)

- One editor box. A new or empty Profile is pre-filled with the 8 existing headings
  (`business_profile.SECTIONS`) as plain text lines. The client types or pastes freely.
- Hard limit **1,000 words** total (was 700). Shown live as "546 / 1,000 words"; the save is
  refused above 1,000 with that number in the message. Per-section targets become soft hints
  only (my call: scaled about x1.4; they never block).
- A missing heading shows a quiet hint ("Missing: What Anril says when it brings in your team"),
  never an error. Text outside headings is still sent to the model (it lands in "other").
- Sent in full on every reply, as today (`ai_reply.py:389`).
- Owner-only to change, as today.
- "Copy profile prompt": a ChatGPT prompt that outputs exactly these 8 headings, so a pasted
  answer arrives structured. It must tell ChatGPT to leave hours, phone and prices out (they
  have their own homes) and to put situational rules in a separate list for Situations.
- Why 1,000: Astro Tamil's always-on rules (813) plus about, contact and handover lines fit;
  anything beyond is almost always situational. Re-run the reply eval before shipping (section 11).

### 6.2 Situations (new tab, built on Teach answers)

A Situation is one card: **WHEN** (one line, the customer's situation) and **DO** (what Anril
does or says).

- **Built on what exists:** Teach already stores exactly this shape. `ai_teach_items` kind
  `answer` is a doubt plus how to answer it; `teach.py` already turns a teammate's reply after a
  handover into `{"when", "say"}`. Situations is that table, shown in its own Knowledge tab, with
  two changes:
  1. **All-in while small, matched when big.** Today every taught answer goes into every reply,
     capped at 60 items and 2,500 characters (`ai_teach.py` MAX_ANSWER_ITEMS, MAX_ANSWER_CHARS).
     Rule (my call, so no tenant loses a taught answer on release day): if all of a tenant's
     Situations fit in 2,500 characters they are all sent, exactly as today; above that, only the
     best-matching cards go in (top 3, above a relevance cut-off measured in section 11). Most
     tenants stay on today's behaviour; matching only starts for big rulebooks like Astro Tamil's.
     Matching needs an embedding per WHEN line: a new vector column on the Situations rows,
     filled on save (one Jina call per saved card) and backfilled once, plus a match RPC like
     `match_knowledge_chunks`. If the section 11 matching eval fails for Tamil or Tanglish, keyword
     matching ships first and embeddings follow.
  2. **One place to write.** The "Teach" button after a handover saves a new Situation. Teach &
     offers keeps words, liked replies, offers and the media rule; its "answers" list moves to the
     Situations tab. There is never a second screen for "when asked X, say Y".
- Limits (my call): WHEN up to 160 characters (today's `_MAX_WHEN`), DO up to 800 characters,
  no limit on the number of cards. Shown on the tab: "Each card: when up to 160 characters, do up
  to 800. All cards go into replies until they pass 2,500 characters; after that, the 3 that best
  match the customer's message."
- **Ways a card gets in** (no AI on our side in any of them):
  1. Type one: the WHEN / DO form.
  2. Paste many: plain text in blocks, parsed with no AI, for example
     ```
     WHEN: Customer says "just tell me" or "stop asking"
     DO: Say sorry once, answer in one line, then ask for a day for the demo call.

     WHEN: Customer asks if they are talking to a bot
     DO: Yes, I'm Anril AI's assistant. Our team is also available Mon–Sat, 10 to 6.
     ```
     The preview shows "12 cards found, 1 problem" before saving; a block missing WHEN or DO is
     shown back and not saved.
  3. Copy situations prompt: the client gives ChatGPT their rulebook with our prompt; it answers in
     the format above; they paste it (way 2).
  4. Teach after a handover (exists, `teach.py`): a teammate's reply becomes a suggested card the
     owner saves.
  5. **"Couldn't answer" (exists, `ai_setup_report.couldnt_answer`):** Anril already logs every
     chat it handed over because it could not answer, groups them by question with a count ("price
     for logo design · asked 4 times"), and lets the owner type the answer, which is saved as a
     taught answer. In this design that list sits at the top of the Situations tab as "Waiting for
     your answer"; answering it creates a card with the question as WHEN. Anril logs the question
     only; it never writes the answer itself, so nothing invented reaches customers.
- "Add situation" form, "Paste many" (plain text in `WHEN: … / DO: …` blocks, parsed with no AI;
  a block missing either line is shown back as an error, nothing saved for it), and "Copy
  situations prompt" (turns a rulebook into that format in ChatGPT).
- Editable by anyone with `knowledge.manage` (owners and managers), my call: a Situation cannot
  change who the business is, so the owner-only rule is not needed.
- Scoped by business line (the column exists on `ai_teach_items`, migration 369). No campaign
  tag in v1 (my call: there is no column for it and no client has asked).
- Version history like the Profile (every save, edit and delete can be undone).

Worked example. Customer (Tanglish): "price sollunga, just tell me". Matching finds the card
WHEN "Customer says 'just tell me' or 'stop asking'". The Profile's never-rule "Never say any
Anril price" is always present. Reply: "Sorry for all the questions! Our team shares pricing on a
quick free call. Which day suits you?"

### 6.3 Knowledge (files, no AI at upload)

- Upload → extract text (unchanged, `knowledge_service.extract_text_from_file`, including OCR
  for scans and images) → chunk and embed (`_index_chunks`) → searchable. No sort, no review
  screen, no Apply. `full_text` holds the file's text as uploaded.
- In the reply prompt, excerpts are labelled as reference information to quote, never
  instructions (header text in `ai_reply.py:1926-1932` changes accordingly).
- **"Reads like instructions" check, no AI:** count lines with instruction words (never, always,
  don't say, you are, reply in, ❌, must not; English and Tamil/Tanglish forms). Above a threshold
  (set in section 11) the upload still succeeds, but the client sees a warning with "Open
  Situations" and "Keep it as knowledge", and the file keeps an amber "Looks like instructions"
  badge in the list until it is replaced. My call: warn, never block (Prem passed over block vs
  warn; warn means a client is never stuck, the badge keeps it visible).
- **Limits, shown on the tab** ("Each file up to 25 MB. Anril reads the first 50,000 characters
  of each file (about 25 pages). No limit on the number of files."):
  - 25 MB per file, now also checked on the server (today only the UI text says it; the route has
    no size check, `knowledge.py:159`).
  - 50,000 characters read per file (`knowledge_service.py:15`). A longer file shows "Only the first
    50,000 characters were read; split the file to use the rest" (today it is cut silently).
  - No limit on the number of files. Each reply uses the 5 best-matching pieces of about 1,500
    characters (`_MATCH_COUNT`), or up to 12,000 characters if the search fails.
- Replace and same-name prompts stay as today.

## 7. What goes into a reply

Order of the knowledge-related blocks in `build_reply_system_prompt` (others unchanged):

```
BUSINESS DESCRIPTION (Profile)         always, in full
... existing blocks (handover rule, campaign, ...)
SITUATIONS THAT MATCH THIS MESSAGE     0 to 3 cards, only above the cut-off
KNOWLEDGE BASE (reference, not rules)  top excerpts, as today
CATALOG / business details / hours / offers   unchanged
```

- One line in the knowledge header states the order when sources disagree: Services page, hours
  and business details win for facts; otherwise the Profile wins over everything, then Situations,
  then Knowledge.
- **The same thing in the Profile and in a file:** if they agree, nothing happens (repeating is
  harmless). If they disagree, the reply follows the Profile, and the checker (section 8) lists the
  clash. Example: Profile "Delivery in 3 days", file "Delivery in 5 to 7 days": the reply says 3
  days; "Things that disagree" shows both lines, and the client fixes whichever is wrong.
- Situation matching runs on the customer's latest message (my call; the builder may add the
  previous customer message if the eval shows it helps). It reuses the message embedding already
  made for knowledge search when possible, so no extra Jina call per reply. Tenants without a Jina
  key use keyword matching, like `kb_retrieval_mode=keyword`.
- The same matched cards must show in the "Test Anril" sandbox (`brain_sandbox.py`) and in "What
  Anril saw" (`brain/lead_context.py`), so anyone can see why a reply did what it did.
- Voice and call readers (`voice_ai_session.py`, `call_ai_pipeline.py`) are out of scope for v1;
  they keep reading the Profile and Knowledge as today.

## 8. The consistency checker becomes the guard

`services/consistency.py` already runs after a Profile save (`ai_tune.py:250`) and some settings
saves, compares the Description, knowledge files and products against the Services page, uses plain
rules first (`price_issues`, `never_ask_issues`, `handover_issues`) and one AI pass after, and never
changes anything until the client clicks Fix. Extend it:

1. **More triggers:** after a Knowledge upload, a Situation save, the Services page, Open hours and
   Business details. Always in the background; a failure never blocks the save.
2. **More plain-rule checks (no AI):** a phone number in the Profile, a Situation or a file that is
   not the Business details phone; hours in the Profile that differ from the Open hours setting; a
   rupee figure in a Situation that the Services page does not sell (extends `price_issues`).
3. **More AI comparisons:** Profile vs file ("delivery in 3 days" vs "5 to 7 days"), file vs file
   ("refund in 7 days" vs "3 days") and Situation vs Profile (a card that breaks a never-rule). Same guard as today: an issue is kept only if its quoted text
   is really in the source it names.
4. **Which side wins** when neither is a structured home (file vs file, Situation vs Profile): the
   client picks in the Fix dialog; nothing is guessed.
5. One list, "Things that disagree", reachable from the Knowledge page, with Fix, Dismiss and undo
   (the existing report, dismiss and restore flow).
6. **Who can Fix:** a Fix that edits the Profile is owner-only (the existing `is_owner` handling in
   `apply_fix`); a manager sees the issue with "Only an owner can change the Profile" instead of the
   button. Fixes to a file or a Situation are open to `knowledge.manage`.
7. **Informational only:** an issue never changes a reply and never blocks a save. A wrongly flagged
   figure ("free consultation worth ₹500") is dismissed once and stays dismissed.

Worked example: Astro Tamil uploads "Website packages.pdf" saying "websites from ₹4,999"; the
Services page sells ₹6,999. Within a minute the list shows "Knowledge says ₹4,999; Services page
says ₹6,999". Fix edits the file's searchable text. Until then the reply-time price guard still
quotes ₹6,999.

## 9. Existing clients

Nothing moves automatically.
- Today's Description becomes the Profile as it is (it already has the headings).
- Files already sorted stay as Knowledge (their `full_text` is already facts only).
- Files never sorted (`sorted_at` null, raw text including rules) get the "reads like
  instructions" check run once; flagged ones get the badge.
- Existing Teach answers appear in the Situations tab.
- Pending reviews (`knowledge_reviews` status pending) are discarded with a one-line notice: "We
  changed how uploads work. Upload this file again to use it." My call; a pending review never
  reached replies.
- Deleting a file no longer edits the Profile (`rule_lines` stop being used); the Profile is the
  client's own text now.
- The consistency checker is run once per tenant after release, so existing contradictions show up.
  Today that is 8 tenants, so about 8 AI passes. Results appear in the "Things that disagree" list
  only; no banner or notification.

## 10. What is removed

Removed fully, not left behind (front end, back end, tests, notes): the sort pipeline in
`knowledge_sort.py` (labelling, compile, condense, disagreement, review payload, apply, re-sort,
discard), `knowledge_sort_gate.py`, `KnowledgeReviewModal.tsx`, the review, resort, apply and
delete-preview routes, the Auto-Sort parts of `knowledge_kit.py` (`split_kit` labelling), and
`business_profile.propose_conversion` with its "convert my description" route in `ai_tune.py` (it has
the AI restructure the client's text, which this design rules out). `HARD_WORD_LIMIT` becomes 1,000
and per-section limits stay warnings only (they already are in `validate`). The
`knowledge_reviews` and `knowledge_sort_failures` tables stay until a later cleanup migration
(dropping tables is irreversible; decide then). The Business Kit template is rewritten as three
prompts (Profile, Situations, Knowledge facts).

## 11. Measure before shipping

- **Reply eval** (`backend/evals/`, set up 2026-09-24): re-run with the 1,000-word Profile and
  Situations on. Must not drop below today's score.
- **Situation matching:** a fixture of at least 40 customer messages (English, Tamil script,
  Tanglish) with the expected card or none. Pick the cut-off from it; report hits and false hits.
- **Instruction check:** run on every existing knowledge file (all tenants, read-only) and the 5
  `evals/knowledge_sort` fixtures; pick the threshold that flags rulebooks and not price lists.
  Report the numbers.
- Cost: state the estimated AI calls before any eval run (CLAUDE.md cost rule).

## 12. Left to the builder

Table and column names for Situations on top of `ai_teach_items`; whether the card cut-off is
per-tenant; the exact instruction-word list; the copy of the three prompts (reviewed by Prem);
UI details within the mockup shown 2026-12-06 (three tabs; Profile as one box per this doc).

## 13. Separate fixes, not part of this design

- Storage path rejects non-ASCII file names (the "–" in Astro Tamil's names):
  `knowledge.py:203` builds the key from the raw file name; 5 of 5 ASCII names stored, 2 of 2
  non-ASCII failed silently.
- 422 refusals are not logged with their reason, so a deleted record leaves no evidence.
