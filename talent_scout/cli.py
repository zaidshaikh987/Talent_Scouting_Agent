"""Headless CLI runner and sample generation entry point."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from talent_scout.config import PROJECT_ROOT, get_settings, validate_runtime_config
from talent_scout.errors import InvalidRequest, ScoutError
from talent_scout.logging import configure_logging, get_logger, set_log_context
from talent_scout.nodes.brief import render_markdown
from talent_scout.schemas import MarketBrief
from talent_scout.state import new_thread_config


def _parse_request_input(request_json: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(request_json, dict):
        return dict(request_json)
    try:
        parsed = json.loads(request_json)
    except json.JSONDecodeError as exc:
        raise InvalidRequest(f"Invalid request JSON: {exc}", node="cli") from exc
    if not isinstance(parsed, dict):
        raise InvalidRequest("request_json must decode to a JSON object.", node="cli")
    return parsed


def _interactive_prompt(interrupt_val: dict[str, Any]) -> dict[str, Any]:
    pause_type = interrupt_val.get("pause_type")
    if pause_type == "clarify":
        print("\n--- Clarification Needed ---", file=sys.stderr)
        answers: list[str] = []
        for idx, q in enumerate(interrupt_val.get("questions", []), start=1):
            print(f"Q{idx}: {q}", file=sys.stderr)
            answers.append(input(f"A{idx}: ").strip())
        return {"answers": answers}

    print("\n--- Search Plan Approval ---", file=sys.stderr)
    print(json.dumps(interrupt_val.get("plan", {}), indent=2), file=sys.stderr)
    resp = input("Approve plan? [Y/n]: ").strip().lower()
    if resp in ("", "y", "yes"):
        return {"approved": True}
    days_raw = input("Days old (blank to keep): ").strip()
    edited: dict[str, Any] = {}
    if days_raw.isdigit():
        edited["days_old"] = int(days_raw)
    return {"approved": False, "edited_plan": edited or None, "comment": resp}


async def run_agent_async(
    request_json: str | dict[str, Any],
    *,
    answers_provider: Callable[[dict[str, Any]], Any] | None = None,
    auto_approve_plan: bool = False,
    output_dir: str | Path | None = None,
    config_overrides: dict[str, Any] | None = None,
    thread_id: str | None = None,
) -> MarketBrief:
    """Run the Talent Market Scout graph asynchronously from request to MarketBrief."""
    from talent_scout.graph import build_graph, new_checkpointer

    run_id = str(uuid4())
    set_log_context(run_id=run_id, node="cli")
    logger = get_logger("cli", run_id=run_id)
    settings = get_settings()
    configure_logging(settings.log_level, log_file=PROJECT_ROOT / "logs" / "scout.log")

    overrides = dict(config_overrides or {})
    validate_runtime_config(
        settings,
        require_llm="llm" not in overrides,
        require_jobs_api="jobs_client" not in overrides,
    )

    payload = _parse_request_input(request_json)
    if output_dir is not None:
        overrides["output_dir"] = str(output_dir)

    cfg = new_thread_config(thread_id or run_id)
    cfg["configurable"].update(overrides)

    graph = build_graph(checkpointer=new_checkpointer(), store=InMemoryStore())
    state = await graph.ainvoke(
        {"run_id": run_id, "raw_input": payload},
        config=cfg,
    )

    while "__interrupt__" in state:
        intr_val = dict(state["__interrupt__"][0].value)
        if intr_val.get("pause_type") == "plan_approval" and auto_approve_plan:
            resume_payload: Any = {"approved": True}
        elif answers_provider is not None:
            resume_payload = answers_provider(intr_val)
        else:
            resume_payload = _interactive_prompt(intr_val)
        state = await graph.ainvoke(Command(resume=resume_payload), config=cfg)

    brief: MarketBrief = state["brief"]
    logger.info("Completed CLI run outlook=%s", brief.outlook)
    return brief


def run_agent(
    request_json: str | dict[str, Any],
    *,
    answers_provider: Callable[[dict[str, Any]], Any] | None = None,
    auto_approve_plan: bool = False,
    output_dir: str | Path | None = None,
    config_overrides: dict[str, Any] | None = None,
    thread_id: str | None = None,
) -> MarketBrief:
    """Synchronous entry point wrapping run_agent_async."""
    coro = run_agent_async(
        request_json,
        answers_provider=answers_provider,
        auto_approve_plan=auto_approve_plan,
        output_dir=output_dir,
        config_overrides=config_overrides,
        thread_id=thread_id,
    )
    try:
        return asyncio.run(coro)
    except RuntimeError:
        coro.close()
        raise


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Talent Market Scout Agent CLI")
    parser.add_argument("--request-json", help="Raw JSON hiring request string")
    parser.add_argument("--role", help="Target job role")
    parser.add_argument("--location", default="", help="Target city, state, or country")
    parser.add_argument("--seniority", default=None, help="Optional seniority")
    parser.add_argument("--work-mode", default=None, help="remote | onsite | hybrid | any")
    parser.add_argument("--currency", default=None, help="Target 3-letter currency code")
    parser.add_argument("--output-dir", default=None, help="Directory for brief.json and brief.md")
    parser.add_argument("--auto-approve", action="store_true", help="Auto-approve search plan")
    parser.add_argument("--ui", action="store_true", help="Launch minimal Gradio web UI")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point supporting `python -m talent_scout.cli`."""
    args = _build_parser().parse_args(argv)
    if args.ui:  # pragma: no cover
        from talent_scout.ui.app import build_ui

        configure_logging(get_settings().log_level, log_file=PROJECT_ROOT / "logs" / "scout.log")
        build_ui().launch()
        return 0

    run_id = str(uuid4())
    try:
        if args.request_json:
            req: str | dict[str, Any] = args.request_json
        elif args.role is not None:
            req = {
                "role": args.role,
                "location": args.location,
                "seniority": args.seniority,
                "work_mode": args.work_mode,
                "currency": args.currency,
            }
        else:
            role = input("Role (e.g. Data Analyst): ").strip()
            location = input("Location (e.g. Bangalore): ").strip()
            req = {"role": role, "location": location}

        brief = run_agent(
            req,
            auto_approve_plan=args.auto_approve,
            output_dir=args.output_dir,
            thread_id=run_id,
        )
        print(render_markdown(brief))
        return 0
    except (ScoutError, Exception) as exc:
        err_run = getattr(exc, "run_id", None) or run_id
        print(f"[run_id={err_run}] Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
