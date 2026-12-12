# Component Inventory (`docs/COMPONENTS.md`)

Single-responsibility module register for every file under [`talent_scout/`](../talent_scout).

| path | single responsibility | why not in a neighbour | line count |
|---|---|---|---|
| `talent_scout/__init__.py` | Expose top-level package version and exports | Package root anchor shared by all submodules | 4 |
| `talent_scout/cli.py` | Parse CLI args, execute headless/UI entrypoints, and handle top-level error boundary | Isolates argv parsing and process exit codes from graph and Gradio concerns | 193 |
| `talent_scout/config.py` | Load `.env` settings, constants (`MAX_POSTINGS`, thresholds, timeouts, FX table), and fail-closed startup key checks | Centralizes tunable thresholds and env aliases so nodes/tools never call `os.getenv` directly | 113 |
| `talent_scout/errors.py` | Define shallow `ScoutError` domain exception hierarchy (`InvalidRequest`, `ApiExhausted`, `MalformedOutput`, `InsufficientData`, `ConfigError`) | Prevents circular imports between `config`, `tools`, and `nodes` | 37 |
| `talent_scout/graph.py` | Wire the LangGraph `StateGraph`, pure routers, `Send` fan-out, and retry policies with zero business logic | Enforces strict separation between graph topology and node transformations | 163 |
| `talent_scout/llm.py` | Instantiate provider chat models, cache prompt files, and execute `invoke_structured` with single-repair + fallback | Keeps LangChain provider specifics, `json_schema` enforcement, and repair logic out of individual nodes | 103 |
| `talent_scout/logging.py` | Configure run-scoped console/file logging with `run_id`/`node` contextvars and regex secret redaction | Guarantees consistent redacted log format across CLI, UI, nodes, and `httpx` | 104 |
| `talent_scout/schemas.py` | Define strict (`extra="forbid"`) Pydantic v2 data contracts passed between tools, LLMs, nodes, and renderers | Contracts stay graph-agnostic and reusable by tools/tests without importing `ScoutState` | 313 |
| `talent_scout/state.py` | Define `ScoutState` TypedDict, all commutative reducers, state update validator, and `new_thread_config` | Separates LangGraph state mutation semantics from graph wiring and schema definitions | 168 |
| `talent_scout/nodes/__init__.py` | Mark `talent_scout.nodes` Python subpackage | Standard namespace boundary isolating graph nodes from I/O tools | 1 |
| `talent_scout/nodes/intake.py` | Normalize incoming `raw_input` into `HiringRequest` and recall/save per-user currency preference in LangGraph `Store` | Isolates request normalization and `Store` access from LLM clarity evaluation | 123 |
| `talent_scout/nodes/clarify.py` | Run `assess_clarity` and manage the Pause 1 `interrupt()`/re-ask lifecycle with keyed idempotent pre-interrupt hooks | Separates human-in-the-loop question state machine from intake and search planning | 366 |
| `talent_scout/nodes/plan.py` | Draft `SearchPlan` (`plan_search`), handle Pause 2 (`approve_plan`), and expand queries (`broaden`) | Keeps search strategy planning and broadening guards independent of HTTP execution | 187 |
| `talent_scout/nodes/gather.py` | Bind `fetch_jobs` to the model (`fetch_postings`), fingerprint/normalize batch data (`dedupe_normalize`), and check `assess_sufficiency` | Coordinates tool invocations and corpus normalization before entering parallel map-reduce | 255 |
| `talent_scout/nodes/analyze.py` | Prepare `Send` batches (`dispatch_batches`), classify each slice (`analyze_batch`), and merge counts/percentiles/IDs (`merge_analysis`) | Separates parallel map-reduce aggregation from narrative brief synthesis | 390 |
| `talent_scout/nodes/brief.py` | Synthesize and ground `MarketBrief` (`synthesize_brief`), render JSON/Markdown (`render_outputs`), and record final log notes (`finalize`) | Keeps synthesis validation and single-source JSON/Markdown rendering co-located per repository spec (multi-node brief module cleanly factored into small helpers) | 790 |
| `talent_scout/tools/__init__.py` | Mark `talent_scout.tools` Python subpackage | Standard namespace boundary separating external I/O and pure normalizers from LangGraph nodes | 1 |
| `talent_scout/tools/jobs_api.py` | Implement async `AdzunaClient` (`httpx` + Tenacity retry), `@tool fetch_jobs`, country inference, and typed `FetchResult` tracking | Isolates external HTTP transport, auth query params, and rate-limit handling from graph nodes | 406 |
| `talent_scout/tools/salary.py` | Parse free-text salaries, annualize non-annual periods, flag predicted pay, and convert via static FX rates | Keeps unit arithmetic, period regexes, and FX conversion pure and independently testable | 239 |
| `talent_scout/tools/skills.py` | Extract skills once per posting and map variants to canonical casing via `_SKILL_SYNONYMS` | Separates text token matching and synonym tables from LLM batch classification | 187 |
| `talent_scout/ui/__init__.py` | Mark `talent_scout.ui` Python subpackage | Namespace boundary isolating Gradio web interface from headless core | 1 |
| `talent_scout/ui/app.py` | Provide `ScoutUISession` and the mobile-responsive Gradio UI handling both pause forms, reload recovery, and error display | Keeps frontend widget layout and UI state serialization separate from CLI and core graph | 344 |
