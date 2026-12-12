"""C06: batch boilerplate suppressed, real assumptions kept."""

from talent_scout.nodes.brief import collect_assumptions


def test_c06_boilerplate_dropped():
    raw = [
        "All 40 postings represent legitimate, verifiable professional hiring opportunities.",
        "Assumed all postings in this batch are legitimate job offerings.",
        "Converted USD to INR using static FX rates.",
    ]
    out = collect_assumptions(raw)
    assert not any("legitimate" in a.lower() for a in out)


def test_c06_real_kept():
    raw = ["Converted USD to INR using static FX rates."]
    assert len(collect_assumptions(raw)) == 1


def test_c06_deduplicated():
    raw = ["Assumed monthly pay for 3 INR postings.",
           "Assumed monthly pay for 3 INR postings."]
    assert len(collect_assumptions(raw)) == 1
