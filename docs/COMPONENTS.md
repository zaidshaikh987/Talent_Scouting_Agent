# Component Inventory (`docs/COMPONENTS.md`)

> [!NOTE]
> Single-responsibility module register for all `23` Python files under [`talent_scout/`](../talent_scout) and `5` FastAPI Studio modules under [`app/`](../app). Line counts match HEAD directly.

## 1. Core Agent (`talent_scout/`)

| Path | Single Responsibility | Why Not in a Neighbour | Lines |
|---|---|---|---:|
| [`talent_scout/__init__.py`](../talent_scout/__init__.py) | Expose top-level package version and exports | Package root anchor shared by all submodules | 4 |
| [`talent_scout/cli.py`](../talent_scout/cli.py) | Parse CLI args, run headless/UI entrypoints, and handle top-level error boundary | Isolates argv parsing and process exit codes from graph and Gradio concerns | 193 |
| [`talent_scout/config.py`](../talent_scout/config.py) | Load `.env` settings, thresholds (`MAX_POSTINGS`, FX rates), provider/model auto-resolution, and fail-closed checks | Centralizes tunable thresholds and env/provider aliases so nodes/tools never call `os.getenv` | 172 |
| [`talent_scout/errors.py`](../talent_scout/errors.py) | Define shallow `ScoutError` domain exception hierarchy (`InvalidRequest`, `ApiExhausted`, `MalformedOutput`, `InsufficientData`, `ConfigError`) | Prevents circular imports between `config`, `tools`, and `nodes` | 37 |
| [`talent_scout/graph.py`](../talent_scout/graph.py) | Wire the LangGraph `StateGraph`, pure routers, `Send` fan-out, and retry policies with zero business logic | Enforces strict separation between graph topology and node transformations | 164 |
| [`talent_scout/llm.py`](../talent_scout/llm.py) | Instantiate Claude/OpenAI/Gemini chat models, cache prompts, and run `invoke_structured` with backoff + single repair + fallback | Keeps provider quirks, `json_schema` enforcement, and transient 503/429 handling out of nodes | 215 |
| [`talent_scout/logging.py`](../talent_scout/logging.py) | Configure run-scoped console/file logging with `run_id`/`node` contextvars and regex secret redaction | Guarantees consistent redacted log formatting across CLI, UI, nodes, and `httpx` | 104 |
| [`talent_scout/schemas.py`](../talent_scout/schemas.py) | Define strict (`extra="forbid"`) Pydantic v2 data contracts passed between tools, LLMs, nodes, and renderers | Contracts stay graph-agnostic and reusable without importing `ScoutState` | 345 |
| [`talent_scout/state.py`](../talent_scout/state.py) | Define `ScoutState` TypedDict, all commutative reducers, state update validator, and `new_thread_config` | Separates LangGraph state mutation semantics from graph wiring and Pydantic schemas | 168 |
| [`talent_scout/nodes/__init__.py`](../talent_scout/nodes/__init__.py) | Mark `talent_scout.nodes` Python subpackage | Standard namespace boundary isolating graph nodes from I/O tools | 1 |
| [`talent_scout/nodes/analyze.py`](../talent_scout/nodes/analyze.py) | Prepare `Send` batches (`dispatch_batches`), classify each slice (`analyze_batch`), and merge stats/IDs (`merge_analysis`) | Separates parallel map-reduce aggregation from narrative brief synthesis | 412 |
| [`talent_scout/nodes/brief.py`](../talent_scout/nodes/brief.py) | Synthesize `MarketBrief` (`synthesize_brief`), enforce confidence floors, validate evidence IDs, and split skill cohorts | Isolates LLM brief synthesis, grounding, and validation from JSON/Markdown rendering | 892 |
| [`talent_scout/nodes/clarify.py`](../talent_scout/nodes/clarify.py) | Run `assess_clarity` and manage Pause 1 (`clarify`) + Pause 2 (`approve_plan`) `interrupt()` lifecycles with idempotent pre-interrupt hooks | Separates human-in-the-loop question/approval state machines from intake and planning | 406 |
| [`talent_scout/nodes/gather.py`](../talent_scout/nodes/gather.py) | Bind `fetch_jobs` (`fetch_postings`), fingerprint/normalize data (`dedupe_normalize`), and evaluate `assess_sufficiency` | Coordinates tool invocations and corpus normalization before parallel map-reduce | 337 |
| [`talent_scout/nodes/intake.py`](../talent_scout/nodes/intake.py) | Normalize incoming `raw_input` into `HiringRequest` and recall/save per-user currency memory in LangGraph `Store` | Isolates request normalization and `Store` access from LLM clarity evaluation | 132 |
| [`talent_scout/nodes/plan.py`](../talent_scout/nodes/plan.py) | Draft `SearchPlan` (`plan_search`) and expand queries (`broaden`) | Keeps search strategy planning and broadening guards independent of HTTP execution | 260 |
| [`talent_scout/nodes/render.py`](../talent_scout/nodes/render.py) | Deterministically render `MarketBrief` to JSON/Markdown (`render_json`, `render_markdown`), write `samples/` (`render_outputs`), and log `finalize` | Separates pure presentation formatting and file output from LLM synthesis/grounding | 169 |
| [`talent_scout/tools/__init__.py`](../talent_scout/tools/__init__.py) | Mark `talent_scout.tools` Python subpackage | Standard namespace boundary separating external I/O and pure normalizers from nodes | 1 |
| [`talent_scout/tools/jobs_api.py`](../talent_scout/tools/jobs_api.py) | Implement async `AdzunaClient` (`httpx` + Tenacity retry), `@tool fetch_jobs`, country inference, and `FetchResult` tracking | Isolates external HTTP transport, auth query params, and rate-limit handling from graph nodes | 467 |
| [`talent_scout/tools/salary.py`](../talent_scout/tools/salary.py) | Parse free-text pay (filtering non-salary funding noise), annualize hourly/daily/weekly/monthly INR/USD, flag predicted pay, and apply static FX | Keeps unit arithmetic, period inference, and FX conversion pure and independently testable | 423 |
| [`talent_scout/tools/skills.py`](../talent_scout/tools/skills.py) | Canonicalize skill variants via `_SKILL_SYNONYMS`, count once per posting, filter role-title noise, and format display casing | Separates text token matching and synonym tables from LLM batch classification | 238 |
| [`talent_scout/ui/__init__.py`](../talent_scout/ui/__init__.py) | Mark `talent_scout.ui` Python subpackage | Namespace boundary isolating Gradio web interface from headless core | 1 |
| [`talent_scout/ui/app.py`](../talent_scout/ui/app.py) | Provide `ScoutUISession` and the mobile-responsive Gradio UI handling both pause forms, reload recovery, and error display | Keeps frontend widget layout and UI state serialization separate from CLI and core graph | 344 |

