"""Graph wiring for Talent Market Scout Agent."""

from __future__ import annotations

from typing import Any, Literal

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from talent_scout.nodes.clarify import assess_clarity, clarify
from talent_scout.nodes.intake import intake
from talent_scout.nodes.plan import plan_search
from talent_scout.state import ScoutState


def route_clarity(state: ScoutState) -> Literal["clarify", "plan_search"]:
    """Route to clarify pause unless clarity is explicitly clear."""
    clarity = state.get("clarity")
    if clarity is not None and clarity.is_clear:
        return "plan_search"
    return "clarify"


def build_graph(
    checkpointer: Any = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Build and compile the Talent Market Scout StateGraph."""
    saver = checkpointer if checkpointer is not None else MemorySaver()
    builder: StateGraph[ScoutState] = StateGraph(ScoutState)

    builder.add_node("intake", intake)
    builder.add_node("assess_clarity", assess_clarity)
    builder.add_node("clarify", clarify)
    builder.add_node("plan_search", plan_search)

    builder.add_edge(START, "intake")
    builder.add_edge("intake", "assess_clarity")
    builder.add_conditional_edges(
        "assess_clarity",
        route_clarity,
        {"clarify": "clarify", "plan_search": "plan_search"},
    )
    builder.add_edge("clarify", "plan_search")
    builder.add_edge("plan_search", END)

    return builder.compile(checkpointer=saver)
