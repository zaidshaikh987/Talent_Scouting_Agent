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
    InsightDimension,
    MarketBrief,
    MergedAnalysis,
    OutlookLevel,
    Recommendations,
    RunNotes,
    SalaryBand,
    SkillCount,
)
from talent_scout.state import ScoutState
from talent_scout.tools.skills import canonicalize, has_canonical_skill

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


def _canonicalize_lead_skills(lead_skills: list[str], corpus_skills: list[SkillCount]) -> list[str]:
    """Normalize known skill casing in recommendations.lead_skills while preserving order."""
    corpus_by_low = {sk.canonical.lower(): sk.canonical for sk in corpus_skills}
    cleaned_skills: list[str] = []
    seen_low: set[str] = set()
    for raw in lead_skills:
        trimmed = raw.strip()
        if not trimmed:
            continue
        low = trimmed.lower()
        if low in corpus_by_low:
            canon = corpus_by_low[low]
        elif has_canonical_skill(trimmed):
            canon = canonicalize(trimmed)
        else:
            canon = trimmed
        if canon.lower() not in seen_low:
            seen_low.add(canon.lower())
            cleaned_skills.append(canon)
    return cleaned_skills


def _comp_denom_and_pct(merged: MergedAnalysis) -> tuple[int, float]:
    """Return salary disclosure denominator and disclosure share percentage."""
    comp = merged.compensation
    denom = comp.n_disclosed + comp.n_missing
    if denom == 0:
        denom = merged.total_postings
    pct = (100.0 * comp.n_disclosed / denom) if denom > 0 else 0.0
    return denom, pct


def _num_present(text: str, val: float | None) -> bool:
    if val is None:
        return True
    rounded = round(val)
    return str(rounded) in text or f"{rounded:,}" in text or f"{val:g}" in text


def _skill_matches_text(skill: SkillCount, text: str) -> bool:
    """Return True if a canonical skill or any of its variants appears as a token in text."""
    for term in (skill.canonical, *skill.variants):
        clean = term.strip()
        if not clean:
            continue
        if clean == "R":
            if re.search(r"(?<![A-Za-z0-9_])R(?![A-Za-z0-9_])", text):
                return True
            continue
        if re.search(
            rf"(?<![A-Za-z0-9_+#.]){re.escape(clean)}(?![A-Za-z0-9_+#.])",
            text,
            flags=re.IGNORECASE,
        ):
            return True
    return False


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

    outlook: OutlookLevel = "Hard to fill" if merged.total_postings <= 3 else draft.outlook
    rec = draft.recommendations.model_copy(
        update={
            "lead_skills": _canonicalize_lead_skills(
                draft.recommendations.lead_skills, merged.skills
            )
        }
    )
    if merged.compensation.n_disclosed == 0:
        rec = rec.model_copy(
            update={"salary_band": SalaryBand(currency=merged.compensation.currency)}
        )
    return draft.model_copy(
        update={"insights": fixed_insights, "outlook": outlook, "recommendations": rec}
    )


def _format_comp_insight_text(merged: MergedAnalysis) -> str:
    """Format deterministic compensation text with median, middle 50% (p25-p75), and share %."""
    comp = merged.compensation
    denom, pct = _comp_denom_and_pct(merged)
    if merged.total_postings == 0:
        return "Insufficient compensation evidence: zero matching postings retrieved."
    if (
        comp.n_disclosed > 0
        and comp.annual_median is not None
        and comp.annual_p25 is not None
        and comp.annual_p75 is not None
    ):
        return (
            f"Disclosed annual pay appears in {pct:.1f}% ({comp.n_disclosed}/{denom}) of postings: "
            f"median {comp.annual_median:,.0f} {comp.currency}, "
            f"middle 50% (25th-75th percentile) {comp.annual_p25:,.0f}-{comp.annual_p75:,.0f} "
            f"{comp.currency}."
        )
    return (
        f"Pay disclosure share is {pct:.1f}% (0/{denom}); median and middle 50% (25th-75th "
        f"percentile) annual pay in {comp.currency} are unavailable."
    )


