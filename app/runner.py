"""Async LangGraph stream runner translating graph updates/tasks into SSE events."""

from __future__ import annotations

import asyncio
import math
import statistics
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from app.events import EventType, RunEventChannel, StreamEvent
from app.store import RunRecord, RunStatus, RunStore, SanitizedRequest
from talent_scout.config import (
    BATCH_SIZE,
    MAX_BROADEN,
    MAX_POSTINGS,
    get_settings,
    validate_runtime_config,
)
from talent_scout.errors import ScoutError
from talent_scout.graph import build_graph
from talent_scout.logging import _SECRET_QUERY_RE, get_logger
from talent_scout.schemas import BatchSummary, MarketBrief, NormalizedPosting
from talent_scout.state import new_thread_config


def build_salary_histogram(
    postings: Sequence[NormalizedPosting],
    *,
    currency: str = "INR",
    buckets: int = 20,
) -> dict[str, Any]:
    """Compute a 20-bucket histogram over disclosed non-predicted annual salaries."""
    values = [
        float(p.salary.annual_mid)
        for p in postings
        if (
            p.salary is not None
            and p.salary.is_disclosed
            and not p.salary.is_predicted
            and p.salary.annual_mid is not None
        )
    ]
    if not values:
        return {
            "buckets": [],
            "min": None,
            "max": None,
            "median": None,
            "count": 0,
            "currency": currency,
        }

    lo = min(values)
    hi = max(values)
    if lo == hi:
        pad = max(1.0, lo * 0.1)
        lo_bound = max(0.0, lo - pad)
        hi_bound = hi + pad
    else:
        lo_bound = lo
        hi_bound = hi

    width = (hi_bound - lo_bound) / buckets
    counts = [0] * buckets
    for val in values:
        idx = int((val - lo_bound) / width) if width > 0 else 0
        idx = max(0, min(buckets - 1, idx))
        counts[idx] += 1

    bucket_items = [
        {
            "index": i,
            "start": round(lo_bound + i * width, 2),
            "end": round(lo_bound + (i + 1) * width, 2),
            "count": counts[i],
        }
        for i in range(buckets)
    ]
    return {
        "buckets": bucket_items,
        "min": round(lo, 2),
        "max": round(hi, 2),
        "median": round(statistics.median(values), 2),
        "count": len(values),
        "currency": currency,
    }


def _safe_text(raw: str) -> str:
    """Redact potential secret strings before emitting to the browser."""
    settings = get_settings()
    cleaned = _SECRET_QUERY_RE.sub(r"\1=***", raw)
    for secret in (
        settings.resolve_llm_api_key(),
        settings.adzuna_app_key,
        settings.adzuna_app_id,
    ):
        tok = secret.strip()
        if len(tok) >= 6:
            cleaned = cleaned.replace(tok, "***")
    return cleaned


def _brief_meta_payload(
    brief: MarketBrief, postings: Sequence[NormalizedPosting]
) -> dict[str, Any]:
    """Build lightweight brief metadata + histogram for brief_ready events."""
    histogram = build_salary_histogram(
        postings, currency=brief.recommendations.salary_band.currency
    )
    return {
        "summary": brief.summary,
        "outlook": brief.outlook,
        "outlook_reason": brief.outlook_reason,
        "recommendations": brief.recommendations.model_dump(),
        "run_notes": brief.run_notes.model_dump(),
        "histogram": histogram,
    }


