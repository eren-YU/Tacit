"""Thread-safe in-process SSE EventBus for real-time local UI updates."""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator

HEARTBEAT_INTERVAL_SECONDS: float = 15.0

KNOWN_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "substrate.updated",
        "scan.progress",
        "todo.changed",
        "folio.updated",
        "ledger.changed",
        "knowledge.changed",
        "injection.logged",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def format_sse_event(event_type: str, payload: dict[str, Any]) -> str:
    """Format a named Server-Sent Event frame matching Tacit's SSE JSON convention."""
    clean_event = (
        str(event_type or "message").replace("\r", "").replace("\n", "").strip()
        or "message"
    )
    serialized = json.dumps(payload, ensure_ascii=False, default=str)
    return f"event: {clean_event}\ndata: {serialized}\n\n"


def _enqueue_drop_oldest(
    queue: asyncio.Queue[dict[str, Any]],
    message: dict[str, Any],
) -> None:
    try:
        queue.put_nowait(message)
    except asyncio.QueueFull:
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            pass


class EventBus:
    """Thread-safe in-process pub/sub bus bridging worker threads and async SSE streams.

    Each subscribed ``asyncio.Queue`` receives event dicts of shape:
    ``{"event": event_type, "data": payload, "at": iso_utc_timestamp}``.
    """

    def __init__(self, max_queue_size: int = 256) -> None:
        self._max_queue_size = max(1, int(max_queue_size))
        self._lock = threading.Lock()
        self._subscribers: list[
            tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]
        ] = []

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    @asynccontextmanager
    async def subscribe(
        self,
        *,
        max_queue_size: int | None = None,
    ) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        """Register an async subscriber queue bound to the current running event loop."""
        loop = asyncio.get_running_loop()
        size = max(1, int(max_queue_size)) if max_queue_size is not None else self._max_queue_size
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=size)
        entry = (loop, queue)
        with self._lock:
            self._subscribers.append(entry)
        try:
            yield queue
        finally:
            with self._lock:
                try:
                    self._subscribers.remove(entry)
                except ValueError:
                    pass

    def publish(self, event_type: str, payload: dict[str, Any]) -> int:
        """Synchronously fan out an event to all subscribers from any thread or coroutine.

        Returns the number of active subscribers to which the event was queued or scheduled.
        """
        clean_type = str(event_type or "").replace("\r", "").replace("\n", "").strip()
        if not clean_type:
            raise ValueError("event_type must be a non-empty string")
        message: dict[str, Any] = {
            "event": clean_type,
            "data": dict(payload),
            "at": _utc_now_iso(),
        }

        try:
            running_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        with self._lock:
            snapshot = list(self._subscribers)

        delivered = 0
        stale: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []
        for entry in snapshot:
            sub_loop, queue = entry
            if sub_loop.is_closed():
                stale.append(entry)
                continue
            if running_loop is sub_loop:
                _enqueue_drop_oldest(queue, message)
                delivered += 1
            else:
                try:
                    sub_loop.call_soon_threadsafe(_enqueue_drop_oldest, queue, message)
                    delivered += 1
                except RuntimeError:
                    stale.append(entry)

        if stale:
            with self._lock:
                self._subscribers = [e for e in self._subscribers if e not in stale]
        return delivered


event_bus = EventBus()

__all__ = [
    "EventBus",
    "HEARTBEAT_INTERVAL_SECONDS",
    "KNOWN_EVENT_TYPES",
    "event_bus",
    "format_sse_event",
]
