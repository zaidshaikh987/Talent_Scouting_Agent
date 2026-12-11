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
