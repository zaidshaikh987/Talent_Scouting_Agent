"""Shared fixtures: a filthy posting set, a fake client, and a graph harness."""

from __future__ import annotations

from pathlib import Path

import pytest

from talent_scout.graph import build_graph
from talent_scout.nodes import render as render_mod
from talent_scout.state import new_thread_config


@pytest.fixture(autouse=True)
def _isolate_samples_dir(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep offline tests isolated from repo samples/ and local .env credentials."""
    monkeypatch.setattr(render_mod, "SAMPLES_DIR", tmp_path / "samples")
    if request.node.get_closest_marker("live") is None:
        if request.path.parent.name != "acceptance":
            monkeypatch.chdir(tmp_path)
        for key in (
            "LLM_PROVIDER",
            "LLM_MODEL",
            "LLM_API_KEY",
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "ADZUNA_APP_ID",
            "ADZUNA_APP_KEY",
        ):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def filthy_postings() -> list[dict[str, object]]:
    """Hourly pay, missing salary, variant skills, one duplicate, one spam."""
    return [
        {
            "id": "filthy-1",
            "title": "Senior Backend Engineer",
            "company": {"display_name": "Acme Corp"},
            "location": {"display_name": "Bangalore, India"},
            "salary_min": None,
            "salary_max": None,
            "description": "$60/hr contract role using Postgres, PostgreSQL, and k8s.",
            "created": "2026-12-01T10:00:00Z",
        },
        {
            "id": "filthy-2",
            "title": "Senior Backend Engineer",
            "company": {"display_name": "Acme Corp"},
            "location": {"display_name": "Bangalore, India"},
            "salary_min": None,
            "salary_max": None,
            "description": "$60/hr contract role using Postgres, PostgreSQL, and k8s.",
            "created": "2026-12-01T10:00:00Z",
        },
        {
            "id": "filthy-3",
            "title": "URGENT!!! HIRING ROCKSTARS APPLY NOW $$$",
            "company": {"display_name": "Fast Cash Staffing"},
            "location": {"display_name": "Remote"},
            "salary_min": None,
            "salary_max": None,
            "description": "Make money fast click here!! No skills needed.",
            "created": "2026-12-02T09:00:00Z",
        },
    ]


@pytest.fixture
def fake_jobs_client(respx_mock: object) -> object:
    """Adzuna mocked; configured per phase as jobs API client lands."""
    return respx_mock


@pytest.fixture
def graph() -> object:
    """Compiled graph with an in-memory checkpointer."""
    return build_graph()


@pytest.fixture
def thread_config() -> dict[str, object]:
    """Stable thread_id for resume tests."""
    return new_thread_config("test-thread-1")
