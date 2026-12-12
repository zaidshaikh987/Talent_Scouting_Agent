"""C07: committed samples must satisfy the invariants. Skips if stale."""

import json
from pathlib import Path

import pytest

from talent_scout.schemas import MarketBrief

SAMPLES = Path("samples")


@pytest.mark.parametrize("name", ["clear", "ambiguous"])
def test_c07_files_present(name):
    for f in ("brief.json", "brief.md", "questions.md"):
        assert (SAMPLES / name / f).exists()


@pytest.mark.parametrize("name", ["clear", "ambiguous"])
def test_c07_validates(name):
    data = json.loads((SAMPLES / name / "brief.json").read_text())
    MarketBrief.model_validate(data)


@pytest.mark.parametrize("name", ["clear", "ambiguous"])
def test_c07_len_ids_equals_n(name):
    data = json.loads((SAMPLES / name / "brief.json").read_text())
    for ins in data["insights"]:
        assert len(ins["posting_ids"]) == ins["n_postings"], ins["text"][:60]


@pytest.mark.parametrize("name", ["clear", "ambiguous"])
def test_c07_p25_plausible(name):
    data = json.loads((SAMPLES / name / "brief.json").read_text())
    band = data["recommendations"]["salary_band"]
    if band["min"]:
        assert band["min"] > 100000, f"band floor {band['min']} looks monthly"


@pytest.mark.parametrize("name", ["clear", "ambiguous"])
def test_c07_skill_sets_disjoint(name):
    data = json.loads((SAMPLES / name / "brief.json").read_text())
    skills = [i for i in data["insights"] if i["dimension"] == "skills"]
    sets = [set(i["posting_ids"]) for i in skills]
    for a in range(len(sets)):
        for b in range(a + 1, len(sets)):
            assert not (sets[a] & sets[b]), "skills insights share ids"
