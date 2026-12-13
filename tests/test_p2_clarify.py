"""Phase P2 tests (T-P2.1..T-P2.7): intake, clarity routing, interrupt/resume, idempotency."""

from __future__ import annotations

from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from pydantic import BaseModel, ValidationError

from talent_scout.errors import InvalidRequest
from talent_scout.graph import build_graph, route_clarity
from talent_scout.nodes import clarify as clarify_mod
from talent_scout.nodes.clarify import _extract_answers, _is_vague_response, clarify
from talent_scout.nodes.intake import intake
from talent_scout.schemas import ClarityVerdict, HiringRequest, SearchPlan
from talent_scout.state import new_thread_config
from talent_scout.tools.jobs_api import infer_country, infer_currency_for_country


class _FakeStructuredModel:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: int = 0

    def invoke(self, _messages: Any) -> Any:
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        resp = self._responses[idx]
        if isinstance(resp, Exception):
            raise resp
        return resp


class FakeChatModel:
    """Minimal fake chat model implementing with_structured_output."""

    def __init__(self, responses: list[Any]) -> None:
        self._responses = responses
        self.method_seen: str | None = None

    def with_structured_output(
        self, schema: type[BaseModel], *, method: str = "json_schema"
    ) -> _FakeStructuredModel:
        self.method_seen = method
        if schema is SearchPlan:
            return _FakeStructuredModel(
                [
                    SearchPlan(
                        title_variants=["Data Analyst", "BI Analyst"],
                        location="Bangalore",
                        country="in",
                    )
                ]
            )
        return _FakeStructuredModel(self._responses)


def test_tp2_1_clear_request_skips_pause() -> None:
    graph = build_graph(checkpointer=MemorySaver())
    llm = FakeChatModel([ClarityVerdict(is_clear=True, questions=[], ambiguity="")])
    cfg = new_thread_config("clear-thread")
    cfg["configurable"]["llm"] = llm

    result = graph.invoke(
        {"raw_input": {"role": "Data Analyst", "location": "Bangalore"}},
        config=cfg,  # type: ignore[arg-type]
    )
    assert route_clarity(result) == "plan_search"
    # Clarify pause did not fire; graph proceeded cleanly to plan_search -> approve_plan pause.
    assert result.get("clarifications", []) == []
    assert result["__interrupt__"][0].value["pause_type"] == "plan_approval"
    assert result["request"].country == "in"
    assert llm.method_seen == "json_schema"


