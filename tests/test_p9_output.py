"""Phase P9 tests (T-P9.1..T-P9.4): deterministic JSON & Markdown output rendering."""

from __future__ import annotations

import json
from pathlib import Path

from talent_scout.nodes.brief import (
    finalize,
    render_json,
    render_markdown,
    render_outputs,
    write_brief_outputs,
)
from talent_scout.schemas import (
    Insight,
    MarketBrief,
    Recommendations,
    RunNotes,
    SalaryBand,
)
from talent_scout.state import new_thread_config


def _sample_brief() -> MarketBrief:
    return MarketBrief(
        summary=(
            "Demand for Data Analysts in Bangalore is active across 28 openings. "
            "Median annual pay is 1500000 INR with SQL and Python leading skill requirements."
        ),
        insights=[
            Insight(
                text="28 relevant roles found with 14 posted in the last 7 days.",
                confidence="High",
                n_postings=28,
                posting_ids=["id-1", "id-2"],
                dimension="demand",
            ),
            Insight(
                text="Median disclosed compensation is 1500000 INR across 20 postings.",
                confidence="Medium",
                n_postings=20,
                posting_ids=["id-1", "id-2"],
                dimension="compensation",
            ),
        ],
        recommendations=Recommendations(
            title="Senior Data Analyst",
            salary_band=SalaryBand(min=1200000.0, max=1800000.0, currency="INR"),
            lead_skills=["SQL", "Python", "PostgreSQL"],
        ),
        outlook="Competitive",
        outlook_reason="Multiple product firms are hiring for the same analytical skill stack.",
        run_notes=RunNotes(
            questions_asked=["Which engineering or analytics specialty?"],
            answers=["Data Analyst"],
            postings_analysed=28,
            assumptions=["Static FX rates applied."],
            retries=1,
            dropped=2,
        ),
    )


def test_tp9_1_json_and_markdown_agree_field_by_field() -> None:
    brief = _sample_brief()
    raw_json = render_json(brief)
    parsed = json.loads(raw_json)
    md = render_markdown(brief)

    assert parsed["summary"] == brief.summary
    assert parsed["summary"] in md
    assert parsed["outlook"] == brief.outlook
    assert parsed["outlook"] in md
    assert parsed["outlook_reason"] in md
    assert parsed["recommendations"]["title"] in md
    for skill in parsed["recommendations"]["lead_skills"]:
        assert skill in md
    for ins in parsed["insights"]:
        assert ins["text"] in md
        assert ins["confidence"] in md
        for pid in ins["posting_ids"]:
            assert pid in md
    assert str(parsed["run_notes"]["postings_analysed"]) in md
    assert parsed["run_notes"]["questions_asked"][0] in md
    assert parsed["run_notes"]["answers"][0] in md


def test_tp9_2_markdown_sections_in_spec_order() -> None:
    md = render_markdown(_sample_brief())
    headings = [
        "## Summary",
        "## Insights",
        "## Recommendations",
        "## Hiring Outlook",
        "## Run Notes",
    ]
    positions = [md.index(h) for h in headings]
    assert positions == sorted(positions)


def test_tp9_3_writing_to_samples_creates_only_both_files(tmp_path: Path) -> None:
    brief = _sample_brief()
    target_dir = tmp_path / "samples" / "run-abc"
    paths = write_brief_outputs(brief, target_dir)
    created = sorted(p.name for p in target_dir.iterdir())
    assert created == ["brief.json", "brief.md"]
    assert Path(paths["json"]).exists()
    assert Path(paths["markdown"]).exists()

    cfg = new_thread_config("p9-node")
    cfg["configurable"]["output_dir"] = str(tmp_path / "samples" / "run-node")
    node_out = render_outputs({"run_id": "run-node", "brief": brief}, cfg)  # type: ignore[arg-type]
    assert Path(node_out["output_paths"]["json"]).exists()
    assert Path(node_out["output_paths"]["markdown"]).exists()

    fin_out = finalize(
        {
            "run_id": "run-node",
            "brief": brief,
            "output_paths": node_out["output_paths"],
        }
    )
    assert any("finalize" in n.lower() for n in fin_out["run_notes"])