class ConsoleRunner:
    """Manage background LangGraph executions, SSE channels, and SQLite persistence."""

    def __init__(
        self,
        store: RunStore,
        *,
        config_overrides: dict[str, Any] | None = None,
    ) -> None:
        self.store = store
        self.memory_store = InMemoryStore()
        self.config_overrides = dict(config_overrides or {})
        self._channels: dict[str, RunEventChannel] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def _build_graph(self) -> Any:
        return build_graph(checkpointer=self.store.checkpointer, store=self.memory_store)

    def _run_config(self, record: RunRecord) -> Any:
        cfg = new_thread_config(record.thread_id)
        cfg["configurable"].update(self.config_overrides)
        cfg["configurable"]["output_dir"] = record.output_dir
        return cfg

    async def get_channel(self, run_ref: str) -> tuple[RunRecord, RunEventChannel] | None:
        """Resolve a run record and ensure an in-memory RunEventChannel is hydrated."""
        record = await self.store.get_run(run_ref)
        if record is None:
            return None
        channel = self._channels.get(record.run_id)
        if channel is None:
            channel = RunEventChannel(
                thread_id=record.thread_id,
                initial_events=record.events,
                initial_seq=record.last_seq,
            )
            if record.status in ("completed", "error", "cancelled"):
                channel.close()
            self._channels[record.run_id] = channel
        return record, channel

    async def start_run(self, request_data: SanitizedRequest) -> RunRecord:
        """Create a persistent run record and launch its background streaming task."""
        run_id = str(uuid4())
        thread_id = str(uuid4())
        output_dir = str(self.store.outputs_dir / run_id)

        record = RunRecord(
            run_id=run_id,
            thread_id=thread_id,
            request=request_data,
            status="running",
            output_dir=output_dir,
        )
        channel = RunEventChannel(thread_id=thread_id)
        channel.publish(
            "intake",
            "run_started",
            {"request": request_data.model_dump()},
        )
        record.events = channel.snapshot()
        record.last_seq = channel.last_seq
        await self.store.create_run(record)
        self._channels[run_id] = channel

        raw_input: dict[str, Any] = {
            "role": request_data.role,
            "location": request_data.location,
        }
        if request_data.seniority:
            raw_input["seniority"] = request_data.seniority
        if request_data.work_mode:
            raw_input["work_mode"] = request_data.work_mode
        if request_data.currency:
            raw_input["currency"] = request_data.currency

        self._spawn_graph_task(
            record,
            channel,
            {"run_id": run_id, "raw_input": raw_input},
        )
        return record

    async def resume_run(self, run_ref: str, resume_payload: dict[str, Any]) -> RunRecord | None:
        """Resume a paused run on its persisted thread_id with Command(resume=...)."""
        resolved = await self.get_channel(run_ref)
        if resolved is None:
            return None
        record, channel = resolved

        if resume_payload.get("action") == "cancel":
            if record.status not in ("paused", "running"):
                raise ValueError(f"Run {record.run_id} is '{record.status}', not active/paused.")
            existing = self._tasks.get(record.run_id)
            if existing is not None and not existing.done():
                existing.cancel()
                await asyncio.gather(existing, return_exceptions=True)
                self._tasks.pop(record.run_id, None)
            channel.publish("approve_plan", "warning", {"message": "Run cancelled by user."})
            await self.store.save_progress(
                record.run_id,
                status="cancelled",
                pause_kind=None,
                pause_payload=None,
                events=channel.snapshot(),
                last_seq=channel.last_seq,
            )
            channel.close()
            updated = await self.store.get_run(record.run_id)
            return updated or record

        if record.status != "paused":
            raise ValueError(f"Run {record.run_id} is '{record.status}', not paused.")

        existing = self._tasks.get(record.run_id)
        if existing is not None and not existing.done():
            raise ValueError(f"Run {record.run_id} already has an active execution task.")

        langgraph_payload = self._translate_resume_payload(record.pause_kind, resume_payload)
        channel.reopen()
        await self.store.save_progress(
            record.run_id,
            status="running",
            pause_kind=None,
            pause_payload=None,
            events=channel.snapshot(),
            last_seq=channel.last_seq,
        )
        self._spawn_graph_task(record, channel, Command(resume=langgraph_payload))
        updated = await self.store.get_run(record.run_id)
        return updated or record

    @staticmethod
    def _translate_resume_payload(
        pause_kind: str | None, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Translate HTTP resume request into exact LangGraph interrupt payload."""
        if "answers" in payload:
            return {"answers": [str(a) for a in payload["answers"]]}
        if pause_kind == "clarify" and isinstance(payload.get("answer"), str):
            return {"answers": [payload["answer"]]}

        action = payload.get("action")
        if action == "approve" or payload.get("approved") is True:
            return {"approved": True, "action": "approve"}
        if action == "edit" or "edited_plan" in payload:
            edited = payload.get("edited_plan") or {}
            return {
                "approved": False,
                "action": "edit",
                "edited_plan": edited,
                "comment": str(payload.get("comment") or "User edited search plan"),
            }
        return payload

    def _spawn_graph_task(
        self,
        record: RunRecord,
        channel: RunEventChannel,
        graph_input: Any,
    ) -> None:
        task = asyncio.create_task(
            self._run_graph_stream(record, channel, graph_input),
            name=f"scout-run-{record.run_id}",
        )
        self._tasks[record.run_id] = task
        task.add_done_callback(lambda _t: self._cleanup_finished_task(record.run_id))

    def _cleanup_finished_task(self, run_id: str) -> None:
        task = self._tasks.get(run_id)
        if task is not None and task.done():
            self._tasks.pop(run_id, None)

    async def _run_graph_stream(
        self,
        record: RunRecord,
        channel: RunEventChannel,
        graph_input: Any,
    ) -> None:
        """Consume LangGraph updates/tasks/custom streams and persist progress."""
        logger = get_logger("console_runner", run_id=record.run_id)
        started_tasks: dict[str, tuple[str, float]] = {}
        active_node_starts: dict[str, list[float]] = {}
        state_cache: dict[str, int] = {"postings_count": 0, "batch_total": 1, "batches_done": 0}
        final_status: RunStatus = "completed"
        pause_kind: str | None = None
        pause_payload: dict[str, Any] | None = None
        err_msg: str | None = None
        active_node_name = "intake"

        def emit(node: str, event_type: EventType, data: dict[str, Any]) -> StreamEvent:
            return channel.publish(node, event_type, data)

        try:
            settings = get_settings()
            validate_runtime_config(
                settings,
                require_llm="llm" not in self.config_overrides,
                require_jobs_api="jobs_client" not in self.config_overrides,
            )
            graph = self._build_graph()
            cfg = self._run_config(record)

            # Hydrate cached batch metadata if resuming midway after a restart.
            snap_before = await graph.aget_state(cfg)
            if snap_before is not None and snap_before.values:
                existing_postings = snap_before.values.get("postings") or []
                if existing_postings:
                    cnt = min(len(existing_postings), MAX_POSTINGS)
                    state_cache["postings_count"] = cnt
                    state_cache["batch_total"] = max(1, math.ceil(cnt / BATCH_SIZE))

            async for mode, payload in graph.astream(
                graph_input,
                config=cfg,
                stream_mode=["updates", "custom", "tasks"],
            ):
                if mode == "tasks" and isinstance(payload, dict):
                    tid = str(payload.get("id") or "")
                    name = str(payload.get("name") or "")
                    if "triggers" in payload and name:
                        active_node_name = name
                        now = time.perf_counter()
                        started_tasks[tid] = (name, now)
                        active_node_starts.setdefault(name, []).append(now)
                        emit(name, "node_started", {})
                    elif tid in started_tasks:
                        started_tasks.pop(tid, None)
                    continue

                if mode == "custom" and isinstance(payload, dict):
                    node_name = str(payload.get("node") or active_node_name)
                    msg = str(payload.get("message") or "")
                    if msg:
                        emit(
                            node_name,
                            "node_progress",
                            {
                                "message": msg,
                                "current": int(payload.get("current", 0)),
                                "total": int(payload.get("total", 0)),
                            },
                        )
                    continue

                if mode != "updates" or not isinstance(payload, dict):
                    continue

                if "__interrupt__" in payload:
                    raw_intrs = payload["__interrupt__"]
                    intr_obj = raw_intrs[0] if raw_intrs else None
                    intr_val = dict(getattr(intr_obj, "value", intr_obj) or {})
                    raw_kind = str(intr_val.get("pause_type") or "clarify")
                    pause_kind = "plan_approval" if raw_kind == "plan_approval" else "clarify"
                    pause_node = "approve_plan" if pause_kind == "plan_approval" else "clarify"
                    active_node_starts.pop(pause_node, None)
                    if pause_kind == "clarify":
                        pause_payload = {
                            "kind": "clarify",
                            "questions": list(intr_val.get("questions", [])),
                            "ambiguity": str(intr_val.get("ambiguity") or ""),
                            "attempt": int(intr_val.get("attempt") or 1),
                        }
                    else:
                        pause_payload = {
                            "kind": "plan_approval",
                            "plan": dict(intr_val.get("plan") or {}),
                        }
                    emit(pause_node, "interrupt", pause_payload)
                    final_status = "paused"
                    break

                for node_name, delta in payload.items():
                    if not isinstance(delta, dict):
                        continue
                    starts = active_node_starts.get(node_name)
                    t0 = starts.pop(0) if starts else None
                    duration_ms = round((time.perf_counter() - t0) * 1000, 1) if t0 else 0.0
                    summary = self._summarize_delta(node_name, delta, state_cache)
                    self._emit_derived_events(
                        emit, node_name, delta, state_cache, record.run_id, phase="pre"
                    )
                    emit(
                        node_name,
                        "node_finished",
                        {"duration_ms": duration_ms, "summary": summary},
                    )
                    self._emit_derived_events(
                        emit, node_name, delta, state_cache, record.run_id, phase="post"
                    )

            if final_status == "completed":
                snap = await graph.aget_state(cfg)
                values = dict(snap.values or {}) if snap else {}
                brief = values.get("brief")
                postings = list(values.get("postings") or [])
                if isinstance(brief, MarketBrief):
                    meta = _brief_meta_payload(brief, postings)
                    emit(
                        "finalize",
                        "brief_ready",
                        {
                            "json_url": f"/runs/{record.run_id}/brief?format=json",
                            "md_url": f"/runs/{record.run_id}/brief?format=md",
                            **meta,
                        },
                    )
        except (ScoutError, Exception) as exc:
            final_status = "error"
            node_err = getattr(exc, "node", None) or active_node_name or "runner"
            err_msg = _safe_text(str(exc))
            logger.error("Console run failed at node=%s: %s", node_err, err_msg)
            emit(
                "error" if node_err == "runner" else node_err,
                "error",
                {
                    "node": str(node_err),
                    "message": err_msg,
                },
            )
        finally:
            await self.store.save_progress(
                record.run_id,
                status=final_status,
                pause_kind=pause_kind,
                pause_payload=pause_payload,
                error_message=err_msg,
                events=channel.snapshot(),
                last_seq=channel.last_seq,
            )
            if final_status in ("completed", "error", "cancelled"):
                channel.close()
                self._channels.pop(record.run_id, None)

    @staticmethod
    def _summarize_delta(
        node_name: str,
        delta: dict[str, Any],
        cache: dict[str, int],
    ) -> str:
        """Build a compact one-line summary for node_finished cards without raw payloads."""
        notes = [str(n) for n in delta.get("run_notes", []) if n]
        if notes:
            return notes[-1]
        if node_name == "analyze_batch":
            batches = delta.get("batch_summaries") or []
            if batches and isinstance(batches[0], BatchSummary):
                bs = batches[0]
                return (
                    f"Batch {bs.batch_index + 1}/{cache['batch_total']}: "
                    f"{bs.demand.n_relevant} relevant, {len(bs.dropped)} dropped"
                )
        return f"{node_name} completed"

    @staticmethod
    def _emit_derived_events(
        emit: Any,
        node_name: str,
        delta: dict[str, Any],
        cache: dict[str, int],
        run_id: str,
        phase: str = "all",
    ) -> None:
        """Emit granular progress, batch, warning, and brief_delta events from deltas."""
        if phase == "post":
            if node_name == "synthesize_brief":
                brief = delta.get("brief")
                if isinstance(brief, MarketBrief):
                    for ins in brief.insights:
                        emit(
                            node_name,
                            "brief_delta",
                            {
                                "dimension": ins.dimension,
                                "confidence": ins.confidence,
                                "text": ins.text,
                                "n": ins.n_postings,
                                "posting_ids": list(ins.posting_ids),
                            },
                        )
            return
        if node_name == "fetch_postings":
            raw = delta.get("raw_postings") or []
            emit(
                node_name,
                "node_progress",
                {
                    "message": f"Fetched {len(raw)} raw job postings",
                    "current": len(raw),
                    "total": max(len(raw), 1),
                },
            )
            if int(delta.get("fetch_retries") or 0) > 0:
                emit(
                    node_name,
                    "warning",
                    {"message": f"Adzuna API retried {delta['fetch_retries']} time(s)."},
                )
            if delta.get("api_exhausted"):
                emit(
                    node_name,
                    "warning",
                    {"message": "Jobs API rate limit reached; proceeding with partial results."},
                )

        elif node_name == "dedupe_normalize":
            kept = delta.get("postings") or []
            dropped = delta.get("dropped_records") or []
            cnt = min(len(kept), MAX_POSTINGS)
            cache["postings_count"] = cnt
            cache["batch_total"] = max(1, math.ceil(cnt / BATCH_SIZE)) if cnt else 1
            emit(
                node_name,
                "node_progress",
                {
                    "message": f"Normalized {len(kept)} postings ({len(dropped)} deduped)",
                    "current": len(kept),
                    "total": max(len(kept) + len(dropped), 1),
                },
            )
            if dropped:
                emit(
                    node_name,
                    "warning",
                    {"message": f"Deduplicated {len(dropped)} duplicate posting(s)."},
                )
            if len(kept) > MAX_POSTINGS:
                emit(
                    node_name,
                    "warning",
                    {"message": f"Capped corpus at {MAX_POSTINGS} newest postings."},
                )

        elif node_name == "assess_sufficiency":
            verdict = delta.get("sufficiency")
            if verdict is not None and not getattr(verdict, "is_sufficient", True):
                emit(
                    node_name,
                    "warning",
                    {"message": str(getattr(verdict, "reason", "Thin corpus."))},
                )

        elif node_name == "broaden":
            attempt = int(delta.get("fetch_attempt") or 1)
            plan = delta.get("plan")
            days = getattr(plan, "days_old", 60)
            emit(
                node_name,
                "warning",
                {
                    "message": (
                        f"Broadening search scope ({attempt}/{MAX_BROADEN}): "
                        f"expanded window to {days} days."
                    )
                },
            )

        elif node_name == "dispatch_batches":
            cache["batches_done"] = 0
            emit(
                node_name,
                "node_progress",
                {
                    "message": (
                        f"Dispatching {cache['batch_total']} parallel batch(es) "
                        f"for {cache['postings_count']} postings"
                    ),
                    "current": 0,
                    "total": cache["batch_total"],
                },
            )

        elif node_name == "analyze_batch":
            batches = delta.get("batch_summaries") or []
            if batches and isinstance(batches[0], BatchSummary):
                bs = batches[0]
                cache["batches_done"] = cache.get("batches_done", 0) + 1
                emit(
                    node_name,
                    "batch_progress",
                    {
                        "index": bs.batch_index,
                        "total": cache["batch_total"],
                        "relevant": bs.demand.n_relevant,
                        "dropped": len(bs.dropped),
                    },
                )
                if bs.dropped:
                    emit(
                        node_name,
                        "warning",
                        {
                            "message": (
                                f"Batch {bs.batch_index + 1}: dropped "
                                f"{len(bs.dropped)} noise posting(s)."
                            )
                        },
                    )
            if int(delta.get("analysis_retries") or 0) > 0:
                emit(
                    node_name,
                    "warning",
                    {"message": "Batch extraction triggered structured-output retry."},
                )

        elif node_name == "merge_analysis":
            merged = delta.get("merged_analysis")
            if merged is not None:
                comp = merged.compensation
                emit(
                    node_name,
                    "node_progress",
                    {
                        "message": (
                            f"Merged {merged.total_postings} postings "
                            f"({comp.n_disclosed} disclosed salaries)"
                        ),
                        "current": cache["batch_total"],
                        "total": cache["batch_total"],
                    },
                )

        elif node_name == "synthesize_brief":
            if int(delta.get("brief_retries") or 0) > 0:
                emit(
                    node_name,
                    "warning",
                    {
                        "message": (
                            "Synthesis repaired structured brief output after validation check."
                        )
                    },
                )
            brief = delta.get("brief")
            if isinstance(brief, MarketBrief) and any(
                "Deterministic fallback brief" in str(a) for a in brief.run_notes.assumptions
            ):
                emit(
                    node_name,
                    "warning",
                    {
                        "message": (
                            "Used deterministic fallback brief after repeated " "validation error."
                        )
                    },
                )
            del run_id

    async def load_brief_artifacts(self, run_ref: str) -> dict[str, Any] | None:
        """Return brief JSON, Markdown, and 20-bucket histogram for a completed run."""
        record = await self.store.get_run(run_ref)
        if record is None:
            return None
        graph = self._build_graph()
        cfg = self._run_config(record)
        snap = await graph.aget_state(cfg)
        values = dict(snap.values or {}) if snap else {}
        brief = values.get("brief")
        postings = list(values.get("postings") or [])

        out_dir = Path(record.output_dir)
        json_path = out_dir / "brief.json"
        md_path = out_dir / "brief.md"

        if not isinstance(brief, MarketBrief) and not json_path.is_file():
            return None

        if isinstance(brief, MarketBrief):
            from talent_scout.nodes.render import render_json, render_markdown

            brief_dict = brief.model_dump()
            brief_md = render_markdown(brief)
            brief_json_str = render_json(brief)
        else:
            brief_json_str = json_path.read_text(encoding="utf-8")
            brief = MarketBrief.model_validate_json(brief_json_str)
            brief_dict = brief.model_dump()
            brief_md = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""

        return {
            "run_id": record.run_id,
            "thread_id": record.thread_id,
            "json": brief_dict,
            "raw_json": brief_json_str,
            "markdown": brief_md,
            "histogram": build_salary_histogram(
                postings, currency=brief.recommendations.salary_band.currency
            ),
        }

    async def load_postings_page(
        self,
        run_ref: str,
        *,
        page: int = 1,
        page_size: int = 25,
        q: str = "",
        skill: str = "",
        disclosed_only: bool = False,
        ids: Sequence[str] = (),
    ) -> dict[str, Any] | None:
        """Return paginated, filterable postings stored in SQLite checkpoint state."""
        record = await self.store.get_run(run_ref)
        if record is None:
            return None
        graph = self._build_graph()
        snap = await graph.aget_state(self._run_config(record))
        values = dict(snap.values or {}) if snap else {}
        postings: list[NormalizedPosting] = list(values.get("postings") or [])

        id_filter = {item.strip() for item in ids if item.strip()}
        q_low = q.strip().lower()
        skill_low = skill.strip().lower()

        filtered: list[dict[str, Any]] = []
        for p in postings:
            if id_filter and p.id not in id_filter:
                continue
            if skill_low and not any(s.lower() == skill_low for s in p.skills):
                continue
            is_disc = bool(p.salary and p.salary.is_disclosed and not p.salary.is_predicted)
            if disclosed_only and not is_disc:
                continue
            if q_low and (
                q_low not in p.title.lower()
                and q_low not in p.company.lower()
                and q_low not in p.location.lower()
                and q_low not in p.id.lower()
            ):
                continue
            filtered.append(
                {
                    "id": p.id,
                    "title": p.title,
                    "company": p.company,
                    "location": p.location,
                    "created_at": p.created_at.isoformat() if p.created_at else None,
                    "skills": list(p.skills),
                    "annual_min": p.salary.annual_min if p.salary else None,
                    "annual_max": p.salary.annual_max if p.salary else None,
                    "annual_median": p.salary.annual_mid if p.salary else None,
                    "currency": p.salary.currency if p.salary else None,
                    "is_disclosed": is_disc,
                    "is_predicted": bool(p.salary and p.salary.is_predicted),
                    "redirect_url": p.redirect_url,
                }
            )

        total = len(filtered)
        start = (page - 1) * page_size
        end = start + page_size
        return {
            "run_id": record.run_id,
            "thread_id": record.thread_id,
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": max(1, math.ceil(total / page_size)) if total else 1,
            "items": filtered[start:end],
        }

    async def shutdown(self) -> None:
        """Cancel in-flight run tasks gracefully during server shutdown."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        for channel in self._channels.values():
            channel.close()
        self._channels.clear()
