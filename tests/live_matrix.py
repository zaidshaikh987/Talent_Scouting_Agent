"""Gate J live adversarial/sparse matrix against real Adzuna and LLM endpoints."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from langgraph.types import Command

import talent_scout.config as cfg_mod
import talent_scout.nodes.analyze as analyze_mod
import talent_scout.nodes.gather as gather_mod
import talent_scout.state as state_mod
from talent_scout.config import get_settings
from talent_scout.graph import build_graph, new_checkpointer
from talent_scout.schemas import MarketBrief
from talent_scout.state import new_thread_config

_LIVE_CASES: list[tuple[str, str, list[str], bool]] = [
    ("Marine Biologist", "Kochi", ["Marine Ecology", "Kochi, India", "Mid-level"], False),
    ("Enginer", "Pune", ["Software Engineer", "Pune, India", "Mid-level"], True),
    ("Developer", "remote", ["Backend Python Developer", "Austin, Texas", "Mid-level"], True),
]


@pytest.mark.live
async def test_gate_j_live_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run hostile/sparse live pairs end-to-end under 120s each with MAX_POSTINGS=60."""
    settings = get_settings()
    if (
        not settings.resolve_llm_api_key()
        or not settings.adzuna_app_id.strip()
        or not settings.adzuna_app_key.strip()
    ):
        pytest.skip("Live LLM/Adzuna credentials required for Gate J live matrix")

    monkeypatch.setattr(cfg_mod, "MAX_POSTINGS", 60)
    monkeypatch.setattr(state_mod, "MAX_POSTINGS", 60)
    monkeypatch.setattr(gather_mod, "MAX_POSTINGS", 60)
    monkeypatch.setattr(analyze_mod, "MAX_POSTINGS", 60)

    graph = build_graph(checkpointer=new_checkpointer())

    for idx, (role, location, canned_answers, must_pause_clarify) in enumerate(_LIVE_CASES):
        if idx > 0:
            await asyncio.sleep(3.0)
        cfg = new_thread_config(f"gate-j-{idx}")
        cfg["configurable"]["output_dir"] = str(tmp_path / f"case_{idx}")
        clarify_paused = False
        started = time.monotonic()

        state: dict[str, Any] = await graph.ainvoke(
            {"run_id": f"gate-j-run-{idx}", "raw_input": {"role": role, "location": location}},
            config=cfg,  # type: ignore[arg-type]
        )
        while "__interrupt__" in state:
            intr = dict(state["__interrupt__"][0].value)
            if intr.get("pause_type") == "clarify":
                clarify_paused = True
                n_q = max(1, len(intr.get("questions", [])))
                payload: dict[str, Any] = {"answers": canned_answers[:n_q]}
            else:
                payload = {"approved": True}
            state = await graph.ainvoke(Command(resume=payload), config=cfg)  # type: ignore[arg-type]

        elapsed = time.monotonic() - started
        brief = MarketBrief.model_validate(state["brief"].model_dump())
        assert elapsed < 120.0, f"{role}, {location} exceeded 120s ({elapsed:.2f}s)"
        if must_pause_clarify:
            assert clarify_paused is True, f"Expected clarify pause for '{role}, {location}'"
        print(
            f"GATE_J | pair={role}, {location} | elapsed={elapsed:.2f}s | "
            f"paused={clarify_paused} | analysed={brief.run_notes.postings_analysed} | "
            f"outlook={brief.outlook} | band=({brief.recommendations.salary_band.min}, "
            f"{brief.recommendations.salary_band.max}) | assumptions={len(brief.run_notes.assumptions)}"
        )
