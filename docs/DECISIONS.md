# Decision Log (`docs/DECISIONS.md`)

> [!NOTE]
> Complete record of implementation decisions and **Architecture Decision Records (`ADR-01` – `ADR-13`)** explaining every threshold, guard, and trade-off.

## 1. Implementation & Tooling Decisions

| Date | Phase | Decision | Rationale |
|---|---|---|---|
| 2026-12-12 | P0 | Store master/gate prompts in `docs/prompt.md` and test/matrix specs in `tests/PROMPTS.md` | Keeps runtime LLM prompts in `prompts/*.md` separate while preserving the full prompt pack and matching Prompt B's reference to `tests/PROMPTS.md`. |
| 2026-12-12 | P0 | Place `talent_scout/` package at repo root alongside `prompts/`, `docs/`, `samples/`, `tests/` | Matches `python -m talent_scout.cli`, `pyproject.toml` `files = ["talent_scout"]`, and `"prompts/*"` lint config directly. |
| 2026-12-12 | P0 | Add `pythonpath = ["."]` to pytest config and include Google/OpenAI LangChain packages | Ensures `pytest` CLI in `Makefile` resolves `talent_scout` without editable install and supports Claude, GPT, and Gemini providers out of the box. |
| 2026-12-12 | P0 | Set `asyncio_default_fixture_loop_scope = "function"` in `pyproject.toml` | Satisfies `pytest-asyncio>=0.24` under `filterwarnings = ["error::DeprecationWarning"]`. |
| 2026-12-12 | P2 | Update `test_empty_graph_compiles` in `tests/test_p0_scaffold.py` to assert compilation via `get_graph()` | Replacing the P0 noop node with real `intake` in P2 rejects missing `raw_input` with `InvalidRequest` by design. |
| 2026-12-12 | P4 | Update `test_p2_clarify.py` post-clarify checks to assert transition to `pause_type == "plan_approval"` | Adding Pause 2 (`approve_plan`) after `plan_search` in P4 causes runs exiting `clarify` to pause cleanly at `approve_plan`. |
| 2026-12-12 | Acceptance | Exclude `tests/acceptance/` from `tests/conftest.py` CWD chdir and omit `-q` + add `--no-cov -o addopts=""` in `scripts/acceptance_report.py` | Lets `Path("samples")` in `test_c07_samples.py` resolve repo samples while keeping global `pyproject.toml` `addopts` intact and letting `-v` print per-test `PASSED`/`FAILED` lines. |

---

## 2. Architecture Decision Records

### ADR-01 — Computed confidence floor
- **Context:** Models tag confidence optimistically.
- **Decision:** Compute a floor from `n_postings`; the model may only downgrade.
- **Consequence:** Tags are auditable and never inflate thin evidence.

### ADR-02 — Deterministic fallback brief
- **Context:** Structured output can fail twice.
- **Decision:** Assemble a brief from computed statistics at `Low` confidence.
- **Consequence:** The run always delivers something honest.

### ADR-03 — Idempotent pre-interrupt work
- **Context:** The node body re-executes from the top on LangGraph `interrupt()` resume.
- **Decision:** All pre-interrupt effects are keyed by `(run_id, attempt)` inside `recorded_effects` and idempotent.
- **Consequence:** No double fetches or duplicated counters.

### ADR-04 — Static FX table
- **Context:** No free live FX service in scope.
- **Decision:** Config-held rates (`STATIC_FX_RATES_TO_USD`), disclosed in the brief.
- **Consequence:** Cross-currency runs carry a stated assumption.

### ADR-05 — Confidence thresholds 25 / 8
- **Context:** Spec requires thresholds be set and justified; models tag optimistically.
- **Decision:** Floor computed in code (`CONFIDENCE_HIGH_MIN = 25`, `CONFIDENCE_MEDIUM_MIN = 8`), model may only downgrade with a stated reason (`n_disclosed == 0` forces `Low` on compensation insights).
- **Consequence:** Thin corpora and zero-pay slices cannot inflate; `25` is the point where a median stabilises on this corpus size, `8` the point below which a single posting moves it materially.

### ADR-06 — `SUFFICIENCY_THRESHOLD = 15`
- **Context:** Broadening must trigger before the cap is reached so thin metro or niche searches automatically widen up to `MAX_BROADEN = 2` attempts.
- **Decision:** Set `SUFFICIENCY_THRESHOLD = 15`.
- **Consequence:** Healthy metro searches clear sufficiency on attempt `0`, while genuinely scarce roles broaden twice then proceed honestly with thin evidence.

