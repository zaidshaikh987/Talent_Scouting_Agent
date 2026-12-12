# Technical Write-Up — Talent Market Scout Agent

## 1. Architecture

The agent is wired in [`talent_scout/graph.py`](../talent_scout/graph.py) as an explicit LangGraph `StateGraph(ScoutState)` with zero inline business logic:

`START -> intake -> assess_clarity -> [clarify] -> plan_search -> approve_plan -> fetch_postings -> dedupe_normalize -> assess_sufficiency -> [broaden x2 max] -> dispatch_batches -> analyze_batch[0..n] -> merge_analysis -> synthesize_brief -> render_outputs -> finalize -> END`.

Each node executes one typed transformation using strict Pydantic v2 contracts (`extra="forbid"`) while tools isolate external HTTP calls (`AdzunaClient` via `httpx.AsyncClient` + `@tool fetch_jobs`), salary annualization/FX conversion, and skill canonicalization. Three independent loop guards protect graph execution: `fetch_attempt < MAX_BROADEN (2)` in `route_sufficiency`, explicit terminal exits on all conditional routers (`route_clarity`, `route_plan`, `route_sufficiency`), and `recursion_limit = 50`.

For large result sets (`MAX_POSTINGS = 300`), `dispatch_batches` slices postings into bounded `BATCH_SIZE = 40` payloads and fans them out via LangGraph `Send` to `analyze_batch`. Corpus statistics—percentiles (`p25`, median, `p75`), disclosure percentage, and exact `posting_ids` per demand, compensation, and skill—are recomputed deterministically in `merge_analysis` and enforced in `synthesize_brief`. Insights are capped by a computed confidence floor (`High >= 25`, `Medium >= 8`, else `Low`), validation errors run one repair pass before falling back to a `Low`-confidence brief, and `brief.json` and `brief.md` render from one `MarketBrief` object.

## 2. Human-in-the-loop

Two human checkpoints use LangGraph `interrupt()` inside nodes (never inside conditional edges) and resume on the same `thread_id` with `Command(resume=...)`:

1. **Clarify pause (`clarify`, Pause 1):** `assess_clarity` routes unclear requests (such as `"Engineer, Texas"`) into `clarify`, emitting one to three targeted questions while skipping clear requests (`"Data Analyst, Bangalore"`). Because LangGraph re-executes paused nodes from the top on resume, pre-interrupt hooks are keyed by `(run_id, attempt)` inside `recorded_effects` to prevent double execution. Vague answers trigger at most one follow-up re-ask before recording an explicit assumption and continuing.
2. **Plan approval (`approve_plan`, Pause 2):** After `plan_search`, the agent pauses so the user can approve the `SearchPlan` or submit edited JSON routing back to `plan_search`.

Both the CLI and Gradio UI share `MemorySaver` checkpointing (surviving mid-pause reloads via `thread_id`) and `InMemoryStore` per-user currency memory at `intake`.

## 3. Failure modes

Six concrete limitations and how the system handles them:

1. **120-char description truncation drops late-mentioned skills** — `dedupe_normalize` hashes the first 120 characters and batch prompts truncate snippets at 240 characters, missing skills mentioned late in long descriptions (plus truncated Adzuna snippets) — **unmitigated**.
2. **static FX drifts on non-USD pairs** — cross-currency pay converts via static `STATIC_FX_RATES_TO_USD` entries in `config.py`, drifting as spot rates move — mitigated via explicit static-rate assumptions in `run_notes` (`ADR-08`).
3. **exact fingerprints miss punctuation-only near-duplicates** — `compute_fingerprint` collapses whitespace and trailing slashes but hashes punctuation verbatim (`"C++ / Linux"` vs `"C++, Linux"`), allowing near-duplicate reposts to survive deduplication — **unmitigated**.
4. **broaden-twice on a niche role admits off-discipline postings** — widening `title_variants` and geography twice when `< 15` postings are found can admit adjacent roles — mitigated by capping retries at `MAX_BROADEN = 2` and tagging thin corpora `Low`.
5. **IQR on n < 8 is near-meaningless but still printed** — when 1–7 disclosed salaries exist, `p25` and `p75` collapse around single outliers while still rendered — mitigated by forcing `Low` directional-only confidence tags and exact disclosure share (`disclosed / total`).
6. **MemorySaver loses an in-flight pause on restart** — active checkpoint threads exist only in process RAM, so restarting the server drops paused runs — mitigated via documentation (`ADR-09`) and `thread_id` lookup error messages.

## 4. What's next

First, fix Failure Mode 1 (`120-char` / snippet truncation) and Failure Mode 3 (punctuation near-duplicates) by passing full posting descriptions to bounded skill extraction and normalizing punctuation noise before fingerprinting. Second, swap `MemorySaver` and `InMemoryStore` for Postgres-backed LangGraph persistence (`PostgresSaver` / `PostgresStore`) so paused sessions survive server restarts. Third, cache daily spot FX rates once per `thread_id`.
