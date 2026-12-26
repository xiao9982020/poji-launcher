"""Role-scoped lifecycle and tracing around the existing chat provider."""
from __future__ import annotations

import re
import threading
from concurrent.futures import CancelledError
from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import uuid4

from .capabilities import Caller, CapabilityGateway
from .events import CURRENT_TRACE, Event, EventBus
from .state import StateConflict, StateEngine, StateKey


ROLE_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
EMOTIONS = frozenset({"平静", "开心", "好奇", "惊讶", "难过", "生气", "害羞", "担心", "困惑", "放松"})


@dataclass(frozen=True)
class Turn:
    role: str
    session: str
    kind: str
    detached: bool = False
    trace: str = field(default_factory=lambda: uuid4().hex)
    cancelled: threading.Event = field(default_factory=threading.Event, compare=False)


class AgentBusy(RuntimeError):
    pass


class AgentRuntime:
    def __init__(self, state: StateEngine, events: EventBus, gateway: CapabilityGateway, *, max_turns: int = 12):
        self.state = state
        self.events = events
        self.gateway = gateway
        self._max_turns = max_turns
        self._lock = threading.Lock()
        self._running = False
        self._turns: dict[str, Turn] = {}
        self._unsubscribe = [events.subscribe_event(name, self.receive_event) for name in (
            "task.created", "task.reminder_ready", "task.completed", "task.paused", "task.resumed", "task.cancelled",
        )]

    def start(self) -> None:
        with self._lock:
            self._running = True

    @contextmanager
    def process(self, role: str, session: str, kind: str):
        # Match the session repository's filename normalization, including Windows case aliases.
        session_key = re.sub(r"[^A-Za-z0-9_-]", "", session).casefold()
        with self._lock:
            active = self._turns.get(session_key)
            if not self._running or len(self._turns) >= self._max_turns or (active and active.role == role):
                raise AgentBusy("此会话正在处理消息，请稍后再试")
            public_session = session if not active and SESSION_ID.fullmatch(session) else ""
            turn = Turn(role, public_session, kind, detached=active is not None)
            key = session_key if session_key and not active else f":{turn.trace}"
            self._turns[key] = turn
        context = {"character_id": role, "session_id": turn.session, "kind": kind}
        trace_token = CURRENT_TRACE.set(turn.trace)
        try:
            self.events.emit("chat.received", "agent", context, trace_id=turn.trace)
            if turn.cancelled.is_set():
                raise CancelledError("对话已取消")
            yield turn
        except Exception as exc:
            self.events.emit("chat.failed", "agent", {**context, "error_type": type(exc).__name__}, trace_id=turn.trace)
            raise
        finally:
            CURRENT_TRACE.reset(trace_token)
            with self._lock:
                self._turns.pop(key, None)

    def generated(self, turn: Turn, session_id: str, expression: str, emotion: str, *, remember: bool) -> None:
        if turn.cancelled.is_set() or not ROLE_ID.fullmatch(turn.role):
            return
        session = session_id if SESSION_ID.fullmatch(session_id) else ""
        expression = expression if ROLE_ID.fullmatch(expression) else ""
        emotion = emotion if emotion in EMOTIONS else ""
        context = {"character_id": turn.role, "session_id": session, "kind": turn.kind}
        self.events.emit("chat.generated", "agent", context, trace_id=turn.trace)
        if remember and expression and session:
            key = StateKey("session", turn.role, f"expression:{session}")
            previous = self.state.get(key)
            if previous is None or previous.value != expression:
                self.state.put(key, expression)
                self.events.emit("character.expression_changed", "agent", {**context, "expression": expression},
                                 trace_id=turn.trace)
        if remember and emotion and session:
            key = StateKey("session", turn.role, f"emotion:{session}")
            previous = self.state.get(key)
            if previous is None or previous.value != emotion:
                self.state.put(key, emotion)
                self.events.emit("character.emotion_changed", "agent", {**context, "emotion": emotion},
                                 trace_id=turn.trace)

    def receive_event(self, event: Event) -> None:
        task = event.payload
        role, task_id, version = task["character_id"], task["task_id"], task["version"]
        key = StateKey("character", role, f"task:{task_id}")
        previous = self.state.get(key)
        if previous and previous.value["version"] >= version:
            return
        try:
            self.state.put(key, {"status": task["status"], "version": version, "event": event.event_type},
                           expected_version=previous.version if previous else 0)
        except StateConflict:
            return
        self.events.emit("agent.task_received", "agent", {
            "character_id": role, "task_id": task_id, "task_event": event.event_type,
        }, trace_id=event.trace_id)

    def request_action(self, role: str, occurrence: int, trace: str):
        return self.gateway.invoke(
            "task.feedback", {"character_id": role, "occurrence": occurrence},
            Caller("agent", frozenset({"task.feedback"})), trace_id=trace,
        )

    def cancel(self, trace_id: str) -> bool:
        with self._lock:
            for turn in self._turns.values():
                if turn.trace == trace_id:
                    turn.cancelled.set()
                    return True
        return False

    def stop(self) -> None:
        with self._lock:
            self._running = False
            for turn in self._turns.values():
                turn.cancelled.set()
        for unsubscribe in self._unsubscribe:
            unsubscribe()
