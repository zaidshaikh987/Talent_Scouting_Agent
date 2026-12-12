# State Schema & Reducer Reference (`docs/STATE.md`)

> [!IMPORTANT]
> Every accumulating field in [`ScoutState`](../talent_scout/state.py) uses a **commutative, associative reducer** so parallel LangGraph `Send` completions and `interrupt()` replays never depend on arrival order.

## Reducer Flow

```mermaid
flowchart LR
    P["Parallel Send<br/>analyze_batch[0..n]"] -->|merge_batch_summaries| B["batch_summaries"]
    F["fetch / dedupe"] -->|merge_by_fingerprint| C["postings (<=300)"]
    F -->|set_union| S["seen_fingerprints"]
    C1["clarify (replay-safe)"] -->|set_union| E["recorded_effects"]
    ALL["all nodes"] -->|append_run_notes| R["run_notes (<=100)"]
```

## Field-by-Field Contract

| Field | Type | Reducer | Written By | Read By | Why It Exists | Why This Reducer (or Why Overwrite Is Correct) |
|---|---|---|---|---|---|---|
| `run_id` | `str` | overwrite | `intake`, CLI/UI entrypoint | all nodes, logging | Unique correlation ID for tracing logs, `samples/<run_id>/`, and idempotency keys | Overwrite is safe because `run_id` is immutable once assigned at run start |
| `raw_input` | `dict[str, Any]` | overwrite | CLI/UI entrypoint (`ainvoke` input) | `intake` | Raw unvalidated payload submitted by caller or UI form | Set once before graph entry and never mutated afterward; overwrite avoids stale duplicates |
| `request` | `HiringRequest` | overwrite | `intake`, `clarify` | `assess_clarity`, `clarify`, `plan_search`, `synthesize_brief` | Canonical normalized hiring request (`role`, `location`, `country`, `currency`, optional qualifiers) | Clarify progressively refines the single authoritative request object; latest refined snapshot wins |
| `clarifications` | `list[QA]` | `operator.add` | `clarify` | `synthesize_brief` | Audit trail of every clarifying question asked and answer received (attempt 1 and optional follow-up) | Append reducer preserves chronological Q&A turns from interrupt resumes without overwriting attempt 1 |
| `clarity` | `ClarityVerdict` | overwrite | `assess_clarity`, `clarify` | `route_clarity`, `clarify` | Ambiguity assessment (`is_clear`, 1–3 targeted questions, reason) controlling Pause 1 routing | Replaced atomically after LLM assessment or clarification completion; only latest verdict governs routing |
| `clarify_attempts` | `int` | overwrite | `clarify` | `clarify` | Bounded re-ask counter ensuring vague clarification answers trigger at most one follow-up | Updated strictly after interrupt resolution (`0 -> 1` or `2`); sequential single writer never races |
| `recorded_effects` | `set[str]` | `set_union` | `clarify` | `clarify` | Keyed pre-interrupt side-effect markers (`clarify:<run_id>:attempt=<n>`) preventing duplicate emission on resume | `set_union` is commutative, associative, and idempotent across replay retries |
| `plan` | `SearchPlan` | overwrite | `plan_search`, `approve_plan`, `broaden` | `approve_plan`, `fetch_postings`, `dedupe_normalize`, `broaden` | Active query parameters (`title_variants`, `location`, `country`, `days_old`, `target_currency`) | Only one plan is active at a time (`plan_search -> approve_plan -> broaden`); latest widened plan replaces prior |
| `plan_approved` | `bool` | overwrite | `plan_search`, `approve_plan` | `route_plan` | Gate boolean set by Pause 2 indicating whether user approved or edited the search plan | Boolean state machine flag (`False` on re-draft, `True` on approval); overwrite reflects current gate decision |
| `raw_postings` | `list[RawPosting]` | overwrite | `fetch_postings` | `dedupe_normalize` | Ephemeral per-fetch batch of typed Adzuna postings from the current `fetch_postings` pass | Overwrite prevents re-scanning prior attempts' raw payloads because deduplicated history already lives in `postings` |
| `postings` | `list[NormalizedPosting]` | `merge_by_fingerprint` | `dedupe_normalize` | `assess_sufficiency`, `dispatch_batches`, `fan_out_batches`, `synthesize_brief` | Master deduplicated, normalized corpus sorted newest-first and capped at `MAX_POSTINGS` (`300`) | `merge_by_fingerprint` deterministically dedupes across broaden loops using timestamp/salary/ID tie-breakers |
| `seen_fingerprints` | `set[str]` | `set_union` | `dedupe_normalize` | `dedupe_normalize` | Cumulative SHA-1 content fingerprints already ingested during this run across broaden passes | `set_union` is the sole associative, idempotent growth primitive so previously seen jobs never re-enter `postings` |
| `fetch_attempt` | `int` | overwrite | `broaden` (default `0`) | `fetch_postings`, `assess_sufficiency`, `broaden`, `route_sufficiency`, `synthesize_brief` | Enforced loop-guard counter capping search broadening at `MAX_BROADEN` (`2`) | Single sequential writer (`broaden` increments `+1`); overwrite cleanly represents current attempt index |
| `fetch_retries` | `int` | `operator.add` | `fetch_postings`, `synthesize_brief` | `synthesize_brief` | Cumulative count of transport retries (Adzuna Tenacity + structured-output repair retries) | Additive counter sums retries cleanly across broaden loops and synthesis without overwriting earlier retry counts |
| `api_exhausted` | `bool` | overwrite | `fetch_postings` | caller diagnostics / resilience checks | Indicates whether Adzuna returned an `ApiExhausted` partial result after hitting 429/timeout retry ceiling | Latest fetch pass determines whether current fetch suffered rate-limit/timeout exhaustion |
| `dropped_records` | `list[DroppedPosting]` | `merge_dropped_records` | `dedupe_normalize`, `merge_analysis` | `synthesize_brief` | Deduplicated log of dropped duplicate fingerprints (from dedupe) and non-job spam (from batch analysis) | Commutative key-deduped merge by `(fingerprint, reason)` preserves all drops cleanly across widen/parallel steps |
| `sufficiency` | `SufficiencyVerdict` | overwrite | `assess_sufficiency` | `route_sufficiency` | Evaluation of whether `len(postings) >= SUFFICIENCY_THRESHOLD` (`15`) vs broadening eligibility | Replaced cleanly on each sufficiency check; router inspects only the latest corpus evaluation |
| `batch_summaries` | `list[BatchSummary]` | `merge_batch_summaries` | `analyze_batch` (parallel `Send`) | `merge_analysis` | Map-stage per-slice metrics (`DemandStats`, `CompensationStats`, `SkillCount`, `posting_ids`) from `Send` workers | Parallel `Send` branches finish in arbitrary order; `merge_batch_summaries` sorts deterministically by `(batch_index, posting_ids)` |
| `merged_analysis` | `MergedAnalysis` | overwrite | `merge_analysis` | `synthesize_brief` | Reduce-stage corpus summary with merged percentiles (`min/p25/median/p75/max`), canonical skills, and provenance IDs | Written once by the single deterministic `merge_analysis` fan-in node |
| `brief` | `MarketBrief` | overwrite | `synthesize_brief` | `render_outputs`, `finalize`, CLI/UI | Strict Pydantic market brief rendered identically to both JSON and Markdown | Written once by `synthesize_brief`; represents final validated output contract |
| `output_paths` | `dict[str, str]` | overwrite | `render_outputs` | `finalize`, caller | File paths (`{"json": ..., "markdown": ...}`) created under `samples/<run_id>/` or `--output-dir` | Single terminal writer (`render_outputs`); overwrite records written artifact locations cleanly |
| `assumptions` | `list[str]` | `merge_unique_strings` | `clarify`, `dedupe_normalize`, `assess_sufficiency`, `merge_analysis`, `synthesize_brief` | `synthesize_brief` | Deduplicated sorted engineering/domain assumptions surfaced in `run_notes.assumptions` | Commutative unique union across nodes guarantees period/FX/snippet/clarify assumptions accumulate without duplication |
| `run_notes` | `list[str]` | `append_run_notes` | `intake`..`finalize` (all nodes) | CLI/UI / debugging traces | Append-only bounded execution log (`MAX_RUN_NOTES=100`) diagnosing pauses, broadens, retries, and counts | Order-preserving bounded append retains the newest 100 operational entries without unbounded state bloat |
