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
    assert "4 of 10" in dims["compensation"].text
    assert dims["skills"].posting_ids == ai_ids
    assert dims["demand"].posting_ids == all_ids
    assert "Elastic" in dims["demand"].text
    assert brief.recommendations.lead_skills == ["AI", "Full-Stack", "Python"]
    snippet_notes = [a for a in brief.run_notes.assumptions if "truncated snippets" in a.lower()]
    assert len(snippet_notes) == 1
    assert any("1 duplicate or noise" in a for a in brief.run_notes.assumptions)
    assert any("predicted/estimated" in a.lower() for a in brief.run_notes.assumptions)


def test_items_2_3_5_band_bounds_evidence_invariants_and_assumption_suppression() -> None:
    """Verify salary_band p25/p75 bounds, strict len(ids)==n_postings, non-empty rules, and hygiene."""
    from talent_scout.nodes.analyze import merge_analysis
    from talent_scout.schemas import BatchSummary

    all_ids = [f"p-{i}" for i in range(12)]
    disclosed_ids = ["p-2", "p-5", "p-9"]
    skill_ids = ["p-1", "p-4", "p-6", "p-10"]
    merged = MergedAnalysis(
        total_postings=12,
        posting_ids=all_ids,
        demand=DemandStats(
            n_relevant=12,
            n_recent_7d=5,
            recent_posting_ids=all_ids[:5],
            relevant_posting_ids=all_ids,
            top_employers=[EmployerCount(name="Acme", n=3, posting_ids=["p-0", "p-1", "p-2"])],
        ),
        compensation=CompensationStats(
            annual_min=90000.0,
            annual_p25=120000.0,
            annual_median=150000.0,
            annual_p75=180000.0,
            annual_max=210000.0,
            n_disclosed=3,
            n_missing=9,
            currency="USD",
            disclosed_values=[90000.0, 150000.0, 210000.0],
            disclosed_posting_ids=disclosed_ids,
        ),
        skills=[
            SkillCount(canonical="Python", n_postings=4, variants=["Python"], posting_ids=skill_ids)
        ],
    )

    # Deliberately give median->p75 in draft salary_band; code must replace with exact p25->p75!
    llm_draft = BriefDraft(
        summary=(
            "Observed 12 postings led by Acme across the market. "
            "Python appears in 4 roles while pay discloses median 150,000 USD."
        ),
        insights=[
            Insight(
                text="12 active openings observed led by Acme.",
                confidence="Medium",
                n_postings=12,
                posting_ids=all_ids,
                dimension="demand",
            ),
            Insight(
                text="Python requested in 4 postings.",
                confidence="Low",
                n_postings=4,
                posting_ids=skill_ids,
                dimension="skills",
            ),
            Insight(
                text="Disclosed: 3 of 12 (25.0%): 25th percentile 120,000 USD, Median 150,000 USD, 75th percentile 180,000 USD.",
                confidence="Low",
                n_postings=3,
                posting_ids=disclosed_ids,
                dimension="compensation",
            ),
        ],
        recommendations=Recommendations(
            title="Software Engineer",
            salary_band=SalaryBand(min=150000.0, max=210000.0, currency="USD"),
            lead_skills=["Python"],
        ),
        outlook="Competitive",
        outlook_reason="Steady hiring demand.",
    )
    cfg = new_thread_config("p8-band-and-hygiene")
    cfg["configurable"]["llm"] = _FakeSynthLLM([llm_draft])

    # Merge BatchSummary containing suppressed boilerplate phrases + real pipeline assumptions.
    batch = BatchSummary(
        batch_index=0,
        posting_ids=all_ids,
        demand=merged.demand,
        compensation=merged.compensation,
        skills=merged.skills,
        assumptions=[
            "All 12 job postings in this batch represent legitimate job openings.",
            "Postings are legitimate job postings from real employers.",
            "All postings represent legitimate, verifiable professional hiring.",
            "Assumed postings appear to be valid corporate role listings.",
            "Categorized all as legitimate job offerings.",
            "Converted GBP to USD using static FX rates (1 USD = 0.79 GBP, 1.0 USD).",
            "Annualized hourly pay using 2080 hours/year (40 hrs/wk x 52 wks).",
            "Adzuna job descriptions are truncated snippets; extracted skill counts reflect explicit mentions in titles and snippets.",
        ],
    )
    m_out = merge_analysis({"run_id": "r-hyg", "batch_summaries": [batch]})["merged_analysis"]
    out = synthesize_brief(
        {
            "run_id": "r-hyg",
            "request": HiringRequest(role="Software Engineer", location="Austin, Texas"),
            "merged_analysis": m_out,
        },
        cfg,  # type: ignore[arg-type]
    )
    brief: MarketBrief = out["brief"]

    # Item 2 assertions: band.min == p25 and band.max == p75
    assert brief.recommendations.salary_band.min == 120000.0
    assert brief.recommendations.salary_band.max == 180000.0
    assert brief.recommendations.salary_band.min < brief.recommendations.salary_band.max

    # Item 3 assertions: len(ids) == n_postings, pairwise distinct id sets across 3 dimensions
    by_dim = {ins.dimension: ins for ins in brief.insights}
    for ins in brief.insights:
        assert len(ins.posting_ids) == ins.n_postings
        assert set(ins.posting_ids).issubset(set(all_ids))
    assert set(by_dim["demand"].posting_ids) != set(by_dim["compensation"].posting_ids)
    assert set(by_dim["compensation"].posting_ids) != set(by_dim["skills"].posting_ids)
    assert set(by_dim["demand"].posting_ids) != set(by_dim["skills"].posting_ids)

    # Item 5 assertions: boilerplate suppressed while FX/annualisation/truncation survive
    suppressed = (
        "represent legitimate",
        "are legitimate job",
        "represent legitimate, verifiable",
        "appear to be valid corporate",
        "legitimate job offerings",
    )
    for phrase in suppressed:
        assert all(phrase not in a.lower() for a in brief.run_notes.assumptions)
    assert any("static fx" in a.lower() for a in brief.run_notes.assumptions)
    assert any("2080 hours/year" in a.lower() for a in brief.run_notes.assumptions)
    assert any("truncated snippets" in a.lower() for a in brief.run_notes.assumptions)
    assert brief.run_notes.assumptions == sorted(set(brief.run_notes.assumptions))

    # Validation edge cases (Item 3 acceptance)
    with pytest.raises(ValidationError):
        Insight(
            text="12 active openings found.",
            confidence="Low",
            n_postings=12,
            posting_ids=[],
            dimension="demand",
        )

    zero_in_nonempty = llm_draft.model_copy(
        update={
            "insights": [
                Insight(
                    text="Zero evidence insight.",
                    confidence="Low",
                    n_postings=0,
                    posting_ids=[],
                    dimension="demand",
                )
            ]
        }
    )
    cfg_zero = new_thread_config("p8-zero-nonempty")
    cfg_zero["configurable"]["llm"] = _FakeSynthLLM([zero_in_nonempty, zero_in_nonempty])
    out_zero = synthesize_brief(
        {
            "run_id": "r-zn",
            "request": HiringRequest(role="Engineer", location="Texas"),
            "merged_analysis": merged,
        },
        cfg_zero,  # type: ignore[arg-type]
    )
    assert out_zero["fetch_retries"] == 1  # n_postings==0 failed validation twice -> fallback

    # Empty corpus valid -> Hard to fill, Low confidence, band bounds None, no raise
    empty_merged = _sample_merged(0)
    cfg_empty = new_thread_config("p8-empty")
    cfg_empty["configurable"]["llm"] = _FakeSynthLLM(
        [ValidationError.from_exception_data("BriefDraft", [])]
    )
    out_empty = synthesize_brief(
        {
            "run_id": "r-e0",
            "request": HiringRequest(role="Engineer", location="Texas"),
            "merged_analysis": empty_merged,
        },
        cfg_empty,  # type: ignore[arg-type]
    )
    b_empty: MarketBrief = out_empty["brief"]
    assert b_empty.outlook == "Hard to fill"
    assert all(ins.confidence == "Low" for ins in b_empty.insights)
    assert b_empty.recommendations.salary_band.min is None
    assert b_empty.recommendations.salary_band.max is None


