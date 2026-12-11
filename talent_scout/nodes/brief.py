"""Brief synthesis, confidence enforcement, output rendering, and finalization nodes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

from talent_scout.config import (
    CONFIDENCE_HIGH_MIN,
    CONFIDENCE_MEDIUM_MIN,
    SAMPLES_DIR,
    SUFFICIENCY_THRESHOLD,
)
from talent_scout.llm import get_chat_model, invoke_structured, load_prompt
from talent_scout.logging import get_logger, set_log_context
from talent_scout.schemas import (
    BriefDraft,
    ConfidenceLevel,
    HiringRequest,
    Insight,
    MarketBrief,
    MergedAnalysis,
    OutlookLevel,
    Recommendations,
    RunNotes,
    SalaryBand,
)
from talent_scout.state import ScoutState

SYNTHESIS_PROMPT: str = load_prompt("synthesis.md")

_CONF_RANK: dict[ConfidenceLevel, int] = {"Low": 1, "Medium": 2, "High": 3}


def confidence_floor(n_postings: int) -> ConfidenceLevel:
    """Compute maximum allowed confidence level for an insight backed by n_postings."""
    if n_postings >= CONFIDENCE_HIGH_MIN:
        return "High"
    if n_postings >= CONFIDENCE_MEDIUM_MIN:
        return "Medium"
    return "Low"


def _count_sentences(text: str) -> int:
    """Count sentences cleanly without splitting inside decimal numbers."""
    parts = [s.strip() for s in re.split(r"(?<!\d)[.!?]+(?:\s+|$)", text.strip()) if s.strip()]
    return len(parts)


def _clamp_insight(ins: Insight) -> Insight:
    """Enforce rule confidence floor; never allow LLM to upgrade past floor."""
    floor = confidence_floor(ins.n_postings)
    if _CONF_RANK[ins.confidence] > _CONF_RANK[floor]:
        return ins.model_copy(
            update={
                "confidence": floor,
                "confidence_reason": (
                    f"Clamped from {ins.confidence} to rule floor {floor} "
                    f"(n_postings={ins.n_postings})."
                ),
            }
        )
    return ins


def _validate_draft(draft: BriefDraft, valid_ids: set[str], merged: MergedAnalysis) -> BriefDraft:
    """Validate summary length, evidence IDs, confidence downgrades, and thin-data guards."""
    n_sent = _count_sentences(draft.summary)
    if not (2 <= n_sent <= 3):
        raise ValueError(f"Summary must be 2 to 3 sentences, got {n_sent}.")

    fixed_insights: list[Insight] = []
    for ins in draft.insights:
        missing_ids = [pid for pid in ins.posting_ids if pid not in valid_ids]
        if missing_ids:
            raise ValueError(f"Insight references unknown posting_ids: {missing_ids}")
        floor = confidence_floor(ins.n_postings)
        if _CONF_RANK[ins.confidence] < _CONF_RANK[floor] and not (
            ins.confidence_reason and ins.confidence_reason.strip()
        ):
            raise ValueError(
                f"Downgrading insight confidence from {floor} to {ins.confidence} "
                "requires a stated confidence_reason."
            )
        fixed_insights.append(_clamp_insight(ins))

    outlook: OutlookLevel = "Hard to fill" if merged.total_postings == 0 else draft.outlook
    rec = draft.recommendations
    if merged.compensation.n_disclosed == 0:
        rec = rec.model_copy(
            update={"salary_band": SalaryBand(currency=merged.compensation.currency)}
        )
    return draft.model_copy(
        update={"insights": fixed_insights, "outlook": outlook, "recommendations": rec}
    )


def _fallback_brief_draft(
    req: HiringRequest,
    merged: MergedAnalysis,
    used_fallback: list[bool],
) -> BriefDraft:
    """Assemble a deterministic Low-confidence brief from computed statistics."""
    used_fallback[0] = True
    n = merged.total_postings
    comp = merged.compensation
    pids = list(merged.posting_ids)
    reason_note = "Deterministic fallback brief generated after structured validation failure."
    top_skills = [s.canonical for s in merged.skills[:5]]

    if n == 0:
        summary = (
            f"No active job postings matched {req.role} in {req.location or 'the target market'} "
            "after search broadening. Disclosed compensation and employer hiring volume remain "
            "unavailable due to insufficient evidence."
        )
        insights = [
            Insight(
                text="Insufficient evidence because zero matching postings were returned.",
                confidence="Low",
                confidence_reason=reason_note,
                n_postings=0,
                posting_ids=[],
                dimension="demand",
            )
        ]
        outlook: OutlookLevel = "Hard to fill"
        outlook_reason = "Zero relevant postings returned even after broadening attempts."
    else:
        pay_text = (
            f"Median disclosed annual pay is {comp.annual_median} {comp.currency} "
            f"across {comp.n_disclosed} of {n} postings."
            if comp.annual_median is not None and comp.n_disclosed > 0
            else f"Disclosed pay is unavailable across all {n} postings."
        )
        summary = (
            f"Observed {n} relevant postings for {req.role} in {req.location or 'target market'}. "
            f"{pay_text}"
        )
        insights = [
            Insight(
                text=(
                    f"Observed {n} relevant postings "
                    f"({merged.demand.n_recent_7d} in last 7 days)."
                ),
                confidence="Low",
                confidence_reason=reason_note,
                n_postings=n,
                posting_ids=pids,
                dimension="demand",
            ),
            Insight(
                text=pay_text,
                confidence="Low",
                confidence_reason=reason_note,
                n_postings=n,
                posting_ids=pids,
                dimension="compensation",
            ),
        ]
        if merged.skills:
            lead = merged.skills[0]
            insights.append(
                Insight(
                    text=f"Top requested skill is {lead.canonical} in {lead.n_postings} postings.",
                    confidence="Low",
                    confidence_reason=reason_note,
                    n_postings=lead.n_postings,
                    posting_ids=pids,
                    dimension="skills",
                )
            )
        outlook = "Hard to fill" if n < SUFFICIENCY_THRESHOLD else "Competitive"
        outlook_reason = (
            f"Thin supply with only {n} postings found."
            if outlook == "Hard to fill"
            else f"Active demand across {n} postings requires competitive positioning."
        )

    band = SalaryBand(
        min=comp.annual_p25 if comp.n_disclosed > 0 else None,
        max=comp.annual_p75 if comp.n_disclosed > 0 else None,
        currency=comp.currency,
    )
    return BriefDraft(
        summary=summary,
        insights=insights,
        recommendations=Recommendations(title=req.role, salary_band=band, lead_skills=top_skills),
        outlook=outlook,
        outlook_reason=outlook_reason,
    )


def _format_synthesis_prompt(req: HiringRequest, merged: MergedAnalysis) -> str:
    comp = merged.compensation
    employers = ", ".join(f"{e.name} ({e.n})" for e in merged.demand.top_employers[:5]) or "none"
    skills = ", ".join(f"{s.canonical} ({s.n_postings})" for s in merged.skills[:10]) or "none"
    return SYNTHESIS_PROMPT.format(
        role=req.role,
        location=req.location or "unspecified",
        currency=comp.currency,
        total_postings=merged.total_postings,
        recent_7d=merged.demand.n_recent_7d,
        top_employers=employers,
        n_disclosed=comp.n_disclosed,
        n_missing=comp.n_missing,
        annual_min=comp.annual_min if comp.annual_min is not None else "unavailable",
        annual_p25=comp.annual_p25 if comp.annual_p25 is not None else "unavailable",
        annual_median=comp.annual_median if comp.annual_median is not None else "unavailable",
        annual_p75=comp.annual_p75 if comp.annual_p75 is not None else "unavailable",
        annual_max=comp.annual_max if comp.annual_max is not None else "unavailable",
        top_skills=skills,
        dropped_count=len(merged.dropped),
        valid_posting_ids=", ".join(merged.posting_ids) or "none",
    )


def synthesize_brief(state: ScoutState, config: RunnableConfig) -> dict[str, Any]:
    """Synthesize MergedAnalysis into a validated MarketBrief with repair/fallback."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="synthesize_brief")
    logger = get_logger("synthesize_brief", run_id=run_id)

    req = state["request"]
    merged = state["merged_analysis"]
    valid_ids = {p.id for p in state.get("postings", [])} | set(merged.posting_ids)
    used_fallback = [False]

    cfg_dict = config.get("configurable") or {}
    llm = cfg_dict.get("llm") or get_chat_model()
    draft, retries = invoke_structured(
        llm,
        BriefDraft,
        [
            SystemMessage(content="You synthesize evidence-backed talent market intelligence."),
            HumanMessage(content=_format_synthesis_prompt(req, merged)),
        ],
        post_validate=lambda d: _validate_draft(d, valid_ids, merged),
        fallback_fn=lambda: _fallback_brief_draft(req, merged, used_fallback),
        run_id=run_id,
        node="synthesize_brief",
    )

    assumptions = sorted({*state.get("assumptions", []), *merged.assumptions})
    notes = [f"synthesize_brief: outlook={draft.outlook}, insights={len(draft.insights)}"]
    if used_fallback[0]:
        fb_msg = "Used deterministic fallback brief after structured model validation failed twice."
        assumptions = sorted({*assumptions, fb_msg})
        notes.append(f"synthesize_brief: {fb_msg}")

    qas = state.get("clarifications", [])
    run_notes_obj = RunNotes(
        questions_asked=[q.question for q in qas],
        answers=[q.answer for q in qas],
        postings_analysed=merged.total_postings,
        assumptions=assumptions,
        retries=state.get("fetch_retries", 0) + retries,
        dropped=len(state.get("dropped_records", [])) or len(merged.dropped),
    )
    brief = MarketBrief(
        summary=draft.summary,
        insights=draft.insights,
        recommendations=draft.recommendations,
        outlook=draft.outlook,
        outlook_reason=draft.outlook_reason,
        run_notes=run_notes_obj,
    )
    logger.info(notes[0])
    return {
        "brief": brief,
        "fetch_retries": retries,
        "assumptions": assumptions,
        "run_notes": notes,
    }


