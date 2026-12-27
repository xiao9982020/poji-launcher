"""ToolRegistry: registration, validation and permission-checked invocation.

A tool spec is deliberately small: allowed actions, a parameter normalizer,
and an executor. Optional risk metadata is used by audit/handoff and future UI.
Executors must not execute arbitrary code; they perform typed, whitelisted
actions only.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .events import EventBus, REPLAYING_EVENT
from .permissions import PermissionDenied, PermissionManager

Normalizer = Callable[[dict, dict, dict], "dict | None"]
Executor = Callable[[dict, dict, dict], dict]
Authorizer = Callable[[dict, dict], None]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    actions: frozenset[str]
    normalize: Normalizer
    execute: Executor
    risk: str = "read"  # read | write | process | network | destructive
    description: str = ""
    authorize: Authorizer | None = None  # optional tool-specific gate
    metadata: dict = field(default_factory=dict)


class ToolRegistry:
    def __init__(self, permissions: PermissionManager | None = None, event_bus: EventBus | None = None) -> None:
        self._permissions = permissions or PermissionManager()
        self._events = event_bus
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if not isinstance(spec, ToolSpec):
            raise TypeError("spec must be a ToolSpec")
        name = str(spec.name or "").strip().lower()
        if not name or name in self._tools:
            raise ValueError(f"工具已存在或名称无效：{name!r}")
        if not spec.actions:
            raise ValueError(f"工具 {name} 未声明任何 action")
        if not callable(spec.normalize) or not callable(spec.execute):
            raise TypeError(f"工具 {name} 缺少 normalize/execute")
        self._tools[name] = spec
        if self._events is not None:
            self._events.publish("tool.registered", tool=name, actions=sorted(spec.actions), risk=spec.risk)

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(str(name or "").strip().lower())

    def names(self) -> list[str]:
        return sorted(self._tools)

    def actions(self, name: str) -> set[str]:
        spec = self.get(name)
        return set(spec.actions) if spec else set()

    def normalize_actions(self, raw: Any, settings: dict, context: dict | None = None,
                          *, limit: int = 5) -> list[dict]:
        """Validate/normalize model-supplied actions through registered specs."""
        if not isinstance(raw, list):
            return []
        ctx = context if isinstance(context, dict) else {}
        result: list[dict] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            spec = self.get(str(item.get("tool") or ""))
            if spec is None:
                continue
            clean = spec.normalize(item, settings or {}, ctx)
            if isinstance(clean, dict):
                result.append(clean)
            if len(result) >= limit:
                break
        return result

    def authorize(self, action: dict, settings: dict) -> None:
        spec = self.get(str(action.get("tool") or ""))
        if spec is None:
            raise PermissionDenied(f"未注册的工具：{action.get('tool')!r}")
        if str(action.get("action") or "") not in spec.actions:
            raise ValueError(f"工具 {spec.name} 不支持动作：{action.get('action')!r}")
        if spec.authorize is not None:
            spec.authorize(action, settings)
        else:
            self._permissions.check_tool(spec.name, str(action.get("action") or ""), settings)

    def invoke(self, action: dict, settings: dict, context: dict | None = None, *, dispatch=None) -> dict:
        """Validate, authorize and execute one normalized tool action.

        Raises on authorization/validation/execution errors; events are emitted
        for audit. LocalToolService catches per-action errors into result dicts.
        """
        if not isinstance(action, dict):
            raise ValueError("action must be a dict")
        if REPLAYING_EVENT.get():
            raise PermissionDenied("事件回放期间不能执行本地工具")
        tool_name = str(action.get("tool") or "").strip().lower()
        action_name = str(action.get("action") or "").strip().lower()
        spec = self.get(tool_name)
        if spec is None:
            raise ValueError(f"未注册的工具：{tool_name!r}")
        if self._events is not None:
            self._events.publish("tool.requested", tool=tool_name, action=action_name)
        clean = spec.normalize(action, settings or {}, context or {})
        if not isinstance(clean, dict):
            raise ValueError(f"工具 {tool_name} 参数无效")
        try:
            self.authorize(clean, settings or {})
        except PermissionDenied as exc:
            if self._events is not None:
                self._events.publish("permission.denied", tool=tool_name, action=action_name, reason=str(exc))
            raise
        started = __import__("time").monotonic()
        try:
            result = (dispatch(spec, clean, settings or {}, context or {}) if dispatch is not None
                      else spec.execute(clean, settings or {}, context or {}))
            if not isinstance(result, dict):
                result = {"ok": True, "result": result}
        except Exception as exc:
            if self._events is not None:
                self._events.publish(
                    "tool.executed", tool=tool_name, action=action_name, ok=False,
                    risk=spec.risk, error=f"{type(exc).__name__}: {exc}",
                    duration_ms=int((__import__("time").monotonic() - started) * 1000),
                )
            raise
        result.setdefault("ok", True)
        if self._events is not None:
            self._events.publish(
                "tool.executed", tool=tool_name, action=action_name, ok=bool(result.get("ok")),
                risk=spec.risk, result=result,
                duration_ms=int((__import__("time").monotonic() - started) * 1000),
            )
        return result

    def execute_actions(self, actions: list[dict], settings: dict, context: dict | None = None,
                        *, capture_errors: bool = True) -> list[dict]:
        results: list[dict] = []
        for action in actions or []:
            try:
                results.append(self.invoke(action, settings, context))
            except Exception as exc:
                if not capture_errors:
                    raise
                results.append({
                    "ok": False,
                    "tool": str(action.get("tool") or "") if isinstance(action, dict) else "",
                    "action": str(action.get("action") or "") if isinstance(action, dict) else "",
                    "error": str(exc),
                })
        return results
