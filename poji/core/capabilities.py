"""Validated calls between trusted Core components and registered providers."""
from __future__ import annotations

import json
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Callable
from uuid import uuid4

from .events import EventBus, REPLAYING_EVENT
from .permissions import PermissionDenied


@dataclass(frozen=True)
class Caller:
    actor: str
    permissions: frozenset[str]


@dataclass(frozen=True)
class Schema:
    required: dict[str, type]
    optional: dict[str, type] = field(default_factory=dict)

    def check(self, value: dict) -> None:
        if not isinstance(value, dict):
            raise ValueError("能力参数必须是对象")
        if self.required.keys() - value.keys() or value.keys() - (self.required.keys() | self.optional.keys()):
            raise ValueError("能力参数字段不匹配")
        for key, item in value.items():
            expected = self.required.get(key) or self.optional[key]
            if type(item) is not expected:
                raise ValueError(f"能力参数 {key} 类型无效")
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        if size > 16384:
            raise ValueError("能力参数超过 16 KB")


@dataclass(frozen=True)
class Capability:
    id: str
    provider: str
    version: int
    permission: str
    input_schema: Schema
    output_schema: Schema | None
    side_effect: str
    timeout: float
    execute: Callable[[dict, str, float], dict | Future]


class CapabilityGateway:
    def __init__(self, events: EventBus):
        self.events = events
        self._capabilities: dict[str, Capability] = {}

    def register(self, capability: Capability) -> None:
        if (not capability.id or capability.id in self._capabilities or capability.version != 1
                or capability.side_effect not in {"none", "local_state", "network", "desktop"} or not capability.timeout > 0):
            raise ValueError("invalid capability declaration")
        self._capabilities[capability.id] = capability

    def invoke(self, name: str, payload: dict, caller: Caller, *, trace_id: str | None = None) -> Future:
        capability = self._capabilities.get(name)
        if capability is None:
            raise ValueError("未注册的能力")
        trace = trace_id or uuid4().hex
        meta = {"capability": name, "actor": caller.actor, "side_effect": capability.side_effect}
        self.events.emit("capability.requested", "gateway", meta, trace_id=trace)
        if REPLAYING_EVENT.get() or capability.permission not in caller.permissions:
            self.events.emit("capability.denied", "gateway", meta, trace_id=trace)
            raise PermissionDenied("该来源没有执行此能力的权限")
        output = Future()

        def finish(result=None, error=None):
            if not output.set_running_or_notify_cancel():
                return
            if error is None and capability.output_schema is not None:
                try:
                    capability.output_schema.check(result)
                except ValueError as exc:
                    error = exc
            if error is not None:
                self.events.emit("capability.failed", "gateway", {**meta, "error_type": type(error).__name__}, trace_id=trace)
                output.set_exception(error)
            else:
                self.events.emit("capability.succeeded", "gateway", meta, trace_id=trace)
                output.set_result(result)

        def upstream_done(upstream):
            try:
                result = upstream.result()
            except Exception as exc:
                finish(error=exc)
            else:
                finish(result=result)

        try:
            capability.input_schema.check(payload)
            self.events.emit("capability.authorized", "gateway", meta, trace_id=trace)
            result = capability.execute(payload, trace, capability.timeout)
        except Exception as exc:
            finish(error=exc)
        else:
            if isinstance(result, Future):
                result.add_done_callback(upstream_done)
                output.add_done_callback(lambda future: result.cancel() if future.cancelled() else None)
            else:
                finish(result=result)
        return output