def _append_sentence(base: str, sentence: str) -> str:
    """Append a sentence cleanly without double punctuation."""
    sep = "" if not base or base.endswith((".", "!", "?")) else "."
    return f"{base}{sep} {sentence}".strip()


def _ground_comp_insight(ins: Insight, merged: MergedAnalysis) -> tuple[str, list[str], int]:
    """Bind compensation insight to disclosed IDs and guarantee median/IQR/% text."""
    comp = merged.compensation
    new_ids, new_n, new_text = list(ins.posting_ids), ins.n_postings, ins.text
    if comp.n_disclosed > 0:
        if comp.disclosed_posting_ids and set(new_ids) != set(comp.disclosed_posting_ids):
            new_ids = list(comp.disclosed_posting_ids)
            new_n = len(comp.disclosed_posting_ids)
        has_all_comp = (
            "%" in new_text
            and _num_present(new_text, comp.annual_p25)
            and _num_present(new_text, comp.annual_median)
            and _num_present(new_text, comp.annual_p75)
        )
        if not has_all_comp:
            new_text = _append_sentence(new_text, _format_comp_insight_text(merged))
        return new_text, new_ids, new_n

    if merged.total_postings > 0:
        rel_ids = merged.demand.relevant_posting_ids
        if rel_ids and set(new_ids) != set(rel_ids):
            new_ids = list(rel_ids)
            new_n = len(rel_ids)
        if "%" not in new_text:
            new_text = _append_sentence(new_text, _format_comp_insight_text(merged))
    return new_text, new_ids, new_n


def _ground_skill_insight(ins: Insight, merged: MergedAnalysis) -> tuple[list[str], int]:
    """Bind skills insight to exact matched skill posting IDs."""
    matched = [sk for sk in merged.skills if sk.posting_ids and _skill_matches_text(sk, ins.text)]
    if len(matched) == 1:
        sk = matched[0]
        if set(ins.posting_ids) != set(sk.posting_ids):
            return list(sk.posting_ids), len(sk.posting_ids)
        return list(ins.posting_ids), ins.n_postings
    if len(matched) > 1:
        union_ids: list[str] = []
        seen_u: set[str] = set()
        for sk in matched:
            for pid in sk.posting_ids:
                if pid not in seen_u:
                    seen_u.add(pid)
                    union_ids.append(pid)
        if set(ins.posting_ids) != set(union_ids):
            n_back = ins.n_postings if 0 < ins.n_postings <= len(union_ids) else len(union_ids)
            return union_ids, n_back
    return list(ins.posting_ids), ins.n_postings


def _ground_demand_insight(ins: Insight, merged: MergedAnalysis) -> tuple[list[str], int]:
    """Bind demand insight to exact employer, 7-day recent, or full corpus posting IDs."""
    rel_ids = merged.demand.relevant_posting_ids
    if not rel_ids:
        return list(ins.posting_ids), ins.n_postings
    total_mentioned = str(merged.total_postings) in ins.text
    emp_match = next(
        (
            emp
            for emp in merged.demand.top_employers
            if emp.posting_ids
            and emp.name.lower() in ins.text.lower()
            and ins.n_postings == emp.n
            and not total_mentioned
        ),
        None,
    )
    if emp_match is not None:
        ids = (
            list(emp_match.posting_ids)
            if set(ins.posting_ids) != set(emp_match.posting_ids)
            else list(ins.posting_ids)
        )
        return ids, ins.n_postings
    if (
        merged.demand.recent_posting_ids
        and ins.n_postings == merged.demand.n_recent_7d
        and not total_mentioned
    ):
        ids = (
            list(merged.demand.recent_posting_ids)
            if set(ins.posting_ids) != set(merged.demand.recent_posting_ids)
            else list(ins.posting_ids)
        )
        return ids, ins.n_postings
    if set(ins.posting_ids) != set(rel_ids):
        return list(rel_ids), len(rel_ids)
    return list(ins.posting_ids), ins.n_postings


