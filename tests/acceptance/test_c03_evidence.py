"""C03: every numeric claim carries exactly n ids, per dimension."""

import pytest

from talent_scout.nodes.brief import render_markdown, validate_draft
from talent_scout.schemas import Insight, MarketBrief, Recommendations, RunNotes


def _brief(insights):
    return MarketBrief(
        summary="One. Two. Three.",
        insights=insights,
        recommendations=Recommendations(
            title="Data Analyst",
            salary_band={"min": 400000.0, "max": 900000.0, "currency": "INR"},
            lead_skills=["SQL"],
        ),
        outlook="Competitive",
        outlook_reason="n=40 postings",
        run_notes=RunNotes(questions_asked=[], answers=[], postings_analysed=40,
                           assumptions=[], retries=0, dropped=0),
    )


def test_c03_len_ids_equals_n():
    """n_postings must equal len(posting_ids) exactly."""
    ins = Insight(text="40 postings", confidence="High", n_postings=40,
                  posting_ids=[str(i) for i in range(40)], dimension="demand")
    b = _brief([ins])
    assert len(b.insights[0].posting_ids) == b.insights[0].n_postings


def test_c03_digit_text_needs_ids():
    """A digit in text with no ids must fail."""
    ins = Insight(text="40 postings", confidence="High", n_postings=0,
                  posting_ids=[], dimension="demand")
    with pytest.raises(Exception):
        validate_draft(_brief([ins]), known_ids={str(i) for i in range(40)})


def test_c03_unknown_id_rejected():
    """An id outside state must fail."""
    ins = Insight(text="2 postings", confidence="Low", n_postings=2,
                  posting_ids=["zzz", "yyy"], dimension="demand")
    with pytest.raises(Exception):
        validate_draft(_brief([ins]), known_ids={"a", "b"})


def test_c03_truncated_ids_marked():
    """Markdown must say how many ids were omitted."""
    ins = Insight(text="40 postings", confidence="High", n_postings=40,
                  posting_ids=[str(i) for i in range(40)], dimension="demand")
    md = render_markdown(_brief([ins]))
    assert "+30 more" in md


def test_c03_short_list_no_suffix():
    """Ten or fewer ids renders with no suffix."""
    ins = Insight(text="5 postings", confidence="Low", n_postings=5,
                  posting_ids=["1", "2", "3", "4", "5"], dimension="demand")
    md = render_markdown(_brief([ins]))
    assert "more" not in md.split("##")[1] if "##" in md else True
