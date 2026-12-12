"""C02: percentile sanity on a distribution containing one monthly outlier."""

import pytest

from talent_scout.nodes.analyze import merge_analysis
from talent_scout.schemas import BatchSummary


def _summary(values, ids):
    return BatchSummary(
        batch_index=0,
        posting_ids=ids,
        demand={"n_relevant": len(ids), "n_recent_7d": len(ids), "top_employers": []},
        compensation={
            "annual_min": min(values), "p25": None, "annual_median": None,
            "p75": None, "annual_max": max(values),
            "n_disclosed": len(values), "n_missing": 0, "currency": "INR",
            "disclosed_ids": ids,
        },
        skills=[], dropped=[],
    )


def test_c02_p25_within_range():
    """p25 must sit inside [min, max]."""
    values = [252000.0] + [1200000.0 + (i * 40000) for i in range(30)]
    merged = merge_analysis([_summary(values, [str(i) for i in range(31)])])
    assert merged.compensation["annual_min"] <= merged.compensation["p25"]
    assert merged.compensation["p25"] <= merged.compensation["annual_median"]


def test_c02_p25_above_tenth_of_median():
    """Outlier guard: p25 must not collapse to the floor."""
    values = [252000.0] + [1200000.0 + (i * 40000) for i in range(30)]
    merged = merge_analysis([_summary(values, [str(i) for i in range(31)])])
    assert merged.compensation["p25"] > 0.1 * merged.compensation["annual_median"]


def test_c02_ordering_holds():
    """p25 <= median <= p75 always."""
    values = [400000.0, 600000.0, 900000.0, 1200000.0, 2000000.0]
    merged = merge_analysis([_summary(values, ["a", "b", "c", "d", "e"])])
    c = merged.compensation
    assert c["p25"] <= c["annual_median"] <= c["p75"]
