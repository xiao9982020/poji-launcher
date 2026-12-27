"""Composition root for the additive Genesis runtime."""
from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

from ..services.director_plugin import DirectorPlugin
from ..services.runtime_adapters import BLOCKS_ID, RUN_BLOCKS, TOOL_RISKS, TOOLS_ID, RuntimeAdapters
from .agent import AgentRuntime
from .audit import AuditLog
from .capabilities import Caller, Capability, CapabilityGateway, Schema
from .catalog import PluginCatalog
from .director_worker import DIRECTOR_CAPABILITY, DIRECTOR_ID
from .events import CURRENT_TRACE, EventBus
from .manifest import load_manifest, ordered_manifests
from .permissions import PermissionDenied
from .plugin_worker import FEEDBACK_CAPABILITY, PLUGIN_ID
from .plugins import LocalProvider, PluginSupervisor, PluginUnavailable
from .state import MemoryStore, StateConflict, StateEngine
from .tasks import TaskNotFound, TaskScheduler


LOCAL_USER = Caller("local-user", frozenset({"task.manage"}))
TASK_COUNT = "task.ready-count"
TASK_BLOCK = Caller("official-task-block", frozenset({TASK_COUNT}))
AUDITED_FIELDS = frozenset({
    "actor", "capability", "character_id", "error_type", "kind", "occurrence", "status",
    "side_effect", "task_event", "task_id", "tool", "action", "version", "plugin_id",
})


class CoreRuntime:
    def __init__(self, data_dir: Path, root: Path, events: EventBus, load_character, *, image_fallback=None,
                 tool_registry=None, run_blocks=None):
        self.events = events
        self.state = StateEngine(data_dir / "core.sqlite3")
        self.memory = MemoryStore(self.state)
        self.gateway = CapabilityGateway(events)
        self.manager = PluginCatalog(self.state)
        self.agent = AgentRuntime(self.state, events, self.gateway)
        self.tasks = TaskScheduler(self.state, events, self.agent.request_action)
        self._load_character = load_character

        official = Path(__file__).resolve().parents[1] / "official"
        manifests = [
            load_manifest(official / "task-director.json", "poji.core.plugin_worker"),
            load_manifest(official / "director.json", "poji.core.director_worker"),
        ]
        expected = {PLUGIN_ID: {FEEDBACK_CAPABILITY, TASK_COUNT}, DIRECTOR_ID: {DIRECTOR_CAPABILITY}}
        use_adapters = tool_registry is not None and run_blocks is not None
        if use_adapters:
            entrypoint = "poji.services.runtime_adapters"
            manifests.extend(load_manifest(official / name, entrypoint) for name in ("local-tools.json", "blocks.json"))
            expected[TOOLS_ID] = {f"legacy.tool.{name}" for name in TOOL_RISKS}
            expected[BLOCKS_ID] = {RUN_BLOCKS}
        if {manifest.id: manifest.capabilities for manifest in manifests} != expected:
            raise ValueError("官方插件清单与内置能力不匹配")
        for manifest in ordered_manifests(manifests):
            if manifest.id in {TOOLS_ID, BLOCKS_ID}:
                self.manager.add(LocalProvider(manifest))
            else:
                self.manager.add(PluginSupervisor(
                    manifest, (sys.executable, "-B", "-s", "-m", manifest.entrypoint), root,
                ))
        self.adapters = RuntimeAdapters(self.manager, self.gateway, tool_registry, run_blocks) if use_adapters else None
        self.director = DirectorPlugin(self.manager, self.gateway, events)
        self.gateway.register(Capability(
            FEEDBACK_CAPABILITY, PLUGIN_ID, 1, "task.feedback",
            Schema({"character_id": str, "occurrence": int}), Schema({"text": str, "emotion": str}),
            "none", 3.5, lambda payload, trace, timeout: self.manager.submit(PLUGIN_ID, FEEDBACK_CAPABILITY, payload, trace, timeout),
        ))
        self.gateway.register(Capability(
            DIRECTOR_CAPABILITY, DIRECTOR_ID, 1, DIRECTOR_CAPABILITY,
            Schema({"candidate": str, "character": dict}), Schema({"decision": dict}),
            "none", 2.0, lambda payload, trace, timeout: self.manager.submit(DIRECTOR_ID, DIRECTOR_CAPABILITY, payload, trace, timeout),
        ))
        self.gateway.register(Capability(
            TASK_COUNT, PLUGIN_ID, 1, TASK_COUNT, Schema({"character_id": str}),
            Schema({"count": int}), "none", 3.0, self._ready_count,
        ))
        if image_fallback is not None:
            self.gateway.register(Capability(
                "image.fallback", "built-in-images", 1, "image.search",
                Schema({"prompt": str}), None, "network", 30.0,
                lambda payload, _trace, _timeout: image_fallback(payload["prompt"][:120]),
            ))
        self.gateway.register(Capability(
            "task.create", "scheduler", 1, "task.manage",
            Schema({"id": str, "character_id": str, "title": str, "mode": str}, {"due_at": int, "period": int, "workspace": str}),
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

    def _ready_count(self, payload, _trace, _timeout):
        self.manager.admit(PLUGIN_ID, TASK_COUNT)
        return {"count": self.tasks.ready_count(payload["character_id"])}

    def count_ready_tasks(self, character_id: str) -> int:
        result = self.gateway.invoke(TASK_COUNT, {"character_id": character_id}, TASK_BLOCK,
                                     trace_id=CURRENT_TRACE.get()).result()
        return result["count"]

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

    def plugin_snapshot(self) -> dict:
        return {"ok": True, "plugins": self.manager.status()}

    def plugin_change(self, body: dict) -> tuple[int, dict]:
        if not isinstance(body, dict) or set(body) != {"id", "action"} or any(type(value) is not str for value in body.values()):
            return 400, {"ok": False, "error": "插件操作格式无效"}
        try:
            plugin = self.manager.change(body["id"], body["action"])
        except LookupError as exc:
            return 404, {"ok": False, "error": str(exc)}
        except ValueError as exc:
            return 409, {"ok": False, "error": str(exc)}
        except PluginUnavailable as exc:
            return 503, {"ok": False, "error": str(exc)}
        self.events.emit("plugin.changed", "local-user", {
            "plugin_id": plugin["id"], "action": body["action"], "status": plugin["state"],
        })
        return 200, {"ok": True, "plugin": plugin}

    def fallback_image(self, prompt: str, *, authorized: bool):
        if not authorized:
            return None
        return self.gateway.invoke(
            "image.fallback", {"prompt": prompt[:120]}, Caller("image-api", frozenset({"image.search"})),
        ).result()

    def mutate(self, body: dict) -> tuple[int, dict]:
        if not isinstance(body, dict):
            return 400, {"ok": False, "error": "待办请求必须是 JSON 对象"}
        if "workspace" in body:
            return 400, {"ok": False, "error": "请从所属工作台添加待办"}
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
