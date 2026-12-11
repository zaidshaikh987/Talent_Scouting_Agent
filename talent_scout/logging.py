"""Structured logging utilities carrying run_id and node name on every line."""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from pathlib import Path
from typing import Any

_RUN_ID: ContextVar[str] = ContextVar("talent_scout_run_id", default="-")
_NODE_NAME: ContextVar[str] = ContextVar("talent_scout_node_name", default="-")

LOG_FORMAT = "%(asctime)s | %(levelname)s | run_id=%(run_id)s | node=%(node)s | %(message)s"
_SECRET_QUERY_RE = re.compile(r"(app_key|api_key|key)=([^&\s\"']+)", flags=re.IGNORECASE)


class RunContextFilter(logging.Filter):
    """Inject run_id and node fields into every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Attach run_id and node attributes when missing."""
        if not hasattr(record, "run_id"):
            record.run_id = _RUN_ID.get()
        if not hasattr(record, "node"):
            record.node = _NODE_NAME.get()
        return True


class SecretRedactFilter(logging.Filter):
    """Mask sensitive query secrets (such as Adzuna app_key) before logging."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact sensitive URL query params in rendered message text."""
        msg = record.getMessage()
        redacted = _SECRET_QUERY_RE.sub(r"\1=***", msg)
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        return True


class _ScoutLoggerAdapter(logging.LoggerAdapter[logging.Logger]):
    """LoggerAdapter that merges default run_id and node into every record."""

    def process(self, msg: Any, kwargs: Any) -> tuple[Any, Any]:
        extra = dict(self.extra) if self.extra else {}
        if "extra" in kwargs and isinstance(kwargs["extra"], dict):
            extra.update(kwargs["extra"])
        if not extra.get("run_id"):
            extra["run_id"] = _RUN_ID.get()
        kwargs["extra"] = extra
        return msg, kwargs


def _attach_handlers(
    target_logger: logging.Logger,
    resolved_level: int,
    log_file: Path | None,
) -> None:
    target_logger.setLevel(resolved_level)
    if not target_logger.handlers:
        stream_handler = logging.StreamHandler()
        stream_handler.addFilter(RunContextFilter())
        stream_handler.addFilter(SecretRedactFilter())
        stream_handler.setFormatter(logging.Formatter(LOG_FORMAT))
        target_logger.addHandler(stream_handler)

    if log_file is not None and not any(
        isinstance(h, logging.FileHandler) and Path(h.baseFilename) == log_file.resolve()
        for h in target_logger.handlers
    ):
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.addFilter(RunContextFilter())
        file_handler.addFilter(SecretRedactFilter())
        file_handler.setFormatter(logging.Formatter(LOG_FORMAT))
        target_logger.addHandler(file_handler)

    target_logger.propagate = False


def configure_logging(level: str = "INFO", *, log_file: Path | None = None) -> None:
    """Configure package and httpx logger formatting with run_id, node name, and redaction."""
    resolved = getattr(logging, level.upper(), logging.INFO)
    _attach_handlers(logging.getLogger("talent_scout"), resolved, log_file)
    _attach_handlers(logging.getLogger("httpx"), resolved, log_file)


def set_log_context(*, run_id: str | None = None, node: str | None = None) -> None:
    """Update contextual run_id and/or node name for subsequent logs."""
    if run_id is not None:
        _RUN_ID.set(run_id)
    if node is not None:
        _NODE_NAME.set(node)


def get_logger(node: str, run_id: str | None = None) -> logging.LoggerAdapter[logging.Logger]:
    """Return a logger adapter bound with node and optional run_id."""
    base = logging.getLogger(f"talent_scout.{node}")
    extra: dict[str, str] = {"node": node}
    if run_id is not None:
        extra["run_id"] = run_id
    return _ScoutLoggerAdapter(base, extra)