def render_json(brief: MarketBrief) -> str:
    """Render MarketBrief to deterministic formatted JSON."""
    return brief.model_dump_json(indent=2) + "\n"


def render_markdown(brief: MarketBrief) -> str:
    """Render MarketBrief to deterministic Markdown with spec section order."""
    lines: list[str] = [
        f"# Talent Market Scout Brief — {brief.recommendations.title}",
        "",
        "## Summary",
        brief.summary,
        "",
        "## Insights",
    ]
    for ins in brief.insights:
        ids_str = ", ".join(ins.posting_ids) if ins.posting_ids else "none"
        reason_suffix = f" ({ins.confidence_reason})" if ins.confidence_reason else ""
        lines.append(
            f"- **[{ins.dimension.upper()} | {ins.confidence}{reason_suffix}]** "
            f"{ins.text} _(n={ins.n_postings}; posting_ids: {ids_str})_"
        )

    band = brief.recommendations.salary_band
    if band.min is not None and band.max is not None:
        band_str = f"{band.min:,.0f} - {band.max:,.0f} {band.currency}"
    elif band.min is not None or band.max is not None:
        val = band.min if band.min is not None else band.max
        band_str = f"{val:,.0f} {band.currency}"
    else:
        band_str = f"Unavailable ({band.currency})"

    skills_str = ", ".join(brief.recommendations.lead_skills) or "Unavailable"
    rn = brief.run_notes
    lines.extend(
        [
            "",
            "## Recommendations",
            f"- **Suggested Title:** {brief.recommendations.title}",
            f"- **Salary Band:** {band_str}",
            f"- **Lead Skills:** {skills_str}",
            "",
            "## Hiring Outlook",
            f"**{brief.outlook}** — {brief.outlook_reason}",
            "",
            "## Run Notes",
            f"- **Postings Analysed:** {rn.postings_analysed}",
            f"- **Retries:** {rn.retries}",
            f"- **Dropped:** {rn.dropped}",
            f"- **Questions Asked:** {'; '.join(rn.questions_asked) or 'None'}",
            f"- **Answers Given:** {'; '.join(rn.answers) or 'None'}",
            f"- **Assumptions:** {'; '.join(rn.assumptions) or 'None'}",
            "",
        ]
    )
    return "\n".join(lines)