def test_split_skill_insights_and_validate_draft_edge_cases() -> None:
    """Cover overlapping skill cohort splitting, R matching, fallback split, and validator failures."""
    from talent_scout.nodes.brief import split_skill_insights, validate_draft

    # Overlapping split: Cloud takes p1,p2; AI keeps distinct p3; full duplicate skipped
    combined = Insight(
        text="Cloud, AI, and R lead technical requirements.",
        confidence="Low",
        n_postings=3,
        posting_ids=["p1", "p2", "p3"],
        dimension="skills",
    )
    dup_skill = Insight(
        text="AI expertise also noted.",
        confidence="Low",
        n_postings=2,
        posting_ids=["p2", "p3"],
        dimension="skills",
    )
    split_out = split_skill_insights(
        [combined, dup_skill],
        skill_ids={"Cloud": ["p1", "p2"], "AI": ["p2", "p3"], "R": ["p1"]},
    )
    assert len(split_out) == 2
    assert set(split_out[0].posting_ids).isdisjoint(set(split_out[1].posting_ids))
    assert "additional" in split_out[1].text.lower()

    # Fallback mode forces Low confidence
    fb_out = split_skill_insights(
        [combined],
        skill_ids={"Cloud": ["p1", "p2"], "AI": ["p2", "p3"]},
        is_fallback=True,
    )
    assert all(ins.confidence == "Low" for ins in fb_out)

    # Public validate_draft checks summary count, exact len, non-empty, downgrade reason
    short_draft = BriefDraft(
        summary="Only one sentence.",
        insights=[],
        recommendations=Recommendations(
            title="Analyst",
            salary_band=SalaryBand(currency="INR"),
            lead_skills=[],
        ),
        outlook="Competitive",
        outlook_reason="Ok",
    )
    with pytest.raises(ValueError):
        validate_draft(short_draft, known_ids={"p1"})

    mismatch_draft = short_draft.model_copy(
        update={
            "summary": "First sentence. Second sentence.",
            "insights": [
                Insight(
                    text="One posting",
                    confidence="Low",
                    n_postings=2,
                    posting_ids=["p1"],
                    dimension="demand",
                )
            ],
        }
    )
    with pytest.raises(ValueError):
        validate_draft(mismatch_draft, known_ids={"p1"})

    unreasoned_dg = short_draft.model_copy(
        update={
            "summary": "First sentence. Second sentence.",
            "insights": [
                Insight(
                    text="Eight postings",
                    confidence="Low",
                    n_postings=8,
                    posting_ids=[f"p{i}" for i in range(8)],
                    dimension="demand",
                )
            ],
        }
    )
    with pytest.raises(ValueError):
        validate_draft(unreasoned_dg, known_ids={f"p{i}" for i in range(8)})


