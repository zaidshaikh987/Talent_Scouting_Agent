"""Tests for FastAPI SSE web console, SQLite restart persistence, and postings drill-down."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import uvicorn
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from app.events import RunEventChannel
from app.main import create_app
from app.runner import build_salary_histogram
from talent_scout.schemas import (
    BatchLLMOutput,
    ClarityVerdict,
    NormalizedPosting,
    NormalizedSalary,
    PostingSkills,
    SearchPlan,
)
from talent_scout.tools.jobs_api import AdzunaClient


class _ConsoleFakeLLM:
    def with_structured_output(
        self, schema: type[BaseModel], *, method: str = "json_schema"
    ) -> Any:
        del method

        class _R:
            def invoke(self, _messages: Any) -> Any:
                if schema is ClarityVerdict:
                    return ClarityVerdict(
                        is_clear=False,
                        questions=[
                            "Which engineering specialty are you hiring for?",
                            "Which city in Texas?",
                        ],
                        ambiguity="Role specialty and city unspecified.",
                    )
                if schema is SearchPlan:
                    return SearchPlan(
                        title_variants=["Software Engineer", "Backend Engineer"],
                        location="Austin, Texas",
                        country="us",
                        target_currency="USD",
                    )
                if schema is BatchLLMOutput:
                    return BatchLLMOutput(
                        posting_skills=[
                            PostingSkills(posting_id="p-1", skills=["Python", "PostgreSQL"]),
                            PostingSkills(posting_id="p-2", skills=["Python"]),
                        ]
                    )
                raise ValueError("Trigger deterministic MarketBrief fallback")

        return _R()

    def bind_tools(self, _tools: list[Any]) -> _ConsoleFakeLLM:
        return self

    def invoke(self, _messages: Any) -> AIMessage:
        return AIMessage(content="", tool_calls=[])  # type: ignore[arg-type]


def _adzuna_sample_payload() -> dict[str, Any]:
    now_iso = datetime.now(UTC).isoformat()
    results = []
    for idx in range(1, 20):
        results.append(
            {
                "id": f"p-{idx}",
                "title": "Software Engineer",
                "company": {"display_name": f"Acme {idx % 3}"},
                "location": {"display_name": "Austin, Texas"},
                "description": f"Role {idx} requiring Python, PostgreSQL, Docker experience.",
                "salary_min": 120000.0 + idx * 2500.0,
                "salary_max": 150000.0 + idx * 2500.0,
                "salary_is_predicted": "0",
                "created": now_iso,
                "redirect_url": f"https://example.com/jobs/{idx}",
            }
        )
    return {"count": len(results), "results": results}


async def _wait_for_status(
    client: httpx.AsyncClient, run_id: str, targets: set[str], timeout_s: float = 10.0
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        res = await client.get(f"/runs/{run_id}")
        assert res.status_code == 200
        body = res.json()
        if body["status"] in targets:
            return dict(body)
        await asyncio.sleep(0.05)
    raise AssertionError(f"Timed out waiting for run {run_id} in {targets}")


def _parse_sse_frames(raw_text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip() or block.strip().startswith("retry:") or block.strip() == ": ping":
            continue
        data_line = None
        for line in block.splitlines():
            if line.startswith("data:"):
                data_line = line[5:].strip()
        if data_line:
            frames.append(json.loads(data_line))
    return frames


class _SignalServer(uvicorn.Server):
    """Uvicorn server signaling an asyncio.Event right after socket bind."""

    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready_event = asyncio.Event()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self.ready_event.set()


@asynccontextmanager
async def _running_server(application: Any) -> AsyncIterator[str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = int(sock.getsockname()[1])
    sock.close()

    config = uvicorn.Config(application, host="127.0.0.1", port=port, log_level="warning")
    server = _SignalServer(config)
    task = asyncio.create_task(server.serve())
    await asyncio.wait_for(server.ready_event.wait(), timeout=5.0)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


@pytest.mark.asyncio
async def test_console_full_sse_lifecycle_replay_and_restart_survival(
    respx_mock: respx.MockRouter,
    tmp_path: Path,
) -> None:
    respx_mock.route(host="127.0.0.1").pass_through()
    respx_mock.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/us/search/\d+").mock(
        return_value=httpx.Response(200, json=_adzuna_sample_payload())
    )
    db_file = tmp_path / "runs.db"
    out_dir = tmp_path / "outputs"
    overrides = {
        "llm": _ConsoleFakeLLM(),
        "jobs_client": AdzunaClient(app_id="test_id", app_key="test_key"),
    }

    # Boot App 1 -> hit Pause 1 (clarify)
    app1 = create_app(
        db_path=db_file,
        outputs_dir=out_dir,
        config_overrides=overrides,
        heartbeat_seconds=0.05,
    )
    async with (
        _running_server(app1) as base_url1,
        httpx.AsyncClient(base_url=base_url1, timeout=10.0) as c1,
    ):
        assert (await c1.get("/")).status_code == 200
        assert (await c1.get("/healthz")).json()["status"] == "ok"
        for name in ("clarify", "plan", "insight"):
            assert (await c1.get(f"/partials/{name}")).status_code == 200

        start_res = await c1.post(
            "/runs",
            json={"role": "Engineer", "location": "Texas"},
        )
        assert start_res.status_code == 200
        run_info = start_res.json()
        run_id = run_info["run_id"]
        thread_id = run_info["thread_id"]
        assert run_id and thread_id

        paused_meta = await _wait_for_status(c1, run_id, {"paused"})
        assert paused_meta["pause_kind"] == "clarify"
        assert paused_meta["pause_payload"]["attempt"] == 1

        # Verify heartbeat keeps SSE connection open while paused
        chunks: list[str] = []
        async with c1.stream("GET", f"/runs/{run_id}/events") as sse_resp:
            assert sse_resp.headers["cache-control"] == "no-cache"
            assert sse_resp.headers["x-accel-buffering"] == "no"
            async for line in sse_resp.aiter_lines():
                chunks.append(line)
                if line == ": ping":
                    break
        joined = "\n".join(chunks)
        assert "retry: 2000" in joined
        assert ": ping" in joined
        events_1 = _parse_sse_frames(joined)
        assert any(ev["type"] == "run_started" for ev in events_1)
        assert any(ev["type"] == "interrupt" and ev["data"]["kind"] == "clarify" for ev in events_1)

        # Verify Last-Event-ID filtering
        filtered_chunks: list[str] = []
        async with c1.stream(
            "GET",
            f"/runs/{run_id}/events",
            headers={"Last-Event-ID": "2"},
        ) as replay_resp:
            async for line in replay_resp.aiter_lines():
                filtered_chunks.append(line)
                if line == ": ping":
                    break
        replayed = _parse_sse_frames("\n".join(filtered_chunks))
        assert all(ev["seq"] > 2 for ev in replayed)

    # Simulate complete server shutdown & restart pointing at the same SQLite ./runs.db
    app2 = create_app(
        db_path=db_file,
        outputs_dir=out_dir,
        config_overrides=overrides,
        heartbeat_seconds=0.05,
    )
    async with (
        _running_server(app2) as base_url2,
        httpx.AsyncClient(base_url=base_url2, timeout=15.0) as c2,
    ):
        restored = (await c2.get(f"/runs/{run_id}")).json()
        assert restored["status"] == "paused"
        assert restored["thread_id"] == thread_id

        # Resume clarify -> reaches plan_approval
        r_clar = await c2.post(
            f"/runs/{run_id}/resume",
            json={"answers": ["Software", "Austin, Texas"]},
        )
        assert r_clar.status_code == 200
        plan_meta = await _wait_for_status(c2, run_id, {"paused"})
        assert plan_meta["pause_kind"] == "plan_approval"

        # Edit plan via /plan/edit -> re-enters plan_search and returns refreshed plan_approval
        r_edit = await c2.post(
            f"/runs/{run_id}/plan/edit",
            json={"edited_plan": {"days_old": 60}},
        )
        assert r_edit.status_code == 200
        edited_meta = await _wait_for_status(c2, run_id, {"paused"})
        assert edited_meta["pause_kind"] == "plan_approval"

        # Approve plan -> reaches completion + brief_ready
        r_app = await c2.post(f"/runs/{run_id}/resume", json={"action": "approve"})
        assert r_app.status_code == 200
        done_meta = await _wait_for_status(c2, run_id, {"completed"}, timeout_s=15.0)
        assert done_meta["status"] == "completed"

        # Verify full replay from seq 0 includes batch_progress, brief_delta, brief_ready
        all_lines: list[str] = []
        async with c2.stream("GET", f"/runs/{run_id}/events") as full_sse:
            async for line in full_sse.aiter_lines():
                all_lines.append(line)
        all_events = _parse_sse_frames("\n".join(all_lines))
        ev_types = [ev["type"] for ev in all_events]
        assert "batch_progress" in ev_types
        assert "brief_delta" in ev_types
        assert "brief_ready" in ev_types
        # Ensure monotonic seq & no secret leakage
        seqs = [ev["seq"] for ev in all_events]
        assert seqs == sorted(set(seqs))
        assert "test_key" not in "\n".join(all_lines)

        # Brief bundle, download endpoints, and 20-bucket histogram
        brief_bundle = (await c2.get(f"/runs/{run_id}/brief")).json()
        assert len(brief_bundle["histogram"]["buckets"]) == 20
        assert (await c2.get(f"/runs/{run_id}/brief?format=json&download=1")).status_code == 200
        md_dl = await c2.get(f"/runs/{run_id}/brief?format=md&download=1")
        assert md_dl.status_code == 200
        assert "attachment;" in md_dl.headers["content-disposition"]

        # Postings pagination & evidence ID drill-down filter
        page1 = (
            await c2.get(f"/runs/{run_id}/postings?page=1&page_size=5&disclosed_only=true")
        ).json()
        assert page1["total"] == 19
        assert len(page1["items"]) == 5
        ids_res = (await c2.get(f"/runs/{run_id}/postings?ids=p-1,p-2")).json()
        assert ids_res["total"] == 2

        # Cancelling an already-completed run is rejected cleanly (409)
        cancel_done = await c2.post(f"/runs/{run_id}/resume", json={"action": "cancel"})
        assert cancel_done.status_code == 409


@pytest.mark.asyncio
async def test_console_error_redaction_and_cancel_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in (
        "LLM_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "ADZUNA_APP_ID",
        "ADZUNA_APP_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    app = create_app(db_path=tmp_path / "err.db", outputs_dir=tmp_path / "out")
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            res = await c.post("/runs", json={"role": "Data Analyst", "location": "Bangalore"})
            run_id = res.json()["run_id"]
            err_meta = await _wait_for_status(c, run_id, {"error"})
            assert "Missing LLM API key" in (err_meta["error_message"] or "")

            # Cancel unknown run -> 404
            assert (
                await c.post("/runs/unknown/resume", json={"action": "cancel"})
            ).status_code == 404
            # Blank role -> 422
            assert (await c.post("/runs", json={"role": "   "})).status_code == 422


def test_salary_histogram_and_event_ring_buffer() -> None:
    postings = [
        NormalizedPosting(
            id="d1",
            fingerprint="fp-d1-0001",
            title="Engineer",
            company="Acme",
            location="Austin",
            salary=NormalizedSalary(
                annual_min=100000.0,
                annual_max=120000.0,
                annual_mid=110000.0,
                currency="USD",
                is_disclosed=True,
                is_predicted=False,
            ),
        ),
        NormalizedPosting(
            id="p1",
            fingerprint="fp-p1-0001",
            title="Engineer",
            company="Acme",
            location="Austin",
            salary=NormalizedSalary(
                annual_min=900000.0,
                annual_max=900000.0,
                annual_mid=900000.0,
                currency="USD",
                is_disclosed=False,
                is_predicted=True,
            ),
        ),
    ]
    hist = build_salary_histogram(postings, currency="USD", buckets=20)
    assert hist["count"] == 1
    assert len(hist["buckets"]) == 20

    bus = RunEventChannel(thread_id="t-1", maxlen=3)
    for idx in range(5):
        bus.publish("intake", "node_progress", {"step": idx})
    assert [ev.seq for ev in bus.snapshot()] == [3, 4, 5]
    assert [ev.seq for ev in bus.replay_since(3)] == [4, 5]