def _ground_insight(ins: Insight, merged: MergedAnalysis, *, is_fallback: bool) -> Insight:
    """Bind insight posting_ids to exact Python evidence pools and ensure full comp stats."""
    was_downgraded = _CONF_RANK[ins.confidence] < _CONF_RANK[
        confidence_floor(ins.n_postings)
    ] and bool(ins.confidence_reason and ins.confidence_reason.strip())
    new_text = ins.text
    if ins.dimension == "compensation":
        new_text, new_ids, new_n = _ground_comp_insight(ins, merged)
    elif ins.dimension == "skills":
        new_ids, new_n = _ground_skill_insight(ins, merged)
    else:
        new_ids, new_n = _ground_demand_insight(ins, merged)

    new_floor = confidence_floor(new_n)
    new_conf = ins.confidence
    if is_fallback:
        new_conf = "Low"
    elif (
        not was_downgraded
        and new_n != ins.n_postings
        and _CONF_RANK[new_conf] < _CONF_RANK[new_floor]
    ):
        new_conf = new_floor
    return _clamp_insight(
        ins.model_copy(
            update={
                "text": new_text,
                "posting_ids": new_ids,
                "n_postings": new_n,
                "confidence": new_conf,
            }
        )
    )


def _synthesize_missing_dimension(
    dim: InsightDimension,
    req: HiringRequest,
    merged: MergedAnalysis,
    *,
    is_fallback: bool,
    reason_note: str | None,
) -> Insight:
    """Deterministically build a required market insight dimension from MergedAnalysis."""
    n = merged.total_postings
    if n == 0:
        return Insight(
            text=f"Insufficient {dim} evidence: zero matching postings retrieved.",
            confidence="Low",
            confidence_reason=reason_note,
            n_postings=0,
            posting_ids=[],
            dimension=dim,
        )

    all_pids = list(merged.demand.relevant_posting_ids or merged.posting_ids)
    if dim == "demand":
        top_emp = ", ".join(f"{e.name} ({e.n})" for e in merged.demand.top_employers[:3])
        emp_clause = f", led by hiring at {top_emp}" if top_emp else ""
        loc_label = req.location or "the target market"
        return Insight(
            text=(
                f"Observed {n} relevant {req.role} postings in {loc_label} "
                f"({merged.demand.n_recent_7d} in last 7 days){emp_clause}."
            ),
            confidence="Low" if is_fallback else confidence_floor(n),
            confidence_reason=reason_note,
            n_postings=n,
            posting_ids=all_pids,
            dimension="demand",
        )
    if dim == "compensation":
        comp = merged.compensation
        comp_pids = (
            list(comp.disclosed_posting_ids or all_pids) if comp.n_disclosed > 0 else all_pids
        )
        n_back = comp.n_disclosed if comp.n_disclosed > 0 else len(comp_pids)
        return Insight(
            text=_format_comp_insight_text(merged),
            confidence="Low" if is_fallback else confidence_floor(n_back),
            confidence_reason=reason_note,
            n_postings=n_back,
            posting_ids=comp_pids,
            dimension="compensation",
        )
    if merged.skills:
        lead = merged.skills[0]
        sk_pids = list(lead.posting_ids or all_pids)
        n_sk = len(lead.posting_ids) if lead.posting_ids else lead.n_postings
        return Insight(
            text=f"{lead.canonical} is the leading skill, appearing in {lead.n_postings} postings.",
            confidence="Low" if is_fallback else confidence_floor(n_sk),
            confidence_reason=reason_note,
            n_postings=n_sk,
            posting_ids=sk_pids,
            dimension="skills",
        )
    return Insight(
        text=f"No recurring standardized technical skills matched across {n} postings.",
        confidence="Low" if is_fallback else confidence_floor(n),
        confidence_reason=reason_note,
        n_postings=n,
        posting_ids=all_pids,
        dimension="skills",
    )


