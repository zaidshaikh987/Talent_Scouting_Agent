# Per-Node Test Specifications & Resilience Matrix

Reference test specifications from Prompt C and Prompt F.

## PROMPT C — NODE TEST SPECIFICATIONS

### T-P1 STATE
1. Every reducer is commutative: merging batches [A,B] and [B,A] yields equal
   postings and equal seen_fingerprints.
2. merge_by_fingerprint drops a duplicate fingerprint and keeps the first
   arrival order-independent.
3. set_union is idempotent: unioning the same set twice changes nothing.
4. Schemas reject unknown fields (extra="forbid") and out-of-range values
   (confidence enum, rating bounds, n_postings >= 0).
5. A node returning a field it was not given still validates; a node returning
   a wrong type raises.

### T-P2 CLARIFY PAUSE
1. Clear request ("Data Analyst, Bangalore") skips the pause: router returns
   plan_search, interrupt never fires.
2. Ambiguous request ("Engineer, Texas") returns 1–3 questions, each
   non-empty and specific (asserts on a discipline or a scope word).
3. interrupt fires exactly once; state before the pause is persisted by the
   checkpointer.
4. Resume with Command(resume={"answers": [...]}) on the same thread_id
   continues past the node, and the answers land in clarifications.
5. The pre-interrupt side effect counter is 1 after resume, not 2 — the node
   re-executed but the effect is idempotent.
6. A vague answer re-asks once, then proceeds with an assumption recorded in
   run_notes.
7. Resuming with a different thread_id starts a new run, not a resume.

### T-P3 FETCH AND DEDUPE
1. fetch_jobs returns typed RawPosting objects, not strings.
2. The tool is bound to the model and appears in the model's tool list.
3. 429 triggers a retry honouring Retry-After; 3 failures return an
   ApiExhausted partial result, not an exception.
4. Timeout returns a partial result with a reason note.
5. Identical postings from two pages collapse to one row and the dropped
   count is recorded.
6. Fingerprints are stable under whitespace, case, and trailing-slash noise.
7. Country inference maps "Bangalore" → in, "Texas" → us, unknown → asks.

### T-P4 PLAN AND BROADEN
1. plan_search emits title variants (>= 2), a location, a date window, and a
   target count within limits.
2. approve_plan pauses; approve proceeds; an edited plan re-enters plan_search
   with the edit applied.
3. broaden widens the date window or the title set, increments fetch_attempt,
   and appends a run note.
4. Broadening is capped at 2: the third insufficiency routes to
   dispatch_batches.
5. Broaden never discards already-collected postings.

### T-P5 SUFFICIENCY
1. Sufficient postings route to dispatch_batches.
2. Insufficient with attempt < 2 routes to broaden.
3. Insufficient with attempt == 2 routes to dispatch_batches and writes the
   "thin evidence" note.
4. Zero postings still routes forward and sets outlook Hard to fill.
5. The sufficiency threshold is a named constant, not a magic number.

### T-P6 BATCHES
1. 0 postings → one empty-batch summary, no crash.
2. 40 postings → exactly 1 Send. 41 → exactly 2. 200 → exactly 5.
3. Each Send payload carries only its slice, not the whole state.
4. merge_analysis sums counts, unions skills by canonical name, recomputes the
   median from the merged distribution (not by averaging medians).
5. A dropped posting in a batch appears in the merged dropped list.
6. Batch order does not affect the merged result.

### T-P7 NORMALIZATION
1. "$60/hr" annualizes with the documented hours constant and records the
   assumption.
2. "£45k" parses to 45000 GBP; "45,000–60,000" yields min 45000, max 60000.
3. Missing both bounds → marked missing, excluded from median, counted in the
   disclosure denominator.
4. Predicted salary is flagged predicted and never merged with disclosed.
5. "Postgres", "PostgreSQL", "psql" collapse to one canonical skill with all
   three recorded as variants.
6. A skill mentioned twice in one posting counts once.
7. An unknown skill passes through trimmed and lowercased.

### T-P8 BRIEF
1. Brief validates against MarketBrief; an extra key fails.
2. Every numeric insight has non-empty posting_ids that exist in state.
3. Confidence never exceeds the rule floor; a downgrade requires a reason.
4. Malformed model output triggers exactly one repair attempt.
5. Two consecutive malformed outputs produce the deterministic fallback brief
   with Low confidence and a run note.
6. Exactly one outlook value, always with a reason string.
7. Summary is 2–3 sentences.
8. run_notes contains questions, answers, analysed count, assumptions, retries,
   dropped.

### T-P9 OUTPUT
1. JSON and Markdown render from the same object and agree field by field.
2. Markdown has the sections in spec order.
3. Writing to samples/<run_id>/ creates both files and no others.
4. Rendering twice is byte-identical for identical input.

### T-P10 RESILIENCE MATRIX
1. 500 postings: capped at 300, batched, briefed, no context overflow.
2. 2 postings in a village: brief with Low confidence, outlook Hard to fill.
3. Fully vague request then vague answer: one re-ask, assumption recorded,
   brief still produced.
4. All salaries hourly: normalization applies, assumption recorded once.
5. All salaries missing: disclosure share 0%, median reported as unavailable.
6. API 429 for the whole run: partial or empty brief, no crash, note written.
7. Model returns prose instead of JSON: repair path, then fallback.
8. Model returns an insight with no posting_ids: validation catches it.

### T-P11 UI
1. The UI renders the pause questions as a form.
2. Submitting answers resumes the same thread_id.
3. A reload mid-pause does not lose the run.
4. Errors surface as a message, not a stack trace.

---

## PROMPT F — EDGE CASE MATRIX

Execute every row and record actual behaviour in `docs/RESILIENCE.md`.

| Case | Input | Required outcome |
|---|---|---|
| Flood | 500 postings | capped 300, batched, briefed |
| Desert | 2 postings | Low confidence, Hard to fill, note |
| Vague twice | "Engineer" then "not sure" | one re-ask, assumption, brief |
| Hourly only | all "$X/hr" | normalized, assumption recorded once |
| No salary | none disclosed | 0% share, median unavailable |
| Mixed currency | GBP + USD | converted, rate note, one currency out |
| Rate limited | 429 all run | partial/empty brief, no crash |
| Timeout | read timeout | partial, note, continue |
| Prose reply | model ignores schema | repair then fallback |
| No evidence | insight without ids | validation rejects, regenerated |

For each: assert no unhandled exception, a note in run_notes, and a brief that
still validates. Fix anything that crashes, hangs, or fabricates.
