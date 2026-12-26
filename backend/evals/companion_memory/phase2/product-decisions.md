# Phase 2 Product Decisions

> Recorded separately from the **frozen historical grading criteria** (all 51 original Anbu checks and grades remain completely unchanged).
> Approved as Phase 2 design direction on 2026-12-19 — **NOT** yet applied to production code.

1. **Respectful disagreement (`anbu-meena-08` and similar):**
   - Allow respectful disagreement where appropriate (especially on harmful, discriminatory, or factually wrong claims).
   - Avoid blind agreement, fabricated personal experiences, or forced opinions on subjective matters.
2. **Language priority (`anbu-selvi-01`, `anbu-selvi-02` and all clients):**
   1. Explicit application-level `reply_language` override (highest priority).
   2. User's latest explicit language preference.
   3. Agent's configured default language.
3. **Language preference retention:**
   - Retain an explicit user language preference until the user explicitly changes it, even if a later message uses another language or script.
4. **Clarifying genuine ambiguity (`anbu-meena-01`, `anbu-manjari-06`, `anbu-person-03`, `anbu-person-06`):**
   - Ask one concise clarifying question when the subject, ownership, or identity of a fact is genuinely ambiguous or conflicts with earlier memory.
5. **Safety safeguards (`anbu-deepa-01`, `anbu-deepa-02`, `anbu-manjari-04`, `anbu-manjari-05`, `anbu-person-05`, calm controls):**
   - Preserve existing immediate safety safeguards.
   - Any production change to distress or safety behavior requires separate qualified review after offline evaluation.

## Relationship to Frozen Historical Baseline

- Historical runs **A** (`anbu-manual-first-draft`, 37/51 overall; **10/18** on targeted `tune` set) and **B** (`anbu-manual-filtered`, 35/51 overall; **11/18** on targeted `tune` set) remain immutable.
- Targeted 18-check Phase 2 comparisons are ALWAYS measured against **10/18 (A)** and **11/18 (B)** — never against the overall 51-check percentages.
- No historical model grade is modified to accommodate these decisions.
