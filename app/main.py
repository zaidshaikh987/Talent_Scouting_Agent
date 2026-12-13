"""FastAPI web console wrapping the LangGraph Talent Market Scout agent."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.events import RunEventChannel
from app.runner import ConsoleRunner
from app.store import RunRecord, RunStore, SanitizedRequest

APP_DIR: Path = Path(__file__).resolve().parent
STATIC_DIR: Path = APP_DIR / "static"
TEMPLATES_DIR: Path = APP_DIR / "templates"


class StartRunRequest(BaseModel):
    """Validated POST /runs payload."""

    model_config = ConfigDict(extra="forbid")

    role: str = Field(min_length=1, max_length=200)
    location: str = Field(default="", max_length=200)
    seniority: str | None = Field(default=None, max_length=80)
    work_mode: Literal["remote", "onsite", "hybrid", "any"] | None = None
    currency: str | None = Field(default=None, max_length=3)

    @field_validator("role")
    @classmethod
    def _validate_non_blank_role(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("role cannot be empty or whitespace.")
        return cleaned

    @field_validator("location", mode="before")
    @classmethod
    def _clean_location(cls, value: Any) -> str:
        return str(value or "").strip()

    @field_validator("seniority", mode="before")
    @classmethod
    def _clean_optional(cls, value: Any) -> str | None:
        cleaned = str(value or "").strip()
        return cleaned or None

    @field_validator("work_mode", mode="before")
    @classmethod
    def _clean_work_mode(cls, value: Any) -> str | None:
        cleaned = str(value or "").strip().lower()
        return cleaned or None

    @field_validator("currency", mode="before")
    @classmethod
    def _clean_currency(cls, value: Any) -> str | None:
        cleaned = str(value or "").strip().upper()
        return cleaned or None


class ResumeRunRequest(BaseModel):
    """Validated POST /runs/{id}/resume payload for clarify or plan_approval."""

    model_config = ConfigDict(extra="forbid")

    answers: list[str] | None = None
    answer: str | None = None
    action: Literal["approve", "edit", "cancel"] | None = None
    approved: bool | None = None
    edited_plan: dict[str, Any] | None = None
    comment: str | None = None


class PlanEditRequest(BaseModel):
    """Validated POST /runs/{id}/plan/edit payload."""

    model_config = ConfigDict(extra="forbid")

    edited_plan: dict[str, Any]
    comment: str | None = None


def _parse_last_event_id(request: Request, last_event_id_q: int | None) -> int:
    header_val = request.headers.get("last-event-id", "").strip()
    if header_val.isdigit():
        return int(header_val)
    if last_event_id_q is not None and last_event_id_q >= 0:
        return last_event_id_q
    return 0


def _serialize_run_summary(record: RunRecord) -> dict[str, Any]:
    return {
        "run_id": record.run_id,
        "thread_id": record.thread_id,
        "request": record.request.model_dump(),
        "status": record.status,
        "pause_kind": record.pause_kind,
        "pause_payload": record.pause_payload,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "error_message": record.error_message,
        "last_seq": record.last_seq,
    }


def _sse_stream(
    channel: RunEventChannel,
    *,
    last_event_id: int,
    heartbeat_seconds: float,
) -> AsyncIterator[str]:
    async def _gen() -> AsyncIterator[str]:
        yield "retry: 2000\n\n"
        queue = channel.subscribe()
        try:
            replayed_max = last_event_id
            for ev in channel.replay_since(last_event_id):
                yield ev.to_sse_frame()
                replayed_max = max(replayed_max, ev.seq)

            if channel.is_closed:
                return

            while True:
                try:
                    async with asyncio.timeout(heartbeat_seconds):
                        live_ev = await queue.get()
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                if live_ev is None:
                    break
                if live_ev.seq <= replayed_max:
                    continue
                replayed_max = live_ev.seq
                yield live_ev.to_sse_frame()
        finally:
            channel.unsubscribe(queue)

    return _gen()


def create_app(
    *,
    db_path: Path | None = None,
    outputs_dir: Path | None = None,
    config_overrides: dict[str, Any] | None = None,
    heartbeat_seconds: float = 15.0,
) -> FastAPI:
    """Create and configure the FastAPI local-first Talent Market Scout web console."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        store = RunStore(db_path=db_path, outputs_dir=outputs_dir)
        await store.open()
        runner = ConsoleRunner(store, config_overrides=config_overrides)
        application.state.store = store
        application.state.runner = runner
        application.state.heartbeat_seconds = heartbeat_seconds
        try:
            yield
        finally:
            await runner.shutdown()
            await store.close()

    application = FastAPI(
        title="Talent Market Scout Console",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$",
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Last-Event-ID"],
    )
    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    def _runner(request: Request) -> ConsoleRunner:
        return request.app.state.runner  # type: ignore[no-any-return]

    def _store(request: Request) -> RunStore:
        return request.app.state.store  # type: ignore[no-any-return]

    @application.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @application.get("/healthz")
    async def healthz(request: Request) -> JSONResponse:
        store = _store(request)
        try:
            cursor = await store._db().execute("SELECT 1")
            await cursor.fetchone()
            await cursor.close()
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"SQLite unavailable: {exc}") from exc
        return JSONResponse({"status": "ok", "db": "sqlite", "db_path": store.db_path.name})

    @application.post("/runs")
    async def create_run(body: StartRunRequest, request: Request) -> JSONResponse:
        runner = _runner(request)
        req_model = SanitizedRequest(**body.model_dump())
        record = await runner.start_run(req_model)
        return JSONResponse({"run_id": record.run_id, "thread_id": record.thread_id})

    @application.get("/runs")
    async def list_runs(request: Request, limit: int = Query(15, ge=1, le=50)) -> JSONResponse:
        records = await _store(request).list_runs(limit=limit)
        return JSONResponse({"runs": [_serialize_run_summary(r) for r in records]})

    @application.get("/runs/{run_ref}")
    async def get_run(run_ref: str, request: Request) -> JSONResponse:
        record = await _store(request).get_run(run_ref)
        if record is None:
            raise HTTPException(status_code=404, detail="Run not found.")
        return JSONResponse(_serialize_run_summary(record))

    @application.get("/runs/{run_ref}/events")
    async def stream_events(
        run_ref: str,
        request: Request,
        last_event_id: int | None = Query(default=None, ge=0),
    ) -> StreamingResponse:
        runner = _runner(request)
        resolved = await runner.get_channel(run_ref)
        if resolved is None:
            raise HTTPException(status_code=404, detail="Run not found.")
        _record, channel = resolved
        since_seq = _parse_last_event_id(request, last_event_id)
        hb = float(getattr(request.app.state, "heartbeat_seconds", 15.0))
        return StreamingResponse(
            _sse_stream(channel, last_event_id=since_seq, heartbeat_seconds=hb),
            media_type="text/event-stream",
            headers={
                "X-Accel-Buffering": "no",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
        )

    @application.post("/runs/{run_ref}/resume")
    async def resume_run(run_ref: str, body: ResumeRunRequest, request: Request) -> JSONResponse:
        payload = body.model_dump(exclude_none=True)
        if not payload:
            raise HTTPException(status_code=422, detail="Empty resume payload.")
        try:
            updated = await _runner(request).resume_run(run_ref, payload)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="Run not found.")
        return JSONResponse(_serialize_run_summary(updated))

    @application.post("/runs/{run_ref}/plan/edit")
    async def edit_plan(run_ref: str, body: PlanEditRequest, request: Request) -> JSONResponse:
        try:
            updated = await _runner(request).resume_run(
                run_ref,
                {
                    "action": "edit",
                    "edited_plan": body.edited_plan,
                    "comment": body.comment or "Edited from search plan panel",
                },
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="Run not found.")
        return JSONResponse(_serialize_run_summary(updated))

    @application.get("/runs/{run_ref}/brief")
    async def get_brief(
        run_ref: str,
        request: Request,
        format: Literal["bundle", "json", "md"] = Query(default="bundle"),
        download: bool = Query(default=False),
    ) -> Any:
        artifacts = await _runner(request).load_brief_artifacts(run_ref)
        if artifacts is None:
            raise HTTPException(status_code=404, detail="Brief not ready or run not found.")

        short_id = artifacts["run_id"][:8]
        if format == "json":
            headers = (
                {"Content-Disposition": f'attachment; filename="brief-{short_id}.json"'}
                if download
                else {}
            )
            return PlainTextResponse(
                artifacts["raw_json"],
                media_type="application/json; charset=utf-8",
                headers=headers,
            )
        if format == "md":
            headers = (
                {"Content-Disposition": f'attachment; filename="brief-{short_id}.md"'}
                if download
                else {}
            )
            return PlainTextResponse(
                artifacts["markdown"],
                media_type="text/markdown; charset=utf-8",
                headers=headers,
            )
        return JSONResponse(
            {
                "run_id": artifacts["run_id"],
                "thread_id": artifacts["thread_id"],
                "json": artifacts["json"],
                "markdown": artifacts["markdown"],
                "histogram": artifacts["histogram"],
            }
        )

    @application.get("/runs/{run_ref}/postings")
    async def get_postings(
        run_ref: str,
        request: Request,
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=25, ge=1, le=100),
        q: str = Query(default=""),
        skill: str = Query(default=""),
        disclosed_only: bool = Query(default=False),
        ids: str = Query(default=""),
    ) -> JSONResponse:
        id_list = [part.strip() for part in ids.split(",") if part.strip()] if ids else []
        result = await _runner(request).load_postings_page(
            run_ref,
            page=page,
            page_size=page_size,
            q=q,
            skill=skill,
            disclosed_only=disclosed_only,
            ids=id_list,
        )
        if result is None:
            raise HTTPException(status_code=404, detail="Run not found.")
        return JSONResponse(result)

    @application.get("/partials/{partial_name}", response_class=HTMLResponse)
    async def render_partial(
        partial_name: Literal["clarify", "plan", "insight"],
        request: Request,
    ) -> HTMLResponse:
        context_map: dict[str, dict[str, Any]] = {
            "clarify": {
                "attempt": 1,
                "ambiguity": "Role or location requires clarification.",
                "questions": ["Which engineering discipline are you targeting?"],
            },
            "plan": {
                "plan": {
                    "title_variants": ["Data Analyst", "Business Intelligence Analyst"],
                    "location": "Bangalore",
                    "days_old": 30,
                    "target_count": 80,
                    "target_currency": "INR",
                }
            },
            "insight": {
                "dimension": "demand",
                "confidence": "High",
                "badge_class": "tag-high",
                "n": 25,
                "text": "Sample grounded market insight.",
                "posting_ids": ["id-1", "id-2", "id-3", "id-4", "id-5"],
            },
        }
        return templates.TemplateResponse(
            request=request,
            name=f"partials/{partial_name}.html",
            context=context_map[partial_name],
        )

    return application


app: FastAPI = create_app()
