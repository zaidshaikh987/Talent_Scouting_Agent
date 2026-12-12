"""Batch analysis nodes: dispatch_batches, analyze_batch, and merge_analysis."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

from talent_scout.config import BATCH_SIZE, MAX_POSTINGS
from talent_scout.llm import get_chat_model, invoke_structured, load_prompt
from talent_scout.logging import get_logger, set_log_context
from talent_scout.schemas import (
    BatchLLMOutput,
    BatchSummary,
    CompensationStats,
    DemandStats,
    DroppedPosting,
    EmployerCount,
    MergedAnalysis,
    NormalizedPosting,
    PostingSkills,
    SkillCount,
)
from talent_scout.state import ScoutState
from talent_scout.tools.skills import canonicalize, extract_skills

BATCH_ANALYSIS_PROMPT: str = load_prompt("batch_analysis.md")

_SPAM_PATTERN = re.compile(
    r"(make money fast|hiring rockstars|\$\$\$|apply now!!!|no experience required|click here)",
    flags=re.IGNORECASE,
)

SUPPRESSED_ASSUMPTION_SUBSTRINGS: tuple[str, ...] = (
    "represent legitimate",
    "are legitimate job",
    "represent legitimate, verifiable",
    "appear to be valid corporate",
    "legitimate job offerings",
)


def is_suppressed_assumption(text: str) -> bool:
    """Return True when an assumption string is per-batch LLM legitimacy boilerplate."""
    low = text.lower()
    return any(sub in low for sub in SUPPRESSED_ASSUMPTION_SUBSTRINGS)


def _percentile(sorted_vals: list[float], p: float) -> float:
    """Compute linear-interpolated percentile p in [0, 1] on a non-empty sorted list."""
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    pos = (len(sorted_vals) - 1) * p
    low = math.floor(pos)
    high = math.ceil(pos)
    if low == high:
        return round(sorted_vals[low], 2)
    frac = pos - low
    return round(sorted_vals[low] * (1.0 - frac) + sorted_vals[high] * frac, 2)


def _compute_comp_stats(
    disclosed_vals: list[float],
    n_missing: int,
    n_predicted_excluded: int,
    currency: str,
    disclosed_posting_ids: list[str] | None = None,
) -> CompensationStats:
    if not disclosed_vals:
        return CompensationStats(
            n_disclosed=0,
            n_missing=n_missing,
            n_predicted_excluded=n_predicted_excluded,
            currency=currency,
            disclosed_values=[],
            disclosed_posting_ids=[],
        )
    ordered = sorted(disclosed_vals)
    return CompensationStats(
        annual_min=round(ordered[0], 2),
        annual_p25=_percentile(ordered, 0.25),
        annual_median=round(float(median(ordered)), 2),
        annual_p75=_percentile(ordered, 0.75),
        annual_max=round(ordered[-1], 2),
        n_disclosed=len(ordered),
        n_missing=n_missing,
        n_predicted_excluded=n_predicted_excluded,
        currency=currency,
        disclosed_values=ordered,
        disclosed_posting_ids=list(disclosed_posting_ids or []),
    )


def _heuristic_batch_fallback(
    postings: list[NormalizedPosting],
    used_fallback: list[bool] | None = None,
) -> BatchLLMOutput:
    """Deterministic fallback spam & skill extraction when structured LLM output fails."""
    if used_fallback is not None:
        used_fallback[0] = True
    dropped: list[DroppedPosting] = []
    posting_skills: list[PostingSkills] = []
    for p in postings:
        blob = f"{p.title}\n{p.description}"
        if _SPAM_PATTERN.search(blob):
            dropped.append(DroppedPosting(fingerprint=p.fingerprint, reason="recruiter spam"))
            continue
        skills, _ = extract_skills(blob)
        posting_skills.append(PostingSkills(posting_id=p.id, skills=skills))
    return BatchLLMOutput(
        dropped=dropped,
        posting_skills=posting_skills,
        assumptions=["Used deterministic batch fallback extraction after model validation error."],
    )


def _summarize_batch(
    batch_index: int,
    postings: list[NormalizedPosting],
    llm_out: BatchLLMOutput,
    target_currency: str,
    ref_now: datetime,
    *,
    used_fallback: bool = False,
) -> BatchSummary:
    """Compute exact per-batch metrics and exact source posting_ids deterministically."""
    valid_fps = {p.fingerprint for p in postings}
    dropped = [d for d in llm_out.dropped if d.fingerprint in valid_fps]
    dropped_fps = {d.fingerprint for d in dropped}

    llm_skills_map: dict[str, list[str]] = {
        entry.posting_id: entry.skills for entry in llm_out.posting_skills
    }
    kept = [p for p in postings if p.fingerprint not in dropped_fps]

    recent_cutoff = ref_now - timedelta(days=7)
    recent_ids: list[str] = []
    employers: Counter[str] = Counter()
    employer_ids: dict[str, list[str]] = defaultdict(list)
    disclosed_vals: list[float] = []
    disclosed_ids: list[str] = []
    n_missing = 0
    n_predicted_excluded = 0
    skill_postings: Counter[str] = Counter()
    skill_variants: dict[str, set[str]] = defaultdict(set)
    skill_ids: dict[str, list[str]] = defaultdict(list)

    for p in kept:
        if p.created_at is not None:
            created = p.created_at if p.created_at.tzinfo else p.created_at.replace(tzinfo=UTC)
            if created >= recent_cutoff:
                recent_ids.append(p.id)
        employers[p.company] += 1
        employer_ids[p.company].append(p.id)

        if p.salary.is_predicted:
            n_predicted_excluded += 1
            n_missing += 1
        elif p.salary.is_disclosed and p.salary.annual_mid is not None:
            disclosed_vals.append(p.salary.annual_mid)
            disclosed_ids.append(p.id)
        else:
            n_missing += 1

        seen_canonical_for_posting: set[str] = set()
        raw_skill_tokens = [*p.skills, *llm_skills_map.get(p.id, [])]
        for raw_skill in raw_skill_tokens:
            canon = canonicalize(raw_skill)
            if not canon:
                continue
            skill_variants[canon].add(raw_skill.strip())
            if canon not in seen_canonical_for_posting:
                seen_canonical_for_posting.add(canon)
                skill_postings[canon] += 1
                skill_ids[canon].append(p.id)
        for canon_k, var_list in p.skill_variants.items():
            skill_variants[canon_k].update(var_list)

    top_employers = [
        EmployerCount(name=name, n=cnt, posting_ids=employer_ids[name])
        for name, cnt in sorted(employers.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    skills = [
        SkillCount(
            canonical=canon,
            n_postings=cnt,
            variants=sorted(skill_variants.get(canon, {canon})),
            posting_ids=skill_ids[canon],
        )
        for canon, cnt in sorted(skill_postings.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    comp = _compute_comp_stats(
        disclosed_vals, n_missing, n_predicted_excluded, target_currency, disclosed_ids
    )
    batch_assumptions = (
        ["Used deterministic batch fallback extraction after model validation error."]
        if used_fallback
        else []
    )
    relevant_ids = [p.id for p in kept]
    return BatchSummary(
        batch_index=batch_index,
        posting_ids=relevant_ids,
        demand=DemandStats(
            n_relevant=len(kept),
            n_recent_7d=len(recent_ids),
            top_employers=top_employers,
            recent_posting_ids=recent_ids,
            relevant_posting_ids=relevant_ids,
        ),
        compensation=comp,
        skills=skills,
        dropped=dropped,
        assumptions=batch_assumptions,
    )


def dispatch_batches(state: ScoutState) -> dict[str, Any]:
    """Prepare bounded postings slice count before Send fan-out."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="dispatch_batches")
    n_postings = min(len(state.get("postings", [])), MAX_POSTINGS)
    n_batches = max(1, math.ceil(n_postings / BATCH_SIZE)) if n_postings > 0 else 1
    return {
        "run_notes": [
            f"dispatch_batches: fanning out {n_postings} postings into {n_batches} batch(es)"
        ]
    }


