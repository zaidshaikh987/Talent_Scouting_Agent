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
