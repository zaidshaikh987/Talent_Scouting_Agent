"""SQLite run registry and AsyncSqliteSaver lifecycle backed by ./runs.db."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import aiosqlite
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from pydantic import BaseModel, ConfigDict, Field

from app.events import EVENT_RING_SIZE, StreamEvent
from talent_scout import schemas
from talent_scout.config import PROJECT_ROOT

RunStatus = Literal["running", "paused", "completed", "error", "cancelled"]

DEFAULT_RUNS_DB_PATH: Path = PROJECT_ROOT / "runs.db"
DEFAULT_RUN_OUTPUTS_DIR: Path = PROJECT_ROOT / "run_outputs"
_ALLOWED_MSGPACK_MODULES = [("talent_scout.schemas", name) for name in dir(schemas)]


def resolve_runs_db_path() -> Path:
    """Resolve SQLite checkpointer/registry path from env or default ./runs.db."""
    env_val = os.environ.get("SCOUT_RUNS_DB", "").strip()
    return Path(env_val) if env_val else DEFAULT_RUNS_DB_PATH


def resolve_outputs_dir() -> Path:
    """Resolve base output directory for console runs."""
    env_val = os.environ.get("SCOUT_RUN_OUTPUTS_DIR", "").strip()
    return Path(env_val) if env_val else DEFAULT_RUN_OUTPUTS_DIR


class SanitizedRequest(BaseModel):
    """Non-secret request summary safe to persist and emit over SSE."""

    model_config = ConfigDict(extra="forbid")

    role: str
    location: str = ""
    seniority: str | None = None
    work_mode: str | None = None
    currency: str | None = None


class RunRecord(BaseModel):
    """Persistent metadata record for one scout run and thread."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    thread_id: str
    request: SanitizedRequest
    status: RunStatus = "running"
    pause_kind: str | None = None
    pause_payload: dict[str, Any] | None = None
    output_dir: str
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    error_message: str | None = None
    last_seq: int = 0
    events: list[StreamEvent] = Field(default_factory=list)


