"""Manage the installed state and availability of bundled official plugins."""
from __future__ import annotations

import threading

from .plugins import LocalProvider, PluginSupervisor, PluginUnavailable
from .state import StateEngine, StateKey


class PluginCatalog:
    def __init__(self, state: StateEngine):
        self._state = state
        self._workers: dict[str, PluginSupervisor | LocalProvider] = {}
        self._records: dict[str, dict] = {}
        self._epochs: dict[str, int] = {}
        self._stopped: set[str] = set()
        self._lock = threading.RLock()
        self._closed = False

    @staticmethod
    def _key(plugin: str) -> StateKey:
        return StateKey("plugin", plugin, "installation")

    def add(self, supervisor: PluginSupervisor | LocalProvider) -> None:
        plugin = supervisor.manifest.id
        if plugin in self._workers or not set(supervisor.manifest.dependencies).issubset(self._workers):
            raise ValueError("插件 ID 重复或依赖尚未注册")
        saved = self._state.get(self._key(plugin))
        self._workers[plugin] = supervisor
        self._records[plugin] = saved.value if saved else {"installed": True, "enabled": True}
        self._epochs[plugin] = 0

    def _available(self, plugin: str) -> bool:
        record = self._records[plugin]
        return (not self._closed and record["installed"] and record["enabled"] and plugin not in self._stopped
                and all(self._available(dep) and self._workers[dep].health()["state"] in {"stopped", "running", "starting"}
                        for dep in self._workers[plugin].manifest.dependencies))

    def revision(self, plugin: str) -> int:
        with self._lock:
            if not self._available(plugin) or self._workers[plugin].health()["state"] == "circuit_open":
                raise PluginUnavailable("插件当前不可用")
            return self._epochs[plugin]

    def submit(self, plugin: str, capability: str, payload: dict, trace: str, timeout: float):
        with self._lock:
            self.admit(plugin, capability)
            worker = self._workers[plugin]
            if not isinstance(worker, PluginSupervisor):
                raise PluginUnavailable("此能力通过核心适配器执行")
            return worker.submit(capability, payload, trace, timeout)

    def admit(self, plugin: str, capability: str) -> None:
        with self._lock:
            self.revision(plugin)
            if capability not in self._workers[plugin].manifest.capabilities:
                raise PluginUnavailable("插件没有声明此能力")

    def start(self):
        with self._lock:
            for plugin, worker in self._workers.items():
                if self._available(plugin):
                    worker.start()

    def close(self):
        with self._lock:
            self._closed = True
        for worker in reversed(self._workers.values()):
            worker.stop()

    def _summary(self, plugin: str) -> dict:
        worker = self._workers[plugin]
        manifest = worker.manifest
        return {
            **worker.health(), **self._records[plugin], "available": self._available(plugin),
            "name": manifest.name, "version": manifest.version, "dependencies": list(manifest.dependencies),
            "permissions": sorted(manifest.permissions), "capabilities": sorted(manifest.capabilities),
            "events": list(manifest.events), "ui": list(manifest.ui), "blocks": list(manifest.blocks),
        }

    def status(self) -> list[dict]:
        with self._lock:
            return [self._summary(plugin) for plugin in self._workers]

    def change(self, plugin: str, action: str) -> dict:
        if action not in {"install", "enable", "disable", "stop", "uninstall", "restart"}:
            raise ValueError("未知的插件操作")
        with self._lock:
            if self._closed:
                raise PluginUnavailable("插件管理服务正在关闭")
            if plugin not in self._workers:
                raise LookupError("官方插件不存在")
            worker = self._workers[plugin]
            record = self._records[plugin]
            if not record["installed"] and action != "install":
                raise ValueError("请先安装插件")
            if action == "restart" and not record["enabled"]:
                raise ValueError("请先启用插件")
            if action in {"install", "enable", "restart"} and any(not self._available(dep) for dep in worker.manifest.dependencies):
                raise ValueError("请先启用依赖插件")
            updated = dict(record)
            if action == "uninstall":
                updated.update(installed=False, enabled=False)
            elif action == "install" and not record["installed"]:
                updated.update(installed=True, enabled=False)
            elif action in {"enable", "disable"}:
                updated["enabled"] = action == "enable"
            if updated != record:
                self._state.put(self._key(plugin), updated)
                self._records[plugin] = updated
            if action != "install" and (action != "enable" or not record["enabled"] or plugin in self._stopped):
                self._epochs[plugin] += 1
            if action in {"disable", "stop", "uninstall", "restart"}:
                self._stopped.add(plugin)
                worker.stop()
            if action in {"enable", "restart"}:
                self._stopped.discard(plugin)
                worker.start()
            # Reconcile dependents once the requested state is persisted.
            for dependent, candidate in self._workers.items():
                if dependent == plugin:
                    continue
                if self._available(dependent):
                    candidate.start()
                else:
                    self._epochs[dependent] += 1
                    candidate.stop()
            return self._summary(plugin)