def test_zero_disclosed_comp_forced_low_grammar_and_broaden_notes() -> None:
    """Zero pay disclosure forces Low comp confidence; singular grammar, role filtering, broaden_attempts work."""
    from talent_scout.nodes.brief import render_markdown, split_skill_insights

    pids = [f"e-{i}" for i in range(16)]
    merged = MergedAnalysis(
        total_postings=16,
        posting_ids=pids,
        demand=DemandStats(
            n_relevant=16,
            n_recent_7d=9,
            recent_posting_ids=pids[:9],
            relevant_posting_ids=pids,
        ),
        compensation=CompensationStats(
            n_disclosed=0,
            n_missing=16,
            currency="INR",
        ),
        skills=[
            SkillCount(canonical="Embedded Systems", n_postings=11, posting_ids=pids[:11]),
            SkillCount(canonical="software engineer", n_postings=2, posting_ids=pids[11:13]),
            SkillCount(canonical="Rust", n_postings=1, posting_ids=[pids[15]]),
        ],
    )
    draft = BriefDraft(
        summary="Demand shows 16 Embedded Rust roles in Chennai. Zero pay was disclosed.",
        insights=[
            Insight(
                text="16 active postings observed in Chennai.",
                confidence="Medium",
                n_postings=16,
                posting_ids=pids,
                dimension="demand",
            ),
            Insight(
                text="Disclosed: 0 of 16 (0.0%); pay metrics unavailable.",
                confidence="Medium",
                n_postings=16,
                posting_ids=pids,
                dimension="compensation",
            ),
            Insight(
                text="Embedded Systems and Rust requested.",
                confidence="Medium",
                n_postings=11,
                posting_ids=pids[:11],
                dimension="skills",
            ),
        ],
        recommendations=Recommendations(
            title="Embedded Rust Developer",
            salary_band=SalaryBand(currency="INR"),
            lead_skills=["embedded software", "software engineer", "sap", "Rust"],
        ),
        outlook="Hard to fill",
        outlook_reason="Niche embedded Rust supply with zero disclosed salaries.",
    )
    cfg = new_thread_config("p8-zero-comp-low")
    cfg["configurable"]["llm"] = _FakeSynthLLM([draft])
    out = synthesize_brief(
        {
            "run_id": "r-rust",
            "request": HiringRequest(
                role="Embedded Rust Developer", location="Chennai", country="in"
            ),
            "merged_analysis": merged,
            "fetch_attempt": 1,
            "fetch_retries": 0,
        },
        cfg,  # type: ignore[arg-type]
    )
    brief: MarketBrief = out["brief"]
    comp_ins = next(ins for ins in brief.insights if ins.dimension == "compensation")
    assert comp_ins.confidence == "Low"
    assert "zero" in (comp_ins.confidence_reason or "").lower()
    assert brief.recommendations.lead_skills == ["Embedded Systems", "SAP", "Rust"]
    assert brief.run_notes.broaden_attempts == 1
    rust_ins = next(ins for ins in brief.insights if "Rust" in ins.text)
    assert "1 posting." in rust_ins.text
    assert "1 postings" not in rust_ins.text
    md = render_markdown(brief)
    assert "- **Broaden Attempts:** 1" in md

    single = split_skill_insights(
        [
            Insight(
                text="Cloud and AI lead.",
                confidence="Low",
                n_postings=2,
                posting_ids=["a", "b"],
                dimension="skills",
            )
        ],
        skill_ids={"Cloud": ["a"], "AI": ["b"]},
    )
    assert all("1 posting." in i.text for i in single)


