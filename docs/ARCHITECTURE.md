# Architecture — Talent Market Scout Agent

> [!IMPORTANT]
> **Frozen architectural contract.** Read at the start of every session. If code and this document disagree, this document wins and the code is the bug.

## 1. Layer Map & Dependency Boundaries

```mermaid
flowchart LR
    CLI["CLI & Gradio UI<br/>(cli.py / ui/app.py)"] --> Graph["Graph Wiring<br/>(graph.py)"]
    Graph --> Nodes["Pure Node Transforms<br/>(nodes/*.py)"]
    Nodes --> Prompts["Versioned Prompts<br/>(prompts/*.md)"]
    Nodes --> LLM["Structured LLM Client<br/>(llm.py)"]
    Nodes --> Tools["External I/O & Normalizers<br/>(tools/*.py)"]
    Nodes --> Schemas["Strict Contracts<br/>(schemas.py)"]
    Tools --> Schemas
```

| Layer | Owns | Must Not |
|---|---|---|
| `graph.py` | Wiring, pure routers, `Send` fan-out, retry policies | Hold business logic or API calls |
| `nodes/` | One state transform per node | Perform HTTP I/O directly or regex-parse JSON |
| `tools/` | Adzuna HTTP client, `@tool`, salary/FX & skills logic | Hold graph state or mutate `ScoutState` |
| `schemas.py` | Strict Pydantic v2 contracts (`extra="forbid"`) | Import `graph.py` or know about `ScoutState` |
| `prompts/` | Role, task, examples, insufficient-evidence rules | Describe raw JSON shape in prose |

---

## 2. Node Register

| Node | Reads | Writes | Failure Mode / Fallback |
|---|---|---|---|
| `intake` | `raw_input`, `Store` | `request`, `run_notes` | Raises `InvalidRequest` |
| `assess_clarity` | `request` | `clarity` (`ClarityVerdict`) | Falls back to unclear verdict |
| `clarify` | `clarity`, `request` | `clarifications`, `request`, `recorded_effects` | Re-asks once, then records assumption |
| `plan_search` | `request`, `plan` | `plan` (`SearchPlan`), `plan_approved=False` | Deterministic default plan |
| `approve_plan` | `plan` | `plan_approved`, `plan` | `interrupt()` -> re-plan on edit |
| `fetch_postings` | `plan`, `fetch_attempt` | `raw_postings`, `fetch_retries`, `api_exhausted` | `ApiExhausted` partial results preserved |
| `dedupe_normalize` | `raw_postings`, `seen_fingerprints` | `postings`, `seen_fingerprints`, `dropped_records` | Duplicate/outlier drops logged |
| `assess_sufficiency` | `postings`, `fetch_attempt` | `sufficiency` (`SufficiencyVerdict`) | Routes to `broaden` until cap `2` |
| `broaden` | `plan`, `fetch_attempt` | Widened `plan`, `fetch_attempt + 1` | Capped strictly at `MAX_BROADEN=2` |
| `dispatch_batches` | `postings` | Batch slice log; triggers `Send` fan-out | Single empty batch on `0` postings |
| `analyze_batch` | Minimal `Send` slice | `batch_summaries` (`BatchSummary`) | Heuristic keyword/spam fallback on error |
| `merge_analysis` | `batch_summaries` | `merged_analysis`, `dropped_records` | Deterministic percentile & ID merge |
| `synthesize_brief` | `merged_analysis`, `request` | `brief` (`MarketBrief`), `assumptions` | 1 repair pass -> `Low`-confidence fallback |
| `render_outputs` | `brief` | `output_paths` (`brief.json`, `brief.md`) | Filesystem error only |
| `finalize` | `brief`, `output_paths` | Final trace entry in `run_notes` | Never raises |

---

## 3. Invariant Register & Loop Guards

| # | Invariant | Enforced In | Verified By |
|---|---|---|---|
| **I1** | All accumulating state reducers are commutative & associative | [`talent_scout/state.py`](../talent_scout/state.py) | `T-P1.1`, `test_tp1_1` |
| **I2** | `interrupt()` called strictly inside nodes, never conditional edges | [`clarify.py`](../talent_scout/nodes/clarify.py), [`plan.py`](../talent_scout/nodes/plan.py) | `T-P2.3`, `T-P4.2` |
| **I3** | Resume always uses `Command(resume=...)` on same `thread_id` | [`cli.py`](../talent_scout/cli.py), [`ui/app.py`](../talent_scout/ui/app.py) | `T-P2.4`, `T-P11.2` |
| **I4** | Broadening capped at `MAX_BROADEN=2` + `RECURSION_LIMIT=50` + terminal exit | [`graph.py`](../talent_scout/graph.py), [`config.py`](../talent_scout/config.py) | `T-P4.4`, `T-P5.3` |
| **I5** | `Send` fan-out emits `max(1, ceil(n/40))` minimal batch slices (`MAX_POSTINGS=300`) | [`graph.py`](../talent_scout/graph.py) | `T-P6.2`, `T-P6.3` |
| **I6** | Skills counted at most once per posting, variants merged canonically | [`skills.py`](../talent_scout/tools/skills.py), [`analyze.py`](../talent_scout/nodes/analyze.py) | `T-P7.5`, `T-P7.6` |
| **I7** | Confidence never exceeds `rule_floor(n)` (`25` High / `8` Medium); `0` disclosed comp forces `Low` | [`brief.py`](../talent_scout/nodes/brief.py) | `T-P8.3` |
| **I8** | Every numeric insight carries exact `len(posting_ids) == n_postings` & disjoint skill cohorts | [`brief.py`](../talent_scout/nodes/brief.py), [`schemas.py`](../talent_scout/schemas.py) | `T-P8.2`, `C03`, `C04` |
| **I9** | Missing/zero/implausible pay never fabricated into midpoints; hourly/monthly/FX disclosed | [`salary.py`](../talent_scout/tools/salary.py) | `T-P7.3`, `C01` |
| **I10** | One `MarketBrief` object renders byte-identically to JSON and Markdown | [`brief.py`](../talent_scout/nodes/brief.py) | `T-P9.1`, `T-P9.4`, `C05` |

---

## 4. ADR Log

The ADR log (`ADR-01` through `ADR-12`) lives in [`docs/DECISIONS.md`](DECISIONS.md).
