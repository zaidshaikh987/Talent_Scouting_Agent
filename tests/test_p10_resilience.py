"""Phase P10 tests (T-P10 & Prompt F Edge Case Matrix): end-to-end resilience."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx
from langchain_core.messages import AIMessage
from langgraph.types import Command
from pydantic import BaseModel, ValidationError

from talent_scout.config import MAX_POSTINGS
from talent_scout.graph import build_graph, is_transient_error, new_checkpointer
from talent_scout.schemas import (
    BatchLLMOutput,
    BriefDraft,
    ClarityVerdict,
    Insight,
    MarketBrief,
    Recommendations,
    SalaryBand,
    SearchPlan,
)
from talent_scout.state import new_thread_config
from talent_scout.tools.jobs_api import AdzunaClient


def _adzuna_item(
    idx: int,
    *,
    title: str = "Data Analyst",
    company: str = "Acme",
    location: str = "Bangalore",
    description: str = "SQL and Python role.",
    salary_min: float | None = 1200000.0,
    salary_max: float | None = 1600000.0,
    predicted: str = "0",
) -> dict[str, Any]:
    return {
        "id": f"res-{idx}",
        "title": f"{title} #{idx}",
        "company": {"display_name": company},
        "location": {"display_name": location},
        "description": f"{description} Ref-{idx}.",
        "salary_min": salary_min,
        "salary_max": salary_max,
        "salary_is_predicted": predicted,
        "created": f"2026-12-{(idx % 20) + 1:02d}T10:00:00Z",
    }


class _MatrixLLM:
    """Configurable schema-aware LLM fake for resilience tests."""

    def __init__(
        self,
        *,
        clarity: ClarityVerdict | None = None,
        plan: SearchPlan | None = None,
        brief_responses: list[Any] | None = None,
    ) -> None:
        self._clarity = clarity or ClarityVerdict(is_clear=True)
        self._plan = plan or SearchPlan(
            title_variants=["Data Analyst", "BI Analyst"],
            location="Bangalore",
            country="in",
            target_currency="INR",
        )
        self._brief_responses = list(brief_responses) if brief_responses else []
        self._brief_idx = 0

    def with_structured_output(
        self, schema: type[BaseModel], *, method: str = "json_schema"
    ) -> Any:
        del method
        parent = self

        class _R:
            def invoke(self, _m: Any) -> Any:
                if schema is ClarityVerdict:
                    return parent._clarity
                if schema is SearchPlan:
                    return parent._plan
                if schema is BatchLLMOutput:
                    return BatchLLMOutput()
                if parent._brief_responses:
                    idx = min(parent._brief_idx, len(parent._brief_responses) - 1)
                    parent._brief_idx += 1
                    item = parent._brief_responses[idx]
                    if isinstance(item, Exception):
                        raise item
                    return item
                raise ValidationError.from_exception_data("BriefDraft", [])

        return _R()

    def bind_tools(self, _tools: list[Any]) -> _MatrixLLM:
        return self

    def invoke(self, _messages: Any) -> AIMessage:
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "fetch_jobs",
                    "args": {
                        "what": self._plan.title_variants[0],
                        "where": self._plan.location,
                        "country": self._plan.country,
                        "days_old": self._plan.days_old,
                        "page": 1,
                    },
                    "id": "call-1",
                }
            ],
        )


async def _run_to_end(
    raw_input: dict[str, Any],
    llm: _MatrixLLM,
    *,
    thread_id: str,
    clarify_resumes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    graph = build_graph(checkpointer=new_checkpointer())
    cfg = new_thread_config(thread_id)
    cfg["configurable"]["llm"] = llm
    cfg["configurable"]["jobs_client"] = AdzunaClient(app_id="id", app_key="key")

    state = await graph.ainvoke({"raw_input": raw_input}, config=cfg)  # type: ignore[arg-type]
    for resume_payload in clarify_resumes or []:
        if (
            "__interrupt__" in state
            and state["__interrupt__"][0].value.get("pause_type") == "clarify"
        ):
            state = await graph.ainvoke(Command(resume=resume_payload), config=cfg)  # type: ignore[arg-type]
    if (
        "__interrupt__" in state
        and state["__interrupt__"][0].value.get("pause_type") == "plan_approval"
    ):
        state = await graph.ainvoke(Command(resume={"approved": True}), config=cfg)  # type: ignore[arg-type]
    return state


@pytest.mark.resilience
async def test_matrix_01_flood_500_postings_capped_300_batched_briefed(
    respx_mock: respx.MockRouter,
) -> None:
    items = [_adzuna_item(i, company=f"Corp-{i % 5}") for i in range(500)]
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        return_value=httpx.Response(200, json={"count": 500, "results": items})
    )
    out = await _run_to_end(
        {"role": "Data Analyst", "location": "Bangalore"},
        _MatrixLLM(),
        thread_id="res-flood",
    )
    assert len(out["postings"]) == MAX_POSTINGS
    assert len(out["batch_summaries"]) == 8  # ceil(300 / 40)
    brief: MarketBrief = out["brief"]
    assert brief.run_notes.postings_analysed == MAX_POSTINGS
    assert any("capped" in n.lower() for n in out["run_notes"])


@pytest.mark.resilience
async def test_matrix_02_desert_2_postings_low_confidence_hard_to_fill(
    respx_mock: respx.MockRouter,
) -> None:
    items = [_adzuna_item(1, location="Marfa, Texas"), _adzuna_item(2, location="Marfa, Texas")]
    respx_mock.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/us/search/\d+").mock(
        return_value=httpx.Response(200, json={"count": 2, "results": items})
    )
    plan = SearchPlan(
        title_variants=["Firmware Engineer", "Embedded Engineer"],
        location="Marfa, Texas",
        country="us",
        target_currency="USD",
    )
    out = await _run_to_end(
        {"role": "Firmware Engineer", "location": "Marfa, Texas"},
        _MatrixLLM(plan=plan),
        thread_id="res-desert",
    )
    brief: MarketBrief = out["brief"]
    assert brief.outlook == "Hard to fill"
    assert all(ins.confidence == "Low" for ins in brief.insights)
    assert any("thin evidence" in n.lower() for n in out["run_notes"])


@pytest.mark.resilience
async def test_matrix_03_vague_twice_one_reask_assumption_brief(
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/us/search/\d+").mock(
        return_value=httpx.Response(200, json={"count": 1, "results": [_adzuna_item(1)]})
    )
    clarity = ClarityVerdict(
        is_clear=False,
        questions=["Which engineering discipline — software, civil, or mechanical?"],
        ambiguity="Role discipline missing.",
    )
    plan = SearchPlan(
        title_variants=["Software Engineer", "Engineer"],
        location="Texas",
        country="us",
        target_currency="USD",
    )
    out = await _run_to_end(
        {"role": "Engineer", "location": "Texas"},
        _MatrixLLM(clarity=clarity, plan=plan),
        thread_id="res-vague-twice",
        clarify_resumes=[{"answers": ["not sure"]}, {"answers": ["idk"]}],
    )
    assert out["clarify_attempts"] == 2
    assert isinstance(out["brief"], MarketBrief)
    assert any("assumption" in n.lower() for n in out["run_notes"])


@pytest.mark.resilience
async def test_matrix_04_hourly_only_normalized_assumption_recorded_once(
    respx_mock: respx.MockRouter,
) -> None:
    items = [
        _adzuna_item(
            i,
            location="Austin, Texas",
            description="Contract role paying $60/hr using SQL and Python.",
            salary_min=None,
            salary_max=None,
        )
        for i in range(16)
    ]
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/us/search/1").mock(
        return_value=httpx.Response(200, json={"count": 16, "results": items})
    )
    plan = SearchPlan(
        title_variants=["Data Analyst", "SQL Analyst"],
        location="Austin, Texas",
        country="us",
        target_currency="USD",
    )
    out = await _run_to_end(
        {"role": "Data Analyst", "location": "Austin, Texas"},
        _MatrixLLM(plan=plan),
        thread_id="res-hourly",
    )
    assert out["merged_analysis"].compensation.annual_median == 124800.0
    hourly_assumptions = [a for a in out["brief"].run_notes.assumptions if "2080 hours/year" in a]
    assert len(hourly_assumptions) == 1


@pytest.mark.resilience
async def test_matrix_05_no_salary_disclosed_zero_share_median_unavailable(
    respx_mock: respx.MockRouter,
) -> None:
    items = [_adzuna_item(i, salary_min=None, salary_max=None) for i in range(16)]
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        return_value=httpx.Response(200, json={"count": 16, "results": items})
    )
    out = await _run_to_end(
        {"role": "Data Analyst", "location": "Bangalore"},
        _MatrixLLM(),
        thread_id="res-nosalary",
    )
    comp = out["merged_analysis"].compensation
    assert comp.n_disclosed == 0
    assert comp.n_missing == 16
    assert comp.annual_median is None
    assert out["brief"].recommendations.salary_band.min is None
    assert out["brief"].recommendations.salary_band.max is None


@pytest.mark.resilience
async def test_matrix_06_mixed_currency_gbp_usd_converted_single_currency_out(
    respx_mock: respx.MockRouter,
) -> None:
    items = [
        _adzuna_item(
            i,
            location="London, UK" if i % 2 == 0 else "Austin, Texas",
            description="Salary £50k per annum." if i % 2 == 0 else "Salary $80k per year.",
            salary_min=None,
            salary_max=None,
        )
        for i in range(16)
    ]
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/gb/search/1").mock(
        return_value=httpx.Response(200, json={"count": 16, "results": items})
    )
    plan = SearchPlan(
        title_variants=["Platform Engineer", "Cloud Engineer"],
        location="London",
        country="gb",
        target_currency="USD",
    )
    out = await _run_to_end(
        {"role": "Platform Engineer", "location": "London", "currency": "USD"},
        _MatrixLLM(plan=plan),
        thread_id="res-mixed-fx",
    )
    assert out["merged_analysis"].compensation.currency == "USD"
    assert out["brief"].recommendations.salary_band.currency == "USD"
    assert any("static fx" in a.lower() for a in out["brief"].run_notes.assumptions)


@pytest.mark.resilience
async def test_matrix_07_rate_limited_429_all_run_degrades_no_crash(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fake_sleep)
    respx_mock.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/in/search/\d+").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "0.1"})
    )
    out = await _run_to_end(
        {"role": "Data Analyst", "location": "Bangalore"},
        _MatrixLLM(),
        thread_id="res-429",
    )
    brief: MarketBrief = out["brief"]
    assert brief.outlook == "Hard to fill"
    assert all(ins.confidence == "Low" for ins in brief.insights)
    assert any("429" in n for n in out["run_notes"])


@pytest.mark.resilience
async def test_matrix_08_timeout_partial_results_continue(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fake_sleep)
    p1 = [_adzuna_item(i) for i in range(16)]
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        side_effect=[
            httpx.Response(200, json={"count": 16, "results": p1}),
            httpx.ReadTimeout("timed out"),
            httpx.ReadTimeout("timed out"),
            httpx.ReadTimeout("timed out"),
        ]
    )

    class _TwoCallLLM(_MatrixLLM):
        def invoke(self, _messages: Any) -> AIMessage:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "fetch_jobs",
                        "args": {
                            "what": "Data Analyst",
                            "where": "Bangalore",
                            "country": "in",
                            "days_old": 30,
                            "page": 1,
                        },
                        "id": "tc-1",
                    },
                    {
                        "name": "fetch_jobs",
                        "args": {
                            "what": "Data Analyst",
                            "where": "Bangalore",
                            "country": "in",
                            "days_old": 30,
                            "page": 1,
                        },
                        "id": "tc-2",
                    },
                ],
            )

    out = await _run_to_end(
        {"role": "Data Analyst", "location": "Bangalore"},
        _TwoCallLLM(),
        thread_id="res-timeout",
    )
    assert out["brief"].run_notes.postings_analysed == 16
    assert out["api_exhausted"] is True
    assert any("partial" in n.lower() for n in out["run_notes"])


@pytest.mark.resilience
async def test_matrix_09_prose_reply_repairs_then_fallback(
    respx_mock: respx.MockRouter,
) -> None:
    items = [_adzuna_item(i) for i in range(16)]
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        return_value=httpx.Response(200, json={"count": 16, "results": items})
    )
    out = await _run_to_end(
        {"role": "Data Analyst", "location": "Bangalore"},
        _MatrixLLM(brief_responses=["Here is a prose essay instead of JSON.", "Still prose."]),
        thread_id="res-prose",
    )
    brief: MarketBrief = out["brief"]
    assert all(ins.confidence == "Low" for ins in brief.insights)
    assert any("fallback" in n.lower() for n in out["run_notes"])


@pytest.mark.resilience
async def test_matrix_10_no_evidence_ids_rejected_and_regenerated(
    respx_mock: respx.MockRouter,
) -> None:
    items = [_adzuna_item(i) for i in range(16)]
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        return_value=httpx.Response(200, json={"count": 16, "results": items})
    )
    valid_ids = [f"res-{i}" for i in range(16)]
    bad_no_ids = ValidationError.from_exception_data("BriefDraft", [])
    bad_fake_ids = BriefDraft(
        summary="Hiring for Data Analysts in Bangalore shows 16 listings. Pay data is available.",
        insights=[
            Insight(
                text="16 active postings observed in Bangalore.",
                confidence="Medium",
                n_postings=16,
                posting_ids=["nonexistent-999"],
                dimension="demand",
            )
        ],
        recommendations=Recommendations(
            title="Data Analyst",
            salary_band=SalaryBand(min=1200000.0, max=1600000.0, currency="INR"),
            lead_skills=["SQL"],
        ),
        outlook="Competitive",
        outlook_reason="Employers compete for SQL talent.",
    )
    repaired = BriefDraft(
        summary=(
            "Hiring for Data Analysts in Bangalore shows 16 active listings. "
            "Pay disclosure is strong with SQL leading required skills."
        ),
        insights=[
            Insight(
                text="16 active postings observed in Bangalore.",
                confidence="Medium",
                n_postings=16,
                posting_ids=valid_ids,
                dimension="demand",
            )
        ],
        recommendations=Recommendations(
            title="Data Analyst",
            salary_band=SalaryBand(min=1200000.0, max=1600000.0, currency="INR"),
            lead_skills=["SQL", "Python"],
        ),
        outlook="Competitive",
        outlook_reason="Employers compete for SQL and Python talent.",
    )
    out = await _run_to_end(
        {"role": "Data Analyst", "location": "Bangalore"},
        _MatrixLLM(brief_responses=[bad_no_ids, repaired]),
        thread_id="res-no-ids",
    )
    assert out["brief"].insights[0].posting_ids == valid_ids
    assert out["brief"].insights[0].confidence == "Medium"

    out_fake = await _run_to_end(
        {"role": "Data Analyst", "location": "Bangalore"},
        _MatrixLLM(brief_responses=[bad_fake_ids, repaired]),
        thread_id="res-fake-ids",
    )
    assert out_fake["brief"].insights[0].posting_ids == valid_ids


def test_is_transient_error_predicate() -> None:
    req = httpx.Request("GET", "https://api.adzuna.com")
    assert is_transient_error(httpx.ReadTimeout("timeout")) is True
    assert (
        is_transient_error(httpx.HTTPStatusError("429", request=req, response=httpx.Response(429)))
        is True
    )
    assert (
        is_transient_error(httpx.HTTPStatusError("503", request=req, response=httpx.Response(503)))
        is True
    )
    assert (
        is_transient_error(httpx.HTTPStatusError("400", request=req, response=httpx.Response(400)))
        is False
    )
    assert is_transient_error(ValueError("validation")) is False
