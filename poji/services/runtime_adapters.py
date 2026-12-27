"""Bridge the existing authorized tool and block executors to official capabilities."""
from __future__ import annotations

from contextvars import ContextVar

from ..core.capabilities import Caller, Capability, Schema
from ..core.events import CURRENT_TRACE
from ..core.plugins import PluginUnavailable


TOOLS_ID = "poji.local-tools"
BLOCKS_ID = "poji.blocks"
RUN_BLOCKS = "legacy.blocks.run"
TOOL_RISKS = {"file": "local_state", "desktop": "desktop", "map": "network", "assist": "network"}
ACTIVE_CORE = ContextVar("poji_active_core", default=None)


class RuntimeAdapters:
    def __init__(self, catalog, gateway, registry, run_blocks):
        self.catalog = catalog
        self.gateway = gateway
        self._registry = registry
        self._run_blocks = run_blocks
        self._tool_call = ContextVar("poji_tool_call")
        self._program_call = ContextVar("poji_program_call")
        self._program_revision = ContextVar("poji_program_revision", default=None)
        self._core_caller = Caller("core-adapters", frozenset({"legacy.local-tools", "legacy.blocks"}))
        for name, risk in TOOL_RISKS.items():
            gateway.register(Capability(
                f"legacy.tool.{name}", TOOLS_ID, 1, "legacy.local-tools", Schema({"action": str}), None,
                risk, 30.0, self._execute_tool(name),
            ))
        gateway.register(Capability(
            RUN_BLOCKS, BLOCKS_ID, 1, "legacy.blocks", Schema({"event": str, "character_id": str}), None,
            "local_state", 30.0, self._execute_program,
        ))

    def _execute_tool(self, name):
        def execute(payload, _trace, _timeout):
            self.catalog.admit(TOOLS_ID, f"legacy.tool.{name}")
            spec, action, settings, context = self._tool_call.get()
            if spec is not self._registry.get(name) or action.get("action") != payload["action"]:
                raise PermissionError("本地工具调用与已校验的请求不匹配")
            self.check_program()
            return spec.execute(action, settings, context)

        return execute

    def tool(self, spec, action, settings, context):
        token = self._tool_call.set((spec, action, settings, context))
        try:
            return self.gateway.invoke(f"legacy.tool.{spec.name}", {"action": action["action"]},
                                       self._core_caller, trace_id=CURRENT_TRACE.get()).result()
        finally:
            self._tool_call.reset(token)

    def _execute_program(self, payload, _trace, _timeout):
        self.catalog.admit(BLOCKS_ID, RUN_BLOCKS)
        char, event, context, settings = self._program_call.get()
        if event != payload["event"] or str(char.get("id") or "") != payload["character_id"]:
            raise PermissionError("积木调用与已校验的请求不匹配")
        token = self._program_revision.set(self.catalog.revision(BLOCKS_ID))
        try:
            return self._run_blocks(char, event, context, settings)
        finally:
            self._program_revision.reset(token)

    def check_program(self):
        revision = self._program_revision.get()
        if revision is not None and self.catalog.revision(BLOCKS_ID) != revision:
            raise PluginUnavailable("积木适配器的状态已变更")

    def check_desktop(self):
        self.check_program()
        self.catalog.admit(TOOLS_ID, "legacy.tool.desktop")

    def program(self, char, event, context, settings):
        token = self._program_call.set((char, event, context, settings))
        try:
            return self.gateway.invoke(
                RUN_BLOCKS, {"event": event, "character_id": str(char.get("id") or "")},
                self._core_caller, trace_id=CURRENT_TRACE.get(),
            ).result()
        finally:
            self._program_call.reset(token)
