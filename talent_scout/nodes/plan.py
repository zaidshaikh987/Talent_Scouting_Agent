"""Search planning and broadening nodes: plan_search and broaden."""

from __future__ import annotations

import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

from talent_scout.config import MAX_BROADEN, MAX_POSTINGS, get_settings
from talent_scout.llm import get_chat_model, invoke_structured, load_prompt
from talent_scout.logging import get_logger, set_log_context
from talent_scout.schemas import HiringRequest, SearchPlan
from talent_scout.state import ScoutState
from talent_scout.tools.jobs_api import infer_country, infer_currency_for_country

PLAN_PROMPT: str = load_prompt("plan.md")


def _ensure_min_variants(variants: list[str], role: str) -> list[str]:
    """Ensure at least two non-empty distinct title variants."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in [*variants, role]:
        norm = item.strip()
        if norm and norm.lower() not in seen:
            seen.add(norm.lower())
            cleaned.append(norm)
    if len(cleaned) < 2:
        stripped = re.sub(
            r"^(senior|sr\.?|junior|jr\.?|lead|principal|staff)\s+", "", role, flags=re.I
        )
        alt = stripped.strip() if stripped.strip().lower() != role.lower() else f"Senior {role}"
        if alt.lower() not in seen:
            cleaned.append(alt)
    if len(cleaned) < 2:
        cleaned.append(f"{role} Specialist")
    return cleaned[:5]


def _fallback_search_plan(request: HiringRequest, prior: SearchPlan | None) -> SearchPlan:
    """Build a valid deterministic SearchPlan if structured generation fails twice."""
    if prior is not None:
        return prior.model_copy(
            update={
                "title_variants": _ensure_min_variants(prior.title_variants, request.role),
                "target_count": min(prior.target_count, MAX_POSTINGS),
            }
        )
    settings = get_settings()
    country = (
        request.country
        or (infer_country(request.location) if request.location else None)
        or settings.default_country
    )
    currency = request.currency or infer_currency_for_country(country, settings.target_currency)
    return SearchPlan(
        title_variants=_ensure_min_variants([], request.role),
        location=request.location or "India",
        country=country,
        days_old=30,
        target_count=min(80, MAX_POSTINGS),
        target_currency=currency,
    )


def plan_search(state: ScoutState, config: RunnableConfig) -> dict[str, Any]:
    """Draft or update a SearchPlan from the clarified request and any user edits."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="plan_search")
    logger = get_logger("plan_search", run_id=run_id)
    req = state["request"]
    prior_plan = state.get("plan")
    is_replan = prior_plan is not None and state.get("plan_approved") is False

    edit_ctx = prior_plan.model_dump_json() if is_replan and prior_plan is not None else "none"
    qa_ctx = (
        "; ".join(f"{q.question} -> {q.answer}" for q in state.get("clarifications", [])) or "none"
    )

    cfg_dict = config.get("configurable") or {}
    llm = cfg_dict.get("llm") or get_chat_model()
    prompt_text = PLAN_PROMPT.format(
        role=req.role,
        location=req.location or "India",
        country=req.country or get_settings().default_country,
        seniority=req.seniority or "unspecified",
        work_mode=req.work_mode or "unspecified",
        currency=req.currency or get_settings().target_currency,
        clarifications=qa_ctx,
        edit_context=edit_ctx,
    )
    plan, retries = invoke_structured(
        llm,
        SearchPlan,
        [
            SystemMessage(content="You generate bounded job-market search plans."),
            HumanMessage(content=prompt_text),
        ],
        fallback_fn=lambda: _fallback_search_plan(req, prior_plan),
        run_id=run_id,
        node="plan_search",
    )

    normalized_plan = plan.model_copy(
        update={
            "title_variants": _ensure_min_variants(plan.title_variants, req.role),
            "target_count": min(plan.target_count, MAX_POSTINGS),
            "broaden_history": prior_plan.broaden_history if prior_plan else plan.broaden_history,
        }
    )
    note = (
        f"plan_search: replanned with variants={normalized_plan.title_variants}, "
        f"days_old={normalized_plan.days_old}"
        if is_replan
        else f"plan_search: drafted variants={normalized_plan.title_variants}, "
        f"days_old={normalized_plan.days_old}"
    )
    logger.info(note)
    return {
        "plan": normalized_plan,
        "plan_approved": False,
        "fetch_retries": retries,
        "run_notes": [note],
    }


