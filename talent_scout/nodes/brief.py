"""Brief synthesis, confidence enforcement, output rendering, and finalization nodes."""

from __future__ import annotations

import re
from collections.abc import Sequence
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
from talent_scout.nodes.analyze import is_suppressed_assumption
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
from talent_scout.tools.skills import (
    canonicalize,
    format_skill_display,
    has_canonical_skill,
    is_role_title_skill,
)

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


def _plural(count: int, noun: str = "posting") -> str:
    """Format singular/plural noun count cleanly."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _canonicalize_lead_skills(
    lead_skills: list[str],
    corpus_skills: list[SkillCount],
    *,
    target_role: str = "",
) -> list[str]:
    """Normalize known skill casing in recommendations.lead_skills while excluding role titles."""
    corpus_by_low = {sk.canonical.lower(): sk.canonical for sk in corpus_skills}
    cleaned_skills: list[str] = []
    seen_low: set[str] = set()
    for raw in lead_skills:
        trimmed = raw.strip()
        if not trimmed or is_role_title_skill(trimmed, target_role):
            continue
        low = trimmed.lower()
        if low in corpus_by_low:
            canon = format_skill_display(corpus_by_low[low])
        elif has_canonical_skill(trimmed):
            canon = canonicalize(trimmed)
        else:
            canon = format_skill_display(trimmed)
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


def _skill_name_in_text(skill_name: str, text: str) -> bool:
    """Return True if a skill name appears as a distinct token in text."""
    clean = skill_name.strip()
    if not clean:
        return False
    if clean == "R":
        return bool(re.search(r"(?<![A-Za-z0-9_])R(?![A-Za-z0-9_])", text))
    return bool(
        re.search(
            rf"(?<![A-Za-z0-9_+#.]){re.escape(clean)}(?![A-Za-z0-9_+#.])",
            text,
            flags=re.IGNORECASE,
        )
    )


def _skill_matches_text(skill: SkillCount, text: str) -> bool:
    """Return True if a canonical skill or any of its variants appears as a token in text."""
    return any(_skill_name_in_text(term, text) for term in (skill.canonical, *skill.variants))


def _enforce_salary_band(merged: MergedAnalysis) -> SalaryBand:
    """Derive recommendations.salary_band deterministically from p25 and p75."""
    comp = merged.compensation
    if comp.n_disclosed == 0:
        return SalaryBand(currency=comp.currency)
    if comp.annual_p25 is not None and comp.annual_p75 is not None:
        return SalaryBand(min=comp.annual_p25, max=comp.annual_p75, currency=comp.currency)
    return SalaryBand(min=comp.annual_min, max=comp.annual_max, currency=comp.currency)


def _clean_whole_decimals(text: str) -> str:
    """Strip trailing .0 on standalone salary/count numbers while preserving percentages."""
    return re.sub(r"(?:^|(?<=[\s(\[-]))(\d[\d,]*)\.0\b(?!%)", r"\1", text)


def _fmt_prompt_num(val: float | None) -> str:
    """Format numeric stats cleanly for prompts without ugly trailing .0."""
    if val is None:
        return "unavailable"
    if val == int(val):
        return f"{int(val):,}"
    return f"{val:,.2f}".rstrip("0").rstrip(".")


def _validate_insights_common(
    insights: Sequence[Insight],
    valid_ids: set[str],
    *,
    require_exact_len: bool,
    non_empty_corpus: bool,
) -> list[Insight]:
    """Validate insight evidence IDs, digit rules, and confidence downgrade reasons."""
    fixed: list[Insight] = []
    for ins in insights:
        if require_exact_len and len(ins.posting_ids) != ins.n_postings:
            raise ValueError(
                f"Insight len(posting_ids)={len(ins.posting_ids)} "
                f"must equal n_postings={ins.n_postings}."
            )
        if non_empty_corpus and ins.n_postings == 0:
            raise ValueError("Insights on a non-empty corpus cannot have n_postings == 0.")
        if re.search(r"\d", ins.text) and not ins.posting_ids:
            raise ValueError("Numeric insight text must carry non-empty posting_ids.")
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
        fixed.append(_clamp_insight(ins))
    return fixed


def validate_draft(
    draft_or_brief: BriefDraft | MarketBrief,
    *,
    known_ids: set[str],
    merged: MergedAnalysis | None = None,
) -> BriefDraft | MarketBrief:
    """Public validator checking exact id lengths, numeric evidence, known_ids, and bounds."""
    n_sent = _count_sentences(draft_or_brief.summary)
    if not (2 <= n_sent <= 3):
        raise ValueError(f"Summary must be 2 to 3 sentences, got {n_sent}.")
    non_empty = (merged.total_postings > 0) if merged is not None else bool(known_ids)
    fixed = _validate_insights_common(
        draft_or_brief.insights,
        known_ids,
        require_exact_len=True,
        non_empty_corpus=non_empty,
    )
    return draft_or_brief.model_copy(update={"insights": fixed})


def _validate_draft(draft: BriefDraft, valid_ids: set[str], merged: MergedAnalysis) -> BriefDraft:
    """Validate summary length, evidence IDs, confidence downgrades, and thin-data guards."""
    n_sent = _count_sentences(draft.summary)
    if not (2 <= n_sent <= 3):
        raise ValueError(f"Summary must be 2 to 3 sentences, got {n_sent}.")

    fixed_insights = _validate_insights_common(
        draft.insights,
        valid_ids,
        require_exact_len=False,
        non_empty_corpus=merged.total_postings > 0,
    )
    outlook: OutlookLevel = "Hard to fill" if merged.total_postings <= 3 else draft.outlook
    rec = draft.recommendations.model_copy(
        update={
            "lead_skills": _canonicalize_lead_skills(
                draft.recommendations.lead_skills,
                merged.skills,
                target_role=draft.recommendations.title,
            ),
            "salary_band": _enforce_salary_band(merged),
        }
    )
    return draft.model_copy(
        update={"insights": fixed_insights, "outlook": outlook, "recommendations": rec}
    )


def _format_comp_insight_text(merged: MergedAnalysis) -> str:
    """Format deterministic compensation text with p25, median, p75, and disclosure share %."""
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
            f"Disclosed: {comp.n_disclosed} of {denom} ({pct:.1f}%): "
            f"25th percentile {comp.annual_p25:,.0f} {comp.currency}, "
            f"Median {comp.annual_median:,.0f} {comp.currency}, "
            f"75th percentile {comp.annual_p75:,.0f} {comp.currency}."
        )
    return (
        f"Disclosed: 0 of {denom} (0.0%); 25th percentile, Median, and 75th percentile "
        f"annual pay in {comp.currency} are unavailable."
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
            and "median" in new_text.lower()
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
    tracked = [sk for sk in merged.skills if sk.posting_ids]
    matched = [sk for sk in tracked if _skill_matches_text(sk, ins.text)]
    if len(matched) == 1:
        sk = matched[0]
        return list(sk.posting_ids), len(sk.posting_ids)
    if len(matched) > 1:
        union_ids: list[str] = []
        seen_u: set[str] = set()
        for sk in matched:
            for pid in sk.posting_ids:
                if pid not in seen_u:
                    seen_u.add(pid)
                    union_ids.append(pid)
        return union_ids, len(union_ids)
    if tracked:
        lead = tracked[0]
        return list(lead.posting_ids), len(lead.posting_ids)
    return list(ins.posting_ids), len(ins.posting_ids) if ins.posting_ids else ins.n_postings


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
        if set(ins.posting_ids) == set(emp_match.posting_ids):
            return list(ins.posting_ids), len(ins.posting_ids)
        ids = list(emp_match.posting_ids)
        return ids, len(ids)
    if (
        merged.demand.recent_posting_ids
        and ins.n_postings == merged.demand.n_recent_7d
        and not total_mentioned
    ):
        if set(ins.posting_ids) == set(merged.demand.recent_posting_ids):
            return list(ins.posting_ids), len(ins.posting_ids)
        ids = list(merged.demand.recent_posting_ids)
        return ids, len(ids)
    if set(ins.posting_ids) == set(rel_ids):
        return list(ins.posting_ids), len(ins.posting_ids)
    return list(rel_ids), len(rel_ids)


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
    new_reason = ins.confidence_reason
    if is_fallback:
        new_conf = "Low"
    elif ins.dimension == "compensation" and merged.compensation.n_disclosed == 0:
        new_conf = "Low"
        new_reason = "Zero postings disclosed salary; insufficient pay evidence."
    elif (
        not was_downgraded
        and new_n != ins.n_postings
        and _CONF_RANK[new_conf] < _CONF_RANK[new_floor]
    ):
        new_conf = new_floor
        if new_reason and new_reason.startswith("Clamped from "):
            new_reason = None
    return _clamp_insight(
        ins.model_copy(
            update={
                "text": new_text,
                "posting_ids": new_ids,
                "n_postings": new_n,
                "confidence": new_conf,
                "confidence_reason": new_reason,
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
        n_back = len(comp_pids)
        comp_conf: ConfidenceLevel = (
            "Low" if (is_fallback or comp.n_disclosed == 0) else confidence_floor(n_back)
        )
        comp_reason = (
            "Zero postings disclosed salary; insufficient pay evidence."
            if (not is_fallback and comp.n_disclosed == 0)
            else reason_note
        )
        return Insight(
            text=_format_comp_insight_text(merged),
            confidence=comp_conf,
            confidence_reason=comp_reason,
            n_postings=n_back,
            posting_ids=comp_pids,
            dimension="compensation",
        )
    skill_candidates = [
        sk for sk in merged.skills if not is_role_title_skill(sk.canonical, req.role)
    ]
    chosen_skills = skill_candidates or list(merged.skills)
    if chosen_skills:
        lead = chosen_skills[0]
        sk_pids = list(lead.posting_ids or all_pids)
        n_sk = len(sk_pids)
        lead_disp = format_skill_display(lead.canonical)
        return Insight(
            text=f"{lead_disp} is the leading skill, appearing in {_plural(lead.n_postings)}.",
            confidence="Low" if is_fallback else confidence_floor(n_sk),
            confidence_reason=reason_note,
            n_postings=n_sk,
            posting_ids=sk_pids,
            dimension="skills",
        )
    return Insight(
        text=f"No recurring standardized technical skills matched across {n} postings.",
        confidence="Low" if is_fallback else confidence_floor(len(all_pids)),
        confidence_reason=reason_note,
        n_postings=len(all_pids),
        posting_ids=all_pids,
        dimension="skills",
    )


def split_skill_insights(
    insights: Sequence[Insight],
    skill_ids: dict[str, list[str]],
    *,
    is_fallback: bool = False,
) -> list[Insight]:
    """Split multi-skill insights one-per-skill and guarantee disjoint skill posting_ids."""
    used_skill_ids: set[str] = set()
    result: list[Insight] = []

    for ins in insights:
        if ins.dimension != "skills":
            result.append(ins)
            continue

        matched: list[tuple[str, list[str]]] = [
            (sk_name, list(dict.fromkeys(pids)))
            for sk_name, pids in skill_ids.items()
            if pids and _skill_name_in_text(sk_name, ins.text)
        ]
        if len(matched) >= 2:
            for sk_name, unique_pids in matched:
                cohort = [pid for pid in unique_pids if pid not in used_skill_ids]
                if not cohort:
                    continue
                used_skill_ids.update(cohort)
                n_cohort = len(cohort)
                conf: ConfidenceLevel = "Low" if is_fallback else confidence_floor(n_cohort)
                reason = (
                    "Deterministic fallback brief generated after structured validation failure."
                    if is_fallback
                    else None
                )
                txt = (
                    f"{sk_name} appears in {_plural(n_cohort)}."
                    if n_cohort == len(unique_pids)
                    else f"{sk_name} appears in {_plural(n_cohort, 'additional distinct posting')}."
                )
                result.append(
                    Insight(
                        text=txt,
                        confidence=conf,
                        confidence_reason=reason,
                        n_postings=n_cohort,
                        posting_ids=cohort,
                        dimension="skills",
                    )
                )
            continue

        target_name = matched[0][0] if len(matched) == 1 else None
        raw_pids = matched[0][1] if len(matched) == 1 else list(dict.fromkeys(ins.posting_ids))
        cohort = [pid for pid in raw_pids if pid not in used_skill_ids]
        if raw_pids and not cohort:
            continue
        used_skill_ids.update(cohort)
        n_cohort = len(cohort)
        txt = ins.text
        if raw_pids and n_cohort < len(raw_pids) and target_name:
            txt = f"{target_name} appears in {_plural(n_cohort, 'additional distinct posting')}."
        conf = "Low" if is_fallback else ins.confidence
        floor = confidence_floor(n_cohort)
        if not is_fallback and _CONF_RANK[conf] < _CONF_RANK[floor] and not ins.confidence_reason:
            conf = floor
        result.append(
            _clamp_insight(
                ins.model_copy(
                    update={
                        "text": txt,
                        "posting_ids": cohort,
                        "n_postings": n_cohort,
                        "confidence": conf,
                    }
                )
            )
        )

    return result


def _finalize_grounded_draft(
    draft: BriefDraft,
    req: HiringRequest,
    merged: MergedAnalysis,
    *,
    is_fallback: bool,
) -> BriefDraft:
    """Ground every insight's posting_ids and ensure demand/compensation/skills coverage."""
    skill_id_map: dict[str, list[str]] = {
        sk.canonical: list(sk.posting_ids)
        for sk in merged.skills
        if sk.posting_ids and not is_role_title_skill(sk.canonical, req.role)
    }
    if not skill_id_map:
        skill_id_map = {
            sk.canonical: list(sk.posting_ids) for sk in merged.skills if sk.posting_ids
        }
    split_insights = split_skill_insights(draft.insights, skill_id_map, is_fallback=is_fallback)
    grounded = [_ground_insight(ins, merged, is_fallback=is_fallback) for ins in split_insights]
    grounded = split_skill_insights(grounded, skill_id_map, is_fallback=is_fallback)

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
                draft.recommendations.lead_skills,
                merged.skills,
                target_role=draft.recommendations.title,
            ),
            "salary_band": _enforce_salary_band(merged),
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
    top_skills = _canonicalize_lead_skills(
        [s.canonical for s in merged.skills], merged.skills, target_role=req.role
    )[:5]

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
        annual_min=_fmt_prompt_num(comp.annual_min),
        annual_p25=_fmt_prompt_num(comp.annual_p25),
        annual_median=_fmt_prompt_num(comp.annual_median),
        annual_p75=_fmt_prompt_num(comp.annual_p75),
        annual_max=_fmt_prompt_num(comp.annual_max),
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


