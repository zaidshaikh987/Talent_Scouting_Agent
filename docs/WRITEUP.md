# Technical Write-Up — Talent Market Scout Agent

## 1. Architecture

The agent is wired in [`talent_scout/graph.py`](../talent_scout/graph.py) as an explicit LangGraph `StateGraph(ScoutState)` with zero inline business logic:

`START -> intake -> assess_clarity -> [clarify] -> plan_search -> approve_plan -> fetch_postings -> dedupe_normalize -> assess_sufficiency -> [broaden x2 max] -> dispatch_batches -> analyze_batch[0..n] -> merge_analysis -> synthesize_brief -> render_outputs -> finalize -> END`.

Each node executes one typed transformation under strict Pydantic v2 contracts (`extra="forbid"`) while tools isolate external HTTP I/O (`AdzunaClient` via `httpx.AsyncClient` and `@tool fetch_jobs`), salary annualization/FX conversion, and skill canonicalization. Three independent loop guards bound execution: `fetch_attempt < MAX_BROADEN (2)` in `route_sufficiency`, explicit terminal branches on every conditional router (`route_clarity`, `route_plan`, `route_sufficiency`), and `recursion_limit = 50`.

For large result sets (`MAX_POSTINGS = 300`), `dispatch_batches` slices postings into minimal `BATCH_SIZE = 40` payloads and fans out via LangGraph `Send` to `analyze_batch`. Corpus statistics—percentiles (`p25`, median, `p75`), disclosure percentage, `broaden_attempts`, and exact `posting_ids` per demand, compensation, and disjoint skill cohort—are recomputed deterministically in `merge_analysis` and grounded in `synthesize_brief`. Insights are bounded by a computed confidence floor (`High >= 25`, `Medium >= 8`, else `Low`, with zero-pay compensation forced to `Low`), validation errors run one repair pass before falling back to a deterministic `Low`-confidence brief, and `brief.json` and `brief.md` render from one `MarketBrief` object.

## 2. Human-in-the-loop

Two human checkpoints use LangGraph `interrupt()` inside nodes (never in conditional edges) and resume on the same `thread_id` via `Command(resume=...)`:

1. **Clarify pause (`clarify`, Pause 1):** `assess_clarity` routes underspecified requests (`"Engineer, Texas"`) into `clarify`, asking one to three targeted questions while skipping clear requests (`"Data Analyst, Bangalore"`). Because LangGraph re-executes paused nodes from the top on resume, pre-interrupt hooks check both the in-process idempotency cache (`_EMITTED_CLARIFY_KEYS`) and committed `recorded_effects` markers (`clarify:<run_id>:attempt=<n>`) emitted upon resume. Vague answers trigger at most one follow-up before recording an explicit assumption.
2. **Plan approval (`approve_plan`, Pause 2):** After `plan_search`, the agent pauses so the reviewer can approve the `SearchPlan` or submit edits routing back to `plan_search`.

The CLI and Gradio UI use `MemorySaver` checkpointing, the FastAPI + SSE console persists checkpoints across process restarts via `AsyncSqliteSaver` (`./runs.db`), and all surfaces share `InMemoryStore` per-user currency memory recalled at `intake`.

## 3. Failure modes

Six concrete limitations and how the system responds:

1. **120-char description truncation drops late-mentioned skills** — `dedupe_normalize` hashes the first 120 characters and batch prompts truncate snippets at 240 characters, missing skills listed late in descriptions (alongside Adzuna's truncated feed snippets) — **unmitigated**.
2. **static FX drifts on non-USD pairs** — cross-currency pay converts via static `STATIC_FX_RATES_TO_USD` entries in `config.py`, drifting as spot rates move — mitigated via explicit static-rate assumptions in `run_notes` (`ADR-08`).
3. **exact fingerprints miss punctuation-only near-duplicates** — `compute_fingerprint` collapses whitespace and trailing slashes but hashes punctuation verbatim (`"C++ / Linux"` vs `"C++, Linux"`), allowing near-duplicate reposts past dedupe — **unmitigated**.
4. **broaden-twice on a niche role admits off-discipline postings** — widening `title_variants` and geography twice when `< 15` postings match can admit adjacent roles — mitigated by capping broadening at `MAX_BROADEN = 2`, logging `broaden_attempts`, and tagging thin evidence `Low`.
5. **IQR on n < 8 is near-meaningless but still printed** — when 1–7 disclosed salaries exist, `p25` and `p75` collapse around sparse outliers while still rendered — mitigated by forcing `Low` directional confidence and printing exact disclosure share (`disclosed / total`).
6. **CLI/Gradio `MemorySaver` loses an in-flight pause on restart** — while the FastAPI web console persists paused runs in SQLite (`AsyncSqliteSaver`), headless CLI and Gradio runs keep checkpoint threads in process RAM (`ADR-09`), mitigated via documentation and clear `thread_id` lookup errors.

## 4. What's next

First, fix Failure Mode 1 (`120-char` / snippet truncation) and Failure Mode 3 (punctuation near-duplicates) by extracting skills across complete posting bodies when available and stripping punctuation noise before fingerprinting. Second, swap `MemorySaver` and `InMemoryStore` for Postgres-backed LangGraph persistence (`PostgresSaver` / `PostgresStore`) so paused runs survive server restarts. Third, cache daily spot FX rates once per `thread_id`.
