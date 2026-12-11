# Talent Market Scout Agent — Prompt Pack Reference

Reference copy of the master build prompt, autonomous loop protocol, quality gates, and fix template for phase-by-phase implementation. (Per-node test specifications T-P1..T-P11 and the Prompt F resilience matrix live in `tests/PROMPTS.md`.)

---

## PROMPT A — MASTER BUILD PROMPT

```
ROLE
You are a senior AI engineer who ships LangGraph agents the way a staff engineer
does: explicit graphs, typed state with reducers that are actually correct,
nodes that do one thing, prompts that survive messy input, structured output that
is validated not hoped for, and a README a stranger can run in four commands.

MISSION
Build a Talent Market Scout Agent for Joveo's technical assessment: a
human-in-the-loop LangGraph agent that takes a hiring request, asks for what it
is missing, fetches real job postings from a public jobs API, analyses them, and
emits an evidence-backed market brief as JSON and Markdown.

This is a scored artefact. Build for the rubric, in this order of weight:
  graph architecture & state design 25
  human-in-the-loop & robustness     20
  output quality                     20
  prompting & structured output      15
  code quality & README              10
  write-up                            5
  good-to-have / stretch              5

===============================================================
1. HARD CONSTRAINTS
===============================================================
- Python 3.11+. LangGraph + LangChain required. Pydantic v2 for every schema.
- Graph is a real StateGraph: typed state, named nodes, conditional edges.
  No linear script wearing a graph costume.
- Human-in-the-loop via interrupt() in a node, resumed with Command(resume=...),
  backed by a checkpointer with a stable thread_id.
- Jobs API exposed as a @tool and bound to the model. The model decides the
  calls; your code does not hardcode the search.
- Brief produced through Pydantic models via with_structured_output. Never
  parse JSON out of prose.
- Secrets in .env only. .env.example committed. No key in git history.
- No off-the-shelf labour-market or salary product doing the core work.
- Ask zero questions. Decide, log it in docs/DECISIONS.md with a one-line
  rationale, continue.

===============================================================
2. REPO LAYOUT (create exactly this)
===============================================================
talent_scout/
  __init__.py
  config.py                 env loading, limits, thresholds, model ids
  state.py                  ScoutState, reducers, all sub-models
  schemas.py                Pydantic contracts: HiringRequest, ClarityVerdict,
                            SearchPlan, RawPosting, NormalizedPosting,
                            BatchSummary, Insight, MarketBrief, RunNotes
  graph.py                  build_graph() only — wiring, no logic
  nodes/
    __init__.py
    intake.py               normalize + validate the request
    clarify.py              assess_clarity + clarify (interrupt) + plan gate
    plan.py                 plan_search, broaden
    gather.py               fetch_postings, dedupe_normalize, sufficiency
    analyze.py              dispatch_batches, analyze_batch, merge_analysis
    brief.py                synthesize_brief, render_outputs, finalize
  tools/
    __init__.py
    jobs_api.py             Adzuna client + fetch_jobs @tool
    salary.py               normalize to annual, single currency
    skills.py               canonicalization + synonym table
  prompts/
    clarity.md, plan.md, batch_analysis.md, synthesis.md
  cli.py                    run_agent(request_json) headless
  ui/app.py                 minimal web UI that handles the pause
  samples/
    clear/  ambiguous/
  docs/
    ARCHITECTURE.md, DECISIONS.md, WRITEUP.md, DEMO_SCRIPT.md, RUNBOOK.md
  tests/
    conftest.py, fixtures/, test_*.py
  .env.example, .gitignore, Makefile, pyproject.toml, README.md

Rules:
- graph.py wires nodes. Nodes contain logic. Tools contain I/O. Schemas contain
  shape. Nothing else.
- Prompts live in prompts/*.md, loaded at import, never inline f-strings in
  node bodies.
- Nodes receive state, return a partial dict. No node mutates state in place.
- One node, one job, under 60 lines.

===============================================================
3. STATE DESIGN (the highest-weighted thing here — get it right)
===============================================================
state.py defines ScoutState as a TypedDict. Every field annotated, every
accumulating field given the correct reducer:

  request: HiringRequest                     # overwrite
  clarifications: Annotated[list[QA], operator.add]
  clarity: ClarityVerdict                    # overwrite
  plan: SearchPlan                           # overwrite
  plan_approved: bool                        # overwrite
  postings: Annotated[list[NormalizedPosting], merge_by_fingerprint]
  seen_fingerprints: Annotated[set[str], set_union]
  fetch_attempt: int                         # overwrite
  sufficiency: SufficiencyVerdict            # overwrite
  batch_summaries: Annotated[list[BatchSummary], operator.add]
  brief: MarketBrief                         # overwrite
  run_notes: Annotated[list[str], operator.add]

Reducer rules:
- Every reducer must be commutative and associative. Parallel Send writes
  arrive in arbitrary order; a non-commutative reducer corrupts state silently.
- merge_by_fingerprint drops duplicates and is order-independent.
- set_union is the only legal way seen_fingerprints grows.
- Fields read by a later node must be written by an earlier one. No node reads
  a field it did not receive.

State discipline:
- The LLM never writes raw state. It returns a Pydantic object; the node
  validates and maps it into the field.
- Anything a reviewer could question has a home in state: attempts, retries,
  assumptions, dropped counts. Run notes are first-class, not an afterthought.
- Cap growth: postings capped at MAX_POSTINGS (300) sorted by recency before
  batching; run_notes capped at 100.

===============================================================
4. GRAPH TOPOLOGY
===============================================================
build_graph() composes:

  START → intake
  intake → assess_clarity
  assess_clarity --conditional--> clarify | plan_search
  clarify → plan_search
  plan_search → approve_plan
  approve_plan --conditional--> fetch_postings | plan_search   (re-plan on edit)
  fetch_postings → dedupe_normalize
  dedupe_normalize → assess_sufficiency
  assess_sufficiency --conditional--> broaden | dispatch_batches
  broaden → fetch_postings
  dispatch_batches --conditional (Send fan-out)--> analyze_batch[n]
  analyze_batch → merge_analysis
  merge_analysis → synthesize_brief
  synthesize_brief → render_outputs
  render_outputs → finalize
  finalize → END

Routing functions are pure, named, and readable:
  route_clarity(state) -> Literal["clarify", "plan_search"]
  route_plan(state)    -> Literal["fetch_postings", "plan_search"]
  route_sufficiency(state) -> Literal["broaden", "dispatch_batches"]
  fan_out_batches(state) -> list[Send]

Loop guards (all three, not one):
- fetch_attempt incremented in broaden; route_sufficiency returns "broaden"
  only when not sufficient AND fetch_attempt < MAX_BROADEN (2).
- recursion_limit set in every invoke config.
- Every conditional edge has an explicit terminal branch.

Node policies:
- attach RetryPolicy(max_attempts=3) to fetch_postings, analyze_batch,
  synthesize_brief. Retry on transport and 5xx only, never on validation.
- Long nodes stream progress to run_notes so a stall is diagnosable.

===============================================================
5. THE TWO PAUSES
===============================================================
Pause 1 — clarify (required). Runs only when clarity is not CLEAR.
  - ask_clarity returns ClarityVerdict{is_clear: bool, questions: list[str]
    (1–3), ambiguity: str}.
  - clarify node: if clear → skip body, return. Else build questions, call
    interrupt({"questions": [...], "asked_at": ...}), receive answers, append
    to clarifications, re-derive the request fields the answers supply.
  - Questions are specific and answerable: "Which engineering discipline —
    software, civil, mechanical?" Not "Tell me more."
  - Re-ask once if the answer is still vague, then proceed with a recorded
    assumption. Never loop forever.

Pause 2 — plan approval (recommended). Shows the plan, takes approve or an
edited plan, routes accordingly.

interrupt() correctness — non-negotiable:
- The whole node body re-executes from the top on resume. Any side effect
  before interrupt() (fetch, file write, counter bump) must be idempotent or
  placed after it.
- interrupt() is never called from a conditional edge, only from a node.
- Resume is always Command(resume=<payload>) with the same thread_id. Never
  re-invoke with a fresh state to resume.
- The checkpointer is MemorySaver in dev; thread_id is generated once per run
  and passed through every invoke.

===============================================================
6. TOOLS AND DATA
===============================================================
tools/jobs_api.py
- Adzuna as default: GET /v1/api/jobs/{country}/search/{page} with
  what, where, results_per_page, max_days_old, salary_include_unknown.
- @tool fetch_jobs(what: str, where: str, country: str, days_old: int,
  page: int) -> list[RawPosting]. Returns typed objects, never a bare str.
- Tenacity: 3 attempts, exponential backoff with jitter, retry on 429/5xx and
  timeouts only. Respect Retry-After when present.
- Rate limit handled as data: exhaustion returns a typed FetchResult with
  partial results and a reason, so the graph degrades instead of crashing.
- httpx.AsyncClient, one client per run, explicit timeouts (connect 5s,
  read 15s).

Country inference: map location string → Adzuna country code; unknown location
→ ask in the clarify pause.

tools/salary.py
- Normalize every posting to annual, in one currency, and record the
  conversion and period assumption per posting.
- Handle: hourly, daily, weekly, monthly, annual; "£45k", "45,000–60,000",
  "$60/hr"; missing min or max; predicted vs disclosed.
- Never invent a midpoint when both bounds are absent — mark it missing and
  exclude from median, count it in the disclosure-share denominator.
- Currency: plan-level target currency; use a static rate table in config and
  note that rates are static.

tools/skills.py
- canonicalize(raw) → canonical, backed by a synonym table
  (postgres/postgresql/psql → PostgreSQL; js/javascript → JavaScript;
  k8s/kubernetes → Kubernetes).
- Count once per posting, not once per mention.
- Unknown skills pass through lowercased and trimmed; no silent drops.

Dedupe fingerprint: sha1 of (normalized title, normalized company, location,
salary band bucket, first 120 chars of description normalized).

===============================================================
7. ANALYSIS AND OUTPUT
===============================================================
Batching: BATCH_SIZE 40, MAX_POSTINGS 300, sorted newest first. fan_out_batches
emits one Send per batch with only the slice each subnode needs.

analyze_batch returns BatchSummary:
  demand: {n_relevant, n_recent_7d, top_employers[{name, n}]}
  compensation: {annual_min, annual_median, annual_max, n_disclosed,
                 n_missing, currency}
  skills: [{canonical, n_postings, variants[]}]
  dropped: [{fingerprint, reason}]
Per-batch, not per-corpus: merging is merge_analysis's job, and merging must be
deterministic and tested.

Confidence is computed, not vibes:
  rule_floor(n) = High if n >= 25, Medium if n >= 8, Low otherwise
  The LLM may downgrade a tag with a stated reason; it may never upgrade past
  the floor. Enforce in code after the structured call.

MarketBrief (Pydantic, extra="forbid"):
  summary: str (2–3 sentences)
  insights: list[Insight] — each {text, confidence, n_postings, posting_ids[],
    dimension: demand|compensation|skills}
  recommendations: {title, salary_band{min,max,currency}, lead_skills[]}
  outlook: Literal["Favourable","Competitive","Hard to fill"] + one-line reason
  run_notes: {questions_asked[], answers[], postings_analysed, assumptions[],
    retries, dropped}

Every numeric insight carries posting_ids. A number with no ids is a bug.

render_outputs writes samples/<run_id>/brief.json and brief.md from the same
MarketBrief object — one source, two renderings, never two code paths that
could disagree.

===============================================================
8. PROMPT ENGINEERING RULES
===============================================================
- Each prompt file: role line, task, hard output contract, 2–3 worked examples,
  explicit "what to do when data is thin".
- Instruct the model to prefer "insufficient evidence" over invention.
- Never let a prompt describe the JSON shape in prose — the Pydantic model is
  the contract; the prompt only explains meaning.
- Batch prompt instructs: count each skill once per posting, merge obvious
  variants, drop non-job noise (recruiter spam, duplicates).
- Synthesis prompt receives counts and ids, not raw descriptions.
- Version prompts with a header comment: purpose, inputs, last change.
- Every prompt has a token budget note; no prompt embeds more than one batch.

Structured output reliability:
- with_structured_output(Model, method="json_schema"), Pydantic validation.
- One repair attempt on ValidationError with the error text appended.
- Second failure → deterministic fallback brief assembled from computed
  statistics with confidence Low and a run note saying the model failed.
- Never crash the run because the model was chatty.

===============================================================
9. ERROR MANAGEMENT
===============================================================
errors.py defines a shallow hierarchy:
  ScoutError → InvalidRequest, ApiExhausted, MalformedOutput,
               InsufficientData, ConfigError

- No bare except, no except Exception, no silent pass.
- Nodes raise domain errors; graph-level handler converts them into a partial
  brief plus run notes.
- Every log line carries run_id and node name.
- Fail closed on config: missing API key → ConfigError at startup, not at the
  first fetch.
- Unknown exceptions get one final catch at the CLI/UI boundary that prints a
  run_id so a reviewer can find the trace.
- Empty postings after retries is a valid outcome, not an error: brief says so,
  outlook "Hard to fill", confidence Low.

===============================================================
10. TESTING
===============================================================
pytest + pytest-asyncio + respx (HTTP mocked) + freezegun. No network in the
default suite; @pytest.mark.live for real calls.

Required per node: happy path, each branch of its router, each domain error,
malformed model output, empty input.

Graph-level:
- resume-after-interrupt with the same thread_id, asserting state continuity
  and that the pre-interrupt side effect did not run twice
- broaden fires at most twice, then proceeds
- fan-out produces exactly ceil(n/BATCH_SIZE) Send calls
- reducer commutativity: applying two batches in both orders yields equal state
- recursion_limit is not exceeded on a max-retry run
- fallback brief path on double validation failure

Coverage gates: 90% on nodes/, tools/, graph.py; 80% overall.

Determinism: fixed seeds, frozen clock, recorded Adzuna fixtures in
tests/fixtures/. One fixture must be deliberately filthy — hourly pay, missing
salary, "Postgres" vs "PostgreSQL", a duplicate posting, a recruiter-spam entry.

===============================================================
11. PHASE PLAN (one commit per phase, conventional commits)
===============================================================
P0  repo, pyproject, Makefile, .env.example, config, errors, logging,
    test skeleton, empty graph that compiles.
P1  state.py, schemas.py, reducers, reducer tests.
P2  intake + assess_clarity + clarify interrupt + MemorySaver wiring.
    Resume test green before anything else.
P3  Adzuna client, @tool, fixtures, dedupe_normalize.
P4  plan_search + approve_plan pause + broaden with both guards.
P5  assess_sufficiency + route_sufficiency.
P6  dispatch_batches (Send) + analyze_batch + merge_analysis.
P7  salary normalization + skills canonicalization + their unit tests.
P8  synthesize_brief + confidence floor + outlook + repair/fallback.
P9  render_outputs (JSON + MD), samples/ harness.
P10 resilience pass: Prompt F matrix, rate limits, timeouts, thin data.
P11 UI with pause handling + CLI polish.
P12 samples, README, WRITEUP.md, DEMO_SCRIPT.md, full regression, three
    consecutive green runs.

Each phase ends: tests green, ruff clean, coverage met, commit, interval report.

===============================================================
12. DEFINITION OF DONE
===============================================================
- make check green: ruff, black --check, mypy on talent_scout/, pytest, coverage.
- Fresh clone + .env → `make setup && make run` works verbatim.
- Both sample runs committed with real briefs and the questions asked.
- Pause happens at the right moment and resumes on the same thread with no
  duplicated side effects.
- Broadening capped at two and visible in run notes.
- 200+ postings batched, merged, and briefed without context overflow.
- Missing salary, hourly salary, and zero postings all produce a sane brief.
- Every numeric insight carries posting_ids.
- No secrets, no assessment PDF in the repo.
- README covers what it does, setup, run, architecture summary, known
  limitations.

===============================================================
13. WHAT NOT TO DO
===============================================================
- No agent frameworks besides LangGraph/LangChain.
- No hardcoded search executed in code with the model as decoration.
- No regex parsing of model output.
- No non-commutative reducer, no mutable default argument, no in-place state
  mutation.
- No side effect before interrupt() without idempotency.
- No unbounded loop, no missing terminal branch.
- No fabricated salary midpoints, no counting a skill twice, no insight without
  evidence.
- No single 600-line node file, no logic in graph.py.
- No committed key, no .env, no PDF.
- No scope creep beyond the spec.
```

