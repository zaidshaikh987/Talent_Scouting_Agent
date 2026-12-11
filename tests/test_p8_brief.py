"""Phase P8 tests (T-P8.1..T-P8.8): synthesize_brief, confidence floor, repair/fallback."""

from __future__ import annotations

import re
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from talent_scout.nodes.brief import confidence_floor, synthesize_brief
from talent_scout.schemas import (
    QA,
    BriefDraft,
    CompensationStats,
    DemandStats,
    DroppedPosting,
    EmployerCount,
    HiringRequest,
    Insight,
    MarketBrief,
    MergedAnalysis,
    Recommendations,
    RunNotes,
    SalaryBand,
    SkillCount,
)
from talent_scout.state import new_thread_config


def _sample_merged(n: int = 30) -> MergedAnalysis:
    pids = [f"id-{i}" for i in range(n)]
    return MergedAnalysis(
        total_postings=n,
        posting_ids=pids,
        demand=DemandStats(
            n_relevant=n,
            n_recent_7d=min(n, 15),
            top_employers=[EmployerCount(name="Razorpay", n=5)],
        ),
        compensation=CompensationStats(
            annual_min=1000000.0 if n > 0 else None,
            annual_p25=1200000.0 if n > 0 else None,
            annual_median=1500000.0 if n > 0 else None,
            annual_p75=1800000.0 if n > 0 else None,
            annual_max=2200000.0 if n > 0 else None,
            n_disclosed=max(0, n - 4),
            n_missing=min(n, 4),
            currency="INR",
            disclosed_values=[1500000.0] * max(0, n - 4),
        ),
        skills=(
            [
                SkillCount(canonical="SQL", n_postings=n, variants=["SQL"]),
                SkillCount(canonical="Python", n_postings=max(0, n - 5), variants=["Python"]),
            ]
            if n > 0
            else []
        ),
        dropped=[DroppedPosting(fingerprint="fp_drop_1", reason="duplicate")],
    )


class _FakeSynthLLM:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def with_structured_output(self, _s: type[BaseModel], *, method: str = "json_schema") -> Any:
        del method
        parent = self

        class _R:
            def invoke(self, _m: Any) -> Any:
                idx = min(parent.calls, len(parent._responses) - 1)
                parent.calls += 1
                item = parent._responses[idx]
                if isinstance(item, Exception):
                    raise item
                return item

        return _R()


def _valid_draft(pids: list[str], *, conf: str = "High", reason: str | None = None) -> BriefDraft:
    return BriefDraft(
        summary=(
            "Hiring demand for Data Analysts in Bangalore is active across 30 openings. "
            "Disclosed pay clusters around 1500000 INR annually with strong SQL and Python demand."
        ),
        insights=[
            Insight(
                text=f"Found {len(pids)} active postings led by Razorpay.",
                confidence=conf,  # type: ignore[arg-type]
                confidence_reason=reason,
                n_postings=len(pids),
                posting_ids=pids,
                dimension="demand",
            )
        ],
        recommendations=Recommendations(
            title="Data Analyst",
            salary_band=SalaryBand(min=1200000.0, max=1800000.0, currency="INR"),
            lead_skills=["SQL", "Python"],
        ),
        outlook="Competitive",
        outlook_reason="Multiple product firms are competing for SQL and Python analysts.",
    )


def test_tp8_1_market_brief_forbids_extra_keys() -> None:
    with pytest.raises(ValidationError):
        MarketBrief(
            summary="Two sentences here. Second sentence.",
            insights=[],
            recommendations=Recommendations(
                title="Data Analyst",
                salary_band=SalaryBand(currency="INR"),
                lead_skills=["SQL"],
            ),
            outlook="Competitive",
            outlook_reason="Active market.",
            run_notes=RunNotes(),
            surprise_extra="fail",  # type: ignore[call-arg]
        )


