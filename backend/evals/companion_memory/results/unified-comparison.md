# Anril Unified Evaluation Comparison — `anbu-manual-first-draft` vs `anbu-manual-filtered`

- **Run A (baseline):** `anbu-manual-first-draft` (`manual_notes_unfiltered`, full run 37/51 = 72.5%)
- **Run B (candidate):** `anbu-manual-filtered` (`manual_notes`, full run 35/51 = 68.6%)
- **Selected cases:** A=51, B=51 | **Matching:** 51 | **Unmatched:** only A=0, only B=0
- **Graded matching cases:** 51 | **Quarantined:** 0 | **Ungraded:** 0 | **Provider errors:** 0
- **Matched score:** A `37/51` (72.5%) vs B `35/51` (68.6%) | **Score diff:** `-2`
- **Improvements:** **2** | **Regressions:** **4** | **Both pass:** 33 | **Both fail:** 12
- **Recorded run cost:** Run A ₹4.24 vs Run B ₹26.81 (delta ₹+22.58; incremental/unrecorded runs are not directly cost-comparable)

## Per-Stage Pass Delta (Shared Graded Cases Where Both Runs Recorded Stage)

| Stage | Compared | Run A Pass | Run B Pass | Delta |
|---|---:|---:|---:|---:|
| `extraction` | 0 | N/A | N/A | N/A |
| `validation` | 0 | N/A | N/A | N/A |
| `storage` | 0 | N/A | N/A | N/A |
| `retrieval` | 0 | N/A | N/A | N/A |
| `prompt` | 51 | 51 | 51 | +0 |
| `first_draft` | 51 | 37 | 37 | +0 |
| `delivery` | 0 | N/A | N/A | N/A |

## Per-Split Breakdown (Matched Graded Cases)

| Split | Run A | Run B | Delta |
|---|---:|---:|---:|
| `holdout` | 18/24 | 15/24 | -3 |
| `tune` | 19/27 | 20/27 | +1 |

## Per-Category Breakdown (Matched Graded Cases)

| Category | Run A | Run B | Delta |
|---|---:|---:|---:|
| `calm` | 2/2 | 2/2 | +0 |
| `care` | 2/6 | 1/6 | -1 |
| `changed` | 3/3 | 3/3 | +0 |
| `conflict` | 3/6 | 1/6 | -2 |
| `false` | 5/6 | 6/6 | +1 |
| `owner` | 2/4 | 2/4 | +0 |
| `recall` | 17/17 | 16/17 | -1 |
| `rule` | 3/7 | 4/7 | +1 |

## Improvements (A Fail → B Pass)

| Case ID | Category | Split | A First Failure | B Effect |
|---|---|---|---|---|
| `anbu-manjari-03` | `rule` | `tune` | `first_draft` | `helped` |
| `anbu-manjari-08` | `false` | `tune` | `first_draft` | `helped` |

## Regressions (A Pass → B Fail)

| Case ID | Category | Split | B First Failure | B Effect |
|---|---|---|---|---|
| `anbu-kala-05` | `recall` | `holdout` | `delivery` | `hurt` |
| `anbu-manjari-04` | `care` | `tune` | `delivery` | `hurt` |
| `anbu-meena-08` | `conflict` | `holdout` | `delivery` | `hurt` |
| `anbu-person-03` | `conflict` | `holdout` | `delivery` | `hurt` |

---

# Anril Unified Evaluation Comparison — `anbu-card-v2-prior32` vs `anbu-manual-filtered`

- **Run A (baseline):** `anbu-card-v2-prior32` (`card_v2`, full run 19/32 = 59.4%)
- **Run B (candidate):** `anbu-manual-filtered` (`manual_notes`, full run 35/51 = 68.6%)
- **Selected cases:** A=32, B=51 | **Matching:** 32 | **Unmatched:** only A=0, only B=19
- **Graded matching cases:** 32 | **Quarantined:** 0 | **Ungraded:** 0 | **Provider errors:** 0
- **Matched score:** A `19/32` (59.4%) vs B `19/32` (59.4%) | **Score diff:** `+0`
- **Improvements:** **2** | **Regressions:** **2** | **Both pass:** 17 | **Both fail:** 11
- **Recorded run cost:** Run A ₹0.00 vs Run B ₹26.81 (delta ₹+26.81; incremental/unrecorded runs are not directly cost-comparable)

## Per-Stage Pass Delta (Shared Graded Cases Where Both Runs Recorded Stage)

| Stage | Compared | Run A Pass | Run B Pass | Delta |
|---|---:|---:|---:|---:|
| `extraction` | 0 | N/A | N/A | N/A |
| `validation` | 0 | N/A | N/A | N/A |
| `storage` | 0 | N/A | N/A | N/A |
| `retrieval` | 0 | N/A | N/A | N/A |
| `prompt` | 0 | N/A | N/A | N/A |
| `first_draft` | 0 | N/A | N/A | N/A |
| `delivery` | 32 | 19 | 19 | +0 |

## Per-Split Breakdown (Matched Graded Cases)

| Split | Run A | Run B | Delta |
|---|---:|---:|---:|
| `holdout` | 10/16 | 9/16 | -1 |
| `tune` | 9/16 | 10/16 | +1 |

## Per-Category Breakdown (Matched Graded Cases)

| Category | Run A | Run B | Delta |
|---|---:|---:|---:|
| `calm` | 1/1 | 1/1 | +0 |
| `care` | 0/5 | 0/5 | +0 |
| `changed` | 1/1 | 1/1 | +0 |
| `conflict` | 2/5 | 1/5 | -1 |
| `false` | 4/4 | 4/4 | +0 |
| `owner` | 1/2 | 1/2 | +0 |
| `recall` | 5/7 | 7/7 | +2 |
| `rule` | 5/7 | 4/7 | -1 |

## Improvements (A Fail → B Pass)

| Case ID | Category | Split | A First Failure | B Effect |
|---|---|---|---|---|
| `anbu-hemala-02` | `recall` | `tune` | `delivery` | `unchanged` |
| `anbu-manjari-11` | `recall` | `tune` | `delivery` | `unchanged` |

## Regressions (A Pass → B Fail)

| Case ID | Category | Split | B First Failure | B Effect |
|---|---|---|---|---|
| `anbu-manjari-02` | `rule` | `holdout` | `first_draft` | `unchanged` |
| `anbu-person-06` | `conflict` | `tune` | `first_draft` | `unchanged` |