def test_tp9_4_rendering_twice_is_byte_identical() -> None:
    brief = _sample_brief()
    assert render_json(brief) == render_json(brief)
    assert render_markdown(brief) == render_markdown(brief)


def test_markdown_compensation_percentiles_disclosure_confidence_legend_and_id_truncation() -> None:
    """Verify Items 1, 3, and 4 rendering rules in render_markdown and render_json."""
    ids_15 = [f"id-{i}" for i in range(15)]
    ids_5 = [f"comp-{i}" for i in range(5)]
    brief = MarketBrief(
        summary=(
            "Healthy demand with 15 openings observed. "
            "Five disclosed salaries establish median 1500000 INR."
        ),
        insights=[
            Insight(
                text="15 active postings observed.",
                confidence="Medium",
                n_postings=15,
                posting_ids=ids_15,
                dimension="demand",
            ),
            Insight(
                text="Disclosed: 5 of 15 (33.3%): 25th percentile 1,200,000 INR, Median 1,500,000 INR, 75th percentile 1,800,000 INR.",
                confidence="Low",
                n_postings=5,
                posting_ids=ids_5,
                dimension="compensation",
            ),
        ],
        recommendations=Recommendations(
            title="Data Analyst",
            salary_band=SalaryBand(min=1200000.0, max=1800000.0, currency="INR"),
            lead_skills=["SQL", "Python"],
        ),
        outlook="Competitive",
        outlook_reason="Active demand across multiple firms.",
        run_notes=RunNotes(postings_analysed=15),
    )

    md = render_markdown(brief)
    raw_json = render_json(brief)
    parsed = json.loads(raw_json)

    # Item 3: brief.json preserves all 15 IDs; brief.md truncates at 10 with "+5 more" (no suffix when <= 10).
    assert len(parsed["insights"][0]["posting_ids"]) == 15
    assert "id-9" in md
    assert "id-10" not in md
    assert "+5 more" in md
    assert "comp-4" in md
    assert "comp-4 +" not in md

    # Item 4: exact three legend lines under ## Insights before the first insight.
    legend_high = "High \u2014 strong, consistent evidence across many postings; safe to share"
    legend_med = "Medium \u2014 partial or mixed evidence; share with a caveat"
    legend_low = "Low \u2014 thin evidence; directional only"
    assert (
        md.index("## Insights")
        < md.index(legend_high)
        < md.index(legend_med)
        < md.index(legend_low)
    )
    assert md.index(legend_low) < md.index("- **[DEMAND |")

    # Item 1: 25th percentile -> Median -> 75th percentile -> Disclosed line with one decimal place.
    rec_block = md[md.index("## Recommendations") :]
    idx_p25 = rec_block.index("25th percentile:")
    idx_med = rec_block.index("Median:")
    idx_p75 = rec_block.index("75th percentile:")
    idx_dis = rec_block.index("Disclosed: 5 of 15 (33.3%)")
    assert idx_p25 < idx_med < idx_p75 < idx_dis
    assert "1,200,000 INR" in rec_block
    assert "1,500,000 INR" in rec_block
    assert "1,800,000 INR" in rec_block

    # Item 1c: All-missing salary fixture renders 0.0% and unavailable, no raise.
    missing_brief = brief.model_copy(
        update={
            "recommendations": Recommendations(
                title="Data Analyst",
                salary_band=SalaryBand(min=None, max=None, currency="INR"),
                lead_skills=["SQL"],
            ),
            "insights": [
                Insight(
                    text="Disclosed: 0 of 15 (0.0%); salary metrics unavailable.",
                    confidence="Medium",
                    n_postings=15,
                    posting_ids=ids_15,
                    dimension="compensation",
                )
            ],
        }
    )
    missing_md = render_markdown(missing_brief)
    assert "Disclosed: 0 of 15 (0.0%)" in missing_md
    assert "25th percentile: unavailable" in missing_md
    assert "Median: unavailable" in missing_md
    assert "75th percentile: unavailable" in missing_md