def test_brief_no_duplicate_decimal_comp_sentence_no_misattribution_and_skill_casing() -> None:
    """Decimal p25 must not duplicate comp prose, unmatched skills never inherit lead IDs, and skill casing stays Title Case."""
    from talent_scout.nodes.brief import _finalize_grounded_draft, _num_present

    assert _num_present("Middle 50% is 127,587.5 to 176,250 USD.", 127587.5) is True
    assert _num_present("Middle 50% is 127,588 to 176,250 USD.", 127587.5) is True

    pids = [f"p-{i}" for i in range(10)]
    merged = MergedAnalysis(
        total_postings=10,
        posting_ids=pids,
        demand=DemandStats(n_relevant=10, n_recent_7d=4, relevant_posting_ids=pids),
        compensation=CompensationStats(
            annual_min=100000.0,
            annual_p25=127587.5,
            annual_median=165180.0,
            annual_p75=176250.0,
            annual_max=210000.0,
            n_disclosed=4,
            n_missing=6,
            currency="USD",
            disclosed_values=[127587.5, 150000.0, 180360.0, 190000.0],
            disclosed_posting_ids=pids[:4],
        ),
        skills=[
            SkillCount(canonical="Python", n_postings=6, posting_ids=pids[:6]),
            SkillCount(canonical="engineering", n_postings=2, posting_ids=pids[6:8]),
        ],
    )
    draft = BriefDraft(
        summary="Hiring sees 10 roles. Disclosed pay is healthy with Python leading.",
        insights=[
            Insight(
                text="10 active postings in the market.",
                confidence="Medium",
                n_postings=10,
                posting_ids=pids,
                dimension="demand",
            ),
            Insight(
                text=(
                    "Compensation data reflects a median annual salary of 165,180 USD with a middle "
                    "50% range of 127,587.5 to 176,250 USD and a 40.0% (4/10) disclosure share."
                ),
                confidence="Low",
                confidence_reason="Only 4 disclosed postings.",
                n_postings=4,
                posting_ids=pids[:4],
                dimension="compensation",
            ),
            Insight(
                text="Figma appears in 3 postings.",
                confidence="Low",
                n_postings=0,
                posting_ids=[],
                dimension="skills",
            ),
            Insight(
                text="engineering appears in 2 postings.",
                confidence="Low",
                n_postings=2,
                posting_ids=pids[6:8],
                dimension="skills",
            ),
        ],
        recommendations=Recommendations(
            title="Software Engineer",
            salary_band=SalaryBand(min=127587.5, max=176250.0, currency="USD"),
            lead_skills=["Python", "engineering"],
        ),
        outlook="Competitive",
        outlook_reason="Healthy demand.",
    )
    grounded = _finalize_grounded_draft(
        draft,
        HiringRequest(role="Software Engineer", location="Austin, Texas", country="us"),
        merged,
        is_fallback=False,
    )
    comp_ins = next(i for i in grounded.insights if i.dimension == "compensation")
    assert comp_ins.text.count("165,180") == 1
    assert "Disclosed: 4 of 10" not in comp_ins.text
    assert all("Figma" not in i.text for i in grounded.insights)
    sk_ins = next(i for i in grounded.insights if i.dimension == "skills")
    assert sk_ins.text.startswith("Engineering ")
    assert sk_ins.posting_ids == pids[6:8]