## 2. FastAPI + SSE Studio (`app/`)

| Path | Single Responsibility | Why Not in a Neighbour | Lines |
|---|---|---|---:|
| [`app/__init__.py`](../app/__init__.py) | Mark `app` Python web package | Isolates FastAPI HTTP/SSE console cleanly from `talent_scout` core graph | 1 |
| [`app/events.py`](../app/events.py) | Define Pydantic SSE `StreamEvent` contract (`seq`, `Last-Event-ID` ring buffer, fan-out queues) | Keeps SSE event framing and replay buffering independent of LangGraph execution | 116 |
| [`app/main.py`](../app/main.py) | Expose FastAPI REST + SSE routes (`/runs`, `/runs/{id}/events`, `/resume`, `/brief`, `/postings`) and static Studio assets | Keeps HTTP routing/status codes separate from async runner lifecycle and SQLite schema | 396 |
| [`app/runner.py`](../app/runner.py) | Bridge `graph.astream(["updates", "custom", "tasks"])` and `Command(resume=...)` to SSE events + histogram metrics | Isolates LangGraph task streaming, cancel safety, and derived UI payloads from FastAPI routes | 799 |
| [`app/store.py`](../app/store.py) | Persist run metadata, strict sanitized requests, event history, and `AsyncSqliteSaver` checkpoints in `./runs.db` | Keeps SQLite schema and restart-safe checkpoint persistence separate from in-memory channels | 273 |