def _finalize_grounded_draft(
    draft: BriefDraft,
    req: HiringRequest,
    merged: MergedAnalysis,
    *,
    is_fallback: bool,
) -> BriefDraft:
    """Ground every insight's posting_ids and ensure demand/compensation/skills coverage."""
    grounded = [_ground_insight(ins, merged, is_fallback=is_fallback) for ins in draft.insights]
    present = {ins.dimension for ins in grounded}
    reason_note = (
        "Deterministic fallback brief generated after structured validation failure."
        if is_fallback
        else None
    )
    for dim in ("demand", "compensation", "skills"):
        if dim not in present:
            grounded.append(
                _synthesize_missing_dimension(
                    dim,
                    req,
                    merged,
                    is_fallback=is_fallback,
                    reason_note=reason_note,
                )
            )
    rec = draft.recommendations.model_copy(
        update={
            "lead_skills": _canonicalize_lead_skills(
                draft.recommendations.lead_skills, merged.skills
            )
        }
    )
    return draft.model_copy(update={"insights": grounded, "recommendations": rec})


def _fallback_brief_draft(
    req: HiringRequest,
    merged: MergedAnalysis,
    used_fallback: list[bool],
) -> BriefDraft:
    """Assemble a deterministic Low-confidence brief from computed statistics."""
    used_fallback[0] = True
    n = merged.total_postings
    comp = merged.compensation
    reason_note = "Deterministic fallback brief generated after structured validation failure."
    top_skills = _canonicalize_lead_skills([s.canonical for s in merged.skills[:5]], merged.skills)

    if n == 0:
        summary = (
            f"No active job postings matched {req.role} in {req.location or 'the target market'} "
            "after search broadening. Disclosed compensation and employer hiring volume remain "
            "unavailable due to insufficient evidence."
        )
        outlook: OutlookLevel = "Hard to fill"
        outlook_reason = "Zero relevant postings returned even after broadening attempts."
    else:
        comp_sentence = _format_comp_insight_text(merged)
        summary = (
            f"Observed {n} relevant postings for {req.role} in {req.location or 'target market'}. "
            f"{comp_sentence}"
        )
        outlook = "Hard to fill" if n < SUFFICIENCY_THRESHOLD else "Competitive"
        outlook_reason = (
            f"Thin supply with only {n} postings found."
            if outlook == "Hard to fill"
            else f"Active demand across {n} postings requires competitive positioning."
        )

    insights = [
        _synthesize_missing_dimension(
            dim,
            req,
            merged,
            is_fallback=True,
            reason_note=reason_note,
        )
        for dim in ("demand", "compensation", "skills")
    ]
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


def _fmt_id_pool(pids: list[str], *, limit: int) -> str:
    """Format a bounded posting_id slice cleanly for the synthesis prompt."""
    if not pids:
        return "none"
    shown = ", ".join(pids[:limit])
    if len(pids) > limit:
        return f"{shown} (+{len(pids) - limit} more; exact IDs bound in post-processing)"
    return shown


