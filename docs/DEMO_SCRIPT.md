# Demo Walkthrough Script (2:55 Timed Beats)

> [!TIP]
> **Target length:** `2:45–2:55` (hard ceiling: `3:00`). Deliver after finalizing [`docs/WRITEUP.md`](WRITEUP.md) so Beat 7 matches **Section 3 item 1** verbatim.

## Pre-Flight Checklist

- Terminal + FastAPI Studio running (`http://127.0.0.1:8000/` via `uvicorn app.main:app --host 127.0.0.1 --port 8000`, or legacy Gradio UI at `http://127.0.0.1:7860/`)
- Editor tabs open: [`README.md`](../README.md), [`talent_scout/graph.py`](../talent_scout/graph.py), [`talent_scout/state.py`](../talent_scout/state.py), [`samples/clear/brief.md`](../samples/clear/brief.md), [`docs/RESILIENCE.md`](RESILIENCE.md), [`docs/WRITEUP.md`](WRITEUP.md)
- Scratch UUID folders cleared from `samples/` before screen share

## Timed Beat Sheet

| Timecode | Spoken Script (1–2 Sentences) | File / Pane Shown on Screen |
|---|---|---|
| `0:00–0:12` | This is Talent Market Scout Agent—a LangGraph agent that turns a messy hiring request into an evidence-backed JSON and Markdown brief using real Adzuna postings and strict Pydantic schemas. | [`README.md`](../README.md) |
| `0:12–0:45` | The pipeline is wired cleanly in `graph.py` with zero business logic inside it. Three pure named routers—`route_clarity`, `route_plan`, and `route_sufficiency`—govern conditional branching, bounded by `MAX_BROADEN=2` and `recursion_limit=50` so retry loops never run away. | [`talent_scout/graph.py`](../talent_scout/graph.py) |
| `0:45–1:05` | `ScoutState` uses commutative `Annotated` reducers so parallel `Send` branches and interrupts remain order-independent. Key accumulators include `merge_by_fingerprint`, which dedupes and caps postings at `300`, `set_union` for fingerprints and idempotency keys, and `merge_batch_summaries`. | [`talent_scout/state.py`](../talent_scout/state.py) |
| `1:05–1:45` | Submitting an ambiguous request like `"Engineer, Texas"` triggers our first `interrupt()` inside `clarify`. Notice the `thread_id` persists across page reloads via SQLite, and `Command(resume=...)` continues seamlessly through Pause 2 plan approval without repeating pre-interrupt work. | Live FastAPI Studio (`http://127.0.0.1:8000`) — Pause 1 form, Execution Trace & `thread_id` badge |
| `1:45–2:15` | Look at the generated `brief.md`: right under Insights we define the High, Medium, and Low confidence legend, every insight links to its tracked dimension `posting_ids` with disjoint skill cohorts, and Recommendations prints `25th percentile`, `Median`, `75th percentile`, and `Disclosed: X of Y (pct%)`. | [`samples/clear/brief.md`](../samples/clear/brief.md) |
| `2:15–2:35` | On hostile or sparse inputs—like zero-salary feeds or only two postings—broadening stops at two attempts, `salary_band` bounds stay `Unavailable` with `0.0%` disclosure and forced `Low` pay confidence rather than inventing a midpoint, and the brief reports `Broaden Attempts` transparently. | [`docs/RESILIENCE.md`](RESILIENCE.md) & [`tests/test_p10_resilience.py`](../tests/test_p10_resilience.py) |
| `2:35–2:55` | Our leading honest limitation is that `120-char` description truncation during fingerprinting and 240-character snippet caps miss skills listed late in long descriptions—currently unmitigated, and first on our Section 4 roadmap before stopping here. | [`docs/WRITEUP.md`](WRITEUP.md) (§3 & §4) |
