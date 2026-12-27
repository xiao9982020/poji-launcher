"""JSONL audit log for dangerous operations and tool results.

Subscribes to EventBus events; all entries are passed through SecretRedactor and
truncated before writing. Audit failures never break the request path. The log
lives in ``data/audit.log`` (gitignored).
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from .events import EventBus
from .security import SecretRedactor
from .utils import now_iso, truncate_text

DEFAULT_EVENTS = (
    "tool.executed", "permission.denied", "ssh.command", "ssh.connected",
    "advanced.action", "settings.reset",
)


class AuditLog:
    def __init__(self, path: Path, event_bus: EventBus, *, enabled: bool = True,
                 redactor: SecretRedactor | None = None, events: tuple[str, ...] = DEFAULT_EVENTS,
                 max_text: int = 500) -> None:
        self.path = Path(path)
        self._bus = event_bus
        self.enabled = enabled
        self._redactor = redactor or SecretRedactor()
        self._max_text = max_text
        self._lock = threading.Lock()
        self._unsubscribers = []
        if enabled:
            for event in events:
                self._unsubscribers.append(event_bus.subscribe(event, self._on_event))

    def sanitize(self, value: Any) -> Any:
        redacted = self._redactor.redact(value)
        if isinstance(redacted, str):
            return truncate_text(redacted, self._max_text)
        if isinstance(redacted, dict):
            return {str(k): self.sanitize(v) for k, v in redacted.items()}
        if isinstance(redacted, list):
            return [self.sanitize(v) for v in redacted]
        return redacted

    def _on_event(self, event: str, **payload: Any) -> None:
        self.write(event, **payload)

    def write(self, event: str, **payload: Any) -> None:
        if not self.enabled:
            return
        entry = {"ts": now_iso(), "event": event, "payload": self.sanitize(payload)}
        try:
            line = json.dumps(entry, ensure_ascii=False)
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        except Exception:
            # Audit must never break tool execution or chat.
            return

    def read_entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        result = []
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    result.append(json.loads(line))
        except Exception:
            return result
        return result

    def close(self) -> None:
        for unsubscribe in self._unsubscribers:
            try:
                unsubscribe()
            except Exception:
                pass
        self._unsubscribers.clear()
