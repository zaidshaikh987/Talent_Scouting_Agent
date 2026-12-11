"""Phase P5 tests (T-P5.1..T-P5.5): assess_sufficiency and broaden routing."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import respx
from langgraph.types import Command
from pydantic import BaseModel

from talent_scout.config import MAX_BROADEN, SUFFICIENCY_THRESHOLD
from talent_scout.graph import build_graph, new_checkpointer, route_sufficiency
from talent_scout.nodes.gather import assess_sufficiency
from talent_scout.schemas import (
    BatchLLMOutput,
    ClarityVerdict,
    NormalizedPosting,
    NormalizedSalary,
    SearchPlan,
)
from talent_scout.state import new_thread_config
from talent_scout.tools.jobs_api import AdzunaClient


def _postings(count: int) -> list[NormalizedPosting]:
    return [
        NormalizedPosting(
            id=f"p-{i}",
            fingerprint=f"fp_{i:08d}",
            title="Data Analyst",
            company="Acme",
            location="Bangalore",
            created_at=datetime(2026, 12, 10, tzinfo=UTC),
            salary=NormalizedSalary(currency="INR", is_disclosed=False),
        )
        for i in range(count)
    ]


def test_tp5_1_sufficient_postings_route_to_dispatch_batches() -> None:
    out = assess_sufficiency({"postings": _postings(SUFFICIENCY_THRESHOLD), "fetch_attempt": 0})
    assert out["sufficiency"].is_sufficient is True
    assert route_sufficiency({"sufficiency": out["sufficiency"], "fetch_attempt": 0}) == (
        "dispatch_batches"
    )


def test_tp5_2_insufficient_with_attempt_lt_2_routes_to_broaden() -> None:
    out = assess_sufficiency({"postings": _postings(2), "fetch_attempt": 0})
    assert out["sufficiency"].is_sufficient is False
    assert route_sufficiency({"sufficiency": out["sufficiency"], "fetch_attempt": 0}) == "broaden"
    assert route_sufficiency({"sufficiency": out["sufficiency"], "fetch_attempt": 1}) == "broaden"


def test_tp5_3_insufficient_at_max_broaden_routes_forward_with_thin_evidence_note() -> None:
    out = assess_sufficiency({"postings": _postings(2), "fetch_attempt": MAX_BROADEN})
    assert out["sufficiency"].is_sufficient is False
    assert (
        route_sufficiency({"sufficiency": out["sufficiency"], "fetch_attempt": MAX_BROADEN})
        == "dispatch_batches"
    )
    assert any("thin evidence" in n.lower() for n in out["run_notes"])


def test_tp5_4_zero_postings_routes_forward_with_hard_to_fill_note() -> None:
    out = assess_sufficiency({"postings": [], "fetch_attempt": MAX_BROADEN})
    assert (
        route_sufficiency({"sufficiency": out["sufficiency"], "fetch_attempt": MAX_BROADEN})
        == "dispatch_batches"
    )
    assert any("thin evidence" in n.lower() for n in out["run_notes"])
    assert any("hard to fill" in n.lower() for n in out["run_notes"])


def test_tp5_5_threshold_is_named_constant() -> None:
    out = assess_sufficiency({"postings": _postings(SUFFICIENCY_THRESHOLD - 1), "fetch_attempt": 0})
    assert out["sufficiency"].threshold == SUFFICIENCY_THRESHOLD
    assert out["sufficiency"].is_sufficient is False


class _FakeGraphLLM:
    def with_structured_output(
        self, schema: type[BaseModel], *, method: str = "json_schema"
    ) -> Any:
        del method

        class _R:
            def invoke(self, _m: Any) -> Any:
                if schema is ClarityVerdict:
                    return ClarityVerdict(is_clear=True)
                if schema is BatchLLMOutput:
                    return BatchLLMOutput()
                return SearchPlan(
                    title_variants=["Firmware Engineer", "Embedded Engineer"],
                    location="Marfa, Texas",
                    country="us",
                )

        return _R()

    def bind_tools(self, _tools: list[Any]) -> _FakeGraphLLM:
        return self

    def invoke(self, _messages: Any) -> Any:
        from langchain_core.messages import AIMessage

        return AIMessage(content="", tool_calls=[])  # type: ignore[arg-type]


async def test_graph_broaden_loop_runs_twice_and_terminates(
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/us/search/\d+").mock(
        return_value=httpx.Response(200, json={"count": 0, "results": []})
    )
    graph = build_graph(checkpointer=new_checkpointer())
    cfg = new_thread_config("p5-broaden-loop")
    cfg["configurable"]["llm"] = _FakeGraphLLM()
    cfg["configurable"]["jobs_client"] = AdzunaClient(app_id="id", app_key="key")

    paused = await graph.ainvoke(
        {"raw_input": {"role": "Firmware Engineer", "location": "Marfa, Texas"}},
        config=cfg,  # type: ignore[arg-type]
    )
    assert paused["__interrupt__"][0].value["pause_type"] == "plan_approval"

    done = await graph.ainvoke(Command(resume={"approved": True}), config=cfg)  # type: ignore[arg-type]
    assert done["fetch_attempt"] == MAX_BROADEN
    assert any("thin evidence" in n.lower() for n in done["run_notes"])
