# Decision Log

Architectural, implementation, and tooling decisions made autonomously during development.

| Date | Phase | Decision | Rationale |
|---|---|---|---|
| 2026-12-12 | P0 | Store master/gate prompts in `docs/prompt.md` and test/matrix specs in `tests/PROMPTS.md` | Keeps runtime LLM prompts in `prompts/*.md` separate while preserving the full prompt pack and matching Prompt B's reference to `tests/PROMPTS.md`. |
| 2026-12-12 | P0 | Place `talent_scout/` package at repo root alongside `prompts/`, `docs/`, `samples/`, `tests/` | Matches `python -m talent_scout.cli`, `pyproject.toml` `files = ["talent_scout"]`, and `"prompts/*"` lint config directly. |
| 2026-12-12 | P0 | Add `pythonpath = ["."]` to pytest config and include Google/OpenAI LangChain packages | Ensures `pytest` CLI in `Makefile` resolves `talent_scout` without editable install and supports Claude, GPT, and Gemini providers out of the box. |
| 2026-12-12 | P0 | Set `asyncio_default_fixture_loop_scope = "function"` in `pyproject.toml` | Satisfies `pytest-asyncio>=0.24` under `filterwarnings = ["error::DeprecationWarning"]`. |
| 2026-12-12 | P2 | Update `test_empty_graph_compiles` in `tests/test_p0_scaffold.py` to assert compilation via `get_graph()` | Replacing the P0 noop node with real `intake` in P2 rejects missing `raw_input` with `InvalidRequest` by design. |
| 2026-12-12 | P4 | Update `test_p2_clarify.py` post-clarify checks to assert transition to `pause_type == "plan_approval"` | Adding Pause 2 (`approve_plan`) after `plan_search` in P4 causes runs exiting `clarify` to pause cleanly at `approve_plan`. |
