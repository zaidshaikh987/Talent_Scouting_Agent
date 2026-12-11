"""Structured logging utilities carrying run_id and node name on every line."""

from __future__ import annotations

import logging
from contextvars import ContextVar
from typing import Any

_RUN_ID: ContextVar[str] = ContextVar("talent_scout_run_id", default="-")
_NODE_NAME: ContextVar[str] = ContextVar("talent_scout_node_name", default="-")

LOG_FORMAT = "%(asctime)s | %(levelname)s | run_id=%(run_id)s | node=%(node)s | %(message)s"


class RunContextFilter(logging.Filter):
    """Inject run_id and node fields into every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Attach run_id and node attributes when missing."""
        if not hasattr(record, "run_id"):
            record.run_id = _RUN_ID.get()
        if not hasattr(record, "node"):
            record.node = _NODE_NAME.get()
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


def configure_logging(level: str = "INFO") -> None:
    """Configure package logger formatting with run_id and node name."""
    pkg_logger = logging.getLogger("talent_scout")
    pkg_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not pkg_logger.handlers:
        handler = logging.StreamHandler()
        handler.addFilter(RunContextFilter())
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        pkg_logger.addHandler(handler)
    pkg_logger.propagate = False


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
