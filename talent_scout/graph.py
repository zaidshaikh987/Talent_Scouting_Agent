"""Graph wiring for Talent Market Scout Agent."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import RetryPolicy, Send

from talent_scout import schemas
from talent_scout.config import BATCH_SIZE, MAX_BROADEN, MAX_POSTINGS
from talent_scout.nodes.analyze import analyze_batch, dispatch_batches, merge_analysis
from talent_scout.nodes.brief import synthesize_brief
from talent_scout.nodes.clarify import approve_plan, assess_clarity, clarify
from talent_scout.nodes.gather import assess_sufficiency, dedupe_normalize, fetch_postings
from talent_scout.nodes.intake import intake
from talent_scout.nodes.plan import broaden, plan_search
from talent_scout.nodes.render import finalize, render_outputs
from talent_scout.state import ScoutState

_ALLOWED_MSGPACK_MODULES = [("talent_scout.schemas", name) for name in dir(schemas)]


def new_checkpointer() -> MemorySaver:
    """Create a MemorySaver checkpointer allowing talent_scout.schemas models."""
    return MemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=_ALLOWED_MSGPACK_MODULES))


def is_transient_error(exc: Exception) -> bool:
    """Retry on network transport, timeout, 429, and 5xx errors only."""
    if isinstance(
        exc, (httpx.TimeoutException, httpx.TransportError, TimeoutError, ConnectionError)
    ):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code == 429 or code >= 500
    return False


def route_clarity(state: ScoutState) -> Literal["clarify", "plan_search"]:
    """Route to clarify pause unless clarity is explicitly clear."""
    clarity = state.get("clarity")
    if clarity is not None and clarity.is_clear:
        return "plan_search"
    return "clarify"


def route_plan(state: ScoutState) -> Literal["fetch_postings", "plan_search"]:
    """Route to fetch_postings when plan is approved, else re-enter plan_search."""
    if state.get("plan_approved"):
        return "fetch_postings"
    return "plan_search"


def route_sufficiency(state: ScoutState) -> Literal["broaden", "dispatch_batches"]:
    """Route to broaden only when insufficient AND fetch_attempt < MAX_BROADEN."""
    verdict = state.get("sufficiency")
    attempt = state.get("fetch_attempt", 0)
    if verdict is not None and not verdict.is_sufficient and attempt < MAX_BROADEN:
        return "broaden"
    return "dispatch_batches"


def fan_out_batches(state: ScoutState) -> list[Send]:
    """Emit minimal Send payloads, one per batch of BATCH_SIZE."""
    postings = list(state.get("postings", []))[:MAX_POSTINGS]
    plan = state.get("plan")
    currency = plan.target_currency if plan is not None else "INR"
    run_id = state.get("run_id", "-")
    ref_now_iso = datetime.now(UTC).isoformat()

    if not postings:
        return [
            Send(
                "analyze_batch",
                {
                    "run_id": run_id,
                    "batch_index": 0,
                    "batch_postings": [],
                    "target_currency": currency,
                    "reference_now_iso": ref_now_iso,
                },
            )
        ]

    sends: list[Send] = []
    for idx, start in enumerate(range(0, len(postings), BATCH_SIZE)):
        sends.append(
            Send(
                "analyze_batch",
                {
                    "run_id": run_id,
                    "batch_index": idx,
                    "batch_postings": postings[start : start + BATCH_SIZE],
                    "target_currency": currency,
                    "reference_now_iso": ref_now_iso,
                },
            )
        )
    return sends


def build_graph(
    checkpointer: Any = None,
    store: BaseStore | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Build and compile the Talent Market Scout StateGraph."""
    saver = checkpointer if checkpointer is not None else new_checkpointer()
    transient_retry = RetryPolicy(max_attempts=3, retry_on=is_transient_error)
    builder: StateGraph[ScoutState] = StateGraph(ScoutState)

    builder.add_node("intake", intake)
    builder.add_node("assess_clarity", assess_clarity)
    builder.add_node("clarify", clarify)
    builder.add_node("plan_search", plan_search)
    builder.add_node("approve_plan", approve_plan)
    builder.add_node("fetch_postings", fetch_postings, retry_policy=transient_retry)
    builder.add_node("dedupe_normalize", dedupe_normalize)
    builder.add_node("assess_sufficiency", assess_sufficiency)
    builder.add_node("broaden", broaden)
    builder.add_node("dispatch_batches", dispatch_batches)
    builder.add_node("analyze_batch", analyze_batch, retry_policy=transient_retry)
    builder.add_node("merge_analysis", merge_analysis)
    builder.add_node("synthesize_brief", synthesize_brief, retry_policy=transient_retry)
    builder.add_node("render_outputs", render_outputs)
    builder.add_node("finalize", finalize)

    builder.add_edge(START, "intake")
    builder.add_edge("intake", "assess_clarity")
    builder.add_conditional_edges(
        "assess_clarity",
        route_clarity,
        {"clarify": "clarify", "plan_search": "plan_search"},
    )
    builder.add_edge("clarify", "plan_search")
    builder.add_edge("plan_search", "approve_plan")
    builder.add_conditional_edges(
        "approve_plan",
        route_plan,
        {"fetch_postings": "fetch_postings", "plan_search": "plan_search"},
    )
    builder.add_edge("fetch_postings", "dedupe_normalize")
    builder.add_edge("dedupe_normalize", "assess_sufficiency")
    builder.add_conditional_edges(
        "assess_sufficiency",
        route_sufficiency,
        {"broaden": "broaden", "dispatch_batches": "dispatch_batches"},
    )
    builder.add_edge("broaden", "fetch_postings")
    builder.add_conditional_edges("dispatch_batches", fan_out_batches, ["analyze_batch"])
    builder.add_edge("analyze_batch", "merge_analysis")
    builder.add_edge("merge_analysis", "synthesize_brief")
    builder.add_edge("synthesize_brief", "render_outputs")
    builder.add_edge("render_outputs", "finalize")
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=saver, store=store)
