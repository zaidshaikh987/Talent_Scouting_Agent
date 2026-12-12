# Decision Log

Architectural, implementation, and tooling decisions made autonomously during development.

| Date | Phase | Decision | Rationale |
|---|---|---|---|
| 2026-12-12 | P0 | Store master/gate prompts in `docs/prompt.md` and test/matrix specs in `tests/PROMPTS.md` | Keeps runtime LLM prompts in `prompts/*.md` separate while preserving the full prompt pack and matching Prompt B's reference to `tests/PROMPTS.md`. |
| 2026-12-12 | P0 | Place `talent_scout/` package at repo root alongside `prompts/`, `docs/`, `samples/`, `tests/` | Matches `python -m talent_scout.cli`, `pyproject.toml` `files = ["talent_scout"]`, and `"prompts/*"` lint config directly. |
| 2026-12-12 | P0 | Add `pythonpath = ["."]` to pytest config and include Google/OpenAI LangChain packages | Ensures `pytest` CLI in `Makefile` resolves `talent_scout` without editable install and supports Claude, GPT, and Gemini providers out of the box. |
| 2026-12-12 | P0 | Set `asyncio_default_fixture_loop_scope = "function"` in `pyproject.toml` | Satisfies `pytest-asyncio>=0.24` under `filterwarnings = ["error::DeprecationWarning"]`. |
| 2026-12-12 | P2 | Update `test_empty_graph_compiles` in `tests/test_p0_scaffold.py` to assert compilation via `get_graph()` | Replacing the P0 noop node with real `intake` in P2 rejects missing `raw_input` with `InvalidRequest` by design. |
| 2026-12-12 | P4 | Update `test_p2_clarify.py` post-clarify checks to assert transition to `pause_type == "plan_approval"` | Adding Pause 2 (`approve_plan`) after `plan_search` in P4 causes runs exiting `clarify` to pause cleanly at `approve_plan`. |

## Architecture Decision Records

### ADR-01 — Computed confidence floor
Context: models tag confidence optimistically.
Decision: compute a floor from n_postings; the model may only downgrade.
Consequence: tags are auditable and never inflate thin evidence.

### ADR-02 — Deterministic fallback brief
Context: structured output can fail twice.
Decision: assemble a brief from computed statistics at Low confidence.
Consequence: the run always delivers something honest.

### ADR-03 — Idempotent pre-interrupt work
Context: the node body re-executes on resume.
Decision: all pre-interrupt effects are keyed and idempotent.
Consequence: no double fetches or duplicated counters.

### ADR-04 — Static FX table
Context: no free live FX in scope.
Decision: config-held rates, disclosed in the brief.
Consequence: cross-currency runs carry a stated assumption.

### ADR-05 — Confidence thresholds 25 / 8
Context: spec requires thresholds be set and justified; models tag optimistically.
Decision: floor computed in code (`CONFIDENCE_HIGH_MIN = 25`, `CONFIDENCE_MEDIUM_MIN = 8`), model may only downgrade with a stated reason.
Consequence: thin corpora cannot inflate; 25 is the point where a median stabilises on this corpus size, 8 the point below which a single posting moves it materially.

### ADR-06 — SUFFICIENCY_THRESHOLD 15
Context: broadening must trigger before the cap is reached so thin metro or niche searches automatically widen up to `MAX_BROADEN = 2` attempts.
Decision: set `SUFFICIENCY_THRESHOLD = 15`.
Consequence: healthy metro searches clear sufficiency on attempt 0, while genuinely scarce roles broaden twice then proceed honestly with thin evidence.

### ADR-07 — BATCH_SIZE 40, MAX_POSTINGS 300
Context: spec requires batching above 200 postings to stay inside LLM context limits while keeping parallel latency low.
Decision: slice batches at `BATCH_SIZE = 40` so a 200-posting run yields 5 parallel `Send` branches, and cap corpus size at `MAX_POSTINGS = 300` newest-first.
Consequence: batch count (`ceil(n / 40)`, max 8) is deterministic and bounded inside prompt token budgets.

### ADR-08 — Static FX table (rate & disclosure policy)
Context: no live FX service is provisioned or required in scope, yet cross-currency postings (for example GBP and USD) must aggregate into one currency.
Decision: normalize via `STATIC_FX_RATES_TO_USD` in `talent_scout/config.py` and emit an explicit static-FX assumption whenever conversion occurs.
Consequence: cross-currency compensation metrics stay single-currency and comparable while explicitly disclosing potential FX drift against spot rates.

### ADR-09 — MemorySaver is in-process
Context: no external PostgreSQL or Redis checkpointer is provisioned in dev scope.
Decision: default to LangGraph `MemorySaver` in-process and document that a server process restart clears active checkpoint state.
Consequence: pauses survive browser reloads cleanly within a running process, but not process restarts (replaceable via checkpointer swap in `graph.py`).

### ADR-10 — Currency memory via InMemoryStore
Context: repeat users in multi-run sessions should not have to restate preferred output currency across searches.
Decision: persist last explicit currency under a per-user namespace (`("user_prefs", user_id)`) in LangGraph `InMemoryStore` and recall it at `intake` only when omitted.
Consequence: cross-run convenience works out of the box, while isolation between unrelated runs depends strictly on supplying distinct `user_id` keys.

### ADR-11 — recursion_limit 50
Context: a worst-case run executes `intake` -> `assess_clarity` -> `clarify` (plus up to 1 re-ask) -> `plan_search` -> `approve_plan` (plus possible re-plan) -> `fetch_postings` -> `dedupe_normalize` -> `assess_sufficiency` -> 2 `broaden` cycles at 3 nodes each -> `dispatch_batches` -> up to 8 `Send` `analyze_batch` branches (at `300/40`) -> `merge_analysis` -> `synthesize_brief` (plus 1 validation repair inside node) -> `render_outputs` -> `finalize`, landing in the 40s in graph supersteps.
Decision: set `RECURSION_LIMIT = 50` in `talent_scout/config.py` with margin above worst-case non-looping traversal, while enforcing `fetch_attempt < MAX_BROADEN (2)` in `route_sufficiency`.
Consequence: a max-retry and max-fanout run never exhausts `recursion_limit`, while true runaway cycles still fail closed before infinite execution.

