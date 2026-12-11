"""Search planning and broadening nodes (placeholder plan_search for P2)."""

from __future__ import annotations

from typing import Any

from talent_scout.schemas import SearchPlan
from talent_scout.state import ScoutState


def plan_search(state: ScoutState) -> dict[str, Any]:
    """Draft a minimal SearchPlan (expanded with LLM tool planning in P4)."""
    req = state["request"]
    return {
        "plan": SearchPlan(
            title_variants=[req.role],
            location=req.location or "India",
            country=req.country or "in",
            target_currency=req.currency or "INR",
        ),
        "run_notes": ["plan_search: created baseline plan"],
    }
