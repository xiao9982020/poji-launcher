"""Central permission checks for real-world tools and filesystem access.

Model output is untrusted: every tool invocation and file path must pass these
checks before execution. Policies are derived from user settings; no model
output can grant itself permissions.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import DEFAULT_SETTINGS


class PermissionDenied(PermissionError, ValueError):
    """Raised when a tool/file operation is not authorized by settings."""


def _cfg(settings: dict | None) -> tuple[dict, dict]:
    s = settings if isinstance(settings, dict) else {}
    tools = s.get("local_tools") if isinstance(s.get("local_tools"), dict) else {}
    behavior = s.get("behavior") if isinstance(s.get("behavior"), dict) else {}
    return tools, behavior


class PermissionManager:
    """Single place where ``local_tools``/``behavior`` switches are enforced."""

    def local_tools_enabled(self, settings: dict | None) -> bool:
        tools, _ = _cfg(settings)
        return tools.get("enabled", True) is not False

    def system_control_enabled(self, settings: dict | None) -> bool:
        _, behavior = _cfg(settings)
        return behavior.get("system_control_enabled", True) is not False

    def desktop_allowed(self, settings: dict | None) -> bool:
        tools, _ = _cfg(settings)
        return (
            self.local_tools_enabled(settings)
            and tools.get("desktop", True) is not False
            and self.system_control_enabled(settings)
        )

    def widget_control_enabled(self, settings: dict | None) -> bool:
        _, behavior = _cfg(settings)
        return behavior.get("character_widget_control", True) is not False

    def root(self, settings: dict | None) -> Path:
        tools, _ = _cfg(settings)
        return Path(str(tools.get("root") or Path.home())).expanduser().resolve()

    def path_allowed(self, path: Path | str, settings: dict | None) -> bool:
        tools, _ = _cfg(settings)
        root = self.root(settings)
        target = Path(path).expanduser()
        if not target.is_absolute():
            target = root / target
        target = target.resolve()
        if tools.get("allow_any_path", False) is True:
            return True
        return target == root or root in target.parents

    def resolve_path(self, raw: str | None, settings: dict | None, *, for_delete: bool = False) -> Path:
        """Resolve a user/model-supplied path inside the authorized root.

        ``local_tools.allow_any_path`` is an explicit opt-in; the default is
        False. Deletion of the configured root or a drive root is always denied.
        """
        if not self.local_tools_enabled(settings):
            raise PermissionDenied("本地工具已在设置中关闭")
        tools, _ = _cfg(settings)
        root = self.root(settings)
        value = str(raw or "").strip()
        path = Path(value).expanduser() if value else root
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        if tools.get("allow_any_path", False) is not True:
            if path != root and root not in path.parents:
                raise PermissionDenied(f"路径不在允许的根目录内：{root}（可在设置中开启任意路径）")
        if for_delete and (path == root or path == Path(path.anchor)):
            raise PermissionDenied("不允许删除根目录或磁盘根")
        return path

    def check_desktop(self, settings: dict | None) -> None:
        if not self.local_tools_enabled(settings):
            raise PermissionDenied("本地工具已在设置中关闭")
        tools, _ = _cfg(settings)
        if tools.get("desktop", True) is False:
            raise PermissionDenied("桌面/系统级工具已在设置中关闭")
        if not self.system_control_enabled(settings):
            raise PermissionDenied("系统级调用已在设置中关闭")

    def check_tool(self, tool: str, action: str, settings: dict | None) -> None:
        """Permission gate for a tool action, before any side effect."""
        tool = str(tool or "").strip().lower()
        if tool == "file":
            if not self.local_tools_enabled(settings):
                raise PermissionDenied("本地工具已在设置中关闭")
            return
        if tool == "desktop":
            self.check_desktop(settings)
            return
        # map and assist are network/read-only helpers; they are gated by their
        # own provider settings, not by local filesystem/desktop permissions.
        if tool in ("map", "assist"):
            return
        # Custom tools are registered by trusted code; ToolRegistry may attach a
        # tool-specific authorize callback. Unknown tools never execute because
        # ToolRegistry checks registration before calling the permission manager.
        return

    def public_scopes(self, settings: dict | None) -> dict[str, Any]:
        """Non-sensitive summary for diagnostics/tests."""
        tools, _ = _cfg(settings)
        return {
            "local_tools": self.local_tools_enabled(settings),
            "file_root": str(self.root(settings)),
            "allow_any_path": tools.get("allow_any_path", False) is True,
            "desktop": self.desktop_allowed(settings),
            "widget_control": self.widget_control_enabled(settings),
        }


__all__ = ["PermissionDenied", "PermissionManager", "DEFAULT_SETTINGS"]
