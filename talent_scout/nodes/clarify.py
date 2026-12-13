"""Clarity assessment and human-in-the-loop clarify interrupt node."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from talent_scout.llm import get_chat_model, invoke_structured, load_prompt
from talent_scout.logging import get_logger, set_log_context
from talent_scout.schemas import QA, ClarityVerdict, HiringRequest, PlanDecision, SearchPlan
from talent_scout.state import ScoutState
from talent_scout.tools.jobs_api import infer_country

CLARITY_PROMPT: str = load_prompt("clarity.md")

_DEFAULT_PRE_INTERRUPT_HOOK: Callable[[str, int, list[str]], None] | None = None
_EMITTED_CLARIFY_KEYS: set[tuple[str, int]] = set()

_VAGUE_ANSWERS: set[str] = {
    "not sure",
    "unsure",
    "idk",
    "i don't know",
    "i dont know",
    "whatever",
    "whatever works",
    "anything",
    "any",
    "up to you",
    "you decide",
    "same",
    "na",
    "n/a",
    "none",
    "maybe",
    "?",
}


def clear_idempotency_registry() -> None:
    """Clear recorded pre-interrupt side-effect keys (used between isolated test runs)."""
    _EMITTED_CLARIFY_KEYS.clear()


def _effect_key(run_id: str, attempt: int) -> str:
    """Return canonical state marker key for recorded_effects."""
    return f"clarify:{run_id}:attempt={attempt}"


def _emit_pre_interrupt_once(
    run_id: str,
    attempt: int,
    questions: list[str],
    hook: Callable[[str, int, list[str]], None] | None,
    recorded_effects: set[str] | None = None,
) -> None:
    """Run any pre-interrupt side effect at most once per (run_id, attempt)."""
    key = (run_id, attempt)
    marker = _effect_key(run_id, attempt)
    if key in _EMITTED_CLARIFY_KEYS or (recorded_effects and marker in recorded_effects):
        _EMITTED_CLARIFY_KEYS.add(key)
        return
    _EMITTED_CLARIFY_KEYS.add(key)
    target = hook if hook is not None else _DEFAULT_PRE_INTERRUPT_HOOK
    if target is not None:
        target(run_id, attempt, questions)


def _fallback_clarity_verdict(request: HiringRequest) -> ClarityVerdict:
    """Treat failed structured clarity checks as unclear with targeted questions."""
    questions: list[str] = []
    if len(request.role.split()) <= 1:
        questions.append(
            f"Which specific discipline or specialty for '{request.role}' are you hiring for?"
        )
    if not request.location or request.country is None:
        questions.append(
            "Which specific city and country should the search target "
            "(for example, Bengaluru/India or Austin/US)?"
        )
    if not questions:
        questions.append(
            f"Could you confirm the target seniority and city scope for '{request.role}' "
            f"in '{request.location}'?"
        )
    return ClarityVerdict(
        is_clear=False,
        questions=questions[:3],
        ambiguity="Request requires explicit discipline or geographic confirmation.",
    )


def _extract_answers(payload: Any) -> list[str]:
    """Normalize resume payload into a list of answer strings."""
    if isinstance(payload, dict):
        if isinstance(payload.get("answers"), list):
            return [str(a).strip() for a in payload["answers"]]
        if "answer" in payload:
            return [str(payload["answer"]).strip()]
    if isinstance(payload, list):
        return [str(a).strip() for a in payload]
    if payload is None:
        return []
    return [str(payload).strip()]


def _is_vague_response(answers: list[str]) -> bool:
    """Return True if all supplied answers are empty or non-committal."""
    if not answers:
        return True
    non_empty = [a for a in answers if a.strip()]
    if not non_empty:
        return True
    return all(
        a.strip().lower().rstrip(".!") in _VAGUE_ANSWERS or len(a.strip()) < 2 for a in non_empty
    )


def _apply_answers_to_request(
    request: HiringRequest,
    questions: list[str],
    answers: list[str],
) -> tuple[HiringRequest, list[str]]:
    """Derive updated HiringRequest fields and record any assumptions."""
    role = request.role
    location = request.location
    country = request.country
    seniority = request.seniority
    work_mode = request.work_mode
    notes = request.notes
    assumptions: list[str] = []

    for question, answer in zip(questions, answers, strict=False):
        q_low = question.lower()
        ans = answer.strip()
        ans_low = ans.lower().rstrip(".!")
        if not ans or ans_low in _VAGUE_ANSWERS:
            continue
        if ans_low in ("yes", "no"):
            if "remote" in q_low and ans_low == "yes":
                work_mode = "remote"
            elif "onsite" in q_low and ans_low == "yes":
                work_mode = "onsite"
            elif "hybrid" in q_low and ans_low == "yes":
                work_mode = "hybrid"
            else:
                notes = f"{notes}; {ans}".strip("; ") if notes else ans
            continue
        if "note" in q_low or "additional" in q_low:
            notes = f"{notes}; {ans}".strip("; ") if notes else ans
        elif any(
            tok in q_low
            for tok in ("discipline", "specialty", "role", "title", "field", "focus area", "track")
        ):
            role = (
                ans if (len(ans.split()) >= 2 or role.lower() in ans.lower()) else f"{ans} {role}"
            )
        elif any(
            tok in q_low
            for tok in (
                "city",
                "state",
                "location",
                "country",
                "metro",
                "region",
                "where",
                "area",
                "geography",
                "market",
                "jurisdiction",
            )
        ):
            location = ans
            inferred = infer_country(ans)
            if inferred is not None:
                country = inferred
        elif "seniority" in q_low or "level" in q_low:
            seniority = ans
        elif any(tok in q_low for tok in ("remote", "onsite", "hybrid", "mode")):
            low_ans = ans.lower()
            if low_ans in ("remote", "onsite", "hybrid", "any"):
                work_mode = low_ans  # type: ignore[assignment]
        else:
            notes = f"{notes}; {ans}".strip("; ") if notes else ans

    updated = request.model_copy(
        update={
            "role": role,
            "location": location,
            "country": country,
            "seniority": seniority,
            "work_mode": work_mode,
            "notes": notes,
        }
    )
    return updated, assumptions


def assess_clarity(state: ScoutState, config: RunnableConfig) -> dict[str, Any]:
    """Assess whether the request has clear role and location or needs clarification."""
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="assess_clarity")
    logger = get_logger("assess_clarity", run_id=run_id)
    req = state["request"]

    cfg_dict = config.get("configurable") or {}
    llm = cfg_dict.get("llm") or get_chat_model()
    prompt_text = CLARITY_PROMPT.format(
        role=req.role,
        location=req.location or "unspecified",
        seniority=req.seniority or "unspecified",
        work_mode=req.work_mode or "unspecified",
        currency=req.currency or "unspecified",
        country=req.country or "unknown",
        notes=req.notes or "none",
        prior_clarifications=len(state.get("clarifications", [])),
    )
    verdict, retries = invoke_structured(
        llm,
        ClarityVerdict,
        [
            SystemMessage(content="You evaluate hiring request specificity."),
            HumanMessage(content=prompt_text),
        ],
        fallback_fn=lambda: _fallback_clarity_verdict(req),
        run_id=run_id,
        node="assess_clarity",
    )

    if (not req.location or (req.country is None and infer_country(req.location) is None)) and (
        verdict.is_clear
    ):
        verdict = ClarityVerdict(
            is_clear=False,
            questions=[
                "Which city and country should we search for this role "
                "(e.g., Bengaluru/India, Austin/US, or London/UK)?"
            ],
            ambiguity="Location could not be mapped to a supported jobs API country.",
        )

    logger.info(
        "Clarity verdict: is_clear=%s questions=%d", verdict.is_clear, len(verdict.questions)
    )
    return {
        "clarity": verdict,
        "fetch_retries": retries,
        "run_notes": [f"assess_clarity: is_clear={verdict.is_clear}"],
    }


def _handle_vague_reask(
    run_id: str,
    questions: list[str],
    updated_req: HiringRequest,
    on_pre_interrupt: Callable[[str, int, list[str]], None] | None,
    recorded_effects: set[str] | None = None,
) -> tuple[QA, HiringRequest, list[str], list[str]]:
    """Ask one follow-up question when the first answer set is vague."""
    reask = [f"Please specify a concrete option for: {questions[0]}"]
    _emit_pre_interrupt_once(run_id, 2, reask, on_pre_interrupt, recorded_effects)
    payload_2 = interrupt(
        {
            "pause_type": "clarify",
            "questions": reask,
            "ambiguity": "Initial clarification answer was vague; one follow-up permitted.",
            "asked_at": datetime.now(UTC).isoformat(),
            "attempt": 2,
        }
    )
    answers_2 = _extract_answers(payload_2)
    qa_2 = QA(question=reask[0], answer=answers_2[0] if answers_2 else "", attempt=2)
    if _is_vague_response(answers_2):
        assumption = (
            f"Proceeded with broad default scope for '{updated_req.role}' in "
            f"'{updated_req.location or 'India'}' after vague clarification answers."
        )
        if updated_req.country is None:
            updated_req = updated_req.model_copy(
                update={"location": updated_req.location or "India", "country": "in"}
            )
        return qa_2, updated_req, [assumption], [f"clarify: assumption recorded — {assumption}"]

    resolved_req, more_assumptions = _apply_answers_to_request(updated_req, reask, answers_2)
    return qa_2, resolved_req, more_assumptions, ["clarify: resolved ambiguity on follow-up"]


def clarify(
    state: ScoutState,
    config: RunnableConfig,
    *,
    on_pre_interrupt: Callable[[str, int, list[str]], None] | None = None,
) -> dict[str, Any]:
    """Pause via interrupt() to collect missing details with idempotent side effects."""
    del config
    clarity = state.get("clarity")
    if clarity is not None and clarity.is_clear:
        return {}

    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="clarify")
    questions = (
        list(clarity.questions)
        if clarity
        else _fallback_clarity_verdict(state["request"]).questions
    )
    ambiguity = clarity.ambiguity if clarity else "Underspecified request."

    recorded_effects = set(state.get("recorded_effects", set()))
    _emit_pre_interrupt_once(run_id, 1, questions, on_pre_interrupt, recorded_effects)
    payload_1 = interrupt(
        {
            "pause_type": "clarify",
            "questions": questions,
            "ambiguity": ambiguity,
            "asked_at": datetime.now(UTC).isoformat(),
            "attempt": 1,
        }
    )
    answers_1 = _extract_answers(payload_1)
    qas = [
        QA(question=q, answer=answers_1[i] if i < len(answers_1) else "", attempt=1)
        for i, q in enumerate(questions)
    ]
    updated_req, assumptions = _apply_answers_to_request(state["request"], questions, answers_1)
    notes = [f"clarify: received {len(answers_1)} initial answer(s)"]
    attempts = 1
    new_effects = {_effect_key(run_id, 1)}

    if _is_vague_response(answers_1):
        attempts = 2
        qa_2, updated_req, more_assumptions, more_notes = _handle_vague_reask(
            run_id, questions, updated_req, on_pre_interrupt, recorded_effects
        )
        qas.append(qa_2)
        assumptions.extend(more_assumptions)
        notes.extend(more_notes)
        new_effects.add(_effect_key(run_id, 2))

    return {
        "clarifications": qas,
        "clarify_attempts": attempts,
        "recorded_effects": new_effects,
        "request": updated_req,
        "assumptions": assumptions,
        "run_notes": notes,
    }


def _parse_plan_decision(payload: Any, current_plan: SearchPlan) -> PlanDecision:
    """Normalize interrupt resume payload at approve_plan into a PlanDecision."""
    if payload is True:
        return PlanDecision(approved=True)
    if isinstance(payload, dict):
        if payload.get("action") == "approve":
            return PlanDecision(approved=True, comment=str(payload.get("comment") or ""))
        edited_raw = payload.get("edited_plan")
        edited_plan: SearchPlan | None = None
        if isinstance(edited_raw, SearchPlan):
            edited_plan = edited_raw
        elif isinstance(edited_raw, dict):
            merged = {**current_plan.model_dump(), **edited_raw}
            edited_plan = SearchPlan.model_validate(merged)
        return PlanDecision(
            approved=bool(payload.get("approved", edited_plan is None)),
            edited_plan=edited_plan,
            comment=str(payload.get("comment") or ""),
        )
    return PlanDecision(approved=False, comment=str(payload or ""))


def approve_plan(state: ScoutState, config: RunnableConfig) -> dict[str, Any]:
    """Pause via interrupt() so the user can approve or edit the SearchPlan."""
    del config
    run_id = state.get("run_id", "-")
    set_log_context(run_id=run_id, node="approve_plan")
    plan = state["plan"]

    payload = interrupt(
        {
            "pause_type": "plan_approval",
            "plan": plan.model_dump(),
            "instructions": "Approve the search plan or supply edited_plan fields.",
        }
    )
    decision = _parse_plan_decision(payload, plan)
    if decision.approved and decision.edited_plan is None:
        return {"plan_approved": True, "run_notes": ["approve_plan: plan approved by user"]}

    updated_plan = decision.edited_plan if decision.edited_plan is not None else plan
    note = (
        f"approve_plan: edits requested ({decision.comment})"
        if decision.comment
        else "approve_plan: user supplied edited plan; re-entering plan_search"
    )
    return {
        "plan": updated_plan,
        "plan_approved": False,
        "run_notes": [note],
    }
