"""Batch analysis nodes: dispatch_batches, analyze_batch, and merge_analysis."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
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
) -> CompensationStats:
    if not disclosed_vals:
        return CompensationStats(
            n_disclosed=0,
            n_missing=n_missing,
            n_predicted_excluded=n_predicted_excluded,
            currency=currency,
            disclosed_values=[],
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
    )


def _heuristic_batch_fallback(postings: list[NormalizedPosting]) -> BatchLLMOutput:
    """Deterministic fallback spam & skill extraction when structured LLM output fails."""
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
) -> BatchSummary:
    """Compute exact per-batch metrics from validated postings and LLM classifications."""
    valid_fps = {p.fingerprint for p in postings}
    dropped = [d for d in llm_out.dropped if d.fingerprint in valid_fps]
    dropped_fps = {d.fingerprint for d in dropped}

    llm_skills_map: dict[str, list[str]] = {
        entry.posting_id: entry.skills for entry in llm_out.posting_skills
    }
    kept = [p for p in postings if p.fingerprint not in dropped_fps]

    recent_cutoff = ref_now - timedelta(days=7)
    n_recent = 0
    employers: Counter[str] = Counter()
    disclosed_vals: list[float] = []
    n_missing = 0
    n_predicted_excluded = 0
    skill_postings: Counter[str] = Counter()
    skill_variants: dict[str, set[str]] = defaultdict(set)

    for p in kept:
        if p.created_at is not None:
            created = p.created_at if p.created_at.tzinfo else p.created_at.replace(tzinfo=UTC)
            if created >= recent_cutoff:
                n_recent += 1
        employers[p.company] += 1

        if p.salary.is_predicted:
            n_predicted_excluded += 1
            n_missing += 1
        elif p.salary.is_disclosed and p.salary.annual_mid is not None:
            disclosed_vals.append(p.salary.annual_mid)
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
        for canon_k, var_list in p.skill_variants.items():
            skill_variants[canon_k].update(var_list)

    top_employers = [
        EmployerCount(name=name, n=cnt)
        for name, cnt in sorted(employers.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    ]
    skills = [
        SkillCount(
            canonical=canon,
            n_postings=cnt,
            variants=sorted(skill_variants.get(canon, {canon})),
        )
        for canon, cnt in sorted(skill_postings.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    comp = _compute_comp_stats(disclosed_vals, n_missing, n_predicted_excluded, target_currency)
    return BatchSummary(
        batch_index=batch_index,
        posting_ids=[p.id for p in kept],
        demand=DemandStats(n_relevant=len(kept), n_recent_7d=n_recent, top_employers=top_employers),
        compensation=comp,
        skills=skills,
        dropped=dropped,
        assumptions=list(llm_out.assumptions),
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
    cfg_dict = config.get("configurable") or {}
    llm = cfg_dict.get("llm") or get_chat_model()
    llm_out, _retries = invoke_structured(
        llm,
        BatchLLMOutput,
        [
            SystemMessage(content="You clean and tag one batch of job postings."),
            HumanMessage(content=prompt_text),
        ],
        fallback_fn=lambda: _heuristic_batch_fallback(postings),
        run_id=run_id,
        node="analyze_batch",
    )
    summary = _summarize_batch(batch_index, postings, llm_out, target_currency, ref_now)
    logger.info("Batch %d analyzed: relevant=%d", batch_index, summary.demand.n_relevant)
    return {"batch_summaries": [summary]}


def merge_analysis(state: ScoutState) -> dict[str, Any]:
    """Deterministically merge all BatchSummary objects into MergedAnalysis."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="merge_analysis")
    batches = sorted(
        state.get("batch_summaries", []),
        key=lambda b: (b.batch_index, tuple(b.posting_ids)),
    )
    currency = batches[0].compensation.currency if batches else "INR"

    n_relevant = sum(b.demand.n_relevant for b in batches)
    n_recent = sum(b.demand.n_recent_7d for b in batches)
    n_missing = sum(b.compensation.n_missing for b in batches)
    n_pred_excl = sum(b.compensation.n_predicted_excluded for b in batches)

    emp_counts: Counter[str] = Counter()
    skill_counts: Counter[str] = Counter()
    skill_variants: dict[str, set[str]] = defaultdict(set)
    disclosed_vals: list[float] = []
    dropped_map: dict[tuple[str, str], DroppedPosting] = {}
    posting_ids: list[str] = []
    seen_ids: set[str] = set()
    assumptions: set[str] = set()

    for b in batches:
        for pid in b.posting_ids:
            if pid not in seen_ids:
                seen_ids.add(pid)
                posting_ids.append(pid)
        for emp in b.demand.top_employers:
            emp_counts[emp.name] += emp.n
        disclosed_vals.extend(b.compensation.disclosed_values)
        for sk in b.skills:
            skill_counts[sk.canonical] += sk.n_postings
            skill_variants[sk.canonical].update(sk.variants or [sk.canonical])
        for d in b.dropped:
            dropped_map[(d.fingerprint, d.reason)] = d
        assumptions.update(b.assumptions)

    top_employers = [
        EmployerCount(name=name, n=cnt)
        for name, cnt in sorted(emp_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    ]
    merged_skills = [
        SkillCount(canonical=canon, n_postings=cnt, variants=sorted(skill_variants[canon]))
        for canon, cnt in sorted(skill_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    comp = _compute_comp_stats(disclosed_vals, n_missing, n_pred_excl, currency)
    dropped_list = [dropped_map[k] for k in sorted(dropped_map)]
    merged = MergedAnalysis(
        total_postings=n_relevant,
        posting_ids=posting_ids,
        demand=DemandStats(
            n_relevant=n_relevant, n_recent_7d=n_recent, top_employers=top_employers
        ),
        compensation=comp,
        skills=merged_skills,
        dropped=dropped_list,
        assumptions=sorted(assumptions),
    )
    return {
        "merged_analysis": merged,
        "dropped_records": dropped_list,
        "assumptions": sorted(assumptions),
        "run_notes": [f"merge_analysis: merged {len(batches)} batches, postings={n_relevant}"],
    }
