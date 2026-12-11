"""Minimal Gradio web UI supporting pause/resume, reload persistence, and error display."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import gradio as gr
from langchain_core.runnables import RunnableConfig
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict

from talent_scout.config import PROJECT_ROOT, get_settings, validate_runtime_config
from talent_scout.errors import ScoutError
from talent_scout.graph import build_graph, new_checkpointer
from talent_scout.logging import configure_logging, get_logger
from talent_scout.nodes.brief import render_json, render_markdown
from talent_scout.schemas import MarketBrief
from talent_scout.state import new_thread_config


class UIViewState(BaseModel):
    """Rendered UI state model tested across pause, reload, resume, and error states."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str = ""
    run_id: str = ""
    status_message: str = ""
    error_message: str = ""
    show_clarify_form: bool = False
    clarify_questions: list[str] = []
    show_plan_form: bool = False
    plan_json: str = ""
    brief_markdown: str = ""
    brief_json: str = ""


class ScoutUISession:
    """Stateful session controller keeping runs resumable across browser reloads."""

    def __init__(
        self,
        *,
        checkpointer: Any = None,
        store: Any = None,
        config_overrides: dict[str, Any] | None = None,
    ) -> None:
        self.checkpointer = checkpointer if checkpointer is not None else new_checkpointer()
        self.store = store if store is not None else InMemoryStore()
        self.config_overrides = dict(config_overrides or {})
        if not self.config_overrides:
            configure_logging(
                get_settings().log_level, log_file=PROJECT_ROOT / "logs" / "scout.log"
            )
        self.graph = build_graph(checkpointer=self.checkpointer, store=self.store)
        self._thread_to_run: dict[str, str] = {}
        self.last_thread_id: str | None = None

    def _run_config(self, thread_id: str) -> RunnableConfig:
        cfg = new_thread_config(thread_id)
        cfg["configurable"].update(self.config_overrides)
        return cfg

    def _validate_keys_if_live(self) -> None:
        settings = get_settings()
        validate_runtime_config(
            settings,
            require_llm="llm" not in self.config_overrides,
            require_jobs_api="jobs_client" not in self.config_overrides,
        )

    def _to_view(
        self,
        thread_id: str,
        run_id: str,
        values: dict[str, Any],
        interrupt_val: dict[str, Any] | None,
    ) -> UIViewState:
        if interrupt_val is not None:
            pause_type = interrupt_val.get("pause_type")
            if pause_type == "clarify":
                qs = [str(q) for q in interrupt_val.get("questions", [])][:3]
                return UIViewState(
                    thread_id=thread_id,
                    run_id=run_id,
                    status_message=f"Clarification required for thread {thread_id}.",
                    show_clarify_form=True,
                    clarify_questions=qs,
                )
            if pause_type == "plan_approval":
                plan_dict = interrupt_val.get("plan") or {}
                return UIViewState(
                    thread_id=thread_id,
                    run_id=run_id,
                    status_message=f"Review and approve search plan for thread {thread_id}.",
                    show_plan_form=True,
                    plan_json=json.dumps(plan_dict, indent=2),
                )

        brief = values.get("brief")
        if isinstance(brief, MarketBrief):
            return UIViewState(
                thread_id=thread_id,
                run_id=run_id,
                status_message=f"Market brief complete (outlook: {brief.outlook}).",
                brief_markdown=render_markdown(brief),
                brief_json=render_json(brief),
            )
        return UIViewState(
            thread_id=thread_id,
            run_id=run_id,
            status_message=f"Run {run_id} ready.",
        )

    @staticmethod
    def _clean_text(value: str | None) -> str:
        """Coerce Gradio None values to trimmed strings."""
        return (value or "").strip()

    def _error_view(self, thread_id: str, run_id: str, exc: Exception) -> UIViewState:
        logger = get_logger("ui", run_id=run_id)
        logger.error("UI boundary error: %s", exc)
        return UIViewState(
            thread_id=thread_id,
            run_id=run_id,
            status_message=f"Run {run_id} failed.",
            error_message=f"Run {run_id} could not complete: {exc}",
        )

    async def start_run(
        self,
        role: str | None,
        location: str | None,
        seniority: str | None = "",
        work_mode: str | None = "",
        currency: str | None = "",
    ) -> UIViewState:
        """Start a new graph run until pause, completion, or error."""
        thread_id = str(uuid4())
        run_id = str(uuid4())
        self._thread_to_run[thread_id] = run_id
        self.last_thread_id = thread_id
        try:
            self._validate_keys_if_live()
            raw_input: dict[str, Any] = {
                "role": self._clean_text(role),
                "location": self._clean_text(location),
            }
            for field, raw_val in (
                ("seniority", seniority),
                ("work_mode", work_mode),
                ("currency", currency),
            ):
                cleaned = self._clean_text(raw_val)
                if cleaned:
                    raw_input[field] = cleaned

            state = await self.graph.ainvoke(
                {"run_id": run_id, "raw_input": raw_input},
                config=self._run_config(thread_id),
            )
            intr = state["__interrupt__"][0].value if "__interrupt__" in state else None
            return self._to_view(thread_id, run_id, state, intr)
        except (ScoutError, Exception) as exc:
            return self._error_view(thread_id, run_id, exc)

    async def submit_clarifications(
        self,
        thread_id: str | None,
        ans1: str | None,
        ans2: str | None = "",
        ans3: str | None = "",
    ) -> UIViewState:
        """Resume a paused clarify run on the same thread_id."""
        tid = self._clean_text(thread_id)
        run_id = self._thread_to_run.get(tid, tid or "-")
        try:
            answers = [
                cleaned for cleaned in (self._clean_text(a) for a in (ans1, ans2, ans3)) if cleaned
            ]
            state = await self.graph.ainvoke(
                Command(resume={"answers": answers}),
                config=self._run_config(tid),
            )
            intr = state["__interrupt__"][0].value if "__interrupt__" in state else None
            return self._to_view(tid, run_id, state, intr)
        except (ScoutError, Exception) as exc:
            return self._error_view(tid, run_id, exc)

    async def submit_plan_decision(
        self,
        thread_id: str | None,
        approved: bool,
        edited_plan_json: str | None = "",
    ) -> UIViewState:
        """Resume a paused plan_approval run on the same thread_id."""
        tid = self._clean_text(thread_id)
        run_id = self._thread_to_run.get(tid, tid or "-")
        try:
            payload: dict[str, Any] = {"approved": approved}
            cleaned_plan = self._clean_text(edited_plan_json)
            if not approved and cleaned_plan:
                payload["edited_plan"] = json.loads(cleaned_plan)
            state = await self.graph.ainvoke(
                Command(resume=payload),
                config=self._run_config(tid),
            )
            intr = state["__interrupt__"][0].value if "__interrupt__" in state else None
            return self._to_view(tid, run_id, state, intr)
        except (ScoutError, Exception) as exc:
            return self._error_view(tid, run_id, exc)

    def restore_run(self, thread_id: str | None = "") -> UIViewState:
        """Restore a paused or completed run after browser reload."""
        tid = self._clean_text(thread_id) or self.last_thread_id or ""
        if not tid:
            return UIViewState(status_message="Ready for a new talent market search.")
        run_id = self._thread_to_run.get(tid, tid)
        try:
            snap = self.graph.get_state(self._run_config(tid))
            values = dict(snap.values or {})
            run_id = str(values.get("run_id") or run_id)
            intr: dict[str, Any] | None = None
            for task in snap.tasks or ():
                if task.interrupts:
                    intr = dict(task.interrupts[0].value)
                    break
            return self._to_view(tid, run_id, values, intr)
        except (ScoutError, Exception) as exc:
            return self._error_view(tid, run_id, exc)