def test_tp2_2_and_3_ambiguous_request_pauses_once_and_persists_state() -> None:
    saver = MemorySaver()
    graph = build_graph(checkpointer=saver)
    verdict = ClarityVerdict(
        is_clear=False,
        questions=[
            "Which engineering discipline — software, civil, or mechanical?",
            "Should the search cover all of Texas or a specific city such as Austin?",
        ],
        ambiguity="Role discipline and state-level location scope are underspecified.",
    )
    llm = FakeChatModel([verdict])
    cfg = new_thread_config("ambig-thread")
    cfg["configurable"]["llm"] = llm

    paused = graph.invoke(
        {"raw_input": {"role": "Engineer", "location": "Texas"}},
        config=cfg,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in paused
    interrupts = paused["__interrupt__"]
    assert len(interrupts) == 1
    questions = interrupts[0].value["questions"]
    assert 1 <= len(questions) <= 3
    assert all(q.strip() for q in questions)
    assert any(
        word in " ".join(questions).lower()
        for word in ("discipline", "software", "city", "scope", "state")
    )

    snapshot = graph.get_state(cfg)  # type: ignore[arg-type]
    assert snapshot.values["request"].role == "Engineer"
    assert snapshot.values["clarity"].is_clear is False


def test_tp2_4_resume_continues_past_node_and_records_clarifications() -> None:
    graph = build_graph(checkpointer=MemorySaver())
    verdict = ClarityVerdict(
        is_clear=False,
        questions=[
            "Which engineering discipline — software, civil, or mechanical?",
            "Which city in Texas — Austin, Dallas, or statewide?",
        ],
        ambiguity="Discipline and city scope missing.",
    )
    cfg = new_thread_config("resume-thread")
    cfg["configurable"]["llm"] = FakeChatModel([verdict])

    paused = graph.invoke(
        {"raw_input": {"role": "Engineer", "location": "Texas"}},
        config=cfg,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in paused

    resumed = graph.invoke(
        Command(resume={"answers": ["Software Engineering", "Austin, Texas"]}),
        config=cfg,  # type: ignore[arg-type]
    )
    assert resumed["__interrupt__"][0].value["pause_type"] == "plan_approval"
    assert len(resumed["clarifications"]) == 2
    assert resumed["clarifications"][0].answer == "Software Engineering"
    assert "software" in resumed["request"].role.lower()
    assert "austin" in resumed["request"].location.lower()


def test_tp2_5_pre_interrupt_side_effect_runs_once_after_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    effect_calls: list[tuple[str, int]] = []

    def fake_hook(run_id: str, attempt: int, _questions: list[str]) -> None:
        effect_calls.append((run_id, attempt))

    monkeypatch.setattr(clarify_mod, "_DEFAULT_PRE_INTERRUPT_HOOK", fake_hook)
    clarify_mod.clear_idempotency_registry()

    graph = build_graph(checkpointer=MemorySaver())
    verdict = ClarityVerdict(
        is_clear=False,
        questions=["Which engineering discipline — software, civil, or mechanical?"],
        ambiguity="Discipline missing.",
    )
    cfg = new_thread_config("idempotent-thread")
    cfg["configurable"]["llm"] = FakeChatModel([verdict])

    paused = graph.invoke(
        {"run_id": "run-idem-1", "raw_input": {"role": "Engineer", "location": "Texas"}},
        config=cfg,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in paused
    assert len(effect_calls) == 1

    resumed = graph.invoke(
        Command(resume={"answers": ["Software Engineer"]}),
        config=cfg,  # type: ignore[arg-type]
    )
    assert resumed["__interrupt__"][0].value["pause_type"] == "plan_approval"
    assert len(effect_calls) == 1
    assert "clarify:run-idem-1:attempt=1" in resumed["recorded_effects"]


def test_tp2_6_vague_answer_reasks_once_then_records_assumption() -> None:
    graph = build_graph(checkpointer=MemorySaver())
    verdict = ClarityVerdict(
        is_clear=False,
        questions=["Which engineering discipline — software, civil, or mechanical?"],
        ambiguity="Discipline missing.",
    )
    cfg = new_thread_config("vague-twice-thread")
    cfg["configurable"]["llm"] = FakeChatModel([verdict])

    first_pause = graph.invoke(
        {"raw_input": {"role": "Engineer", "location": "Texas"}},
        config=cfg,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in first_pause

    second_pause = graph.invoke(
        Command(resume={"answers": ["not sure"]}),
        config=cfg,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in second_pause
    assert second_pause["__interrupt__"][0].value["attempt"] == 2

    finished = graph.invoke(
        Command(resume={"answers": ["whatever works"]}),
        config=cfg,  # type: ignore[arg-type]
    )
    assert finished["__interrupt__"][0].value["pause_type"] == "plan_approval"
    assert any("assumption" in note.lower() for note in finished["run_notes"])
    assert len(finished["assumptions"]) >= 1


def test_tp2_7_different_thread_id_starts_fresh_run() -> None:
    saver = MemorySaver()
    graph = build_graph(checkpointer=saver)
    verdict = ClarityVerdict(
        is_clear=False,
        questions=["Which engineering discipline — software, civil, or mechanical?"],
        ambiguity="Discipline missing.",
    )
    cfg_a = new_thread_config("thread-A")
    cfg_a["configurable"]["llm"] = FakeChatModel([verdict])
    cfg_b = new_thread_config("thread-B")
    cfg_b["configurable"]["llm"] = FakeChatModel([verdict])

    paused_a = graph.invoke(
        {"raw_input": {"role": "Engineer", "location": "Texas"}},
        config=cfg_a,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in paused_a

    # Resuming with Command(resume=...) on an unseen thread_id starts at START (no prior state).
    with pytest.raises(InvalidRequest):
        graph.invoke(
            Command(resume={"answers": ["Software Engineer"]}),
            config=cfg_b,  # type: ignore[arg-type]
        )

    fresh_b = graph.invoke(
        {"raw_input": {"role": "Engineer", "location": "Texas"}},
        config=cfg_b,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in fresh_b
    assert saver.get_tuple(cfg_a) is not None  # type: ignore[arg-type]


def test_assess_clarity_repairs_once_and_falls_back_to_unclear() -> None:
    graph = build_graph(checkpointer=MemorySaver())
    bad = ValidationError.from_exception_data("ClarityVerdict", [])
    good = ClarityVerdict(is_clear=True, questions=[], ambiguity="")

    cfg_repair = new_thread_config("repair-clarity")
    cfg_repair["configurable"]["llm"] = FakeChatModel([bad, good])
    ok = graph.invoke(
        {"raw_input": {"role": "Data Analyst", "location": "Bangalore"}},
        config=cfg_repair,  # type: ignore[arg-type]
    )
    assert ok["clarity"].is_clear is True
    assert ok["fetch_retries"] == 1

    cfg_fallback = new_thread_config("fallback-clarity")
    cfg_fallback["configurable"]["llm"] = FakeChatModel([bad, bad])
    paused = graph.invoke(
        {"raw_input": {"role": "Engineer", "location": "Atlantis"}},
        config=cfg_fallback,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in paused


def test_unknown_location_forces_pause_even_if_llm_says_clear() -> None:
    graph = build_graph(checkpointer=MemorySaver())
    cfg = new_thread_config("unknown-loc")
    cfg["configurable"]["llm"] = FakeChatModel([ClarityVerdict(is_clear=True)])
    paused = graph.invoke(
        {"raw_input": {"role": "Data Analyst", "location": "Atlantis"}},
        config=cfg,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in paused


def test_intake_rejects_missing_role() -> None:
    graph = build_graph(checkpointer=MemorySaver())
    cfg = new_thread_config("invalid-intake")
    with pytest.raises(InvalidRequest):
        graph.invoke({"raw_input": {"role": "   ", "location": "Bangalore"}}, config=cfg)  # type: ignore[arg-type]


def test_route_clarity_handles_default_and_request_object() -> None:
    assert route_clarity({}) == "clarify"
    assert (
        route_clarity(
            {
                "request": HiringRequest(role="Data Analyst", location="Bangalore"),
                "clarity": ClarityVerdict(is_clear=True),
            }
        )
        == "plan_search"
    )


def test_clarify_follow_up_resolves_and_updates_seniority_work_mode() -> None:
    graph = build_graph(checkpointer=MemorySaver())
    verdict = ClarityVerdict(
        is_clear=False,
        questions=[
            "Which engineering discipline — software, civil, or mechanical?",
            "What seniority level are you targeting?",
            "Is this remote, onsite, or hybrid?",
            "Any extra notes?",
        ][:3],
        ambiguity="Needs discipline, seniority, and work mode.",
    )
    cfg = new_thread_config("followup-resolve")
    cfg["configurable"]["llm"] = FakeChatModel([verdict])

    paused_1 = graph.invoke(
        {"raw_input": {"role": "Engineer", "location": "Austin, Texas", "country": "US"}},
        config=cfg,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in paused_1

    paused_2 = graph.invoke(
        Command(resume={"answers": ["not sure", "idk", ""]}),
        config=cfg,  # type: ignore[arg-type]
    )
    assert "__interrupt__" in paused_2

    resumed = graph.invoke(
        Command(resume={"answers": ["Software Engineering"]}),
        config=cfg,  # type: ignore[arg-type]
    )
    assert resumed["__interrupt__"][0].value["pause_type"] == "plan_approval"
    assert "software" in resumed["request"].role.lower()


def test_clarify_direct_skip_and_helpers() -> None:
    cfg = new_thread_config("direct-skip")
    assert clarify({"clarity": ClarityVerdict(is_clear=True)}, cfg) == {}  # type: ignore[arg-type]
    assert _extract_answers({"answer": "Senior"}) == ["Senior"]
    assert _extract_answers(["Remote"]) == ["Remote"]
    assert _extract_answers(None) == []
    assert _extract_answers("Hybrid") == ["Hybrid"]
    assert _is_vague_response([]) is True
    assert _is_vague_response(["  "]) is True

    req_out = intake({"request": HiringRequest(role="Data Analyst", location="Bangalore")})
    assert req_out["request"].country == "in"
    assert infer_country("Austin, Texas, USA") == "us"
    assert infer_country("Unknown Place") is None
    assert infer_currency_for_country(None) == "INR"

    verdict_fallback = clarify_mod._fallback_clarity_verdict(
        HiringRequest(role="Senior Data Analyst", location="Bangalore", country="in")
    )
    assert verdict_fallback.is_clear is False
    assert len(verdict_fallback.questions) == 1

    updated, _ = clarify_mod._apply_answers_to_request(
        HiringRequest(role="Data Analyst", location="Bangalore", country="in"),
        [
            "What seniority level?",
            "Remote or onsite work mode?",
            "Any domain notes?",
        ],
        ["Senior", "remote", "Fintech domain"],
    )
    assert updated.seniority == "Senior"
    assert updated.work_mode == "remote"
    assert updated.notes == "Fintech domain"

    role_software, _ = clarify_mod._apply_answers_to_request(
        HiringRequest(role="Engineer", location="Texas", country="us"),
        ["Which engineering discipline are you hiring for?"],
        ["Software"],
    )
    assert role_software.role == "Software Engineer"

    role_mgmt, _ = clarify_mod._apply_answers_to_request(
        HiringRequest(role="Consultant", location="California", country="us"),
        ["Which consulting specialty are you hiring for?"],
        ["Management"],
    )
    assert role_mgmt.role == "Management Consultant"

    assert _is_vague_response(["yes"]) is False
    assert _is_vague_response(["no"]) is False
    binary_notes, _ = clarify_mod._apply_answers_to_request(
        HiringRequest(role="Data Analyst", location="Bangalore", country="in"),
        ["Include contract roles?"],
        ["yes"],
    )
    assert binary_notes.notes == "yes"

    # Simulate pre-populated recorded_effects across process restart.
    seen_calls: list[int] = []
    clarify_mod.clear_idempotency_registry()
    clarify_mod._emit_pre_interrupt_once(
        "run-restart",
        1,
        ["Q1"],
        lambda _rid, att, _qs: seen_calls.append(att),
        recorded_effects={"clarify:run-restart:attempt=1"},
    )
    assert seen_calls == []
