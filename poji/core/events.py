"""Compatibility hooks and bounded structured events for Poji."""
from __future__ import annotations

import logging
import json
import threading
from collections import OrderedDict, defaultdict, deque
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable
from uuid import uuid4

from .utils import now_iso

Handler = Callable[..., None]
LOGGER = logging.getLogger("poji.events")
REPLAYING_EVENT = ContextVar("poji_replaying_event", default=False)
CURRENT_TRACE = ContextVar("poji_trace_id", default=None)


@dataclass(frozen=True)
class Event:
    event_id: str
    event_type: str
    source: str
    timestamp: str
    trace_id: str
    _payload_json: bytes
    schema_version: int = 1

    @property
    def payload(self) -> dict:
        return json.loads(self._payload_json)

    def as_dict(self) -> dict:
        return {
            "event_id": self.event_id, "event_type": self.event_type, "source": self.source,
            "timestamp": self.timestamp, "trace_id": self.trace_id, "payload": self.payload,
            "schema_version": self.schema_version,
        }


class EventBus:
    """Publish/subscribe for lifecycle/audit hooks.

    - exact event names and the ``"*"`` wildcard are supported;
    - handlers are called synchronously in subscription order;
    - one failing subscriber never breaks other subscribers or the publisher;
    - ``publish`` returns the number of handlers invoked.
    """

    def __init__(self, *, queue_limit: int = 128, history_limit: int = 512) -> None:
        if queue_limit < 1 or history_limit < 1:
            raise ValueError("event limits must be positive")
        self._lock = threading.RLock()
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self._structured: dict[str, list[tuple[Callable[[Event], None], bool]]] = defaultdict(list)
        self._queue: deque[tuple[Event, int]] = deque()
        self._history: deque[Event] = deque(maxlen=history_limit)
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._queue_limit = queue_limit
        self._history_limit = max(history_limit, queue_limit)
        self._draining = False
        self._depth = ContextVar("poji_event_depth", default=0)
        self.errors = 0
        self.dropped = 0

    def subscribe(self, event: str, handler: Handler) -> Callable[[], None]:
        if not isinstance(event, str) or not event:
            raise ValueError("event name must be a non-empty string")
        if not callable(handler):
            raise TypeError("event handler must be callable")
        with self._lock:
            self._handlers[event].append(handler)

        def unsubscribe() -> None:
            with self._lock:
                handlers = self._handlers.get(event, [])
                if handler in handlers:
                    handlers.remove(handler)
                if not handlers:
                    self._handlers.pop(event, None)

        return unsubscribe

    def publish(self, event: str, **payload: Any) -> int:
        if not isinstance(event, str) or not event:
            raise ValueError("event name must be a non-empty string")
        with self._lock:
            handlers = list(self._handlers.get(event, ())) + list(self._handlers.get("*", ()))
        # De-duplicate handlers subscribed to both the event and wildcard.
        seen: set[int] = set()
        count = 0
        for handler in handlers:
            marker = id(handler)
            if marker in seen:
                continue
            seen.add(marker)
            count += 1
            try:
                handler(event, **payload)
            except Exception as exc:  # subscribers are isolated from the publisher
                self.errors += 1
                LOGGER.warning("event subscriber failed for %s: %s", event, type(exc).__name__)
        return count

    def subscriber_count(self, event: str | None = None) -> int:
        with self._lock:
            if event is None:
                return sum(len(items) for items in self._handlers.values())
            return len(self._handlers.get(event, ())) + len(self._handlers.get("*", ()))

    def clear(self) -> None:
        with self._lock:
            self._handlers.clear()
            self._structured.clear()

    def subscribe_event(self, event_type: str, handler: Callable[[Event], None], *,
                        observe_replay: bool = False) -> Callable[[], None]:
        if not event_type or not callable(handler):
            raise ValueError("invalid event subscription")
        item = (handler, observe_replay)
        with self._lock:
            self._structured[event_type].append(item)

        def unsubscribe() -> None:
            with self._lock:
                entries = self._structured.get(event_type, [])
                if item in entries:
                    entries.remove(item)
                if not entries:
                    self._structured.pop(event_type, None)

        return unsubscribe

    def emit(self, event_type: str, source: str, payload: dict, *, trace_id: str | None = None,
             event_id: str | None = None) -> bool:
        if not isinstance(payload, dict):
            raise ValueError("event payload must be an object")
        depth = self._depth.get() + 1
        if REPLAYING_EVENT.get() or depth > 8:
            return False
        event_id = event_id or uuid4().hex
        trace_id = trace_id or uuid4().hex
        for token in (event_id, event_type, source, trace_id):
            if not isinstance(token, str) or not 0 < len(token) <= 160:
                raise ValueError("invalid event metadata")
        packed = json.dumps(payload, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(packed) > 8192:
            raise ValueError("event payload exceeds 8192 bytes")
        event = Event(event_id, event_type, source, now_iso(), trace_id, packed)
        with self._lock:
            if event_id in self._seen:
                return False
            if len(self._queue) >= self._queue_limit:
                self.dropped += 1
                return False
            self._seen[event_id] = None
            if len(self._seen) > self._history_limit:
                self._seen.popitem(last=False)
            self._queue.append((event, depth))
            if self._draining:
                return True
            self._draining = True
        while True:
            with self._lock:
                if not self._queue:
                    self._draining = False
                    return True
                item, level = self._queue.popleft()
                self._history.append(item)
            token = self._depth.set(level)
            try:
                self._deliver(item, replay=False)
            finally:
                self._depth.reset(token)

    def _deliver(self, event: Event, *, replay: bool) -> None:
        with self._lock:
            handlers = list(self._structured.get(event.event_type, ())) + list(self._structured.get("*", ()))
        selected = {id(handler): handler for handler, observer in handlers if not replay or observer}
        for handler in selected.values():
            try:
                handler(event)
            except Exception as exc:
                with self._lock:
                    self.errors += 1
                LOGGER.warning("event subscriber failed for %s: %s", event.event_type, type(exc).__name__)

    def recent(self) -> tuple[Event, ...]:
        with self._lock:
            return tuple(self._history)

    def replay(self, event_id: str) -> bool:
        if REPLAYING_EVENT.get():
            return False
        event = next((item for item in self.recent() if item.event_id == event_id), None)
        if event is None:
            return False
        token = REPLAYING_EVENT.set(True)
        try:
            self._deliver(event, replay=True)
        finally:
            REPLAYING_EVENT.reset(token)
        return True
