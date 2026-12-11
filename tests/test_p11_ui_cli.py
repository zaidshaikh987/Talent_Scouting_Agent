"""Phase P11 tests (T-P11.1..T-P11.4): Gradio UI pause/reload/resume, CLI, and Store memory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from langchain_core.messages import AIMessage
from langgraph.store.memory import InMemoryStore
from pydantic import BaseModel

from talent_scout.cli import main as cli_main
from talent_scout.cli import run_agent, run_agent_async
from talent_scout.errors import ConfigError
from talent_scout.graph import build_graph, new_checkpointer
from talent_scout.schemas import BatchLLMOutput, ClarityVerdict, MarketBrief, SearchPlan
from talent_scout.state import new_thread_config
from talent_scout.tools.jobs_api import AdzunaClient
from talent_scout.ui.app import ScoutUISession, build_ui


class _UIFakeLLM:
    def __init__(self, *, unclear_first: bool = True) -> None:
        self.unclear_first = unclear_first

    def with_structured_output(
        self, schema: type[BaseModel], *, method: str = "json_schema"
    ) -> Any:
        del method
        unclear = self.unclear_first

        class _R:
            def invoke(self, _m: Any) -> Any:
                if schema is ClarityVerdict:
                    if unclear:
                        return ClarityVerdict(
                            is_clear=False,
                            questions=[
                                "Which engineering discipline — software or mechanical?",
                                "Which city in Texas — Austin or Dallas?",
                            ],
                            ambiguity="Discipline and city unspecified.",
                        )
                    return ClarityVerdict(is_clear=True)
                if schema is SearchPlan:
                    return SearchPlan(
                        title_variants=["Software Engineer", "Backend Engineer"],
                        location="Austin, Texas",
                        country="us",
                        target_currency="USD",
                    )
                if schema is BatchLLMOutput:
                    return BatchLLMOutput()
                raise ValueError("Use deterministic brief fallback for UI fake")

        return _R()

    def bind_tools(self, _tools: list[Any]) -> _UIFakeLLM:
        return self

    def invoke(self, _messages: Any) -> AIMessage:
        return AIMessage(content="", tool_calls=[])  # type: ignore[arg-type]


async def test_tp11_1_2_3_ui_renders_pause_form_resumes_same_thread_and_survives_reload(
    respx_mock: respx.MockRouter,
    tmp_path: Path,
) -> None:
    respx_mock.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/us/search/\d+").mock(
        return_value=httpx.Response(200, json={"count": 0, "results": []})
    )
    checkpointer = new_checkpointer()
    store = InMemoryStore()
    overrides = {
        "llm": _UIFakeLLM(unclear_first=True),
        "jobs_client": AdzunaClient(app_id="id", app_key="key"),
        "output_dir": str(tmp_path / "ui_out"),
    }
    session = ScoutUISession(checkpointer=checkpointer, store=store, config_overrides=overrides)
    blocks = build_ui(session)
    assert blocks is not None

    # 1. Start run -> pauses at clarify and renders questions for the form.
    v1 = await session.start_run(role="Engineer", location="Texas")
    assert v1.show_clarify_form is True
    assert len(v1.clarify_questions) == 2
    assert v1.thread_id
    original_thread_id = v1.thread_id

    # 3. Reload mid-pause (new ScoutUISession using same checkpointer & store) preserves run.
    reloaded = ScoutUISession(checkpointer=checkpointer, store=store, config_overrides=overrides)
    v_reloaded = reloaded.restore_run(original_thread_id)
    assert v_reloaded.thread_id == original_thread_id
    assert v_reloaded.show_clarify_form is True
    assert v_reloaded.clarify_questions == v1.clarify_questions

    # 2. Submitting answers resumes the exact same thread_id -> hits plan approval form.
    v2 = await reloaded.submit_clarifications(
        original_thread_id, "Software Engineering", "Austin, Texas"
    )
    assert v2.thread_id == original_thread_id
    assert v2.show_plan_form is True
    assert json.loads(v2.plan_json)["location"] == "Austin, Texas"

    # Approve plan -> reaches final rendered brief.
    v3 = await reloaded.submit_plan_decision(original_thread_id, approved=True)
    assert v3.show_plan_form is False
    assert v3.brief_markdown.startswith("# Talent Market Scout Brief")
    assert json.loads(v3.brief_json)["outlook"] == "Hard to fill"


async def test_tp11_4_ui_errors_surface_as_message_not_stack_trace() -> None:
    session = ScoutUISession(config_overrides={"llm": _UIFakeLLM(unclear_first=False)})
    err_view = await session.start_run(role="   ", location="Bangalore")
    assert err_view.error_message
    assert "Traceback" not in err_view.error_message
    assert err_view.run_id in err_view.error_message


def test_cli_run_agent_headless_and_fail_closed_config(
    respx_mock: respx.MockRouter,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in (
        "LLM_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "ADZUNA_APP_ID",
        "ADZUNA_APP_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ConfigError):
        run_agent({"role": "Data Analyst", "location": "Bangalore"})

    respx_mock.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/us/search/\d+").mock(
        return_value=httpx.Response(200, json={"count": 0, "results": []})
    )
    brief = run_agent(
        json.dumps({"role": "Data Analyst", "location": "Austin, Texas"}),
        auto_approve_plan=True,
        output_dir=tmp_path / "cli_out",
        config_overrides={
            "llm": _UIFakeLLM(unclear_first=False),
            "jobs_client": AdzunaClient(app_id="id", app_key="key"),
        },
    )
    assert isinstance(brief, MarketBrief)
    assert (tmp_path / "cli_out" / "brief.json").exists()
    assert (tmp_path / "cli_out" / "brief.md").exists()


async def test_cli_main_and_store_remembers_currency_across_runs(
    respx_mock: respx.MockRouter,
    tmp_path: Path,
) -> None:
    respx_mock.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/us/search/\d+").mock(
        return_value=httpx.Response(200, json={"count": 0, "results": []})
    )
    store = InMemoryStore()
    graph = build_graph(checkpointer=new_checkpointer(), store=store)
    overrides = {
        "llm": _UIFakeLLM(unclear_first=False),
        "jobs_client": AdzunaClient(app_id="id", app_key="key"),
        "user_id": "recruiter-1",
    }

    # Run 1 specifies EUR currency -> persisted in LangGraph Store.
    cfg1 = new_thread_config("store-run-1")
    cfg1["configurable"].update(overrides)
    await graph.ainvoke(
        {"raw_input": {"role": "Data Analyst", "location": "Austin, Texas", "currency": "EUR"}},
        config=cfg1,  # type: ignore[arg-type]
    )

    # Run 2 omits currency -> recalls EUR from Store!
    cfg2 = new_thread_config("store-run-2")
    cfg2["configurable"].update(overrides)
    paused2 = await graph.ainvoke(
        {"raw_input": {"role": "Data Analyst", "location": "Austin, Texas"}},
        config=cfg2,  # type: ignore[arg-type]
    )
    assert paused2["request"].currency == "EUR"
    assert any("store" in n.lower() for n in paused2["run_notes"])

    asked: list[str] = []

    def _provider(intr: dict[str, Any]) -> dict[str, Any]:
        if intr.get("pause_type") == "clarify":
            asked.extend(intr.get("questions", []))
            return {"answers": ["Software Engineering", "Austin, Texas"]}
        return {"approved": True}

    brief_intr = await run_agent_async(
        {"role": "Engineer", "location": "Texas"},
        answers_provider=_provider,
        output_dir=tmp_path / "cli_clarify_out",
        config_overrides={
            "llm": _UIFakeLLM(unclear_first=True),
            "jobs_client": AdzunaClient(app_id="id", app_key="key"),
        },
    )
    assert len(asked) == 2
    assert brief_intr.run_notes.answers == ["Software Engineering", "Austin, Texas"]

    # Check invalid JSON input and UI helper branches cleanly.
    with pytest.raises(Exception, match="Invalid request JSON"):
        await run_agent_async(
            "{not valid json",
            config_overrides={
                "llm": _UIFakeLLM(unclear_first=False),
                "jobs_client": AdzunaClient(app_id="id", app_key="key"),
            },
        )

    fresh_session = ScoutUISession(
        config_overrides={
            "llm": _UIFakeLLM(unclear_first=False),
            "jobs_client": AdzunaClient(app_id="id", app_key="key"),
        }
    )
    empty_restore = fresh_session.restore_run("")
    assert "ready" in empty_restore.status_message.lower()
    err_submit = await fresh_session.submit_clarifications("nonexistent", "ans")
    assert err_submit.error_message and "Traceback" not in err_submit.error_message


def test_cli_main_boundary_errors_return_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("ADZUNA_APP_ID", "test-id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "test-key")
    assert cli_main(["--role", "   ", "--location", "Bangalore"]) == 1
    assert cli_main(["--request-json", "not-json"]) == 1


async def test_tp11_5_ui_handles_none_inputs_from_gradio(respx_mock: respx.MockRouter) -> None:
    """Hidden or cleared Gradio Textbox/Dropdown components pass None; handle cleanly."""
    respx_mock.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/us/search/\d+").mock(
        return_value=httpx.Response(200, json={"count": 0, "results": []})
    )
    session = ScoutUISession(
        config_overrides={
            "llm": _UIFakeLLM(unclear_first=True),
            "jobs_client": AdzunaClient(app_id="id", app_key="key"),
        }
    )

    v1 = await session.start_run(
        "Engineer",
        "Texas",
        seniority=None,  # type: ignore[arg-type]
        work_mode=None,  # type: ignore[arg-type]
        currency=None,  # type: ignore[arg-type]
    )
    assert v1.show_clarify_form is True
    assert len(v1.clarify_questions) == 2

    # Gradio 6 sends None for the hidden 3rd answer box when only 2 questions are shown.
    v2 = await session.submit_clarifications(
        v1.thread_id,
        "Software Engineering",
        "Austin, Texas",
        None,  # type: ignore[arg-type]
    )
    assert v2.error_message == ""
    assert v2.show_plan_form is True

    v3 = await session.submit_plan_decision(
        v2.thread_id,
        approved=True,
        edited_plan_json=None,  # type: ignore[arg-type]
    )
    assert v3.error_message == ""
    assert v3.brief_markdown.startswith("# Talent Market Scout Brief")

    restored = session.restore_run(None)  # type: ignore[arg-type]
    assert restored.thread_id == v1.thread_id
