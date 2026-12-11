"""Typed LangGraph state definition and commutative reducers."""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict, get_type_hints
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from pydantic import TypeAdapter

from talent_scout.config import MAX_POSTINGS, MAX_RUN_NOTES, RECURSION_LIMIT
from talent_scout.schemas import (
    QA,
    BatchSummary,
    ClarityVerdict,
    DroppedPosting,
    HiringRequest,
    MarketBrief,
    MergedAnalysis,
    NormalizedPosting,
    RawPosting,
    SearchPlan,
    SufficiencyVerdict,
)


def _prefer_candidate(candidate: NormalizedPosting, existing: NormalizedPosting) -> bool:
    """Return True when candidate deterministically outranks existing."""
    cand_rank = (
        1 if candidate.salary.is_disclosed else 0,
        candidate.created_at.timestamp() if candidate.created_at else 0.0,
    )
    curr_rank = (
        1 if existing.salary.is_disclosed else 0,
        existing.created_at.timestamp() if existing.created_at else 0.0,
    )
    return cand_rank > curr_rank or (cand_rank == curr_rank and candidate.id < existing.id)


def merge_by_fingerprint(
    left: list[NormalizedPosting],
    right: list[NormalizedPosting],
) -> list[NormalizedPosting]:
    """Merge postings deterministically, deduping by fingerprint and sorting newest-first."""
    by_fp: dict[str, NormalizedPosting] = {}
    for item in [*left, *right]:
        posting = (
            item if isinstance(item, NormalizedPosting) else NormalizedPosting.model_validate(item)
        )
        existing = by_fp.get(posting.fingerprint)
        if existing is None or _prefer_candidate(posting, existing):
            by_fp[posting.fingerprint] = posting

    ordered = sorted(
        by_fp.values(),
        key=lambda p: (-(p.created_at.timestamp() if p.created_at else 0.0), p.fingerprint),
    )
    return ordered[:MAX_POSTINGS]


def set_union(left: set[str], right: set[str]) -> set[str]:
    """Return commutative, idempotent union of string sets."""
    result: set[str] = set()
    for val in (*left, *right):
        if not isinstance(val, str):
            raise TypeError(f"Expected str in fingerprint set, got {type(val).__name__}")
        result.add(val)
    return result


def merge_batch_summaries(
    left: list[BatchSummary],
    right: list[BatchSummary],
) -> list[BatchSummary]:
    """Merge batch summaries deterministically by batch_index and posting_ids."""
    combined = [
        item if isinstance(item, BatchSummary) else BatchSummary.model_validate(item)
        for item in (*left, *right)
    ]
    return sorted(combined, key=lambda b: (b.batch_index, tuple(b.posting_ids)))


def merge_dropped_records(
    left: list[DroppedPosting],
    right: list[DroppedPosting],
) -> list[DroppedPosting]:
    """Merge dropped posting records commutatively and without duplicates."""
    by_key: dict[tuple[str, str], DroppedPosting] = {}
    for item in (*left, *right):
        rec = item if isinstance(item, DroppedPosting) else DroppedPosting.model_validate(item)
        by_key[(rec.fingerprint, rec.reason)] = rec
    return [by_key[k] for k in sorted(by_key)]


def merge_unique_strings(left: list[str], right: list[str]) -> list[str]:
    """Merge unique assumption strings commutatively."""
    unique: set[str] = set()
    for item in (*left, *right):
        if not isinstance(item, str):
            raise TypeError(f"Expected str, got {type(item).__name__}")
        unique.add(item)
    return sorted(unique)


def append_run_notes(left: list[str], right: list[str]) -> list[str]:
    """Append run notes and cap to MAX_RUN_NOTES most recent entries."""
    combined: list[str] = []
    for item in (*left, *right):
        if not isinstance(item, str):
            raise TypeError(f"Expected str in run_notes, got {type(item).__name__}")
        combined.append(item)
    return combined[-MAX_RUN_NOTES:]


class ScoutState(TypedDict, total=False):
    """Complete typed state for Talent Market Scout graph."""

    run_id: str
    raw_input: dict[str, Any]
    request: HiringRequest
    clarifications: Annotated[list[QA], operator.add]
    clarity: ClarityVerdict
    clarify_attempts: int
    recorded_effects: Annotated[set[str], set_union]
    plan: SearchPlan
    plan_approved: bool
    raw_postings: list[RawPosting]
    postings: Annotated[list[NormalizedPosting], merge_by_fingerprint]
    seen_fingerprints: Annotated[set[str], set_union]
    fetch_attempt: int
    fetch_retries: Annotated[int, operator.add]
    api_exhausted: bool
    dropped_records: Annotated[list[DroppedPosting], merge_dropped_records]
    sufficiency: SufficiencyVerdict
    batch_summaries: Annotated[list[BatchSummary], merge_batch_summaries]
    merged_analysis: MergedAnalysis
    brief: MarketBrief
    output_paths: dict[str, str]
    assumptions: Annotated[list[str], merge_unique_strings]
    run_notes: Annotated[list[str], append_run_notes]


_STATE_ADAPTERS: dict[str, TypeAdapter[Any]] = {
    field_name: TypeAdapter(field_type)
    for field_name, field_type in get_type_hints(ScoutState, include_extras=True).items()
}


def validate_state_update(update: dict[str, Any]) -> dict[str, Any]:
    """Validate a partial state dict returned by a node."""
    validated: dict[str, Any] = {}
    for key, value in update.items():
        adapter = _STATE_ADAPTERS.get(key)
        if adapter is None:
            raise TypeError(f"Unknown ScoutState field: '{key}'")
        validated[key] = adapter.validate_python(value)
    return validated


def new_thread_config(
    thread_id: str | None = None,
    *,
    recursion_limit: int = RECURSION_LIMIT,
) -> RunnableConfig:
    """Build a LangGraph runnable config with a stable thread_id and recursion_limit."""
    tid = thread_id or str(uuid4())
    return {"configurable": {"thread_id": tid}, "recursion_limit": recursion_limit}
