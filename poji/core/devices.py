"""Core-owned registry, authorization and persistent command receipts."""
from __future__ import annotations

import re
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

from .capabilities import Caller, Capability, Schema
from .device_worker import CAPS, PLUGIN, config, devices
from .permissions import PermissionDenied
from .manifest import load_manifest
from .plugins import PluginSupervisor
from .state import StateConflict, StateKey

OPERATOR = Caller("device-panel", frozenset(CAPS))


class DeviceBridge:
    def __init__(self, core, root):
        self.core = core
        self.state = core.state
        self.path = self.state.path.parent / "iot.local.json"
        self.commands = threading.Lock()
        manifest = load_manifest(Path(__file__).resolve().parents[1] / "official" / "device-bridge.json",
                                 "poji.core.device_worker")
        if manifest.id != PLUGIN or manifest.capabilities != frozenset(CAPS) or manifest.permissions != frozenset(CAPS):
            raise ValueError("设备桥接清单与权限不匹配")
        core.manager.add(PluginSupervisor(
            manifest, (sys.executable, "-B", "-s", "-m", manifest.entrypoint, str(self.path)),
            Path(root),
        ))
        for cap in CAPS:
            required = {"id": str} if cap == CAPS[0] else {"id": str, "on": bool}
            core.gateway.register(Capability(
                cap, PLUGIN, 1, cap, Schema(required), None, "network", 9,
                lambda payload, trace, timeout, name=cap: core.manager.submit(PLUGIN, name, payload, trace, timeout),
            ))

    def operate(self, body):
        registry = devices(config(self.path))
        if body is None:
            return {"devices": list(registry.values()), "stopped": self._stopped()}
        op = body.get("op")
        if op in ("stop", "resume"):
            if body.get("confirmed") is not True:
                raise PermissionDenied("请确认设备控制状态")
            self.state.put(StateKey("global", "iot", "stopped"), op == "stop")
            return {"stopped": self._stopped()}
        key = body.get("id")
        if not isinstance(key, str) or key not in registry:
            raise LookupError("请先在本机登记设备")
        if op == "observe":
            try:
                result = self.core.gateway.invoke(CAPS[0], {"id": key}, OPERATOR).result(timeout=10)
            except Exception:
                result = {"status": "unavailable"}
            if result.get("status") == "observed" and result.get("online"):
                state_key = StateKey("global", "iot", key)
                previous = self.state.get(state_key)
                self.state.put(state_key, result)
                if previous is None or previous.value.get("value") != result["value"]:
                    self.core.events.emit("iot.state.changed", "device-bridge", {"device_id": key})
            return {"result": result}
        if op == "set":
            if body.get("confirmed") is not True or not registry[key]["can_set"] or self._stopped():
                raise PermissionDenied("设备控制未获授权或已暂停")
            target = body.get("on")
            command = body.get("command")
            if type(target) is not bool or not isinstance(command, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{16,75}", command):
                raise ValueError("设备命令无效")
            return {"result": self._set(key, target, command)}
        raise ValueError("未知设备操作")

    def _stopped(self):
        stopped = self.state.get(StateKey("global", "iot", "stopped"))
        return bool(stopped and stopped.value)

    def workspace_snapshot(self):
        try:
            registry = devices(config(self.path))
        except (OSError, ValueError, KeyError, TypeError):
            return []
        result = []
        for key, device in registry.items():
            cached = self.state.get(StateKey("global", "iot", key))
            observed = cached.value if cached else {}
            at = observed.get("observed_at", 0)
            result.append({"name": device["name"], "room": device["room"], "value": observed.get("value", ""),
                           "fresh": 0 <= time.time() - at <= 30, "observed_at": at})
        return result

    def cached_reading(self, key):
        if not isinstance(key, str) or key not in devices(config(self.path)):
            raise LookupError("设备未登记")
        self.core.manager.revision(PLUGIN)
        cached = self.state.get(StateKey("global", "iot", key))
        if cached is None or not 0 <= time.time() - cached.value["observed_at"] <= 30:
            raise ValueError("状态已过期，请先从设备页读取")
        value = cached.value["value"]
        if value not in {"on", "off", "True", "False"} and not re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,12})?", value):
            raise ValueError("此设备状态没有通过积木的类型校验")
        return value

    def _set(self, key, target, command):
        if not self.commands.acquire(False):
            raise StateConflict("已有设备命令正在核验")
        try:
            if self._stopped():
                raise PermissionDenied("设备控制已暂停")
            latest = devices(config(self.path)).get(key)
            if not latest or not latest["can_set"]:
                raise PermissionDenied("设备控制许可已撤销")
            receipt = StateKey("global", "iot-commands", command)
            previous = self.state.get(receipt)
            if previous:
                record = previous.value
                if record["id"] != key or record["on"] != target:
                    raise StateConflict("设备命令编号已使用")
                return {**record, "status": "unknown" if record["status"] == "pending" else record["status"]}
            trace = uuid4().hex
            record = {"id": key, "on": target, "command_id": command, "trace_id": trace, "schema_version": 1,
                      "status": "pending", "deadline": time.time() + 9}
            stored = self.state.put(receipt, record, expected_version=0)
            self.core.events.emit("iot.command.requested", "device-bridge", {"device_id": key}, trace_id=trace)
            try:
                result = self.core.gateway.invoke(CAPS[1], {"id": key, "on": target}, OPERATOR, trace_id=trace).result(timeout=10)
            except Exception:
                result = {"status": "unknown"}
            record.update(result)
            self.state.put(receipt, record, expected_version=stored.version)
            self.core.events.emit("iot.command." + record["status"], "device-bridge", {"device_id": key}, trace_id=trace)
            return record
        finally:
            self.commands.release()