def test_tp8_2_and_3_and_6_and_7_and_8_brief_synthesis_invariants() -> None:
    assert confidence_floor(25) == "High"
    assert confidence_floor(24) == "Medium"
    assert confidence_floor(8) == "Medium"
    assert confidence_floor(7) == "Low"

    merged = _sample_merged(10)  # floor is Medium for 10 postings!
    # LLM tries to upgrade to High; code clamps down to Medium.
    draft_overconfident = _valid_draft(merged.posting_ids, conf="High")
    cfg = new_thread_config("p8-happy")
    cfg["configurable"]["llm"] = _FakeSynthLLM([draft_overconfident])

    out = synthesize_brief(
        {
            "run_id": "r-brief",
            "request": HiringRequest(role="Data Analyst", location="Bangalore", country="in"),
            "clarifications": [QA(question="Which city?", answer="Bangalore", attempt=1)],
            "merged_analysis": merged,
            "assumptions": ["Static FX rates applied."],
            "fetch_retries": 1,
            "dropped_records": [DroppedPosting(fingerprint="fp_drop_1", reason="duplicate")],
        },
        cfg,  # type: ignore[arg-type]
    )
    brief: MarketBrief = out["brief"]
    assert brief.insights[0].confidence == "Medium"
    assert brief.insights[0].confidence_reason is not None
    assert set(brief.insights[0].posting_ids).issubset(set(merged.posting_ids))
    assert brief.outlook in ("Favourable", "Competitive", "Hard to fill")
    assert brief.outlook_reason.strip()
    sentences = [s for s in re.split(r"[.!?]+", brief.summary) if s.strip()]
    assert 2 <= len(sentences) <= 3
    assert brief.run_notes.questions_asked == ["Which city?"]
    assert brief.run_notes.answers == ["Bangalore"]
    assert brief.run_notes.postings_analysed == 10
    assert brief.run_notes.retries == 1
    assert brief.run_notes.dropped == 1
    assert "Static FX rates applied." in brief.run_notes.assumptions


def test_tp8_3_downgrade_without_reason_triggers_repair() -> None:
    merged = _sample_merged(30)  # floor High
    no_reason_downgrade = _valid_draft(merged.posting_ids, conf="Low", reason=None)
    with_reason_downgrade = _valid_draft(
        merged.posting_ids, conf="Low", reason="High salary variance across sub-roles."
    )
    llm = _FakeSynthLLM([no_reason_downgrade, with_reason_downgrade])
    cfg = new_thread_config("p8-downgrade-repair")
    cfg["configurable"]["llm"] = llm

    out = synthesize_brief(
        {
            "run_id": "r-dg",
            "request": HiringRequest(role="Data Analyst", location="Bangalore"),
            "merged_analysis": merged,
        },
        cfg,  # type: ignore[arg-type]
    )
    assert llm.calls == 2
    assert out["brief"].insights[0].confidence == "Low"
    assert "variance" in (out["brief"].insights[0].confidence_reason or "").lower()


def test_tp8_4_and_5_malformed_triggers_one_repair_then_deterministic_fallback() -> None:
    merged = _sample_merged(12)
    bad = ValidationError.from_exception_data("BriefDraft", [])
    good = _valid_draft(merged.posting_ids, conf="Medium")

    llm_repair = _FakeSynthLLM([bad, good])
    cfg_r = new_thread_config("p8-repair-ok")
    cfg_r["configurable"]["llm"] = llm_repair
    out_r = synthesize_brief(
        {
            "run_id": "r-rep",
            "request": HiringRequest(role="Data Analyst", location="Bangalore"),
            "merged_analysis": merged,
        },
        cfg_r,  # type: ignore[arg-type]
    )
    assert llm_repair.calls == 2
    assert out_r["brief"].outlook == "Competitive"

    llm_fail_twice = _FakeSynthLLM([bad, bad, good])
    cfg_f = new_thread_config("p8-fallback")
    cfg_f["configurable"]["llm"] = llm_fail_twice
    out_f = synthesize_brief(
        {
            "run_id": "r-fb",
            "request": HiringRequest(role="Data Analyst", location="Bangalore"),
            "merged_analysis": merged,
        },
        cfg_f,  # type: ignore[arg-type]
    )
    assert llm_fail_twice.calls == 2  # exactly 1 repair attempt, never 3 calls
    brief = out_f["brief"]
    assert all(ins.confidence == "Low" for ins in brief.insights)
    assert any("fallback" in n.lower() for n in out_f["run_notes"])
    assert any("fallback" in a.lower() for a in brief.run_notes.assumptions)


