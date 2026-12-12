# Talent Market Scout Agent

A human-in-the-loop LangGraph & LangChain agent that turns a hiring request into an evidence-backed talent market brief (`brief.json` and `brief.md`): open job volume and recency, normalized annual compensation in one currency, canonicalized skills, hiring outlook, and full run traceability.

## What It Does

1. **Intake & Clarity Gate**: Normalizes a hiring request (`role`, `location`, optional `seniority`, `work_mode`, `currency`) and evaluates specificity using `prompts/clarity.md`. Ambiguous requests (for example `"Engineer, Texas"`) pause via LangGraph `interrupt()` with 1–3 targeted questions and resume cleanly on the same `thread_id` via `Command(resume=...)`. Vague answers trigger at most one follow-up before recording an explicit assumption.
2. **Search Plan & Human Approval**: Drafts a bounded `SearchPlan` (title variants, country code, recency window, target count) and pauses at `approve_plan` so the user can approve or edit the plan before fetching.
3. **Model-Driven Tool Calling & Deduplication**: Binds the Adzuna `@tool fetch_jobs` to the chat model (`httpx.AsyncClient`, Tenacity retries honoring `Retry-After`), deduplicates postings by SHA-1 content fingerprint, and normalizes salaries (hourly/daily/weekly/monthly/annual + static FX conversion) and canonical skills (e.g. `Postgres` / `PostgreSQL` / `psql` → `PostgreSQL`, counted once per posting).
4. **Bounded Broadening**: If gathered postings fall below `SUFFICIENCY_THRESHOLD` (`15`), `broaden` widens the date window and title variants up to `MAX_BROADEN` (`2`) attempts before proceeding with a thin-evidence note.
5. **Parallel Map-Reduce Analysis (`Send`)**: Fans out up to `MAX_POSTINGS` (`300`) postings into minimal `BATCH_SIZE` (`40`) slices via LangGraph `Send` to `analyze_batch`, then merges counts, unions skills, and recomputes compensation medians/quartiles from the merged distribution in `merge_analysis`.
6. **Evidence-Backed Brief & Deterministic Fallback**: Synthesizes a strict Pydantic `MarketBrief` (`extra="forbid"`) enforcing a computed confidence floor (`High >= 25`, `Medium >= 8`, else `Low`), `posting_ids` traceability on every numeric insight, one repair attempt on validation failure, and a deterministic fallback brief on double failure. Renders `brief.json` and `brief.md` from the same `MarketBrief` object.

## Architecture Summary

```mermaid
flowchart TD
    START --> intake --> assess_clarity
    assess_clarity -->|unclear| clarify --> plan_search
    assess_clarity -->|clear| plan_search
    plan_search --> approve_plan
    approve_plan -->|edited| plan_search
    approve_plan -->|approved| fetch_postings
    fetch_postings --> dedupe_normalize --> assess_sufficiency
    assess_sufficiency -->|insufficient and attempt < 2| broaden --> fetch_postings
    assess_sufficiency -->|sufficient or max attempts| dispatch_batches
    dispatch_batches -->|Send fan-out| analyze_batch --> merge_analysis
    merge_analysis --> synthesize_brief --> render_outputs --> finalize --> END
```

Key architectural invariants are frozen in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and verified in tests:
- Typed `ScoutState` with commutative, associative reducers (`merge_by_fingerprint`, `set_union`, `merge_batch_summaries`, `merge_dropped_records`, `merge_unique_strings`).
- LangGraph `MemorySaver` checkpointer + `InMemoryStore` cross-run currency preference memory.
- Dual `interrupt()` checkpoints (`clarify`, `approve_plan`) with keyed idempotency before pause.

## Quickstart (4 Commands)

```bash
cp .env.example .env    # Add LLM_PROVIDER / LLM_API_KEY and ADZUNA_APP_ID / ADZUNA_APP_KEY
make setup              # Install dependencies and pre-commit hooks
make run                # Run headless interactive CLI (or use --ui for Gradio web UI)
```

### Additional Run Modes

```bash
# Headless JSON request
python -m talent_scout.cli --role "Data Analyst" --location "Bangalore" --auto-approve

# Launch minimal mobile-responsive Gradio UI (supports pause/resume + browser reload)
python -m talent_scout.cli --ui

# Run full lint, typecheck, test suite, and strict 90% coverage gate
make check

# Run live Adzuna API check (requires ADZUNA_APP_ID and ADZUNA_APP_KEY in .env)
make live-test
```

## Sample Runs

Committed live sample outputs (generated against the live Adzuna API and structured-output LLM pipeline) are included under `samples/`:
- [`samples/clear/`](samples/clear/): `"Data Analyst, Bangalore"` — skips clarification pause (`questions.md` shows `None`), fetches and deduplicates 123 real Adzuna postings across 4 parallel `Send` batches, and produces [`brief.json`](samples/clear/brief.json) and [`brief.md`](samples/clear/brief.md).
- [`samples/ambiguous/`](samples/ambiguous/): `"Engineer, Texas"` — triggers Pause 1 (`questions.md` records the 2 clarifying questions asked and answers supplied), resolves to `"Software Engineer"` in `"Austin, Texas"`, analyzes 162 real Adzuna postings across 5 parallel `Send` batches, and produces [`brief.json`](samples/ambiguous/brief.json) and [`brief.md`](samples/ambiguous/brief.md).

## Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — Layer rules, node register, and invariants
- [`docs/STATE.md`](docs/STATE.md) — Field-by-field `ScoutState` schema, writers, readers, and reducer invariants
- [`docs/COMPONENTS.md`](docs/COMPONENTS.md) — Module map with single-responsibility boundaries and line counts
- [`docs/DECISIONS.md`](docs/DECISIONS.md) — Architectural decision records (`ADR-01` through `ADR-11`)
- [`docs/WRITEUP.md`](docs/WRITEUP.md) — 1-page design rationale, HITL, honest failure modes, and roadmap
- [`docs/RESILIENCE.md`](docs/RESILIENCE.md) — 13-row offline & live Gate J resilience matrix results
- [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) — Timed 2:45–2:55 walkthrough script
- [`docs/RUNBOOK.md`](docs/RUNBOOK.md) — Operations and troubleshooting guide

## Known Limitations

- **Static FX table**: Cross-currency normalization uses `STATIC_FX_RATES_TO_USD` in `talent_scout/config.py` and discloses the assumed rates in `run_notes.assumptions` rather than calling a live FX service.
- **In-memory persistence by default**: Dev runs use LangGraph `MemorySaver` and `InMemoryStore`; state persists across browser reloads within a running server process, not across container restarts (swap in `SqliteSaver`/`PostgresSaver` for production).
- **Regex skill extraction**: Unknown skills pass through canonicalization lowercased, while synonym collapsing relies on the curated table in `talent_scout/tools/skills.py` plus batch LLM tagging.
- **Public jobs API dependency**: Live fetches require valid Adzuna credentials in `.env`; default tests run offline against recorded Adzuna fixtures via `respx`.
