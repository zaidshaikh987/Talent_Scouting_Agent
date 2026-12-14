# Talent Market Scout Agent

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![LangGraph StateGraph](https://img.shields.io/badge/LangGraph-StateGraph%20%2B%20HITL-1C3C3C)](https://langchain-ai.github.io/langgraph/)
[![LLM Providers](https://img.shields.io/badge/LLM-Claude%20%7C%20OpenAI%20%7C%20Gemini-6366F1)](#supported-llm-providers-claude-openai-gemini)
[![Pydantic v2](https://img.shields.io/badge/Pydantic-v2%20StrictModel-E92063)](https://docs.pydantic.dev/)
[![Test Suite](https://img.shields.io/badge/Tests-156%20Passing%20%7C%2091%25%20Strict%20Cov-2EA44F)](tests/)

> **A human-in-the-loop LangGraph & LangChain agent that turns a messy hiring request into an evidence-backed JSON + Markdown market brief** — live demand & 7-day recency, normalized annual compensation (`p25`, median, `p75`, disclosure share) in a single currency, canonicalized skills counted once per posting, hiring outlook, and full source `posting_ids` provenance.

> [!NOTE]
> Built around strict invariants frozen in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): zero business logic inside [`graph.py`](talent_scout/graph.py), commutative reducers for parallel `Send` map-reduce, idempotent pre-interrupt replay protection, code-computed confidence floors, and deterministic fallback synthesis on double schema failure.

---

## Problem & Solution

- **Customer Problem:** Before launching programmatic job campaigns, Joveo Customer Success Managers manually inspect scattered job boards to estimate competitiveness, salary bands, and priority skills—a slow workflow lacking traceable posting evidence. Unconstrained LLM wrappers break in real deployments by guessing ambiguous inputs, hallucinating midpoints when pay isn't disclosed, or misreading funding/monthly pay text.
- **Production Solution:** **Talent Market Scout Agent** is a typed LangGraph `StateGraph` + LangChain agent (supporting Anthropic Claude, OpenAI GPT, and Google Gemini) deployed as a live FastAPI + SSE Studio (`AsyncSqliteSaver`) and CLI. It pauses cleanly for human clarification (`clarify`) or search-plan review (`approve_plan`), queries live Adzuna listings via model-bound `@tool fetch_jobs`, computes all quantiles and disjoint `posting_ids` deterministically in Python, and outputs a strict Pydantic `MarketBrief` (JSON + Markdown).

![Talent Market Scout Agent Architecture](docs/assets/architecture.png)

---

## Clone & Run in 4 Steps

Works identically on **Windows (PowerShell)**, **macOS**, and **Linux**, and runs cleanly with **Anthropic Claude**, **OpenAI GPT**, or **Google Gemini** keys out of the box.

### 1. Clone and create a virtual environment

<table>
<tr>
<th>macOS / Linux / Git Bash</th>
<th>Windows PowerShell</th>
</tr>
<tr>
<td>

```bash
git clone https://github.com/zaidshaikh987/Talent_Scouting_Agent.git
cd Talent_Scouting_Agent
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

</td>
<td>

```powershell
git clone https://github.com/zaidshaikh987/Talent_Scouting_Agent.git
cd Talent_Scouting_Agent
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

</td>
</tr>
</table>

### 2. Configure `.env` (choose any 1 LLM key + Adzuna keys)

Copy `.env.example` (`cp .env.example .env` or `Copy-Item .env.example .env`), add your free [Adzuna API](https://developer.adzuna.com/) keys, and paste **any one** LLM key:

```env
# --- Pick ONE LLM setup (or paste OPENAI_API_KEY / GEMINI_API_KEY / ANTHROPIC_API_KEY directly) ---

# Option 1: Anthropic Claude
LLM_PROVIDER=anthropic
LLM_MODEL=claude-sonnet-4-5
LLM_API_KEY=sk-ant-...

# Option 2: OpenAI GPT
# LLM_PROVIDER=openai
# LLM_MODEL=gpt-4o-mini
# LLM_API_KEY=sk-...

# Option 3: Google Gemini
# LLM_PROVIDER=google
# LLM_MODEL=gemini-2.5-flash
# LLM_API_KEY=AIza...

# --- Required Public Jobs Feed ---
ADZUNA_APP_ID=your_adzuna_app_id
ADZUNA_APP_KEY=your_adzuna_app_key
```

> [!TIP]
> **Zero-friction provider detection:** If you leave `LLM_PROVIDER`/`LLM_MODEL` untouched after copying `.env.example` and paste `OPENAI_API_KEY=...`, `GEMINI_API_KEY=...`, `GOOGLE_API_KEY=...`, or `ANTHROPIC_API_KEY=...`, [`config.py`](talent_scout/config.py) automatically resolves the matching provider and safe default model so copied `.env` defaults never clash with your API key.

### 3. Launch the Agent (Web Studio or CLI)

<table>
<tr>
<th>Surface</th>
<th>macOS / Linux</th>
<th>Windows PowerShell</th>
</tr>
<tr>
<td><strong>FastAPI + SSE Intelligence Studio</strong> <em>(Recommended)</em><br/>Live node stream, Pause 1 & 2 forms, SQLite restart persistence (<code>./runs.db</code>), 20-bucket histogram & posting inspector at <code>http://127.0.0.1:8000</code></td>
<td>

```bash
make ui
```

</td>
<td>

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

</td>
</tr>
<tr>
<td><strong>Interactive Headless CLI</strong><br/>Pauses in terminal on <code>interrupt()</code> and resumes via <code>Command(resume=...)</code></td>
<td>

```bash
make run
```

</td>
<td>

```powershell
.\.venv\Scripts\python.exe -m talent_scout.cli
```

</td>
</tr>
<tr>
<td><strong>One-Shot Clear Sample CLI</strong></td>
<td>

```bash
python -m talent_scout.cli --role "Data Analyst" --location "Bangalore" --auto-approve
```

</td>
<td>

```powershell
.\.venv\Scripts\python.exe -m talent_scout.cli --role "Data Analyst" --location "Bangalore" --auto-approve
```

</td>
</tr>
<tr>
<td><strong>Legacy Gradio Web UI</strong> (<code>http://127.0.0.1:7860</code>)</td>
<td>

```bash
python -m talent_scout.cli --ui
```

</td>
<td>

```powershell
.\.venv\Scripts\python.exe -m talent_scout.cli --ui
```

</td>
</tr>
</table>

### 4. Verify Offline (no API keys needed)

```bash
# macOS / Linux (lint, format, strict mypy, 156 offline tests, >=90% strict coverage gate)
make check

# Windows PowerShell
.\.venv\Scripts\ruff.exe check .; .\.venv\Scripts\black.exe --check .; .\.venv\Scripts\mypy.exe; .\.venv\Scripts\mypy.exe app --strict; .\.venv\Scripts\pytest.exe -m "not live"; .\.venv\Scripts\coverage.exe report --include='*/nodes/*,*/tools/*,*/graph.py' --fail-under=90

# Weighted 46-point offline acceptance scoreboard
python scripts/acceptance_report.py
```

---

## Supported LLM Providers (`Claude` · `OpenAI` · `Gemini`)

All four structured schemas (`ClarityVerdict`, `SearchPlan`, `BatchLLMOutput`, `BriefDraft` with `extra="forbid"`) and `@tool fetch_jobs` tool-calling are verified against all three LangChain provider SDKs:

| Provider | `LLM_PROVIDER` | Default Model | Supported Key Env Vars | Structured Output & Retry Guard |
|---|---|---|---|---|
| **Anthropic Claude** | `anthropic` | `claude-sonnet-4-5` | `LLM_API_KEY` or `ANTHROPIC_API_KEY` | Strict `json_schema` + 1 validation repair + `anthropic.APIError` backoff |
| **OpenAI GPT** | `openai` | `gpt-4o-mini` | `LLM_API_KEY` or `OPENAI_API_KEY` | Strict `json_schema` + reasoning-model (`o1`/`o3`/`o4`/`gpt-5`) `temperature` guard + `openai.APIError` backoff |
| **Google Gemini** | `google` or `gemini` | `gemini-2.5-flash` | `LLM_API_KEY`, `GEMINI_API_KEY`, or `GOOGLE_API_KEY` | Strict `json_schema` + `retryDelay` honoring backoff + deterministic fallback |

> Missing credentials fail closed cleanly with `ConfigError` before making external API calls. Never commit `.env`.

---

## Graph Architecture

```mermaid
flowchart TD
    START([START]) --> intake[intake<br/>Normalize request + Store currency lookup]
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

- **Loop guards:** `fetch_attempt < MAX_BROADEN (2)` in `route_sufficiency`, explicit terminal exits on all three routers (`route_clarity`, `route_plan`, `route_sufficiency`), capped model tool calls (`MAX_MODEL_TOOL_CALLS = 8`), and `RECURSION_LIMIT = 50`.
- **Commutative state:** Accumulating channels use verified order-independent reducers (`merge_by_fingerprint`, `set_union`, `merge_batch_summaries`, `merge_dropped_records`, `merge_unique_strings`). See [`docs/STATE.md`](docs/STATE.md).

---

## Core Guarantees

| Stage | Module(s) | Guarantee |
|---|---|---|
| **1. Intake & Currency Memory** | [`intake.py`](talent_scout/nodes/intake.py) | Normalizes `HiringRequest` (`role`, `location`, ISO currency, work mode) and persists/recalls user currency preferences via LangGraph `InMemoryStore`. |
| **2. Dual HITL Pauses** | [`clarify.py`](talent_scout/nodes/clarify.py), [`plan.py`](talent_scout/nodes/plan.py) | **Pause 1 (`clarify`):** asks 1–3 targeted questions when ambiguous (at most 1 vague follow-up before recording an assumption), idempotent via `_EMITTED_CLARIFY_KEYS` + `recorded_effects`.<br>**Pause 2 (`approve_plan`):** previews editable `SearchPlan` before fetching. |
| **3. Tool-Bound Jobs Fetch** | [`gather.py`](talent_scout/nodes/gather.py), [`jobs_api.py`](talent_scout/tools/jobs_api.py) | Binds `@tool fetch_jobs` to the active chat model (`bind_tools`) over an async `httpx` + Tenacity Adzuna client honoring `Retry-After` and returning partial `FetchResult` payloads safely on per-row errors or `429`/timeout pressure. |
| **4. Normalization & Broadening** | [`salary.py`](talent_scout/tools/salary.py), [`skills.py`](talent_scout/tools/skills.py) | SHA-1 dedupes postings; annualizes hourly/daily/weekly/monthly salaries with currency-aware inference; filters startup funding text (`"€9M Series A"`), predicted pay, and `> $2.5M USD` outliers (`ADR-13`); canonicalizes skill synonyms (`Postgres` -> `PostgreSQL`, `sap` -> `SAP`) once per posting; broadens at most `2` times (`< 15` postings). |
| **5. Parallel `Send` Map-Reduce** | [`graph.py`](talent_scout/graph.py), [`analyze.py`](talent_scout/nodes/analyze.py) | Caps at `MAX_POSTINGS=300` newest-first, slices `BATCH_SIZE=40` chunks across `Send`, and deterministically computes quantiles (`p25`, median, `p75`), disclosure `%`, and exact per-dimension `posting_ids`. |
| **6. Grounded Brief & Outputs** | [`brief.py`](talent_scout/nodes/brief.py), [`render.py`](talent_scout/nodes/render.py) | Clamps insight confidence to `High >= 25` / `Medium >= 8` / `Low` (forcing `Low` when `0` pay disclosed), enforces disjoint skill cohorts, repairs once on schema error before deterministic fallback, and writes `brief.json` + `brief.md` from one `MarketBrief`. |

---

## Live Sample Runs

Committed samples under [`samples/`](samples/) were generated live against the Adzuna API and structured-output pipeline on HEAD:

| Sample | Request | Pause 1 (`clarify`) | Analysed (`Send`) | `p25` / Median / `p75` | Disclosed | Lead Skills & Outlook | Files |
|---|---|---:|---:|---|---:|---|---|
| **Clear** | `Data Analyst`, `Bangalore` | Skipped (`None`) | `100` (`3` batches) | `252,000` / `1,100,000` / `1,700,000 INR` | `13 / 100` (`13.0%`) | `Cloud, AI, Data Engineering, SQL, Python` — **Competitive** | [`brief.md`](samples/clear/brief.md) · [`brief.json`](samples/clear/brief.json) · [`questions.md`](samples/clear/questions.md) |
| **Ambiguous** | `Engineer`, `Texas` | `2` Qs (`Software Engineer`, `Austin, Texas`) | `97` (`3` batches) | `142,750` / `165,360` / `197,600 USD` | `17 / 97` (`17.5%`) | `Full-Stack, AI, Cloud, Java, React` — **Competitive** | [`brief.md`](samples/ambiguous/brief.md) · [`brief.json`](samples/ambiguous/brief.json) · [`questions.md`](samples/ambiguous/questions.md) |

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
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Dual-OS setup, verification commands, and `run_id` debugging playbook |

---

## Verification & Quality Gates

- **`ruff check .` & `black --check .`**: Zero lint or formatting violations across all 46 Python files.
- **`mypy` & `mypy app --strict`**: Clean strict type-checking across all `23` modules in `talent_scout/` and `5` modules in `app/`.
- **`pytest -m "not live"`**: `156 passed, 2 deselected` offline tests covering state reducers, dual HITL resume & idempotency, broadening/sufficiency, salary & skill normalization, FastAPI SSE + SQLite restart recovery, architecture & secret-hygiene anti-cheat checks, and sample integrity (`90.07%` total coverage, `91%` strict coverage across `nodes/`, `tools/`, `graph.py`).
- **`python scripts/acceptance_report.py`**: `46 / 46` weighted rubric invariant checks (`100.0%`).
- **Live suite (`pytest -m live --no-cov -s`)**: Optional live Adzuna + Gate J matrix tests (requires active API credentials in `.env`).

---

## Known Limitations

- **Snippet truncation:** Deduplication hashes the first 120 characters of descriptions and Adzuna feeds truncate job descriptions, causing skills mentioned late in long listings to be missed ([`WRITEUP.md`](docs/WRITEUP.md) §3.1 — *unmitigated*).
- **Punctuation near-duplicates:** `compute_fingerprint` collapses whitespace, casing, and trailing slashes, while punctuation-only variations (`"C++ / Linux"` vs `"C++, Linux"`) still hash separately (*unmitigated*).
- **Static FX table:** Cross-currency pay converts via `STATIC_FX_RATES_TO_USD` in [`config.py`](talent_scout/config.py) and explicitly discloses assumed rates in `run_notes.assumptions`.
- **CLI/Gradio RAM checkpointing:** CLI and Gradio UI use `MemorySaver` (browser reloads recover cleanly via `thread_id`, whereas full Python process restarts clear CLI/Gradio checkpoints); use the FastAPI SSE Studio (`app/`) for SQLite (`AsyncSqliteSaver`) persistence across restarts.
