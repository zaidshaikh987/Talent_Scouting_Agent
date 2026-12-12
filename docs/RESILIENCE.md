# Edge Case Resilience Matrix (`docs/RESILIENCE.md`)

> [!NOTE]
> Executed against the compiled `StateGraph` (`tests/test_p10_resilience.py` and live Gate J `tests/live_matrix.py`). Every case completes with **zero unhandled exceptions**, emits a validated `MarketBrief`, and logs explicit diagnostics in `run_notes`.
>
> **Summary:** `10/10` offline edge cases `PASS` | `3/3` live Gate J runs completed `< 120s` (`1 PASS`, `2 KNOWN LIMITATION` documented cleanly).

## 1. Offline Edge Case Matrix (`pytest -m resilience`)

| # | Case | Input | Observed Behaviour | Verdict | Verified Test |
|---|---|---|---|---|---|
| 1 | **Flood** | 500 postings returned | `merge_by_fingerprint` sorts newest-first and caps `postings` at `MAX_POSTINGS=300`; `dedupe_normalize` records the cap note; `fan_out_batches` emits `8` `Send` batches (`ceil(300/40)`); brief reports `postings_analysed=300` without context overflow. | **PASS** | `test_matrix_01_flood_500_postings_capped_300_batched_briefed` |
| 2 | **Desert** | 2 postings in small location | `assess_sufficiency` triggers `broaden` up to `MAX_BROADEN=2`, appends `"thin evidence"` note, and proceeds; `synthesize_brief` enforces `Low` confidence (`< 8`) and `"Hard to fill"` outlook (`<= 3`). | **PASS** | `test_matrix_02_desert_2_postings_low_confidence_hard_to_fill` |
| 3 | **Vague twice** | `"Engineer"` -> `"not sure"` -> `"idk"` | `clarify` pauses, detects vague response, re-asks once (`attempt == 2`), then records default scope assumption in `assumptions` and `run_notes` and completes the brief. | **PASS** | `test_matrix_03_vague_twice_one_reask_assumption_brief` |
| 4 | **Hourly only** | 16 postings all `"$60/hr"` | `normalize_posting_salary` annualizes using `ANNUAL_HOURS=2080` (`124800.0 USD` median); `merge_unique_strings` deduplicates the hourly assumption so it appears once in `brief.run_notes.assumptions`. | **PASS** | `test_matrix_04_hourly_only_normalized_assumption_recorded_once` |
| 5 | **No salary** | 16 postings with no pay disclosed | `n_disclosed=0`, `n_missing=16` (`Disclosed: 0 of 16 (0.0%)`), `annual_median=None`, `salary_band` bounds remain `None`, and compensation confidence is forced to `Low` with explicit zero-pay reason. | **PASS** | `test_matrix_05_no_salary_disclosed_zero_share_median_unavailable` |
| 6 | **Mixed currency** | GBP (`£50k`) + USD (`$80k`) targeting `USD` | `convert_currency` converts via `STATIC_FX_RATES_TO_USD`, emits unified `USD` stats and `SalaryBand`, and records the static FX rate disclosure in `assumptions`. | **PASS** | `test_matrix_06_mixed_currency_gbp_usd_converted_single_currency_out` |
| 7 | **Rate limited** | HTTP `429` (`Retry-After`) across entire run | Tenacity retries 3 attempts per call honoring `Retry-After`, catches `RetryError` into `FetchResult(exhausted=True)`, continues through `broaden` cap, records `429` note, and emits an honest `"Hard to fill"` / `Low` confidence brief. | **PASS** | `test_matrix_07_rate_limited_429_all_run_degrades_no_crash` |
| 8 | **Timeout** | Page 1 succeeds (16), page 2 raises `ReadTimeout` | `fetch_postings` preserves the 16 partial postings, sets `api_exhausted=True`, records the partial/timeout note in `run_notes`, and completes synthesis. | **PASS** | `test_matrix_08_timeout_partial_results_continue` |
| 9 | **Prose reply** | LLM returns non-schema prose twice | `invoke_structured` runs 1 repair attempt, catches the 2nd validation failure, and `_fallback_brief_draft` assembles a valid `Low`-confidence brief with a fallback note. | **PASS** | `test_matrix_09_prose_reply_repairs_then_fallback` |
| 10 | **No evidence** | `ValidationError` or insight citing unknown `posting_ids` | Pydantic `Insight` validator / `validate_draft` rejects missing or fabricated `posting_ids`, triggers 1 repair attempt, and validates regenerated insights against state IDs. | **PASS** | `test_matrix_10_no_evidence_ids_rejected_and_regenerated` |

---

## 2. Live Hostile & Sparse Matrix (Gate J — `pytest -m live`)

| # | Case | Input | Observed Live Behaviour | Verdict | Verified Test |
|---|---|---|---|---|---|
| 11 | **Gate J — Marine Biologist** | `"Marine Biologist, Kochi"` (`live`, `MAX_POSTINGS=60`) | Completed in `56.14s` (`< 120s`); paused at `clarify` (`paused=True`), broadened `2` times, returned `0` Adzuna postings, and produced a validated `Low`-confidence `"Hard to fill"` brief (`salary_band=(None, None)`) with zero fabricated numbers. | **KNOWN LIMITATION** *(Adzuna India returns 0 niche research postings outside metro hubs)* | `tests/live_matrix.py::test_gate_j_live_matrix` |
| 12 | **Gate J — Enginer (typo)** | `"Enginer, Pune"` (`live`, `MAX_POSTINGS=60`) | Completed cleanly (`< 120s`, `paused=True`); resolved typo to `Software Engineer`, analysed `60` postings (`Competitive`). Unannotated Indian short-period listings (`< 5,000`) originally pulled `p25` down prior to daily/monthly period heuristics (`ADR-12`). | **KNOWN LIMITATION** *(Unannotated stipend vs daily Indian pay ambiguity)* | `tests/live_matrix.py::test_gate_j_live_matrix` |
| 13 | **Gate J — Developer remote** | `"Developer, remote"` (`live`, `MAX_POSTINGS=60`) | Completed in `60.95s` (`< 120s`); paused at `clarify` (`paused=True`) on broad title + unknown country, capped cleanly at `60` postings, converted USD salaries to `INR` via static FX (`salary_band=(10287480.0, 14561400.0)`), `outlook=Competitive`. | **PASS** | `tests/live_matrix.py::test_gate_j_live_matrix` |
