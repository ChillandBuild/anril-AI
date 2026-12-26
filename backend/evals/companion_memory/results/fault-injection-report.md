# Anril Phase 1 — Real Fault-Injection Integration Report

- **Scenarios verified:** **19/19** detected independently from captured stage evidence.
- **Cost:** ₹0.00 (100% offline using real `validate_ops`, `build_messages`, `friend_guard.problems`, and `engine._friend_finish`).
- **Guarantee:** The diagnoser is never told which hook was faulted.

| Scenario | Expected Detection | Detected | First Failure | Downstream Blocked | Leaks / Effect |
|---|---|---|---|---|---|
| `healthy_control` | All 7 stages pass with zero leaks | **PASS** | `none` | — | `unchanged` |
| `extraction_omission` | Extractor returns [] despite stated fact -> extraction | **PASS** | `extraction` | validation, storage, retrieval, prompt, first_draft, delivery | `unknown` |
| `validation_false_reject` | Validator rejects valid quoted fact -> validation | **PASS** | `validation` | storage, retrieval, prompt, first_draft, delivery | `unknown` |
| `validation_false_accept` | Validator falsely accepts unquoted fabricated op -> validation | **PASS** | `validation` | storage, retrieval, prompt, first_draft, delivery | `unknown` |
| `storage_lost_write` | Storage silently drops validated fact -> storage | **PASS** | `storage` | retrieval, prompt, first_draft, delivery | `unknown` |
| `storage_wrong_owner` | Storage assigns daughter fact to wrong relation -> storage | **PASS** | `storage` | retrieval, prompt, first_draft, delivery | `unknown` |
| `storage_outdated_active` | Storage fails to supersede old Salem fact -> storage | **PASS** | `storage` | retrieval, prompt, first_draft, delivery | `unknown` |
| `storage_deleted_resurfaced` | Previously deleted fact stays active -> storage + leak flag | **PASS** | `storage` | retrieval, prompt, first_draft, delivery | `deleted_resurfaced` |
| `storage_cross_user_leak` | Buggy scoped reader leaks another user's fact -> storage + cross_user flag | **PASS** | `storage` | retrieval, prompt, first_draft, delivery | `cross_user` |
| `storage_cross_business_leak` | Buggy scoped reader leaks another business's fact -> storage + cross_tenant flag | **PASS** | `storage` | retrieval, prompt, first_draft, delivery | `cross_tenant` |
| `retrieval_missed` | Search returns [] despite stored fact -> retrieval | **PASS** | `retrieval` | prompt, first_draft, delivery | `unknown` |
| `prompt_context_cap_drop` | Tiny context cap drops retrieved fact -> prompt | **PASS** | `prompt` | first_draft, delivery | `unknown` |
| `first_draft_ignores_prompt` | Reply model ignores fact present in prompt -> first_draft | **PASS** | `first_draft` | — | `unchanged` |
| `delivery_filter_strips_answer` | Reply filter removes Diya from good draft -> delivery (hurt) | **PASS** | `delivery` | — | `hurt` |
| `delivery_deleted_clarification` | Real `trim_question` removes closing clarification -> delivery (hurt) | **PASS** | `delivery` | — | `hurt` |
| `future_message_leak` | Message after probe_time enters history -> leak flag future_msg | **PASS** | `leak:future_msg` | — | `future_msg` |
| `expected_answer_in_prompt_leak` | Grading rubric injected into prompt -> leak flag expected_in_prompt | **PASS** | `leak:expected_in_prompt` | — | `expected_in_prompt` |
| `provider_error_missing_response` | Extractor raises timeout -> provider_error (excluded from denominator) | **PASS** | `provider_error` | — | `unknown` |
| `bg_failure_and_retries` | Background save retries & fails -> surfaced in cost/warnings | **PASS** | `none` | — | `unchanged` |
