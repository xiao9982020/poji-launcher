"""Minimal synchronous EventBus (no framework, no async runtime)."""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from typing import Any, Callable

Handler = Callable[..., None]
LOGGER = logging.getLogger("poji.events")


class EventBus:
    """Publish/subscribe for lifecycle/audit hooks.

    - exact event names and the ``"*"`` wildcard are supported;
    - handlers are called synchronously in subscription order;
    - one failing subscriber never breaks other subscribers or the publisher;
    - ``publish`` returns the number of handlers invoked.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self.errors = 0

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