def test_brief_enforces_true_ids_all_dimensions_comp_metrics_skill_casing_and_assumptions() -> None:
    """Verify all 5 rubric fixes end-to-end inside synthesize_brief."""
    all_ids = [f"p-{i}" for i in range(10)]
    disclosed_ids = ["p-1", "p-4", "p-7", "p-9"]
    ai_ids = ["p-0", "p-4", "p-8"]
    elastic_ids = ["p-1", "p-7"]
    merged = MergedAnalysis(
        total_postings=10,
        posting_ids=all_ids,
        demand=DemandStats(
            n_relevant=10,
            n_recent_7d=6,
            recent_posting_ids=all_ids[:6],
            relevant_posting_ids=all_ids,
            top_employers=[EmployerCount(name="Elastic", n=2, posting_ids=elastic_ids)],
        ),
        compensation=CompensationStats(
            annual_min=140000.0,
            annual_p25=154960.0,
            annual_median=169050.0,
            annual_p75=200165.0,
            annual_max=220000.0,
            n_disclosed=4,
            n_missing=6,
            n_predicted_excluded=1,
            currency="USD",
            disclosed_values=[140000.0, 160000.0, 178100.0, 220000.0],
            disclosed_posting_ids=disclosed_ids,
        ),
        skills=[
            SkillCount(canonical="AI", n_postings=3, variants=["ai", "AI"], posting_ids=ai_ids),
            SkillCount(
                canonical="Full-Stack",
                n_postings=2,
                variants=["full-stack"],
                posting_ids=["p-2", "p-5"],
            ),
        ],
        dropped=[DroppedPosting(fingerprint="fp_dup_1", reason="duplicate")],
    )

    # Simulate an LLM emitting sequential slices, missing 'demand', omitting p25/pct, and lowercase skills.
    imperfect_draft = BriefDraft(
        summary=(
            "Austin software hiring shows 10 active openings led by Elastic. "
            "AI leads requested skills while pay transparency reaches 40 percent."
        ),
        insights=[
            Insight(
                text="Disclosed pay reports a median of 169,050 USD and 75th percentile 200,165 USD.",
                confidence="Low",
                confidence_reason="Only 4 disclosed postings.",
                n_postings=4,
                posting_ids=["p-0", "p-1", "p-2", "p-3"],  # bad sequential slice!
                dimension="compensation",
            ),
            Insight(
                text="AI expertise leads technical demand in 3 postings.",
                confidence="Low",
                n_postings=3,
                posting_ids=["p-4", "p-5", "p-6"],  # bad sequential slice!
                dimension="skills",
            ),
        ],
        recommendations=Recommendations(
            title="Software Engineer",
            salary_band=SalaryBand(min=154960.0, max=200165.0, currency="USD"),
            lead_skills=["ai", "full-stack", "python"],
        ),
        outlook="Competitive",
        outlook_reason="Active enterprise hiring requires competitive offers.",
    )
    cfg = new_thread_config("p8-rubric-5-fixes")
    cfg["configurable"]["llm"] = _FakeSynthLLM([imperfect_draft])

    out = synthesize_brief(
        {
            "run_id": "r-polish",
            "request": HiringRequest(role="Software Engineer", location="Austin, Texas"),
            "merged_analysis": merged,
            "assumptions": [
                "Adzuna job descriptions are truncated snippets; extracted skill counts reflect explicit mentions in titles and snippets.",
                "adzuna job descriptions are truncated snippets; extracted skill counts reflect explicit mentions in titles and snippets.",
            ],
            "dropped_records": [DroppedPosting(fingerprint="fp_dup_1", reason="duplicate")],
        },
        cfg,  # type: ignore[arg-type]
    )
    brief: MarketBrief = out["brief"]

    dims = {ins.dimension: ins for ins in brief.insights}
    assert set(dims.keys()) == {"demand", "compensation", "skills"}
    assert dims["compensation"].posting_ids == disclosed_ids
    assert "154,960" in dims["compensation"].text
    assert "200,165" in dims["compensation"].text
    assert "40.0%" in dims["compensation"].text
    assert "4/10" in dims["compensation"].text
    assert dims["skills"].posting_ids == ai_ids
    assert dims["demand"].posting_ids == all_ids
    assert "Elastic" in dims["demand"].text
    assert brief.recommendations.lead_skills == ["AI", "Full-Stack", "Python"]
    snippet_notes = [a for a in brief.run_notes.assumptions if "truncated snippets" in a.lower()]
    assert len(snippet_notes) == 1
    assert any("1 duplicate or noise" in a for a in brief.run_notes.assumptions)
    assert any("predicted/estimated" in a.lower() for a in brief.run_notes.assumptions)
