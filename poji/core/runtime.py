"""Composition root for the additive Genesis runtime."""
from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

from .agent import AgentRuntime
from .audit import AuditLog
from .capabilities import Caller, Capability, CapabilityGateway, Schema
from .events import CURRENT_TRACE, EventBus
from .permissions import PermissionDenied
from .plugin_worker import FEEDBACK_CAPABILITY, PLUGIN_ID
from .plugins import PluginManager, PluginManifest, PluginSupervisor
from .state import MemoryStore, StateConflict, StateEngine
from .tasks import TaskNotFound, TaskScheduler


LOCAL_USER = Caller("local-user", frozenset({"task.manage"}))
AUDITED_FIELDS = frozenset({
    "actor", "capability", "character_id", "error_type", "kind", "occurrence", "status",
    "side_effect", "task_event", "task_id", "tool", "action", "version",
})


class CoreRuntime:
    def __init__(self, data_dir: Path, root: Path, events: EventBus, load_character):
        self.events = events
        self.state = StateEngine(data_dir / "core.sqlite3")
        self.memory = MemoryStore(self.state)
        self.gateway = CapabilityGateway(events)
        self.manager = PluginManager()
        self.agent = AgentRuntime(self.state, events, self.gateway)
        self.tasks = TaskScheduler(self.state, events, self.agent.request_action)
        self._load_character = load_character

        manifest = PluginManifest(
            PLUGIN_ID, "Poji 待办导演", "1.0.0", 1, "poji.core.plugin_worker",
            (), frozenset(), frozenset({FEEDBACK_CAPABILITY}),
        )
        worker = PluginSupervisor(manifest, (sys.executable, "-B", "-s", "-m", manifest.entrypoint), root)
        self.manager.add(worker)
        self.gateway.register(Capability(
            FEEDBACK_CAPABILITY, manifest.id, 1, "task.feedback",
            Schema({"character_id": str, "occurrence": int}), Schema({"text": str, "emotion": str}),
            "none", 3.5, lambda payload, trace, timeout: worker.submit(FEEDBACK_CAPABILITY, payload, trace, timeout),
        ))
        self.gateway.register(Capability(
            "task.create", "scheduler", 1, "task.manage",
            Schema({"id": str, "character_id": str, "title": str, "mode": str}, {"due_at": int, "period": int}),
            None, "local_state", 3.0, lambda payload, trace, _timeout: self._create_task(payload, trace),
        ))
        self.gateway.register(Capability(
            "task.change", "scheduler", 1, "task.manage", Schema({"id": str, "occurrence": int, "action": str}),
            None, "local_state", 3.0, lambda payload, trace, _timeout: self.tasks.change(payload, trace),
        ))
        self._audit = AuditLog(data_dir / "core-audit.log", events, events=())
        self._unsubscribe = [events.subscribe_event("*", self._audit_event)]
        self._unsubscribe.extend(events.subscribe(name, self._tool_event) for name in (
            "tool.requested", "tool.executed", "tool.failed", "permission.denied",
        ))
        self._unsubscribe.extend(events.subscribe(name, self._model_event) for name in ("model.completed", "model.failed"))

    def _create_task(self, payload: dict, trace: str) -> dict:
        character = self._load_character(payload["character_id"])
        if not character or character.get("id") != payload["character_id"]:
            raise ValueError("请选择有效的角色")
        return self.tasks.create(payload, trace)

    def _audit_event(self, event) -> None:
        metadata = {key: value for key, value in event.payload.items()
                    if key in AUDITED_FIELDS and type(value) in {str, int, bool}}
        self._audit.write(event.event_type, event_id=event.event_id, trace_id=event.trace_id,
                          source=event.source, **metadata)

    def _tool_event(self, event: str, **payload) -> None:
        metadata = {key: payload[key] for key in ("tool", "action") if isinstance(payload.get(key), str)}
        if event == "tool.executed" and payload.get("ok") is False:
            event = "tool.failed"
        self.events.emit(event, "tool-registry", metadata, trace_id=CURRENT_TRACE.get())

    def _model_event(self, event: str, **payload) -> None:
        metadata = {key: payload[key] for key in ("kind", "error_type") if isinstance(payload.get(key), str)}
        self.events.emit(event, "model-gateway", metadata, trace_id=CURRENT_TRACE.get())

    def start(self) -> None:
        self.agent.start()
        self.manager.start()
        self.tasks.start()

    def close(self) -> None:
        self.tasks.close()
        try:
            self.manager.close()
        finally:
            self.agent.stop()
            for unsubscribe in self._unsubscribe:
                unsubscribe()
            self._audit.close()

    def snapshot(self) -> dict:
        return {"ok": True, "tasks": self.tasks.list(), "plugins": self.manager.status()}

    def mutate(self, body: dict) -> tuple[int, dict]:
        if not isinstance(body, dict):
            return 400, {"ok": False, "error": "待办请求必须是 JSON 对象"}
        name = "task.create" if "title" in body else "task.change"
        trace = uuid4().hex
        try:
            task = self.gateway.invoke(name, body, LOCAL_USER, trace_id=trace).result()
        except PermissionDenied:
            return 403, {"ok": False, "error": "待办操作未获授权"}
        except TaskNotFound as exc:
            return 404, {"ok": False, "error": str(exc)}
        except StateConflict as exc:
            return 409, {"ok": False, "error": str(exc)}
        except (ValueError, RecursionError) as exc:
            return 400, {"ok": False, "error": str(exc)}
        return 200, {"ok": True, "task": task, "trace_id": trace}