def _format_synthesis_prompt(req: HiringRequest, merged: MergedAnalysis) -> str:
    comp = merged.compensation
    denom, pct = _comp_denom_and_pct(merged)
    employers = ", ".join(f"{e.name} ({e.n})" for e in merged.demand.top_employers[:5]) or "none"
    skills = ", ".join(f"{s.canonical} ({s.n_postings})" for s in merged.skills[:10]) or "none"
    emp_id_lines = (
        "\n".join(
            f"  * {e.name} (n={e.n}): {_fmt_id_pool(e.posting_ids, limit=15)}"
            for e in merged.demand.top_employers[:5]
        )
        or "  * none"
    )
    skill_id_lines = (
        "\n".join(
            f"  * {s.canonical} (n={s.n_postings}): {_fmt_id_pool(s.posting_ids, limit=30)}"
            for s in merged.skills[:6]
        )
        or "  * none"
    )
    return SYNTHESIS_PROMPT.format(
        role=req.role,
        location=req.location or "unspecified",
        currency=comp.currency,
        total_postings=merged.total_postings,
        recent_7d=merged.demand.n_recent_7d,
        top_employers=employers,
        n_disclosed=comp.n_disclosed,
        total_salary_denom=denom,
        disclosure_pct=f"{pct:.1f}",
        n_missing=comp.n_missing,
        annual_min=comp.annual_min if comp.annual_min is not None else "unavailable",
        annual_p25=comp.annual_p25 if comp.annual_p25 is not None else "unavailable",
        annual_median=comp.annual_median if comp.annual_median is not None else "unavailable",
        annual_p75=comp.annual_p75 if comp.annual_p75 is not None else "unavailable",
        annual_max=comp.annual_max if comp.annual_max is not None else "unavailable",
        top_skills=skills,
        dropped_count=len(merged.dropped),
        demand_evidence_ids=_fmt_id_pool(
            merged.demand.relevant_posting_ids or merged.posting_ids, limit=30
        ),
        recent_evidence_ids=_fmt_id_pool(merged.demand.recent_posting_ids, limit=30),
        employer_evidence_ids=emp_id_lines,
        disclosed_evidence_ids=_fmt_id_pool(comp.disclosed_posting_ids, limit=30),
        skill_evidence_ids=skill_id_lines,
    )


def _collect_run_assumptions(
    state: ScoutState, merged: MergedAnalysis, dropped_count: int, *, used_fallback: bool
) -> list[str]:
    """Build deduplicated pipeline assumptions and omit empty noise."""
    raw_items: list[str] = [*(state.get("assumptions", []) or []), *merged.assumptions]
    if dropped_count > 0:
        raw_items.append(
            "Deduplicated raw job feed and removed non-job noise before analysis "
            f"({merged.total_postings + dropped_count} candidates reviewed; "
            f"{dropped_count} duplicate or noise postings dropped)."
        )
    if merged.compensation.n_predicted_excluded > 0:
        raw_items.append(
            f"Excluded {merged.compensation.n_predicted_excluded} predicted/estimated salary "
            "listing(s) from disclosed pay statistics."
        )
    if used_fallback:
        raw_items.append(
            "Used deterministic fallback brief after structured model validation failed twice."
        )
    deduped: dict[str, str] = {}
    for item in raw_items:
        clean = item.strip()
        if clean and clean.lower() not in deduped:
            deduped[clean.lower()] = clean
    return sorted(deduped.values())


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
    draft = _finalize_grounded_draft(draft, req, merged, is_fallback=used_fallback[0])

    dropped_count = len(state.get("dropped_records", [])) or len(merged.dropped)
    assumptions = _collect_run_assumptions(
        state, merged, dropped_count, used_fallback=used_fallback[0]
    )
    notes = [f"synthesize_brief: outlook={draft.outlook}, insights={len(draft.insights)}"]
    if used_fallback[0]:
        notes.append(
            "synthesize_brief: Used deterministic fallback brief "
            "after structured model validation failed twice."
        )

    qas = state.get("clarifications", [])
    brief = MarketBrief(
        summary=draft.summary,
        insights=draft.insights,
        recommendations=draft.recommendations,
        outlook=draft.outlook,
        outlook_reason=draft.outlook_reason,
        run_notes=RunNotes(
            questions_asked=[q.question for q in qas],
            answers=[q.answer for q in qas],
            postings_analysed=merged.total_postings,
            assumptions=assumptions,
            retries=state.get("fetch_retries", 0) + retries,
            dropped=dropped_count,
        ),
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
