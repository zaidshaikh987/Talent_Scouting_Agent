"""Gather nodes: fetch_postings, dedupe_normalize, and assess_sufficiency."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from contextlib import nullcontext
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

from talent_scout.config import MAX_BROADEN, MAX_POSTINGS, SUFFICIENCY_THRESHOLD
from talent_scout.llm import get_chat_model
from talent_scout.logging import get_logger, set_log_context
from talent_scout.schemas import (
    DroppedPosting,
    NormalizedPosting,
    RawPosting,
    SearchPlan,
    SufficiencyVerdict,
)
from talent_scout.state import ScoutState
from talent_scout.tools.jobs_api import (
    AdzunaClient,
    bind_jobs_tool,
    collect_fetch_results,
    fetch_jobs,
    infer_country,
    use_jobs_client,
)
from talent_scout.tools.salary import normalize_posting_salary
from talent_scout.tools.skills import extract_skills


def _norm_text(text: str) -> str:
    """Normalize whitespace, casing, and trailing slashes for stable fingerprinting."""
    no_trailing_slash = re.sub(r"/+(?=\s|$)", "", text.lower())
    return " ".join(no_trailing_slash.split())


def _salary_bucket(posting: RawPosting) -> str:
    s_min = (
        int(round(posting.salary_min / 5000.0) * 5000) if posting.salary_min is not None else "na"
    )
    s_max = (
        int(round(posting.salary_max / 5000.0) * 5000) if posting.salary_max is not None else "na"
    )
    return f"{s_min}-{s_max}"


def compute_fingerprint(posting: RawPosting) -> str:
    """Compute SHA-1 fingerprint from normalized title, company, location, salary, and snippet."""
    parts = [
        _norm_text(posting.title),
        _norm_text(posting.company),
        _norm_text(posting.location),
        _salary_bucket(posting),
        _norm_text(posting.description)[:120],
    ]
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()


def _plan_tool_prompt(plan: SearchPlan) -> list[Any]:
    return [
        SystemMessage(
            content=(
                "You decide which fetch_jobs tool calls to execute for a hiring market search. "
                "Emit one or more fetch_jobs calls covering the title variants, location, "
                "country, and recency window."
            )
        ),
        HumanMessage(
            content=(
                f"Title variants: {', '.join(plan.title_variants)}\n"
                f"Location: {plan.location}\n"
                f"Country: {plan.country}\n"
                f"Days old: {plan.days_old}\n"
                f"Target postings: {plan.target_count}"
            )
        ),
    ]


MAX_MODEL_TOOL_CALLS: int = 8


async def _run_model_tool_calls(
    plan: SearchPlan, tool_calls: list[dict[str, Any]]
) -> list[RawPosting]:
    """Execute bounded, deduplicated model fetch_jobs calls, falling back if none emitted."""
    calls = [c for c in tool_calls if c.get("name") == "fetch_jobs"][:MAX_MODEL_TOOL_CALLS]
    if not calls:
        calls = [
            {
                "name": "fetch_jobs",
                "args": {
                    "what": plan.title_variants[0],
                    "where": plan.location,
                    "country": plan.country,
                    "days_old": plan.days_old,
                    "page": 1,
                },
            }
        ]
    collected: list[RawPosting] = []
    for call in calls:
        args = dict(call.get("args") or {})
        raw_country = str(args.get("country") or plan.country).strip().lower()
        country = infer_country(raw_country) or (
            raw_country if len(raw_country) == 2 else plan.country
        )
        try:
            days_old = max(1, min(int(args.get("days_old") or plan.days_old), 365))
        except (ValueError, TypeError):
            days_old = plan.days_old
        try:
            page = max(1, min(int(args.get("page") or 1), 100))
        except (ValueError, TypeError):
            page = 1
        norm_args: dict[str, Any] = {
            "what": str(args.get("what") or plan.title_variants[0]).strip(),
            "where": str(args.get("where") or plan.location).strip(),
            "country": country,
            "days_old": days_old,
            "page": page,
        }
        postings = await fetch_jobs.ainvoke(norm_args)
        collected.extend(postings)
        if len(collected) >= plan.target_count:
            break
    return collected


async def fetch_postings(state: ScoutState, config: RunnableConfig) -> dict[str, Any]:
    """Use LLM-bound fetch_jobs tool to fetch raw job postings."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="fetch_postings")
    logger = get_logger("fetch_postings", run_id=run_id)
    plan = state["plan"]

    cfg_dict = config.get("configurable") or {}
    llm = cfg_dict.get("llm") or get_chat_model()
    bound = bind_jobs_tool(llm)
    ai_msg = bound.invoke(_plan_tool_prompt(plan))
    tool_calls = list(getattr(ai_msg, "tool_calls", []) or [])

    injected_client = cfg_dict.get("jobs_client")
    client_cm = injected_client if injected_client is not None else AdzunaClient()
    async with client_cm as client, use_jobs_client(client):
        with collect_fetch_results() as results, nullcontext():
            collected = await _run_model_tool_calls(plan, tool_calls)

    retries = sum(r.retries for r in results)
    reasons = [r.reason for r in results if r.exhausted and r.reason]
    exhausted = any(r.exhausted for r in results)
    notes = [
        f"fetch_postings: attempt={state.get('fetch_attempt', 0)} calls={len(tool_calls)} "
        f"fetched={len(collected)}"
    ]
    if reasons:
        notes.append(f"fetch_postings: partial/degraded fetch — {'; '.join(reasons)}")
    logger.info(notes[0])
    return {
        "raw_postings": collected,
        "fetch_retries": retries,
        "api_exhausted": exhausted,
        "run_notes": notes,
    }


