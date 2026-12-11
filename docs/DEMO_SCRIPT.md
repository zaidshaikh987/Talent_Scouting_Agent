# Demo Walkthrough Script (2–3 Minutes)

**Goal**: Show the agent end-to-end, highlight the LangGraph architecture, prove HITL pause/resume + edge-case safety, and explain key engineering choices.

---

### 0:00 – 0:30 | Problem & Graph Architecture
- Open [`README.md`](../README.md) and [`talent_scout/graph.py`](../talent_scout/graph.py).
- Walk through the `StateGraph`: `intake -> assess_clarity -> [clarify] -> plan_search -> approve_plan -> fetch_postings -> dedupe_normalize -> assess_sufficiency -> [broaden x2 max] -> dispatch_batches (Send fan-out) -> analyze_batch -> merge_analysis -> synthesize_brief -> render_outputs -> finalize`.
- Point out `graph.py` holds zero business logic, `ScoutState` (`talent_scout/state.py`) uses commutative reducers (`merge_by_fingerprint`, `set_union`, `merge_batch_summaries`), and loop caps (`MAX_BROADEN = 2`, `recursion_limit = 50`).

### 0:30 – 1:15 | Live Demo 1 — Clear Request & Plan Gate
- Launch the Gradio UI (`python -m talent_scout.cli --ui`) or CLI (`python -m talent_scout.cli --role "Data Analyst" --location "Bangalore"`).
- Enter **Role**: `Data Analyst`, **Location**: `Bangalore`.
- Show that `assess_clarity` skips Pause 1 (`clarify`) and goes straight to Pause 2 (`approve_plan`), displaying the generated `SearchPlan` (title variants, country `in`, 30-day window).
- Click **Approve & Fetch** -> show the rendered brief (`brief.md` + `brief.json`) with `High`/`Medium` confidence tags and traceable `posting_ids` on every insight.

### 1:15 – 2:10 | Live Demo 2 — Ambiguous Request, Interrupt/Resume & Reload Safety
- Enter **Role**: `Engineer`, **Location**: `Texas`.
- Agent pauses at `clarify` and displays 2 targeted questions (*Which engineering discipline?* / *Which city in Texas?*).
- Reload the UI / show `restore_run(thread_id)` recovering the paused questions on the exact same `thread_id`.
- Submit `"Software Engineering"` and `"Austin, Texas"`, approve the plan, and inspect `Run Notes` showing the questions asked, answers given, and updated brief.

### 2:10 – 2:45 | Engineering Rigor & Edge Cases
- Briefly show [`talent_scout/nodes/brief.py`](../talent_scout/nodes/brief.py) (`confidence_floor` clamping + 1 repair attempt + deterministic fallback) and [`talent_scout/tools/salary.py`](../talent_scout/tools/salary.py) (hourly annualization `2080` hrs, predicted salary exclusion, static FX disclosure).
- Run `make check` (`ruff`, `black --check`, `mypy`, `pytest`, 90% strict node/tool coverage) to show all automated tests and [`docs/RESILIENCE.md`](RESILIENCE.md) passing cleanly.