def _unpack_view(view: UIViewState) -> tuple[Any, ...]:
    qs = view.clarify_questions
    return (
        view.thread_id,
        view.status_message,
        gr.update(value=view.error_message, visible=bool(view.error_message)),
        gr.update(visible=view.show_clarify_form),
        gr.update(value=qs[0] if len(qs) > 0 else "", visible=len(qs) > 0),
        gr.update(visible=len(qs) > 0),
        gr.update(value=qs[1] if len(qs) > 1 else "", visible=len(qs) > 1),
        gr.update(visible=len(qs) > 1),
        gr.update(value=qs[2] if len(qs) > 2 else "", visible=len(qs) > 2),
        gr.update(visible=len(qs) > 2),
        gr.update(visible=view.show_plan_form),
        view.plan_json,
        view.brief_markdown,
        view.brief_json,
    )


def build_ui(session: ScoutUISession | None = None) -> gr.Blocks:
    """Construct the minimal 375px-responsive Gradio Blocks UI."""
    ctrl = session if session is not None else ScoutUISession()

    with gr.Blocks(title="Talent Market Scout Agent") as demo:
        gr.HTML(
            "<style>.gradio-container{max-width:720px!important;margin:0 auto!important;}"
            "</style>"
        )
        gr.Markdown("# Talent Market Scout Agent")
        gr.Markdown("Evidence-backed hiring market briefs with human-in-the-loop checkpoints.")

        thread_box = gr.Textbox(label="Thread ID (reload-safe)", interactive=False)
        status_md = gr.Markdown("Ready.")
        error_box = gr.Textbox(label="Error", visible=False, interactive=False)

        with gr.Group():
            role_in = gr.Textbox(label="Role", placeholder="e.g. Data Analyst or Engineer")
            loc_in = gr.Textbox(label="Location", placeholder="e.g. Bangalore or Texas")
            with gr.Row():
                sen_in = gr.Textbox(label="Seniority (optional)", placeholder="e.g. Senior")
                mode_in = gr.Dropdown(
                    label="Work Mode (optional)",
                    choices=["", "remote", "onsite", "hybrid", "any"],
                    value="",
                )
                curr_in = gr.Textbox(label="Currency (optional)", placeholder="INR / USD")
            start_btn = gr.Button("Scout Market", variant="primary")

        with gr.Group(visible=False) as clarify_panel:
            gr.Markdown("### Clarify Request")
            q1_md = gr.Markdown(visible=False)
            a1_in = gr.Textbox(label="Answer 1", visible=False)
            q2_md = gr.Markdown(visible=False)
            a2_in = gr.Textbox(label="Answer 2", visible=False)
            q3_md = gr.Markdown(visible=False)
            a3_in = gr.Textbox(label="Answer 3", visible=False)
            clarify_btn = gr.Button("Submit Answers", variant="primary")

        with gr.Group(visible=False) as plan_panel:
            gr.Markdown("### Search Plan Approval")
            plan_box = gr.Code(label="Search Plan JSON", language="json")
            with gr.Row():
                approve_btn = gr.Button("Approve & Fetch", variant="primary")
                replan_btn = gr.Button("Update Plan")

        brief_md = gr.Markdown()
        with gr.Accordion("Raw JSON Brief", open=False):
            brief_json_box = gr.Code(language="json")

        outputs = [
            thread_box,
            status_md,
            error_box,
            clarify_panel,
            q1_md,
            a1_in,
            q2_md,
            a2_in,
            q3_md,
            a3_in,
            plan_panel,
            plan_box,
            brief_md,
            brief_json_box,
        ]

        async def _on_start(r: str, loc: str, s: str, m: str, c: str) -> tuple[Any, ...]:
            return _unpack_view(await ctrl.start_run(r, loc, s, m, c))

        async def _on_clarify(tid: str, x1: str, x2: str, x3: str) -> tuple[Any, ...]:
            return _unpack_view(await ctrl.submit_clarifications(tid, x1, x2, x3))

        async def _on_approve(tid: str, pjson: str) -> tuple[Any, ...]:
            return _unpack_view(await ctrl.submit_plan_decision(tid, True, pjson))

        async def _on_replan(tid: str, pjson: str) -> tuple[Any, ...]:
            return _unpack_view(await ctrl.submit_plan_decision(tid, False, pjson))

        def _on_reload(tid: str = "") -> tuple[Any, ...]:
            return _unpack_view(ctrl.restore_run(tid))

        start_btn.click(_on_start, [role_in, loc_in, sen_in, mode_in, curr_in], outputs)
        clarify_btn.click(_on_clarify, [thread_box, a1_in, a2_in, a3_in], outputs)
        approve_btn.click(_on_approve, [thread_box, plan_box], outputs)
        replan_btn.click(_on_replan, [thread_box, plan_box], outputs)
        demo.load(_on_reload, inputs=[thread_box], outputs=outputs)

    return demo  # type: ignore[no-any-return]