_OFF_ROLE_GENERAL_RE = re.compile(
    r"\b(?:tgt|pgt|prt|school\s+teacher|branch\s+manager|hair\s*&\s*skin|clinics?|"
    r"salon|telecaller|accountant|receptionist|cashier|pharmacist|dentist|nurse)\b",
    flags=re.IGNORECASE,
)
_OFF_ROLE_INDUSTRIAL_RE = re.compile(
    r"\b(?:dcs|scada|plc|sis\s+engineering|field\s+service|residential\s+engineer|"
    r"deputy\s+manager\s*-\s*quality|plant\s+commissioning|hardware\s+design)\b",
    flags=re.IGNORECASE,
)
_INDUSTRIAL_REQUEST_RE = re.compile(
    r"\b(?:hardware|embedded|firmware|electrical|electronic|mechanical|civil|"
    r"quality|manufacturing|plant|automation|instrumentation|control)\b",
    flags=re.IGNORECASE,
)


def _is_relevant_to_role(
    raw: RawPosting,
    target_role: str,
    variants: Sequence[str],
) -> bool:
    """Reject clear off-discipline noise (e.g. teachers or DCS plant leads in data roles)."""
    role_ctx = f"{target_role} {' '.join(variants)}".lower()
    if not role_ctx.strip():
        return True

    title_low = raw.title.lower()
    blob_low = f"{raw.title} {raw.description[:400]}".lower()

    general_match = _OFF_ROLE_GENERAL_RE.search(blob_low)
    if general_match and general_match.group(0).lower() not in role_ctx:
        return False

    if not _INDUSTRIAL_REQUEST_RE.search(role_ctx):
        ind_match = _OFF_ROLE_INDUSTRIAL_RE.search(blob_low)
        if ind_match and ind_match.group(0).lower() not in role_ctx:
            return False

    specialized_tech = any(
        tok in role_ctx
        for tok in ("data scientist", "data science", "machine learning", "mlops", "rust", "devops")
    )
    if not specialized_tech:
        return True
    is_unrelated = ("teacher" in title_low) or ("clinic" in blob_low and "health" not in role_ctx)
    return not is_unrelated


