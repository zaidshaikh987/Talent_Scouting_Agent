"""C04: a combined multi-skill insight must split one-per-skill."""

from talent_scout.nodes.brief import split_skill_insights
from talent_scout.schemas import Insight


def _combined():
    return Insight(
        text="Cloud in 18 postings, AI in 17, Data Engineering in 16.",
        confidence="Medium", n_postings=18,
        posting_ids=[str(i) for i in range(48)],
        dimension="skills",
    )


def test_c04_splits_into_three():
    """Three skills -> three insights."""
    out = split_skill_insights(
        [_combined()],
        skill_ids={"Cloud": [str(i) for i in range(18)],
                   "AI": [str(i) for i in range(18, 35)],
                   "Data Engineering": [str(i) for i in range(35, 51)]},
    )
    assert len(out) == 3


def test_c04_each_len_matches_n():
    """Every split insight satisfies len(ids) == n."""
    out = split_skill_insights(
        [_combined()],
        skill_ids={"Cloud": [str(i) for i in range(18)],
                   "AI": [str(i) for i in range(18, 35)],
                   "Data Engineering": [str(i) for i in range(35, 51)]},
    )
    for ins in out:
        assert len(ins.posting_ids) == ins.n_postings


def test_c04_disjoint_ids():
    """Split insights must not share ids."""
    out = split_skill_insights(
        [_combined()],
        skill_ids={"Cloud": [str(i) for i in range(18)],
                   "AI": [str(i) for i in range(18, 35)],
                   "Data Engineering": [str(i) for i in range(35, 51)]},
    )
    a, b, c = (set(i.posting_ids) for i in out)
    assert not (a & b) and not (b & c) and not (a & c)