def write_brief_outputs(brief: MarketBrief, output_dir: Path) -> dict[str, str]:
    """Write brief.json and brief.md to output_dir and return string paths."""
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "brief.json"
    md_path = output_dir / "brief.md"
    json_path.write_text(render_json(brief), encoding="utf-8")
    md_path.write_text(render_markdown(brief), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


def render_outputs(state: ScoutState, config: RunnableConfig) -> dict[str, Any]:
    """Render MarketBrief to JSON and Markdown under samples/<run_id>/."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="render_outputs")
    cfg_dict = config.get("configurable") or {}
    custom_dir = cfg_dict.get("output_dir")
    out_dir = Path(str(custom_dir)) if custom_dir else SAMPLES_DIR / run_id
    paths = write_brief_outputs(state["brief"], out_dir)
    return {
        "output_paths": paths,
        "run_notes": [f"render_outputs: wrote {paths['json']} and {paths['markdown']}"],
    }


def finalize(state: ScoutState) -> dict[str, Any]:
    """Finalize run summary notes."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="finalize")
    logger = get_logger("finalize", run_id=run_id)
    brief = state["brief"]
    msg = (
        f"finalize: completed outlook={brief.outlook} "
        f"analysed={brief.run_notes.postings_analysed}"
    )
    logger.info(msg)
    return {"run_notes": [msg]}
