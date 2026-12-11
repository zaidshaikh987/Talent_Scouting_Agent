"""Minimal P0 state scaffold for compiling the empty graph."""

from __future__ import annotations

from typing import TypedDict
from uuid import uuid4


class ScoutState(TypedDict, total=False):
    """Typed graph state (expanded with full fields and reducers in P1)."""

    run_id: str


def new_thread_config(
    thread_id: str | None = None,
    *,
    recursion_limit: int = 50,
) -> dict[str, object]:
    """Build a LangGraph runnable config with a stable thread_id and recursion_limit."""
    tid = thread_id or str(uuid4())
    return {"configurable": {"thread_id": tid}, "recursion_limit": recursion_limit}