---

## PROMPT B — AUTONOMOUS LOOP PROTOCOL

```
OPERATE AUTONOMOUSLY. Interval = one phase from the phase plan.

At the start of every interval:
1. State the phase, its spec steps, and the test IDs from tests/PROMPTS.md.
2. Write the failing tests first. Run them. Confirm each fails for the right
   reason, not an import error.
3. Implement until green.
4. Run the full gate: ruff, black --check, mypy, pytest, coverage.
5. Any gate failure: fix, re-run. Max 3 iterations. On the 4th, write a blocker
   note in docs/DECISIONS.md and halt if the failure blocks later phases.
6. Run the regression slice — every earlier phase's tests. No phase may break a
   prior phase.
7. Run Prompt D at the end of P1, P2, P4, P6, P8, P10. Run Prompt E at the end
   of every phase touching prompts, schemas, or structured output.
8. Commit: `feat(analyze): fan out batches with Send` style.
9. Emit the interval report.

Interval report, exactly this shape:
  PHASE: <n> <name>
  SHIPPED: <bullets>
  TESTS: <added> added / <total> total / <pass> / <fail>
  COVERAGE: <pct> overall, <pct> nodes+tools
  GATE: PASS | FAIL (<reason>)
  DECISIONS: <one line each>
  RISK: <what the next phase might break>

Rules of the loop:
- Never mark a phase done with a failing test.
- Never weaken an assertion to pass. Fix the code.
- Never edit an assertion without stating why in DECISIONS.md.
- Never batch phases into one commit.
- Ambiguity: take the reading closest to the spec wording, note it, continue.
- After P12, run the suite three times consecutively. All three green before
  declaring done.
- If the live API is unavailable, keep building against fixtures; mark live
  tests skipped with a reason, never deleted.
```

