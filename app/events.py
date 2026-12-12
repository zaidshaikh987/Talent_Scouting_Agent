"""Pydantic v2 SSE event models and monotonic ring-buffer event bus."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EventType = Literal[
    "run_started",
    "node_started",
    "node_progress",
    "node_finished",
    "batch_progress",
    "interrupt",
    "warning",
    "brief_delta",
    "brief_ready",
    "error",
]

EVENT_RING_SIZE: int = 500


class StreamEvent(BaseModel):
    """Typed SSE event envelope emitted by the runner and replayed on reconnect."""

    model_config = ConfigDict(extra="forbid")

    seq: int = Field(ge=1)
    node: str = Field(min_length=1)
    type: EventType
    ts: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    thread_id: str = Field(min_length=1)
    data: dict[str, Any] = Field(default_factory=dict)

    def to_sse_frame(self) -> str:
        """Format this event into standard text/event-stream wire framing."""
        payload = self.model_dump_json()
        return f"id: {self.seq}\nevent: {self.type}\ndata: {payload}\n\n"


class RunEventChannel:
    """In-memory ring buffer + fan-out queues for one active or historical run."""

    def __init__(
        self,
        *,
        thread_id: str,
        initial_events: list[StreamEvent] | None = None,
        initial_seq: int = 0,
        maxlen: int = EVENT_RING_SIZE,
    ) -> None:
        self.thread_id = thread_id
        self._buffer: deque[StreamEvent] = deque(initial_events or [], maxlen=maxlen)
        max_existing = max((ev.seq for ev in self._buffer), default=0)
        self._seq: int = max(initial_seq, max_existing)
        self._subscribers: set[asyncio.Queue[StreamEvent | None]] = set()
        self._closed: bool = False

    @property
    def last_seq(self) -> int:
        """Return highest issued sequence number."""
        return self._seq

    @property
    def is_closed(self) -> bool:
        """Return True once the run reached a terminal state and closed streams."""
        return self._closed

    def snapshot(self) -> list[StreamEvent]:
        """Return bounded event history in sequence order."""
        return list(self._buffer)

    def replay_since(self, last_event_id: int) -> list[StreamEvent]:
        """Return buffered events strictly newer than Last-Event-ID."""
        return [ev for ev in self._buffer if ev.seq > last_event_id]

    def publish(self, node: str, event_type: EventType, data: dict[str, Any]) -> StreamEvent:
        """Create, buffer, and fan out the next monotonic StreamEvent."""
        self._closed = False
        self._seq += 1
        event = StreamEvent(
            seq=self._seq,
            node=node,
            type=event_type,
            thread_id=self.thread_id,
            data=data,
        )
        self._buffer.append(event)
        for queue in list(self._subscribers):
            queue.put_nowait(event)
        return event

    def close(self) -> None:
        """Signal active SSE subscribers that the run has terminated."""
        self._closed = True
        for queue in list(self._subscribers):
            queue.put_nowait(None)

    def reopen(self) -> None:
        """Re-arm channel before resuming a run after pause or retry."""
        self._closed = False

    def subscribe(self) -> asyncio.Queue[StreamEvent | None]:
        """Register a subscriber queue for live events."""
        queue: asyncio.Queue[StreamEvent | None] = asyncio.Queue()
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[StreamEvent | None]) -> None:
        """Remove a closed or disconnected SSE subscriber queue."""
        self._subscribers.discard(queue)
