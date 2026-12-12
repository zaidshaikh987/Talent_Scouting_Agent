"""Phase P4 tests (T-P4.1..T-P4.5): plan_search, approve_plan pause, broaden guards."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import respx
from langgraph.types import Command
from pydantic import BaseModel

from talent_scout.config import MAX_BROADEN, MAX_POSTINGS
from talent_scout.graph import build_graph, new_checkpointer, route_plan, route_sufficiency
from talent_scout.nodes.plan import broaden, plan_search
from talent_scout.schemas import (
    ClarityVerdict,
    HiringRequest,
    NormalizedPosting,
    NormalizedSalary,
    SearchPlan,
    SufficiencyVerdict,
)
from talent_scout.state import new_thread_config
from talent_scout.tools.jobs_api import AdzunaClient


class _SeqStructuredModel:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self._idx = 0

    def invoke(self, _messages: Any) -> Any:
        item = self._responses[min(self._idx, len(self._responses) - 1)]
        self._idx += 1
        return item


class FakePlanLLM:
    """Fake LLM supporting structured outputs and tool binding for P4 tests."""

    def __init__(
        self,
        clarity: ClarityVerdict,
        plans: list[SearchPlan],
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> None:
        self._clarity = clarity
        self._plans = plans
        self._plan_idx = 0
        self._tool_calls = tool_calls or []

    def with_structured_output(
        self, schema: type[BaseModel], *, method: str = "json_schema"
    ) -> _SeqStructuredModel:
        del method
        if schema is ClarityVerdict:
            return _SeqStructuredModel([self._clarity])
        plan = self._plans[min(self._plan_idx, len(self._plans) - 1)]
        self._plan_idx += 1
        return _SeqStructuredModel([plan])

    def bind_tools(self, _tools: list[Any]) -> FakePlanLLM:
        return self

    def invoke(self, _messages: Any) -> Any:
        from langchain_core.messages import AIMessage

        return AIMessage(content="", tool_calls=self._tool_calls)  # type: ignore[arg-type]


def test_tp4_1_plan_search_emits_variants_location_window_and_bounded_target() -> None:
    cfg = new_thread_config("p4-plan-only")
    cfg["configurable"]["llm"] = FakePlanLLM(
        ClarityVerdict(is_clear=True),
        [
            SearchPlan(
                title_variants=["Data Analyst", "BI Analyst", "Product Data Analyst"],
                location="Bangalore",
                country="in",
                days_old=30,
                target_count=80,
                target_currency="INR",
            )
        ],
    )
    out = plan_search(
        {
            "run_id": "r-plan",
            "request": HiringRequest(role="Data Analyst", location="Bangalore", country="in"),
        },
        cfg,  # type: ignore[arg-type]
    )
    plan = out["plan"]
    assert len(plan.title_variants) >= 2
    assert plan.location == "Bangalore"
    assert 1 <= plan.days_old <= 365
    assert 1 <= plan.target_count <= MAX_POSTINGS


async def test_tp4_2_approve_plan_pauses_approves_and_re_enters_on_edit(
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        return_value=httpx.Response(200, json={"count": 0, "results": []})
    )
    initial_plan = SearchPlan(
        title_variants=["Data Analyst", "BI Analyst"],
        location="Bangalore",
        country="in",
        days_old=30,
        target_count=80,
        target_currency="INR",
    )
    edited_plan = SearchPlan(
        title_variants=["Data Analyst", "Analytics Engineer", "BI Analyst"],
        location="Bangalore",
        country="in",
        days_old=14,
        target_count=60,
        target_currency="INR",
    )
    llm = FakePlanLLM(ClarityVerdict(is_clear=True), [initial_plan, edited_plan])
    graph = build_graph(checkpointer=new_checkpointer())
    cfg = new_thread_config("p4-approve-edit")
    cfg["configurable"]["llm"] = llm
    cfg["configurable"]["jobs_client"] = AdzunaClient(app_id="id", app_key="key")

    paused_1 = await graph.ainvoke(
        {"raw_input": {"role": "Data Analyst", "location": "Bangalore"}},
        config=cfg,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in paused_1
    assert paused_1["__interrupt__"][0].value["pause_type"] == "plan_approval"

    paused_2 = await graph.ainvoke(
        Command(
            resume={
                "approved": False,
                "edited_plan": {
                    "title_variants": ["Data Analyst", "Analytics Engineer", "BI Analyst"],
                    "days_old": 14,
                    "target_count": 60,
                },
            }
        ),
        config=cfg,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in paused_2
    assert paused_2["plan"].days_old == 14
    assert "Analytics Engineer" in paused_2["plan"].title_variants

    done = await graph.ainvoke(Command(resume={"approved": True}), config=cfg)  # type: ignore[arg-type]
    assert "__interrupt__" not in done
    assert done["plan_approved"] is True
    assert route_plan(done) == "fetch_postings"


def test_tp4_3_and_5_broaden_widens_window_increments_attempt_and_keeps_postings() -> None:
    existing_posting = NormalizedPosting(
        id="keep-1",
        fingerprint="fp_keep_0001",
        title="Firmware Engineer",
        company="Rural Sensors",
        location="Marfa, Texas",
        created_at=datetime(2026, 12, 5, tzinfo=UTC),
        salary=NormalizedSalary(currency="USD", is_disclosed=False),
    )
    state: dict[str, Any] = {
        "run_id": "r-broaden",
        "plan": SearchPlan(
            title_variants=["Firmware Engineer"],
            location="Marfa, Texas",
            country="us",
            days_old=30,
            target_count=80,
            target_currency="USD",
        ),
        "fetch_attempt": 0,
        "postings": [existing_posting],
    }
    out = broaden(state)  # type: ignore[arg-type]
    assert out["fetch_attempt"] == 1
    assert out["plan"].days_old > 30
    assert len(out["plan"].title_variants) >= 2
    assert "postings" not in out
    assert any("broaden" in n.lower() for n in out["run_notes"])


def test_tp4_4_broaden_capped_at_two_and_routes_to_dispatch_on_third() -> None:
    verdict_thin = SufficiencyVerdict(
        is_sufficient=False,
        n_postings=2,
        threshold=15,
        reason="Only 2 postings found.",
    )
    assert route_sufficiency({"sufficiency": verdict_thin, "fetch_attempt": 0}) == "broaden"
    assert route_sufficiency({"sufficiency": verdict_thin, "fetch_attempt": 1}) == "broaden"
    assert (
        route_sufficiency({"sufficiency": verdict_thin, "fetch_attempt": MAX_BROADEN})
        == "dispatch_batches"
    )


def test_broaden_never_strips_role_down_to_bare_generic_suffix() -> None:
    out = broaden(
        {
            "run_id": "r-ds",
            "request": HiringRequest(role="Data Scientist", location="Nashik", country="in"),
            "plan": SearchPlan(
                title_variants=["Junior Data Scientist", "Data Scientist"],
                location="Nashik",
                country="in",
                days_old=30,
                target_count=80,
                target_currency="INR",
            ),
            "fetch_attempt": 0,
        }  # type: ignore[arg-type]
    )
    variants = out["plan"].title_variants
    assert "Scientist" not in variants
    assert "Engineer" not in variants
    assert any(
        v in variants for v in ("Machine Learning Engineer", "Data Analyst", "Applied Scientist")
    )
