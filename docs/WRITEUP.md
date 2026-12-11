# Technical Write-Up — Talent Market Scout Agent

## 1. Architecture: Explicit StateGraph & Commutative Reducers

The agent is implemented as an explicit LangGraph `StateGraph(ScoutState)` in `talent_scout/graph.py` with zero business logic in the wiring layer. State is typed end-to-end (`ScoutState`) using strict Pydantic v2 contracts (`extra="forbid"`). Because parallel `Send` map-reduce branches (`analyze_batch[n]`) complete in arbitrary order, every accumulating state channel uses a commutative, associative reducer (`merge_by_fingerprint` sorting newest-first and capping at `MAX_POSTINGS=300`; `set_union` for fingerprints; `merge_batch_summaries` sorting by `(batch_index, posting_ids)`; `merge_dropped_records`; `merge_unique_strings` for deduplicated assumptions).

Three independent loop guards prevent runaway graphs: a hard `fetch_attempt < MAX_BROADEN (2)` counter in `route_sufficiency`, explicit terminal branches on every conditional edge, and `recursion_limit=50` in `new_thread_config`. Transient network/429/5xx faults are retried with Tenacity (`RetryPolicy(max_attempts=3)` and `Retry-After` respect), while validation errors trigger at most one structured repair attempt before degrading to a deterministic `Low`-confidence fallback brief.

## 2. Human-in-the-Loop (HITL) & Checkpointing

Two human checkpoints are implemented via LangGraph `interrupt()` inside nodes (never inside conditional edges) and resumed with `Command(resume=...)` on a persistent `thread_id`:
- **Pause 1 (`clarify`, required)**: Triggered by `route_clarity` only when `assess_clarity` detects missing role discipline or unmappable/broad geography (skipping clear requests such as `"Data Analyst, Bangalore"`). Because LangGraph re-executes a paused node from line 1 upon resume, pre-interrupt side effects in `clarify` are keyed by `(run_id, attempt)` via `_emit_pre_interrupt_once` so resumption never duplicates emissions. Vague answers trigger at most one follow-up re-ask before logging an explicit assumption and proceeding.
- **Pause 2 (`approve_plan`, recommended)**: Surfaces the drafted `SearchPlan` for user approval or JSON edits; edited plans route back through `plan_search` before fetching.

Both `ScoutUISession` (`talent_scout/ui/app.py`) and `cli.py` share `new_checkpointer()` (`MemorySaver` with explicit `JsonPlusSerializer` allowlist) and `InMemoryStore` (bonus stretch goal: cross-run preferred currency memory in `intake`).

## 3. Honest Failure Modes

- **Static FX & Pay Period Heuristics**: Cross-currency postings convert via static rates (`STATIC_FX_RATES_TO_USD`) and hourly rates annualize via `2080` hrs/yr. Both are explicitly logged in `run_notes.assumptions`, but live market FX drift or non-standard shift schedules are not reflected.
- **Curated Skill Synonyms**: Well-known tech aliases (`Postgres`/`PostgreSQL`/`psql`, `k8s`/`Kubernetes`) collapse reliably, whereas emerging or highly domain-specific non-tech abbreviations fall back to lowercased surface strings unless the batch LLM unifies them.
- **Adzuna Salary Sparsity & Ambiguous Locations**: Many Adzuna listings omit compensation or provide predicted bands (`salary_is_predicted`). The agent excludes predicted/missing salaries from medians (reporting disclosure share honestly), and maps single-city names via a curated dictionary—obscure towns can trigger Pause 1 unless country context is supplied.
- **No Live Cloud Deployment Link / Fixture-Backed Samples**: Live deployment and hosted public URL (optional recommended item) are not provisioned; the app runs locally via `python -m talent_scout.cli --ui` (`Gradio`), and the committed `samples/` runs were generated against recorded Adzuna API v1 fixture payloads because live `ADZUNA_APP_ID`/`ADZUNA_APP_KEY` credentials were not configured in `.env`.

## 4. Recommended & Stretch Checklist

- **Implemented**: Minimal mobile-responsive Gradio UI (`ui/app.py`), Pause 2 (`approve_plan`), parallel `Send` batch analysis, structured-output repair + deterministic fallback, and LangGraph `InMemoryStore` currency memory across runs.
- **Not Done**: Hosted cloud deployment link (runs locally; ready for Gradio/Docker hosting once `.env` secrets are configured).

## 5. What's Next

With additional time, I would: (1) swap `MemorySaver` / `InMemoryStore` for `PostgresSaver` / `PostgresStore` for multi-instance persistence across container restarts, (2) fetch daily ECB/FX rates once per run cached in state, (3) add multi-provider job sources behind a unified `JobsProvider` protocol, and (4) stream per-node progress events directly into the UI timeline.
