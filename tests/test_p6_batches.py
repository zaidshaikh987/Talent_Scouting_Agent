"""Phase P6 tests (T-P6.1..T-P6.6): Send fan-out, analyze_batch, merge_analysis."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx
from langgraph.types import Command
from pydantic import BaseModel

from talent_scout.graph import build_graph, fan_out_batches, new_checkpointer
from talent_scout.nodes.analyze import analyze_batch, dispatch_batches, merge_analysis
from talent_scout.schemas import (
    BatchLLMOutput,
    BatchSummary,
    ClarityVerdict,
    CompensationStats,
    DemandStats,
    DroppedPosting,
    EmployerCount,
    NormalizedPosting,
    NormalizedSalary,
    PostingSkills,
    SearchPlan,
    SkillCount,
)
from talent_scout.state import new_thread_config
from talent_scout.tools.jobs_api import AdzunaClient


def _make_norm(
    idx: int,
    *,
    company: str = "Acme",
    annual_mid: float | None = None,
    skills: list[str] | None = None,
    day: int = 10,
) -> NormalizedPosting:
    return NormalizedPosting(
        id=f"p-{idx}",
        fingerprint=f"fp_{idx:08d}",
        title="Data Analyst",
        company=company,
        location="Bangalore",
        description="SQL and Python analytics role.",
        created_at=datetime(2026, 12, day, tzinfo=UTC),
        salary=NormalizedSalary(
            annual_min=annual_mid,
            annual_max=annual_mid,
            annual_mid=annual_mid,
            currency="INR",
            period="annual" if annual_mid is not None else "unknown",
            is_disclosed=annual_mid is not None,
        ),
        skills=skills or [],
    )


class _FakeBatchLLM:
    def __init__(self, out: BatchLLMOutput) -> None:
        self._out = out

    def with_structured_output(
        self, _schema: type[BaseModel], *, method: str = "json_schema"
    ) -> Any:
        del method
        out = self._out

        class _R:
            def invoke(self, _m: Any) -> BatchLLMOutput:
                return out

        return _R()


def test_tp6_1_zero_postings_produces_empty_summary_no_crash() -> None:
    cfg = new_thread_config("p6-empty")
    cfg["configurable"]["llm"] = _FakeBatchLLM(BatchLLMOutput())
    sends = fan_out_batches({"run_id": "r0", "postings": []})
    assert len(sends) == 1
    out = analyze_batch(sends[0].arg, cfg)  # type: ignore[arg-type]
    summary = out["batch_summaries"][0]
    assert summary.demand.n_relevant == 0
    assert summary.compensation.n_disclosed == 0
    assert summary.skills == []


@pytest.mark.parametrize(
    ("count", "expected_sends"),
    [(40, 1), (41, 2), (200, 5)],
)
def test_tp6_2_and_3_fan_out_send_counts_and_minimal_payload(
    count: int, expected_sends: int
) -> None:
    postings = [_make_norm(i) for i in range(count)]
    state: dict[str, Any] = {
        "run_id": "r-fan",
        "postings": postings,
        "clarifications": [],
        "raw_postings": [],
        "seen_fingerprints": set(),
        "run_notes": ["should not be forwarded"],
    }
    dispatch_batches(state)  # type: ignore[arg-type]
    sends = fan_out_batches(state)  # type: ignore[arg-type]
    assert len(sends) == expected_sends
    total_sliced = 0
    for send in sends:
        assert send.node == "analyze_batch"
        payload = send.arg
        assert set(payload.keys()) <= {
            "run_id",
            "batch_index",
            "batch_postings",
            "target_currency",
            "reference_now_iso",
        }
        assert "postings" not in payload
        assert "run_notes" not in payload
        assert "raw_postings" not in payload
        total_sliced += len(payload["batch_postings"])
    assert total_sliced == count


def test_tp6_4_5_6_merge_analysis_recomputes_median_unions_skills_and_order_independent() -> None:
    # Batch 0 has 1 value [100], Batch 1 has 3 values [200, 300, 1000]
    # Average of medians would be (100 + 300)/2 = 200; true merged median of [100, 200, 300, 1000] is 250!
    b0 = BatchSummary(
        batch_index=0,
        posting_ids=["p-1"],
        demand=DemandStats(
            n_relevant=1,
            n_recent_7d=1,
            top_employers=[EmployerCount(name="Acme", n=1)],
        ),
        compensation=CompensationStats(
            annual_min=100.0,
            annual_median=100.0,
            annual_max=100.0,
            n_disclosed=1,
            n_missing=0,
            currency="USD",
            disclosed_values=[100.0],
        ),
        skills=[SkillCount(canonical="PostgreSQL", n_postings=1, variants=["Postgres"])],
        dropped=[DroppedPosting(fingerprint="fp_spam_1", reason="recruiter spam")],
    )
    b1 = BatchSummary(
        batch_index=1,
        posting_ids=["p-2", "p-3", "p-4"],
        demand=DemandStats(
            n_relevant=3,
            n_recent_7d=2,
            top_employers=[EmployerCount(name="Acme", n=2), EmployerCount(name="Beta", n=1)],
        ),
        compensation=CompensationStats(
            annual_min=200.0,
            annual_median=300.0,
            annual_max=1000.0,
            n_disclosed=3,
            n_missing=0,
            currency="USD",
            disclosed_values=[200.0, 300.0, 1000.0],
        ),
        skills=[SkillCount(canonical="PostgreSQL", n_postings=2, variants=["PostgreSQL", "psql"])],
        dropped=[],
    )

    merged_01 = merge_analysis({"run_id": "m1", "batch_summaries": [b0, b1]})["merged_analysis"]
    merged_10 = merge_analysis({"run_id": "m1", "batch_summaries": [b1, b0]})["merged_analysis"]

    assert merged_01 == merged_10
    assert merged_01.total_postings == 4
    assert merged_01.demand.n_recent_7d == 3
    assert merged_01.demand.top_employers[0] == EmployerCount(name="Acme", n=3)
    assert merged_01.compensation.annual_median == 250.0
    assert merged_01.skills[0].canonical == "PostgreSQL"
    assert merged_01.skills[0].n_postings == 3
    assert set(merged_01.skills[0].variants) == {"Postgres", "PostgreSQL", "psql"}
    assert DroppedPosting(fingerprint="fp_spam_1", reason="recruiter spam") in merged_01.dropped


def test_analyze_batch_drops_spam_and_counts_skills_once_per_posting() -> None:
    p_ok = _make_norm(1, company="Razorpay", annual_mid=1500000.0, skills=["SQL"])
    p_spam = _make_norm(2, company="SpamCo")
    cfg = new_thread_config("p6-spam")
    cfg["configurable"]["llm"] = _FakeBatchLLM(
        BatchLLMOutput(
            dropped=[DroppedPosting(fingerprint=p_spam.fingerprint, reason="recruiter spam")],
            posting_skills=[PostingSkills(posting_id=p_ok.id, skills=["Python", "python", "SQL"])],
        )
    )
    out = analyze_batch(
        {
            "run_id": "r-batch",
            "batch_index": 0,
            "batch_postings": [p_ok, p_spam],
            "target_currency": "INR",
            "reference_now_iso": "2026-12-12T00:00:00+00:00",
        },
        cfg,  # type: ignore[arg-type]
    )
    summary = out["batch_summaries"][0]
    assert summary.demand.n_relevant == 1
    assert summary.posting_ids == [p_ok.id]
    assert summary.dropped[0].fingerprint == p_spam.fingerprint
    py_counts = [s for s in summary.skills if "python" in s.canonical.lower()]
    assert len(py_counts) == 1
    assert py_counts[0].n_postings == 1


@pytest.mark.graph
async def test_graph_send_fanout_executes_parallel_batches_and_merges(
    respx_mock: respx.MockRouter,
) -> None:
    results = [
        {
            "id": f"bulk-{i}",
            "title": "Data Analyst",
            "company": {"display_name": f"Company-{i % 3}"},
            "location": {"display_name": "Bangalore"},
            "description": "SQL and Python analytics role.",
            "salary_min": 1000000 + i * 10000,
            "salary_max": 1200000 + i * 10000,
            "salary_is_predicted": "0",
            "created": "2026-12-10T09:00:00Z",
        }
        for i in range(45)
    ]
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        return_value=httpx.Response(200, json={"count": 45, "results": results})
    )

    class _FullGraphFakeLLM:
        def with_structured_output(
            self, schema: type[BaseModel], *, method: str = "json_schema"
        ) -> Any:
            del method

            class _R:
                def invoke(self, _m: Any) -> Any:
                    if schema is ClarityVerdict:
                        return ClarityVerdict(is_clear=True)
                    if schema is SearchPlan:
                        return SearchPlan(
                            title_variants=["Data Analyst", "BI Analyst"],
                            location="Bangalore",
                            country="in",
                        )
                    return BatchLLMOutput()

            return _R()

        def bind_tools(self, _tools: list[Any]) -> _FullGraphFakeLLM:
            return self

        def invoke(self, _messages: Any) -> Any:
            from langchain_core.messages import AIMessage

            return AIMessage(content="", tool_calls=[])  # type: ignore[arg-type]

    graph = build_graph(checkpointer=new_checkpointer())
    cfg = new_thread_config("p6-parallel-graph")
    cfg["configurable"]["llm"] = _FullGraphFakeLLM()
    cfg["configurable"]["jobs_client"] = AdzunaClient(app_id="id", app_key="key")

    paused = await graph.ainvoke(
        {"raw_input": {"role": "Data Analyst", "location": "Bangalore"}},
        config=cfg,  # type: ignore[arg-type]
    )
    assert paused["__interrupt__"][0].value["pause_type"] == "plan_approval"

    done = await graph.ainvoke(Command(resume={"approved": True}), config=cfg)  # type: ignore[arg-type]
    assert len(done["batch_summaries"]) == 2
    assert done["merged_analysis"].total_postings == 45
    assert done["merged_analysis"].compensation.n_disclosed == 45


def test_exact_evidence_ids_and_clean_batch_assumptions() -> None:
    """Verify per-skill, per-employer, disclosed-salary, and recent IDs + no LLM boilerplate."""
    p0 = _make_norm(0, company="Elastic", annual_mid=160000.0, skills=["Python"], day=10)
    p1 = _make_norm(1, company="Oracle", annual_mid=None, skills=["AI", "Java"], day=10)
    p2 = _make_norm(2, company="Elastic", annual_mid=200000.0, skills=["AI"], day=1)

    cfg0 = new_thread_config("p6-ev-0")
    cfg0["configurable"]["llm"] = _FakeBatchLLM(
        BatchLLMOutput(
            assumptions=["Extracted skills strictly from titles in batch 0."],
        )
    )
    cfg1 = new_thread_config("p6-ev-1")
    cfg1["configurable"]["llm"] = _FakeBatchLLM(
        BatchLLMOutput(
            assumptions=["All postings in batch 1 appeared legitimate."],
        )
    )

    out0 = analyze_batch(
        {
            "run_id": "r-ev",
            "batch_index": 0,
            "batch_postings": [p0, p1],
            "target_currency": "USD",
            "reference_now_iso": "2026-12-12T00:00:00+00:00",
        },
        cfg0,  # type: ignore[arg-type]
    )
    out1 = analyze_batch(
        {
            "run_id": "r-ev",
            "batch_index": 1,
            "batch_postings": [p2],
            "target_currency": "USD",
            "reference_now_iso": "2026-12-12T00:00:00+00:00",
        },
        cfg1,  # type: ignore[arg-type]
    )

    b0, b1 = out0["batch_summaries"][0], out1["batch_summaries"][0]
    # Per-batch LLM chatter must not leak into assumptions.
    assert b0.assumptions == []
    assert b1.assumptions == []

    m_fwd = merge_analysis({"run_id": "r-ev", "batch_summaries": [b0, b1]})["merged_analysis"]
    m_rev = merge_analysis({"run_id": "r-ev", "batch_summaries": [b1, b0]})["merged_analysis"]
    assert m_fwd == m_rev
    assert m_fwd.compensation.disclosed_posting_ids == ["p-0", "p-2"]
    assert m_fwd.demand.recent_posting_ids == ["p-0", "p-1"]
    assert m_fwd.demand.relevant_posting_ids == ["p-0", "p-1", "p-2"]
    emp_map = {e.name: e.posting_ids for e in m_fwd.demand.top_employers}
    assert emp_map["Elastic"] == ["p-0", "p-2"]
    assert emp_map["Oracle"] == ["p-1"]
    skill_map = {s.canonical: s.posting_ids for s in m_fwd.skills}
    assert skill_map["AI"] == ["p-1", "p-2"]
    assert skill_map["Python"] == ["p-0"]


def test_merge_analysis_synthetic_batch_single_disclosed_and_median_only() -> None:
    """Cover synthetic BatchSummary reconstruction paths when disclosed_values is omitted."""
    b_one = BatchSummary(
        batch_index=0,
        posting_ids=["p-0"],
        demand=DemandStats(n_relevant=1, n_recent_7d=1, top_employers=[]),
        compensation=CompensationStats(
            annual_min=500000.0,
            annual_max=500000.0,
            n_disclosed=1,
            n_missing=0,
            currency="INR",
            disclosed_posting_ids=["p-0"],
        ),
    )
    m_one = merge_analysis([b_one])  # type: ignore[arg-type]
    assert m_one.compensation.annual_median == 500000.0

    b_med = BatchSummary(
        batch_index=0,
        posting_ids=["p-1", "p-2"],
        demand=DemandStats(n_relevant=2, n_recent_7d=0, top_employers=[]),
        compensation=CompensationStats(
            annual_median=750000.0,
            n_disclosed=2,
            n_missing=0,
            currency="INR",
            disclosed_posting_ids=["p-1", "p-2"],
        ),
    )
    m_med = merge_analysis([b_med])  # type: ignore[arg-type]
    assert m_med.compensation.annual_median == 750000.0
