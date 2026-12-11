"""Phase P0 tests: scaffold, config fail-closed, errors, logging, empty graph."""

from __future__ import annotations

import logging
from io import StringIO
from pathlib import Path

import pytest

from talent_scout.config import Settings, get_settings, validate_runtime_config
from talent_scout.errors import (
    ApiExhausted,
    ConfigError,
    InsufficientData,
    InvalidRequest,
    MalformedOutput,
    ScoutError,
)
from talent_scout.graph import build_graph
from talent_scout.logging import (
    RunContextFilter,
    SecretRedactFilter,
    configure_logging,
    get_logger,
    set_log_context,
)


def test_error_hierarchy() -> None:
    for cls in (InvalidRequest, ApiExhausted, MalformedOutput, InsufficientData, ConfigError):
        err = cls("boom", run_id="r1", node="intake")
        assert isinstance(err, ScoutError)
        assert err.run_id == "r1"
        assert err.node == "intake"


def test_config_fail_closed_on_missing_keys(monkeypatch: pytest.MonkeyPatch) -> None:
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
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    with pytest.raises(ConfigError):
        validate_runtime_config(settings, require_llm=True, require_jobs_api=False)
    with pytest.raises(ConfigError):
        validate_runtime_config(settings, require_llm=False, require_jobs_api=True)


def test_config_resolves_provider_specific_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "google")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    monkeypatch.setenv("ADZUNA_APP_ID", "app-id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "app-key")
    settings = get_settings()
    assert settings.resolve_llm_api_key() == "test-gem-key"
    validate_runtime_config(settings, require_llm=True, require_jobs_api=True)


def test_logging_includes_run_id_and_node() -> None:
    stream = StringIO()
    configure_logging("INFO")
    root = logging.getLogger("talent_scout")
    handler = logging.StreamHandler(stream)
    handler.addFilter(RunContextFilter())
    for existing in root.handlers:
        if existing.formatter:
            handler.setFormatter(existing.formatter)
            break
    root.addHandler(handler)
    try:
        set_log_context(run_id="run-123", node="intake")
        adapter = get_logger("intake", run_id="run-123")
        adapter.info("hello world")
        output = stream.getvalue()
        assert "run-123" in output
        assert "intake" in output
        assert "hello world" in output
    finally:
        root.removeHandler(handler)


def test_empty_graph_compiles(thread_config: dict[str, object]) -> None:
    compiled = build_graph()
    assert compiled is not None
    assert "configurable" in thread_config
    assert compiled.get_graph() is not None


def test_logging_redacts_secrets_and_writes_file(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "scout.log"
    configure_logging("INFO", log_file=log_path)
    httpx_logger = logging.getLogger("httpx")
    httpx_logger.info(
        'HTTP Request: GET https://api.adzuna.com/v1/api/jobs/in/search/1?app_id=id1&app_key=supersecret99 "HTTP/1.1 200 OK"'
    )
    for h in httpx_logger.handlers:
        h.flush()
    contents = log_path.read_text(encoding="utf-8")
    assert "supersecret99" not in contents
    assert "app_key=***" in contents
    assert SecretRedactFilter().filter(
        logging.LogRecord("x", logging.INFO, "", 0, "app_key=%s", ("secretval",), None)
    )
