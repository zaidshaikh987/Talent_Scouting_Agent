"""Batch analysis nodes: dispatch_batches, analyze_batch, and merge_analysis."""

from __future__ import annotations

from typing import Any

from talent_scout.state import ScoutState


def dispatch_batches(state: ScoutState) -> dict[str, Any]:
    """Prepare bounded postings slice before Send fan-out (expanded in P6)."""
    del state
    return {}
