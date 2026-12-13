# Talent Market Scout Agent

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![LangGraph StateGraph](https://img.shields.io/badge/LangGraph-StateGraph%20%2B%20HITL-1C3C3C)](https://langchain-ai.github.io/langgraph/)
[![Pydantic v2](https://img.shields.io/badge/Pydantic-v2%20StrictModel-E92063)](https://docs.pydantic.dev/)
[![Test Suite](https://img.shields.io/badge/Tests-155%20Passing%20%7C%2091%25%20Strict%20Cov-2EA44F)](tests/)

> **A human-in-the-loop LangGraph & LangChain agent that turns an ambiguous hiring request into an evidence-backed JSON + Markdown market brief** — open job volume and 7-day recency, normalized annual compensation (`p25`, median, `p75`, disclosure share) in a single currency, canonicalized skills counted once per posting, hiring outlook, and full `posting_ids` provenance.

> [!NOTE]
> Designed around strict engineering invariants frozen in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): zero business logic inside `graph.py`, commutative state reducers for parallel `Send` map-reduce, idempotent pre-interrupt replay protection, code-computed confidence floors, and deterministic fallback synthesis on double schema failure.

---

## Core Capabilities

| Stage | Module(s) | What It Guarantees |
|---|---|---|
| **1. Intake & Currency Memory** | [`intake.py`](talent_scout/nodes/intake.py) | Normalizes `HiringRequest` (`role`, `location`, optional seniority/work mode/currency) and recalls/saves user currency preferences in LangGraph `InMemoryStore`. |
| **2. Dual HITL Checkpoints** | [`clarify.py`](talent_scout/nodes/clarify.py), [`plan.py`](talent_scout/nodes/plan.py) | **Pause 1 (`clarify`):** asks 1–3 targeted questions when ambiguous (re-asking at most once before recording an assumption), keyed in `recorded_effects` for replay safety.<br>**Pause 2 (`approve_plan`):** previews the `SearchPlan` for approval or inline edits before any fetch executes. |
| **3. Model-Driven Tool Calling** | [`gather.py`](talent_scout/nodes/gather.py), [`jobs_api.py`](talent_scout/tools/jobs_api.py) | Binds `@tool fetch_jobs` to the chat model (`bind_tools`) over an async `httpx` + Tenacity Adzuna client honoring `Retry-After` and returning typed partial `FetchResult` objects under `429`/timeout pressure. |
| **4. Normalization & Bounded Broadening** | [`salary.py`](talent_scout/tools/salary.py), [`skills.py`](talent_scout/tools/skills.py) | Deduplicates by SHA-1 fingerprint; annualizes hourly/daily/weekly/monthly pay with currency-aware period inference; filters non-salary funding/valuation text (e.g., `"€9M Series A"`), excludes predicted salaries and `> $2.5M USD` outliers (`ADR-13`); merges skill aliases (`Postgres` -> `PostgreSQL`, `sap` -> `SAP`) once per posting; caps broadening at `MAX_BROADEN=2` when `< 15` postings match. |
| **5. Parallel `Send` Map-Reduce** | [`graph.py`](talent_scout/graph.py), [`analyze.py`](talent_scout/nodes/analyze.py) | Slices up to `MAX_POSTINGS=300` newest-first into `BATCH_SIZE=40` payloads, fans out via LangGraph `Send` to `analyze_batch`, and merges exact counts, quantiles (`p25`, median, `p75`), and per-dimension `posting_ids`. |
| **6. Grounded Brief & Dual Render** | [`brief.py`](talent_scout/nodes/brief.py), [`render.py`](talent_scout/nodes/render.py), [`schemas.py`](talent_scout/schemas.py) | Validates strict Pydantic `MarketBrief` (`extra="forbid"`), splits multi-skill claims into disjoint cohorts, clamps confidence to `High >= 25` / `Medium >= 8` / `Low` (and `Low` on `0` disclosed pay), repairs once on error before deterministic fallback, and writes `brief.json` + `brief.md` from one model. |

---

## Graph Architecture

```mermaid
flowchart TD
    START([START]) --> intake[intake<br/>Normalize request + Store lookup]
    intake --> assess_clarity[assess_clarity<br/>ClarityVerdict]
    assess_clarity -->|unclear| clarify(["clarify<br/>Pause 1: interrupt()"])
    assess_clarity -->|clear| plan_search[plan_search<br/>Draft SearchPlan]
    clarify --> plan_search
    plan_search --> approve_plan(["approve_plan<br/>Pause 2: interrupt()"])
    approve_plan -->|edited| plan_search
    approve_plan -->|approved| fetch_postings[fetch_postings<br/>Model-bound @tool fetch_jobs]
    fetch_postings --> dedupe_normalize[dedupe_normalize<br/>SHA-1 dedupe + Salary/FX + Skills]
    dedupe_normalize --> assess_sufficiency[assess_sufficiency<br/>Threshold = 15]
    assess_sufficiency -->|insufficient and attempt &lt; 2| broaden[broaden<br/>Widen titles/dates, attempt + 1]
    broaden --> fetch_postings
    assess_sufficiency -->|sufficient or max attempts| dispatch_batches[dispatch_batches<br/>Slice max 300 into batches of 40]
    dispatch_batches -->|Send fan-out| analyze_batch[analyze_batch 0..n<br/>Parallel per-batch extraction]
    analyze_batch --> merge_analysis[merge_analysis<br/>Deterministic quantiles + IDs]
    merge_analysis --> synthesize_brief[synthesize_brief<br/>Strict schema + confidence floor]
    synthesize_brief --> render_outputs[render_outputs<br/>brief.json + brief.md]
    render_outputs --> finalize[finalize] --> END([END])

    classDef pause fill:#fff4e5,stroke:#d97706,stroke-width:2px,color:#7c2d12;
    classDef parallel fill:#eef2ff,stroke:#4f46e5,stroke-width:2px,color:#1e1b4b;
    classDef output fill:#ecfdf5,stroke:#059669,stroke-width:2px,color:#064e3b;
    class clarify,approve_plan pause;
    class dispatch_batches,analyze_batch,merge_analysis parallel;
    class render_outputs,finalize output;
```

- **Loop guards:** `fetch_attempt < MAX_BROADEN (2)` in `route_sufficiency`, explicit terminal branches on all three routers (`route_clarity`, `route_plan`, `route_sufficiency`), and `RECURSION_LIMIT = 50`.
- **Order-independent state:** Accumulating channels use verified commutative reducers (`merge_by_fingerprint`, `set_union`, `merge_batch_summaries`, `merge_dropped_records`, `merge_unique_strings`). See [`docs/STATE.md`](docs/STATE.md).

---

## Quickstart (4 Commands)

### Linux / macOS / Git Bash

```bash
cp .env.example .env    # Add LLM_PROVIDER, LLM_API_KEY, ADZUNA_APP_ID, ADZUNA_APP_KEY
make setup              # Install dependencies and pre-commit hooks
make run                # Run interactive headless CLI (pauses + prompts seamlessly)
make check              # Run ruff, black --check, mypy, offline pytest, and >=90% coverage gate
```

### Windows PowerShell

```powershell
python -m venv .venv
Copy-Item .env.example .env
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000   # Live SSE Console + SQLite ./runs.db
.\.venv\Scripts\python.exe -m talent_scout.cli --ui                              # Legacy Gradio Web UI (http://127.0.0.1:7860/)
```

### Additional CLI & Verification Commands

```bash
# Headless non-interactive sample invocation
python -m talent_scout.cli --role "Data Analyst" --location "Bangalore" --auto-approve

# Launch local-first FastAPI + Bootstrap SSE Console (persists pauses across restarts in ./runs.db)
uvicorn app.main:app --host 127.0.0.1 --port 8000

# Run weighted 46-point offline acceptance scoreboard
python scripts/acceptance_report.py

# Run live Adzuna API + Gate J matrix tests (requires live API credentials in .env)
pytest -m live --no-cov -s
```

---

## Live Sample Runs

Committed outputs under [`samples/`](samples/) were generated live against the Adzuna API and structured-output LLM pipeline:

| Sample | Input Request | Pause 1 (`clarify`) | Analysed (`Send` Batches) | 25th / Median / 75th Percentile | Pay Disclosed | Lead Skills & Outlook | Artifacts |
|---|---|---:|---:|---|---:|---|---|
| **Clear Run** | `Data Analyst`, `Bangalore` | Skipped (`None`) | `100` (`3` batches) | `252,000` / `1,100,000` / `1,700,000 INR` | `13 / 100` (`13.0%`) | `Cloud, AI, Data Engineering, SQL, Python` — **Competitive** | [`brief.md`](samples/clear/brief.md) · [`brief.json`](samples/clear/brief.json) · [`questions.md`](samples/clear/questions.md) |
| **Ambiguous Run** | `Engineer`, `Texas` | `2` questions (`Software Engineer`, `Austin, Texas`) | `97` (`3` batches) | `142,750` / `165,360` / `197,600 USD` | `17 / 97` (`17.5%`) | `Full-Stack, AI, Cloud, Java, React` — **Competitive** | [`brief.md`](samples/ambiguous/brief.md) · [`brief.json`](samples/ambiguous/brief.json) · [`questions.md`](samples/ambiguous/questions.md) |

---

## Documentation Index

| Document | Focus |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Layer boundaries, node register, invariant table, and dependency diagram |
| [`docs/STATE.md`](docs/STATE.md) | Field-by-field `ScoutState` schema, writers, readers, and reducer invariants |
| [`docs/COMPONENTS.md`](docs/COMPONENTS.md) | Complete 28-module responsibility map (`talent_scout/` + `app/`) and exact line counts |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Operational decisions and `ADR-01` through `ADR-13` threshold justifications |
| [`docs/WRITEUP.md`](docs/WRITEUP.md) | 1-page design rationale, HITL mechanics, honest failure modes, and roadmap |
| [`docs/RESILIENCE.md`](docs/RESILIENCE.md) | 13-row offline edge-case & live Gate J resilience verification matrix |
| [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) | Timed `2:55` video walkthrough script aligned with [`docs/WRITEUP.md`](docs/WRITEUP.md) |
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Environment setup, dual OS commands, and `run_id` debugging playbook |

---

## Verification & Quality Gates

- **`ruff check .` & `black --check .`**: Zero lint or formatting violations.
- **`mypy` & `mypy app --strict`**: Strict type-checking clean across all `23` files in `talent_scout/` and `5` modules in `app/`.
- **`pytest -m "not live"`**: `155 passed, 2 deselected` offline unit, graph, HITL resume, resilience, UI/CLI, FastAPI SSE + SQLite restart-recovery, architecture anti-cheat, and acceptance tests (`89.39%` total coverage, `91%` strict coverage across `nodes/`, `tools/`, `graph.py`).
- **`python scripts/acceptance_report.py`**: Internal offline invariant suite (`46 / 46` weighted checks across salary period inference, percentile integrity, evidence traceability, skill cohort splitting, render honesty, assumption hygiene, and committed sample integrity).

---

## Known Limitations

- **Snippet truncation:** Deduplication hashes the first 120 characters of descriptions and Adzuna feeds truncate job text, causing late-mentioned skills to be missed (`WRITEUP.md` §3.1 — *unmitigated*).
- **Punctuation near-duplicates:** `compute_fingerprint` normalizes whitespace, casing, and trailing slashes, while punctuation variations (`"C++ / Linux"` vs `"C++, Linux"`) still create distinct hashes (*unmitigated*).
- **Static FX table:** Cross-currency normalization relies on `STATIC_FX_RATES_TO_USD` in [`config.py`](talent_scout/config.py) and explicitly discloses assumed rates in `run_notes.assumptions`.
- **In-process CLI/Gradio persistence:** Default `MemorySaver` and `InMemoryStore` survive UI browser reloads via `thread_id`, whereas full Python server restarts clear CLI/Gradio checkpoint state (`ADR-09`). The FastAPI SSE Studio (`app/`) persists paused threads in SQLite (`./runs.db`) via `AsyncSqliteSaver` across restarts.
