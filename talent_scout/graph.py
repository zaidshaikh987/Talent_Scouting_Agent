"""Graph wiring for Talent Market Scout Agent."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from talent_scout.state import ScoutState


def _noop(state: ScoutState) -> dict[str, Any]:
    """P0 identity node so the empty scaffold graph compiles."""
    return {"run_id": state.get("run_id", "")}


def build_graph(
    checkpointer: Any = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Build and compile the Talent Market Scout StateGraph."""
    saver = checkpointer if checkpointer is not None else MemorySaver()
    builder: StateGraph[ScoutState] = StateGraph(ScoutState)
    builder.add_node("noop", _noop)
    builder.add_edge(START, "noop")
    builder.add_edge("noop", END)
    return builder.compile(checkpointer=saver)