def collect_assumptions(raw_items: Sequence[str]) -> list[str]:
    """Suppress per-batch LLM boilerplate and return sorted, deduplicated assumptions."""
    deduped: dict[str, str] = {}
    for item in raw_items:
        clean = item.strip()
        if clean and not is_suppressed_assumption(clean) and clean.lower() not in deduped:
            deduped[clean.lower()] = clean
    return sorted(deduped.values())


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
    return collect_assumptions(raw_items)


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
            broaden_attempts=state.get("fetch_attempt", 0),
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


def _extract_comp_markdown_lines(brief: MarketBrief) -> list[str]:
    """Render p25, median, p75, and disclosure share lines for Markdown output."""
    band = brief.recommendations.salary_band
    curr = band.currency
    n_total = brief.run_notes.postings_analysed
    comp_ins = next((ins for ins in brief.insights if ins.dimension == "compensation"), None)

    if band.min is None and band.max is None:
        return [
            "  - 25th percentile: unavailable",
            "  - Median: unavailable",
            "  - 75th percentile: unavailable",
            f"  - Disclosed: 0 of {n_total} (0.0%)",
        ]

    p25_str = f"{band.min:,.0f} {curr}" if band.min is not None else "unavailable"
    p75_str = f"{band.max:,.0f} {curr}" if band.max is not None else "unavailable"

    med_val: float | None = None
    search_texts = [comp_ins.text if comp_ins else "", brief.summary]
    for txt in search_texts:
        match = re.search(r"\bmedian\b[^.\d\n]*([\d,]+(?:\.\d+)?)", txt, flags=re.IGNORECASE)
        if match:
            med_val = float(match.group(1).replace(",", ""))
            break
    if med_val is None and band.min is not None and band.max is not None and band.min == band.max:
        med_val = band.min
    med_str = f"{med_val:,.0f} {curr}" if med_val is not None else "unavailable"

    n_disclosed = 0
    if comp_ins is not None:
        dis_match = re.search(r"\bDisclosed:\s*(\d+)\s+of\s+\d+", comp_ins.text)
        n_disclosed = int(dis_match.group(1)) if dis_match else comp_ins.n_postings
    pct = (n_disclosed / n_total * 100.0) if n_total > 0 else 0.0
    return [
        f"  - 25th percentile: {p25_str}",
        f"  - Median: {med_str}",
        f"  - 75th percentile: {p75_str}",
        f"  - Disclosed: {n_disclosed} of {n_total} ({pct:.1f}%)",
    ]