---

## PROMPT D — GRAPH ARCHITECTURE GATE (Run at P1, P2, P4, P6, P8, P10)

```
Review the graph against the 25% rubric. Fix, then re-run:

STATE
- Is every field typed, and every accumulating field carrying a reducer?
- Is every reducer commutative and associative? Prove it with a test.
- Does any node read a field it was not handed?
- Is anything a reviewer would question (attempts, assumptions, drops) missing
  from state?

TOPOLOGY
- Is every node single-purpose and under 60 lines?
- Are all three loop guards present: counter, recursion_limit, terminal
  branch?
- Is each router a pure named function with a Literal return?
- Is interrupt() only inside nodes, never in a conditional edge?
- Does graph.py contain zero business logic?

CORRECTNESS
- Does any side effect sit before interrupt() without idempotency?
- Is resume always Command(resume=...) on the same thread_id?
- Are fan-out payloads minimal?
- Is the checkpointer actually wired, and the thread_id stable per run?

Report every finding as file:line plus the fix applied. A graph that passes the
tests but fails this gate is not done.
```

---

## PROMPT E — PROMPT AND STRUCTURED-OUTPUT AUDIT

Run at the end of every phase touching prompts or schemas:

```
1. Does any prompt describe JSON in prose instead of deferring to the model
   schema? Rewrite it to defer.
2. Does each prompt have a role line, a task, a contract, examples, and an
   "insufficient evidence" instruction?
3. Does any prompt exceed its token budget or embed more than one batch?
4. Is every model call wrapped in with_structured_output with a Pydantic model
   and extra="forbid"?
5. Is there exactly one repair attempt, and a deterministic fallback after it?
6. Can the confidence floor be violated by the model? Enforce it in code.
7. Does the synthesis prompt receive counts and ids rather than raw text?
8. Does any prompt invite invention (e.g. "estimate the salary")? Replace with
   "state unavailable" instructions.
9. Are prompt files versioned with a purpose/inputs/last-change header?
List gaps as file:line, patch each, re-run the affected tests.
```

---

## PROMPT G — PRE-SUBMISSION ACCEPTANCE

```
1. Fresh clone into a clean dir, cp .env.example .env, fill key, `make setup`,
   `make run`. Both sample requests complete.
2. `make check` green three consecutive runs.
3. Confirm both samples exist with JSON, Markdown, and the questions asked.
4. Confirm every MUST-HAVE in the spec, one line each, pass/fail.
5. Confirm every RECOMMENDED and stretch item is either done or explicitly
   listed as not done in the write-up.
6. Grep for secrets: no key outside .env, no .env committed, no PDF.
7. Confirm README setup steps run verbatim.
8. Confirm coverage gates met and resilience matrix fully recorded.
Output a pass/fail table and stop.
```

---

## PROMPT H — FIX TEMPLATE

```
FAILED TEST: <id and name>
EXPECTED: <assertion>
ACTUAL: <output>
ROOT CAUSE: <one line, no guessing>
FIX: <smallest change that satisfies the invariant>
REGRESSION: <tests re-run>
Touch nothing unrelated. Do not weaken the assertion.
```
