"""Output rendering and finalization nodes: JSON, Markdown, and file persistence."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig

from talent_scout.config import SAMPLES_DIR
from talent_scout.logging import get_logger, set_log_context
from talent_scout.schemas import MarketBrief
from talent_scout.state import ScoutState


def _clean_whole_decimals(text: str) -> str:
    """Strip trailing .0 on standalone salary/count numbers while preserving percentages."""
    return re.sub(r"(?:^|(?<=[\s(\[-]))(\d[\d,]*)\.0\b(?!%)", r"\1", text)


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