def analyze_batch(state: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:
    """Analyze a single batch slice of postings into one BatchSummary."""
    run_id = str(state.get("run_id") or "-")
    batch_index = int(state.get("batch_index", 0))
    target_currency = str(state.get("target_currency") or "INR")
    set_log_context(run_id=run_id, node="analyze_batch")
    logger = get_logger("analyze_batch", run_id=run_id)

    raw_slice = state.get("batch_postings") or []
    postings = [
        p if isinstance(p, NormalizedPosting) else NormalizedPosting.model_validate(p)
        for p in raw_slice
    ]
    ref_iso = state.get("reference_now_iso")
    ref_now = datetime.fromisoformat(str(ref_iso)) if ref_iso else datetime.now(UTC)

    if not postings:
        empty = _summarize_batch(batch_index, [], BatchLLMOutput(), target_currency, ref_now)
        return {"batch_summaries": [empty]}

    lines = [
        f"- id={p.id} | fp={p.fingerprint} | title={p.title} | company={p.company} | "
        f"desc={p.description[:240].replace(chr(10), ' ')}"
        for p in postings
    ]
    prompt_text = BATCH_ANALYSIS_PROMPT.format(
        batch_index=batch_index,
        posting_count=len(postings),
        target_currency=target_currency,
        postings_text="\n".join(lines),
    )
    used_fallback = [False]
    cfg_dict = config.get("configurable") or {}
    llm = cfg_dict.get("llm") or get_chat_model()
    llm_out, _retries = invoke_structured(
        llm,
        BatchLLMOutput,
        [
            SystemMessage(content="You clean and tag one batch of job postings."),
            HumanMessage(content=prompt_text),
        ],
        fallback_fn=lambda: _heuristic_batch_fallback(postings, used_fallback),
        run_id=run_id,
        node="analyze_batch",
    )
    summary = _summarize_batch(
        batch_index,
        postings,
        llm_out,
        target_currency,
        ref_now,
        used_fallback=used_fallback[0],
    )
    logger.info("Batch %d analyzed: relevant=%d", batch_index, summary.demand.n_relevant)
    return {"batch_summaries": [summary]}


def _extend_unique(target: list[str], seen: set[str], items: list[str]) -> None:
    """Append items not yet in seen while preserving deterministic encounter order."""
    for item in items:
        if item not in seen:
            seen.add(item)
            target.append(item)


def _build_merged_analysis(batches: list[BatchSummary]) -> MergedAnalysis:
    """Aggregate sorted BatchSummary items into one deterministic MergedAnalysis."""
    currency = batches[0].compensation.currency if batches else "INR"
    n_relevant = sum(b.demand.n_relevant for b in batches)
    n_recent = sum(b.demand.n_recent_7d for b in batches)
    n_missing = sum(b.compensation.n_missing for b in batches)
    n_pred_excl = sum(b.compensation.n_predicted_excluded for b in batches)

    emp_counts: Counter[str] = Counter()
    emp_ids: dict[str, list[str]] = defaultdict(list)
    emp_seen: dict[str, set[str]] = defaultdict(set)
    skill_counts: Counter[str] = Counter()
    skill_variants: dict[str, set[str]] = defaultdict(set)
    skill_ids: dict[str, list[str]] = defaultdict(list)
    skill_seen: dict[str, set[str]] = defaultdict(set)
    disclosed_vals: list[float] = []
    disclosed_ids: list[str] = []
    disclosed_seen: set[str] = set()
    recent_ids: list[str] = []
    recent_seen: set[str] = set()
    dropped_map: dict[tuple[str, str], DroppedPosting] = {}
    posting_ids: list[str] = []
    seen_ids: set[str] = set()
    assumptions: set[str] = set()

    for b in batches:
        _extend_unique(posting_ids, seen_ids, b.posting_ids)
        _extend_unique(recent_ids, recent_seen, b.demand.recent_posting_ids)
        for emp in b.demand.top_employers:
            emp_counts[emp.name] += emp.n
            _extend_unique(emp_ids[emp.name], emp_seen[emp.name], emp.posting_ids)
        disclosed_vals.extend(b.compensation.disclosed_values)
        if not b.compensation.disclosed_values and b.compensation.n_disclosed > 0:
            c_min = b.compensation.annual_min
            c_max = b.compensation.annual_max
            c_med = b.compensation.annual_median
            n_d = b.compensation.n_disclosed
            if c_min is not None and c_max is not None:
                if n_d == 1:
                    disclosed_vals.append(c_min)
                else:
                    step = (c_max - c_min) / (n_d - 1)
                    disclosed_vals.extend(c_min + step * i for i in range(n_d))
            elif c_med is not None:
                disclosed_vals.extend([c_med] * n_d)
        _extend_unique(disclosed_ids, disclosed_seen, b.compensation.disclosed_posting_ids)
        for sk in b.skills:
            skill_counts[sk.canonical] += sk.n_postings
            skill_variants[sk.canonical].update(sk.variants or [sk.canonical])
            _extend_unique(skill_ids[sk.canonical], skill_seen[sk.canonical], sk.posting_ids)
        for d in b.dropped:
            dropped_map[(d.fingerprint, d.reason)] = d
        assumptions.update(a for a in b.assumptions if not is_suppressed_assumption(a))

    top_employers = [
        EmployerCount(name=name, n=cnt, posting_ids=emp_ids[name])
        for name, cnt in sorted(emp_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    ]
    merged_skills = [
        SkillCount(
            canonical=canon,
            n_postings=cnt,
            variants=sorted(skill_variants[canon]),
            posting_ids=skill_ids[canon],
        )
        for canon, cnt in sorted(skill_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    comp = _compute_comp_stats(disclosed_vals, n_missing, n_pred_excl, currency, disclosed_ids)
    return MergedAnalysis(
        total_postings=n_relevant,
        posting_ids=posting_ids,
        demand=DemandStats(
            n_relevant=n_relevant,
            n_recent_7d=n_recent,
            top_employers=top_employers,
            recent_posting_ids=recent_ids,
            relevant_posting_ids=posting_ids,
        ),
        compensation=comp,
        skills=merged_skills,
        dropped=[dropped_map[k] for k in sorted(dropped_map)],
        assumptions=sorted(assumptions),
    )


def merge_analysis(state: ScoutState) -> dict[str, Any]:
    """Deterministically merge BatchSummary items from ScoutState or a direct sequence."""
    raw: Any = state
    if isinstance(raw, Sequence):
        batches = sorted(
            raw,
            key=lambda b: (b.batch_index, tuple(b.posting_ids)),
        )
        return _build_merged_analysis(batches)  # type: ignore[return-value]

    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="merge_analysis")
    batches = sorted(
        state.get("batch_summaries", []),
        key=lambda b: (b.batch_index, tuple(b.posting_ids)),
    )
    merged = _build_merged_analysis(batches)
    return {
        "merged_analysis": merged,
        "dropped_records": merged.dropped,
        "assumptions": merged.assumptions,
        "run_notes": [
            f"merge_analysis: merged {len(batches)} batches, postings={merged.total_postings}"
        ],
    }