def dedupe_normalize(state: ScoutState) -> dict[str, Any]:
    """Deduplicate raw postings by fingerprint, drop off-role noise, and normalize fields."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="dedupe_normalize")
    plan = state.get("plan")
    req = state.get("request")
    target_role = req.role if req else ""
    variants = list(plan.title_variants) if plan else []
    check_relevance = bool(target_role or variants)
    target_currency = plan.target_currency if plan else "INR"
    default_src = "USD" if plan and plan.country == "us" else target_currency

    local_seen = set(state.get("seen_fingerprints", set()))
    new_fps: set[str] = set()
    normalized: list[NormalizedPosting] = []
    dropped: list[DroppedPosting] = []
    assumptions: list[str] = []

    for raw in state.get("raw_postings", []):
        fp = compute_fingerprint(raw)
        if fp in local_seen:
            dropped.append(DroppedPosting(fingerprint=fp, reason="duplicate"))
            continue
        local_seen.add(fp)
        new_fps.add(fp)
        if check_relevance and not _is_relevant_to_role(raw, target_role, variants):
            dropped.append(DroppedPosting(fingerprint=fp, reason="off-role / unrelated discipline"))
            continue
        salary = normalize_posting_salary(
            raw, target_currency=target_currency, default_source_currency=default_src
        )
        assumptions.extend(salary.assumptions)
        skills, variants_map = extract_skills(f"{raw.title}\n{raw.description}")
        normalized.append(
            NormalizedPosting(
                id=raw.id,
                fingerprint=fp,
                title=raw.title,
                company=raw.company,
                location=raw.location,
                description=raw.description,
                created_at=raw.created_at,
                salary=salary,
                skills=skills,
                skill_variants=variants_map,
                redirect_url=raw.redirect_url,
            )
        )

    notes = [f"dedupe_normalize: kept={len(normalized)}, dropped_dup={len(dropped)}"]
    if normalized:
        assumptions.append(
            "Adzuna job descriptions are truncated snippets; extracted skill counts reflect "
            "explicit mentions in titles and snippets."
        )
    if len(normalized) > MAX_POSTINGS:
        cap_msg = f"Capped postings at MAX_POSTINGS={MAX_POSTINGS} sorted newest-first."
        notes.append(f"dedupe_normalize: {cap_msg}")
        assumptions.append(cap_msg)

    return {
        "postings": normalized,
        "seen_fingerprints": new_fps,
        "dropped_records": dropped,
        "assumptions": assumptions,
        "run_notes": notes,
    }


def assess_sufficiency(state: ScoutState) -> dict[str, Any]:
    """Check whether enough normalized postings were gathered or broadening is needed."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="assess_sufficiency")
    logger = get_logger("assess_sufficiency", run_id=run_id)

    n_postings = len(state.get("postings", []))
    attempt = state.get("fetch_attempt", 0)
    is_sufficient = n_postings >= SUFFICIENCY_THRESHOLD
    assumptions: list[str] = []

    if is_sufficient:
        reason = f"Collected {n_postings} postings (>= threshold {SUFFICIENCY_THRESHOLD})."
        notes = [f"assess_sufficiency: {reason}"]
    elif attempt < MAX_BROADEN:
        reason = (
            f"Collected {n_postings} postings (< threshold {SUFFICIENCY_THRESHOLD}); "
            f"broadening attempt {attempt + 1}/{MAX_BROADEN}."
        )
        notes = [f"assess_sufficiency: {reason}"]
    else:
        reason = (
            f"Thin evidence: collected {n_postings} postings after {MAX_BROADEN} broadening "
            "attempts; proceeding with available data."
        )
        notes = [f"assess_sufficiency: {reason}"]
        assumptions.append(reason)
        if n_postings == 0:
            zero_note = (
                "assess_sufficiency: thin evidence (0 postings returned); "
                "default outlook Hard to fill."
            )
            notes.append(zero_note)
            assumptions.append("Zero postings found; market classified as Hard to fill.")

    verdict = SufficiencyVerdict(
        is_sufficient=is_sufficient,
        n_postings=n_postings,
        threshold=SUFFICIENCY_THRESHOLD,
        reason=reason,
    )
    logger.info(reason)
    return {
        "sufficiency": verdict,
        "assumptions": assumptions,
        "run_notes": notes,
    }