_CREATE_RUNS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS console_runs (
    run_id TEXT PRIMARY KEY,
    thread_id TEXT UNIQUE NOT NULL,
    request_json TEXT NOT NULL,
    status TEXT NOT NULL,
    pause_kind TEXT,
    pause_payload_json TEXT,
    output_dir TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    error_message TEXT,
    last_seq INTEGER NOT NULL DEFAULT 0,
    events_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_console_runs_thread ON console_runs(thread_id);
CREATE INDEX IF NOT EXISTS idx_console_runs_updated ON console_runs(updated_at DESC);
"""


class RunStore:
    """SQLite persistence manager owning AsyncSqliteSaver and run registry rows."""

    def __init__(
        self,
        db_path: Path | None = None,
        outputs_dir: Path | None = None,
    ) -> None:
        self.db_path = db_path if db_path is not None else resolve_runs_db_path()
        self.outputs_dir = outputs_dir if outputs_dir is not None else resolve_outputs_dir()
        self._conn: aiosqlite.Connection | None = None
        self._checkpointer: AsyncSqliteSaver | None = None

    @property
    def checkpointer(self) -> AsyncSqliteSaver:
        """Return initialized AsyncSqliteSaver checkpointer."""
        if self._checkpointer is None:
            raise RuntimeError("RunStore.open() must be awaited before accessing checkpointer.")
        return self._checkpointer

    async def open(self) -> None:
        """Open SQLite connection, configure WAL, and initialize LangGraph tables."""
        if self._conn is not None:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(str(self.db_path))
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA synchronous=NORMAL;")
        await conn.executescript(_CREATE_RUNS_TABLE_SQL)
        await conn.commit()

        serde = JsonPlusSerializer(allowed_msgpack_modules=_ALLOWED_MSGPACK_MODULES)
        saver = AsyncSqliteSaver(conn, serde=serde)
        await saver.setup()
        self._conn = conn
        self._checkpointer = saver

    async def close(self) -> None:
        """Close underlying SQLite connection cleanly."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
            self._checkpointer = None

    def _db(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("RunStore is not open.")
        return self._conn

    @staticmethod
    def _row_to_record(row: Sequence[Any]) -> RunRecord:
        (
            run_id,
            thread_id,
            request_json,
            status,
            pause_kind,
            pause_payload_json,
            output_dir,
            created_at,
            updated_at,
            error_message,
            last_seq,
            events_json,
        ) = row
        raw_events = json.loads(events_json or "[]")
        return RunRecord(
            run_id=run_id,
            thread_id=thread_id,
            request=SanitizedRequest.model_validate_json(request_json),
            status=status,
            pause_kind=pause_kind,
            pause_payload=json.loads(pause_payload_json) if pause_payload_json else None,
            output_dir=output_dir,
            created_at=created_at,
            updated_at=updated_at,
            error_message=error_message,
            last_seq=int(last_seq or 0),
            events=[StreamEvent.model_validate(item) for item in raw_events],
        )

    async def create_run(self, record: RunRecord) -> RunRecord:
        """Insert a new run row into SQLite."""
        conn = self._db()
        bounded_events = [ev.model_dump() for ev in record.events[-EVENT_RING_SIZE:]]
        await conn.execute(
            """
            INSERT INTO console_runs (
                run_id, thread_id, request_json, status, pause_kind, pause_payload_json,
                output_dir, created_at, updated_at, error_message, last_seq, events_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.run_id,
                record.thread_id,
                record.request.model_dump_json(),
                record.status,
                record.pause_kind,
                json.dumps(record.pause_payload) if record.pause_payload is not None else None,
                record.output_dir,
                record.created_at,
                record.updated_at,
                record.error_message,
                record.last_seq,
                json.dumps(bounded_events),
            ),
        )
        await conn.commit()
        return record

    async def get_run(self, run_ref: str) -> RunRecord | None:
        """Look up a run record by run_id or thread_id."""
        conn = self._db()
        cursor = await conn.execute(
            """
            SELECT run_id, thread_id, request_json, status, pause_kind, pause_payload_json,
                   output_dir, created_at, updated_at, error_message, last_seq, events_json
            FROM console_runs
            WHERE run_id = ? OR thread_id = ?
            LIMIT 1
            """,
            (run_ref, run_ref),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return self._row_to_record(row) if row is not None else None

    async def list_runs(self, limit: int = 20) -> list[RunRecord]:
        """List recent runs ordered newest first."""
        conn = self._db()
        cursor = await conn.execute(
            """
            SELECT run_id, thread_id, request_json, status, pause_kind, pause_payload_json,
                   output_dir, created_at, updated_at, error_message, last_seq, events_json
            FROM console_runs
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_record(row) for row in rows]

    async def save_progress(
        self,
        run_id: str,
        *,
        status: RunStatus,
        pause_kind: str | None = None,
        pause_payload: dict[str, Any] | None = None,
        error_message: str | None = None,
        events: list[StreamEvent] | None = None,
        last_seq: int | None = None,
    ) -> None:
        """Persist updated run status, interrupt metadata, and event tail to SQLite."""
        conn = self._db()
        now = datetime.now(UTC).isoformat()
        fields = ["status = ?", "pause_kind = ?", "pause_payload_json = ?", "updated_at = ?"]
        params: list[Any] = [
            status,
            pause_kind,
            json.dumps(pause_payload) if pause_payload is not None else None,
            now,
        ]
        if error_message is not None or status in ("running", "paused", "completed"):
            fields.append("error_message = ?")
            params.append(error_message)
        if events is not None:
            bounded = [ev.model_dump() for ev in events[-EVENT_RING_SIZE:]]
            fields.append("events_json = ?")
            params.append(json.dumps(bounded))
        if last_seq is not None:
            fields.append("last_seq = ?")
            params.append(last_seq)

        params.append(run_id)
        await conn.execute(
            f"UPDATE console_runs SET {', '.join(fields)} WHERE run_id = ?",
            tuple(params),
        )
        await conn.commit()
