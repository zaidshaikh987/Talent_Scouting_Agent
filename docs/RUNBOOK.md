# Operations & Troubleshooting Runbook (`docs/RUNBOOK.md`)

## 1. Environment & Startup Checks

Copy [`.env.example`](../.env.example) to `.env` and populate credentials before running:

| Variable | Example / Options | Notes |
|---|---|---|
| `LLM_PROVIDER` | `anthropic` (default), `openai`, `google` | Provider backend for `get_chat_model()` |
| `LLM_MODEL` | `claude-sonnet-4-5`, `gpt-4o-mini`, `gemini-2.5-flash` | Configured model identifier |
| `LLM_API_KEY` | *(secret)* | Also supports `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY` |
| `ADZUNA_APP_ID` / `ADZUNA_APP_KEY` | *(secret)* | Adzuna developer credentials (`ConfigError` raised on startup if missing) |

> [!CAUTION]
> Never commit `.env`. Startup fails closed with `ConfigError` before making external requests whenever required keys are absent.

---

## 2. Verification & Run Commands

| Action | Unix / macOS / Git Bash (`Makefile`) | Windows PowerShell (`.venv`) |
|---|---|---|
| Install deps & hooks | `make setup` | `.\.venv\Scripts\pip.exe install -r requirements.txt; .\.venv\Scripts\pre-commit.exe install` |
| Interactive CLI | `make run` | `.\.venv\Scripts\python.exe -m talent_scout.cli` |
| Launch Gradio Web UI | `python -m talent_scout.cli --ui` | `.\.venv\Scripts\python.exe -m talent_scout.cli --ui` |
| Full offline gate (`lint + types + test + >=90% cov`) | `make check` | `.\.venv\Scripts\ruff.exe check .; .\.venv\Scripts\black.exe --check .; .\.venv\Scripts\mypy.exe; .\.venv\Scripts\pytest.exe -m "not live"; .\.venv\Scripts\coverage.exe report --include='*/nodes/*,*/tools/*,*/graph.py' --fail-under=90` |
| Offline rubric scoreboard (`46/46`) | `python scripts/acceptance_report.py` | `.\.venv\Scripts\python.exe scripts/acceptance_report.py` |
| Live API + Gate J matrix | `pytest -m live --no-cov -s` | `.\.venv\Scripts\pytest.exe -m live --no-cov -s` |

---

## 3. Diagnosing Issues via `run_id`

Every log line in `logs/scout.log` and stderr carries `run_id=<uuid> | node=<node_name>` with `api_key` / `app_key` values automatically masked by `SecretRedactFilter`:

| Symptom | Root Cause / System Behaviour | Where to Inspect |
|---|---|---|
| **Adzuna HTTP `429` / Timeout** | `AdzunaClient` retries up to 3 attempts honoring `Retry-After`, then preserves partial results with `api_exhausted=True`. | `run_notes.retries` and `logs/scout.log` |
| **Gemini `503` / Validation Fallback** | `invoke_structured` retries transient `429`/`503` via Tenacity (`retryDelay`) and runs 1 repair attempt before falling back deterministically (`Low` confidence). | `run_notes.assumptions` & `run_notes.retries` |
| **Zero Salary Disclosed (`0.0%`)** | Salary band reports `Unavailable` (never fabricated) and compensation confidence clamps cleanly to `Low`. | `recommendations.salary_band` in `brief.json` |
| **UI Pause Lost on Process Restart** | `MemorySaver` stores checkpoints in process RAM; browser reloads recover cleanly via `ScoutUISession.restore_run(thread_id)`, whereas restarting the Python process drops checkpoints (`ADR-09`). | Gradio UI `Thread ID` field & stderr |