_GENERIC_ROLE_SUFFIXES: set[str] = {
    "engineer",
    "developer",
    "scientist",
    "analyst",
    "manager",
    "consultant",
    "architect",
    "specialist",
    "lead",
    "director",
    "coordinator",
    "intern",
    "administrator",
    "officer",
    "associate",
    "technician",
    "teacher",
    "assistant",
}

_ADJACENT_ROLE_MAP: list[tuple[tuple[str, ...], list[str]]] = [
    (
        ("data scientist", "data science"),
        [
            "Data Scientist",
            "Machine Learning Engineer",
            "Data Analyst",
            "Analytics Engineer",
            "Applied Scientist",
        ],
    ),
    (
        ("machine learning", "ml engineer", "ai engineer"),
        ["Machine Learning Engineer", "AI Engineer", "Data Scientist", "MLOps Engineer"],
    ),
    (
        ("data analyst", "bi analyst", "business intelligence"),
        ["Data Analyst", "Business Intelligence Analyst", "Analytics Engineer", "BI Analyst"],
    ),
    (
        ("embedded rust", "rust developer", "rust engineer"),
        ["Embedded Rust Developer", "Rust Developer", "Embedded Systems Engineer"],
    ),
    (
        ("firmware engineer",),
        ["Firmware Engineer", "Embedded Engineer", "Embedded Software Engineer"],
    ),
    (
        ("devops", "site reliability", "sre"),
        ["DevOps Engineer", "Site Reliability Engineer", "Cloud Engineer", "Platform Engineer"],
    ),
    (
        ("software engineer", "software developer", "backend engineer", "full stack"),
        ["Software Engineer", "Backend Engineer", "Full Stack Engineer", "Software Developer"],
    ),
]


def _widen_titles(variants: list[str], role: str | None) -> list[str]:
    """Generate wider domain-preserving variants without truncating to generic suffixes."""
    widened = list(variants)
    seen = {v.lower() for v in widened}
    candidates: list[str] = []
    for title in [*variants, *([role] if role else [])]:
        stripped = re.sub(
            r"^(?:on-site|onsite|remote|hybrid|mid-level|mid|senior|sr\.?|junior|jr\.?|"
            r"lead|principal|staff|associate)\s+",
            "",
            title.strip(),
            flags=re.I,
        ).strip()
        # Strip a second stacked qualifier (e.g. "On-site Junior Data Scientist").
        stripped = re.sub(
            r"^(?:on-site|onsite|remote|hybrid|mid-level|mid|senior|sr\.?|junior|jr\.?|"
            r"lead|principal|staff|associate)\s+",
            "",
            stripped,
            flags=re.I,
        ).strip()
        if stripped and stripped.lower() not in _GENERIC_ROLE_SUFFIXES:
            candidates.append(stripped)
        words = stripped.split()
        if len(words) >= 3:
            two_word = " ".join(words[-2:])
            if two_word.lower() not in _GENERIC_ROLE_SUFFIXES:
                candidates.append(two_word)
        low_title = stripped.lower()
        for needles, adj_list in _ADJACENT_ROLE_MAP:
            if any(needle in low_title for needle in needles):
                candidates.extend(adj_list)
    for cand in candidates:
        if cand.lower() not in seen:
            seen.add(cand.lower())
            widened.append(cand)
    return _ensure_min_variants(widened, role or variants[0])[:5]


def broaden(state: ScoutState) -> dict[str, Any]:
    """Widen date window, titles, and location scope, incrementing fetch_attempt."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="broaden")
    logger = get_logger("broaden", run_id=run_id)

    plan = state["plan"]
    attempt = state.get("fetch_attempt", 0) + 1
    new_days = min(365, plan.days_old * 2)
    req = state.get("request")
    new_titles = _widen_titles(plan.title_variants, req.role if req else None)

    new_location = plan.location
    if attempt >= MAX_BROADEN and "," in plan.location:
        new_location = plan.location.split(",")[-1].strip() or plan.location

    summary = (
        f"attempt {attempt}/{MAX_BROADEN}: days_old {plan.days_old}->{new_days}, "
        f"location='{new_location}', titles={len(new_titles)}"
    )
    widened_plan = plan.model_copy(
        update={
            "days_old": new_days,
            "title_variants": new_titles,
            "location": new_location,
            "broaden_history": [*plan.broaden_history, summary],
        }
    )
    logger.info("Broadened search plan: %s", summary)
    return {
        "plan": widened_plan,
        "fetch_attempt": attempt,
        "run_notes": [f"broaden: {summary}"],
    }