### ADR-07 — `BATCH_SIZE = 40`, `MAX_POSTINGS = 300`
- **Context:** Spec requires batching above `200` postings to stay inside LLM context limits while keeping parallel latency low.
- **Decision:** Slice batches at `BATCH_SIZE = 40` so a 200-posting run yields 5 parallel `Send` branches, and cap corpus size at `MAX_POSTINGS = 300` newest-first.
- **Consequence:** Batch count (`ceil(n / 40)`, max `8`) is deterministic and bounded inside prompt token budgets.

### ADR-08 — Static FX table (rate & disclosure policy)
- **Context:** No live FX service is provisioned or required in scope, yet cross-currency postings (for example GBP and USD) must aggregate into one currency.
- **Decision:** Normalize via `STATIC_FX_RATES_TO_USD` in `talent_scout/config.py` and emit an explicit static-FX assumption whenever conversion occurs.
- **Consequence:** Cross-currency compensation metrics stay single-currency and comparable while explicitly disclosing potential FX drift against spot rates.

### ADR-09 — `MemorySaver` is in-process
- **Context:** No external PostgreSQL or Redis checkpointer is provisioned in dev scope.
- **Decision:** Default to LangGraph `MemorySaver` in-process and document that a server process restart clears active checkpoint state.
- **Consequence:** Pauses survive browser reloads cleanly within a running process, but not process restarts (replaceable via checkpointer swap in `graph.py`).

### ADR-10 — Currency memory via `InMemoryStore`
- **Context:** Repeat users in multi-run sessions should not have to restate preferred output currency across searches.
- **Decision:** Persist last explicit currency under a per-user namespace (`("user_prefs", user_id)`) in LangGraph `InMemoryStore` and recall it at `intake` only when omitted.
- **Consequence:** Cross-run convenience works out of the box, while isolation between unrelated runs depends strictly on supplying distinct `user_id` keys.

### ADR-11 — `recursion_limit = 50`
- **Context:** A worst-case run executes `intake` -> `assess_clarity` -> `clarify` (plus up to 1 re-ask) -> `plan_search` -> `approve_plan` (plus possible re-plan) -> `fetch_postings` -> `dedupe_normalize` -> `assess_sufficiency` -> 2 `broaden` cycles at 3 nodes each -> `dispatch_batches` -> up to 8 `Send` `analyze_batch` branches (at `300/40`) -> `merge_analysis` -> `synthesize_brief` (plus 1 validation repair inside node) -> `render_outputs` -> `finalize`, landing in the 40s in graph supersteps.
- **Decision:** Set `RECURSION_LIMIT = 50` in `talent_scout/config.py` with margin above worst-case non-looping traversal, while enforcing `fetch_attempt < MAX_BROADEN (2)` in `route_sufficiency`.
- **Consequence:** A max-retry and max-fanout run never exhausts `recursion_limit`, while true runaway cycles still fail closed before infinite execution.

### ADR-12 — Currency-aware unannotated salary period inference
- **Context:** Indian Adzuna listings frequently return monthly salaries (e.g., `21,000` or `28,000` INR) with `period=None` and no `"per month"` cue in the truncated snippet, collapsing `p25` below plausible annual compensation floors, while explicit `"annual"` values must stay untouched and `0.0` bounds must count as missing.
- **Decision:** Coerce non-positive (`<= 0`) bounds to missing, preserve any explicit `"period"` verbatim, infer monthly (`*12`) for unannotated INR in `[5,000, 150,000)` and USD-equivalent in `[1,000, 15,000)` (plus daily/hourly sub-thresholds), and disclose the inferred period in `assumptions`.
- **Consequence:** Unannotated monthly INR salaries annualize cleanly without corrupting explicit annual US/UK salaries or silent coercions.

### ADR-13 — Free-text `M` scaling context & `$2.5M` outlier guard
- **Context:** Live European job snippets containing startup funding text (e.g., `"€9M Series A"`) previously matched `_SINGLE_RE` as `9,000,000 EUR` annual salary, skewing `p75` wildly above realistic compensation.
- **Decision:** Require salary/pay context or an explicit annual cue for free-text `M`-scale tokens, ignore funding/revenue followers (`Series`, `funding`, `revenue`, `valuation`), reject free-text parsed salaries above `$2.0M USD` equivalent, and exclude unannotated API numbers exceeding `$2.5M USD` equivalent with a recorded assumption.
- **Consequence:** Real startup funding figures never contaminate compensation percentiles while genuine disclosed salaries pass untouched.
