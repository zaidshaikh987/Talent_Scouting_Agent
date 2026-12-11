# Operations & Troubleshooting Runbook

## 1. Environment & Startup Checks

Copy `.env.example` to `.env` and populate:
- `LLM_PROVIDER`: `anthropic` (default), `openai`, or `google`
- `LLM_MODEL`: e.g. `claude-sonnet-4-5`, `gpt-4o-mini`, or `gemini-2.5-flash`
- `LLM_API_KEY` (or provider-specific `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `GEMINI_API_KEY`)
- `ADZUNA_APP_ID` and `ADZUNA_APP_KEY`

Startup fails closed with `ConfigError` before making external requests when required credentials are absent.

## 2. Running Verification Gates

```bash
make lint             # ruff check + black --check
make types            # mypy strict over talent_scout/
make test             # offline unit + graph + resilience tests (excludes @pytest.mark.live)
make coverage-strict  # >=90% coverage across nodes/, tools/, and graph.py
make check            # all of the above
make live-test        # live Adzuna API smoke test (requires Adzuna credentials)
```

## 3. Diagnosing Issues with `run_id`

Every log line carries `run_id=<uuid> | node=<node_name>`:
- **API 429 / Timeout**: `AdzunaClient` retries up to 3 times honoring `Retry-After` and returns partial results with `api_exhausted=True` and a note in `run_notes`. Check `fetch_retries` and `run_notes` in `brief.json`.
- **Fallback Brief Triggered**: If `BriefDraft` validation fails twice (including repair), `synthesize_brief` emits a deterministic `Low`-confidence brief and logs the failure in `run_notes.assumptions`.
- **UI Pause Lost on Restart**: `MemorySaver` stores checkpoints in process memory; browser tab reloads keep the active run via `ScoutUISession.restore_run(thread_id)`, while restarting the Python server clears in-memory checkpoints.
