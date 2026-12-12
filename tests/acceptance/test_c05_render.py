"""C05: the rendered brief must contain p25, disclosure share, legend."""

from talent_scout.nodes.brief import render_markdown

from .test_c03_evidence import _brief
from talent_scout.schemas import Insight


def _comp_insight():
    return Insight(text="median 1250000 INR", confidence="Medium", n_postings=32,
                   posting_ids=[str(i) for i in range(32)],
                   dimension="compensation")


def test_c05_p25_rendered():
    assert "25th percentile" in render_markdown(_brief([_comp_insight()]))


def test_c05_disclosure_pct_rendered():
    md = render_markdown(_brief([_comp_insight()]))
    assert "Disclosed:" in md and "%" in md


def test_c05_legend_present():
    md = render_markdown(_brief([_comp_insight()]))
    for line in ("safe to share", "share with a caveat", "directional only"):
        assert line in md.lower()


def test_c05_legend_before_first_insight():
    md = render_markdown(_brief([_comp_insight()]))
    assert md.lower().index("directional only") < md.index("25th percentile")


def test_c05_no_float_decimal_in_percentiles():
    md = render_markdown(_brief([_comp_insight()]))
    assert "1,250,000.0" not in md
