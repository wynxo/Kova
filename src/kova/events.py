"""A tiny fan-out event bus shared across the server's background tasks."""

from __future__ import annotations

import asyncio
import threading
from typing import TypedDict


class ToolCallDelta(TypedDict):
    """Display-only cumulative argument snapshot, keyed by index within a model pass.

    The arguments string may be incomplete JSON. Only the subsequent tool_call
    event is executable. Consumers that do not display previews may ignore this.
    """

    type: str
    index: int
    id: str
    name: str
    arguments: str



class EventBus:
    """Deliver events without letting slow subscribers accumulate unbounded backlog."""

    DEFAULT_QUEUE_SIZE = 256

    def __init__(self, max_queue_size: int = DEFAULT_QUEUE_SIZE) -> None:
        if max_queue_size < 1:
            raise ValueError("max_queue_size must be positive")
        self.max_queue_size = max_queue_size
        self._subscribers: list[asyncio.Queue[dict]] = []
        self._lock = threading.Lock()

    def subscribe(self) -> asyncio.Queue[dict]:
        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=self.max_queue_size)
        with self._lock:
            self._subscribers.append(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict]) -> None:
        with self._lock:
            try:
                self._subscribers.remove(queue)
            except ValueError:
                pass

    def publish(self, event: dict) -> None:
        with self._lock:
            queues = list(self._subscribers)
        for queue in queues:
            if queue.full():
                # Keep the latest state/progress notifications for a slow or
                # suspended browser instead of retaining an unbounded backlog.
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(event)


class ConversationStates:
    """In-memory lifecycle state; a restarted server has no active turns."""

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self.states: dict[str, str] = {}

    def get(self, chat_id: str) -> str:
        return self.states.get(chat_id, "done")

    def transition(self, chat_id: str, event: str) -> None:
        state = {"turn_start": "working", "approval": "blocked-on-approval",
                 "question": "blocked-on-approval", "approval_resolved": "working",
                 "question_resolved": "working", "turn_end": "done"}.get(event)
        if state is not None:
            self.states[chat_id] = state
            self.bus.publish({"type": "conversation_state", "chat_id": chat_id, "state": state})