def render_markdown(brief: MarketBrief) -> str:
    """Render MarketBrief to deterministic Markdown with spec section order."""
    lines: list[str] = [
        f"# Talent Market Scout Brief — {brief.recommendations.title}",
        "",
        "## Summary",
        _clean_whole_decimals(brief.summary),
        "",
        "## Insights",
        "High \u2014 strong, consistent evidence across many postings; safe to share",
        "Medium \u2014 partial or mixed evidence; share with a caveat",
        "Low \u2014 thin evidence; directional only",
        "",
    ]
    for ins in brief.insights:
        if ins.posting_ids:
            shown = ", ".join(ins.posting_ids[:10])
            remaining = len(ins.posting_ids) - 10
            ids_str = f"{shown} +{remaining} more" if remaining > 0 else shown
        else:
            ids_str = "none"
        reason_suffix = f" ({ins.confidence_reason})" if ins.confidence_reason else ""
        clean_ins_text = _clean_whole_decimals(ins.text)
        lines.append(
            f"- **[{ins.dimension.upper()} | {ins.confidence}{reason_suffix}]** "
            f"{clean_ins_text} _(n={ins.n_postings}; posting_ids: {ids_str})_"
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
            *_extract_comp_markdown_lines(brief),
            f"- **Lead Skills:** {skills_str}",
            "",
            "## Hiring Outlook",
            f"**{brief.outlook}** — {brief.outlook_reason}",
            "",
            "## Run Notes",
            f"- **Postings Analysed:** {rn.postings_analysed}",
            f"- **Retries:** {rn.retries}",
            f"- **Broaden Attempts:** {rn.broaden_attempts}",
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
