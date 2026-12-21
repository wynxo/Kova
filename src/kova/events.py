"""A bounded, replayable fan-out event bus for server background tasks."""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, TypedDict
from uuid import uuid4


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


@dataclass(frozen=True, eq=False)
class EventEnvelope(Mapping[str, Any]):
    """One event and its server-lifetime-unique SSE cursor.

    It also behaves like the original event dictionary for older in-process
    consumers that still index dequeued events by keys such as type or id.
    """

    event_id: str
    sequence: int
    event: dict

    def __getitem__(self, key: str) -> Any:
        return self.event[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.event)

    def __len__(self) -> int:
        return len(self.event)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, EventEnvelope):
            return (self.event_id, self.sequence, self.event) == (other.event_id, other.sequence, other.event)
        if isinstance(other, Mapping):
            return self.event == dict(other)
        return NotImplemented


@dataclass(frozen=True)
class EventSubscription:
    """Replay metadata plus a queue-compatible handle for existing subscribers."""

    queue: asyncio.Queue[EventEnvelope | None]
    initial_event_id: str
    replay: tuple[EventEnvelope, ...] = ()
    replay_gap: str | None = None

    def __getattr__(self, name: str):
        # Preserve the queue API (get_nowait, qsize, full, etc.) while exposing
        # replay metadata to the newer SSE endpoint.
        return getattr(self.queue, name)


class EventBus:
    """Fan out events with bounded queues and a bounded reconnect replay window.

    Event IDs include a random server-instance prefix so a cursor from before a
    restart cannot be mistaken for an event in the new process. A slow
    subscriber is disconnected on overflow; its Last-Event-ID can then replay
    the missed frames instead of silently skipping them.
    """

    DEFAULT_QUEUE_SIZE = 256
    DEFAULT_REPLAY_SIZE = 512

    def __init__(self, max_queue_size: int = DEFAULT_QUEUE_SIZE,
                 replay_size: int = DEFAULT_REPLAY_SIZE) -> None:
        if max_queue_size < 1:
            raise ValueError("queue size must be positive")
        if replay_size < 1:
            raise ValueError("replay_size must be positive")
        self.max_queue_size = max_queue_size
        self.replay_size = replay_size
        self._instance = uuid4().hex
        self._sequence = 0
        self._history: deque[EventEnvelope] = deque(maxlen=self.replay_size)
        self._subscribers: list[asyncio.Queue[EventEnvelope | None]] = []
        self._overflowed: set[asyncio.Queue[EventEnvelope | None]] = set()
        self._lock = threading.Lock()

    def _event_id(self) -> str:
        return f"{self._instance}:{self._sequence}"

    def subscribe(self, last_event_id: str | None = None) -> EventSubscription:
        """Subscribe from a cursor, replaying later frames when still available.

        A missing cursor starts at the current point in time. A cursor from a
        previous server instance, the future, or beyond the replay window
        yields a gap reason so the client can refresh its authoritative state.
        Replay is returned as a bounded snapshot rather than preloaded into the
        live queue, preserving strict ordering even when the queue is small.
        """
        queue: asyncio.Queue[EventEnvelope | None] = asyncio.Queue(maxsize=self.max_queue_size)
        with self._lock:
            current_id = self._event_id()
            initial_id = current_id
            replay_gap = None
            replay_after = None

            if last_event_id:
                try:
                    instance, raw_sequence = last_event_id.rsplit(":", 1)
                    if not raw_sequence.isascii() or not raw_sequence.isdecimal():
                        raise ValueError
                    sequence = int(raw_sequence)
                except (ValueError, AttributeError):
                    replay_gap = "invalid-cursor"
                else:
                    if instance != self._instance:
                        replay_gap = "server-restarted"
                    elif sequence > self._sequence:
                        replay_gap = "invalid-cursor"
                    elif self._history and sequence < self._history[0].sequence - 1:
                        replay_gap = "replay-window-expired"
                    else:
                        initial_id = last_event_id
                        replay_after = sequence

            replay = ()
            if replay_gap is None and replay_after is not None:
                replay = tuple(frame for frame in self._history if frame.sequence > replay_after)

            self._subscribers.append(queue)
            return EventSubscription(queue, initial_id, replay, replay_gap)

    def unsubscribe(self, queue: asyncio.Queue[EventEnvelope | None] | EventSubscription) -> None:
        # Before replay metadata existed, subscribe() returned the queue itself.
        # Accept both forms so existing in-process callers keep working.
        if isinstance(queue, EventSubscription):
            queue = queue.queue
        with self._lock:
            try:
                self._subscribers.remove(queue)
            except ValueError:
                pass
            self._overflowed.discard(queue)

    def publish(self, event: dict | None) -> str | None:
        """Publish a replayable event, or deliver the legacy shutdown sentinel.

        ``None`` has always meant "close subscribers" in the server lifecycle.
        It is control flow, not a notification, so it must never enter replay
        history or consume an event sequence number.
        """
        with self._lock:
            if event is None:
                for queue in self._subscribers:
                    while True:
                        try:
                            queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    queue.put_nowait(None)
                return None

            self._sequence += 1
            frame = EventEnvelope(self._event_id(), self._sequence, dict(event))
            self._history.append(frame)
            for queue in self._subscribers:
                if queue in self._overflowed:
                    continue
                if queue.full():
                    # Stop this stream and let EventSource reconnect with its
                    # last delivered ID. Replaying is safer than silently
                    # dropping a reminder or a state transition.
                    while True:
                        try:
                            queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    self._overflowed.add(queue)
                    queue.put_nowait(None)
                else:
                    queue.put_nowait(frame)
            return frame.event_id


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
