"""Local tool service: file, desktop, map and assist actions.

This is the modular replacement for the legacy ``normalize_local_actions`` /
``execute_local_actions`` pair in ``app.py``. It owns a :class:`ToolRegistry`
with one spec per tool:

``file``
    ``list/read/write/append/mkdir/delete/copy/move/search``. Every path is
    resolved through :meth:`PermissionManager.resolve_path`, so the configured
    root, ``local_tools.allow_any_path`` and the delete-root guard are enforced
    before any side effect. ``local_tools.enabled`` is enforced too.
``desktop``
    All legacy desktop actions (``LOCAL_DESKTOP_ACTIONS``). Gated by
    :meth:`PermissionManager.check_desktop` (``local_tools.enabled``,
    ``local_tools.desktop`` and ``behavior.system_control_enabled``). The
    low-level input/OCR/window helpers come from :mod:`poji.services.desktop`.
``map``
    ``nearby/refresh``; calls the injected ``nearby_landmarks`` callback.
``assist``
    ``image_search/images/search``; normalised to ``image_search`` and calls
    the injected ``assist_image_search`` callback.

The service never imports ``app``, never performs network I/O itself and never
executes arbitrary Python/JS/shell commands. ``desktop open`` only accepts the
legacy whitelisted application aliases, ``http(s)`` URLs, or a file path that
passes ``PermissionManager.resolve_path``.

Public API
----------
``LocalToolService(permissions, event_bus=None, *, nearby_landmarks=None,
assist_image_search=None, static_dir=None)``
    Build the registry and expose the two methods below.
``normalize_actions(raw, settings=None) -> list[dict]``
    Legacy normaliser semantics: at most 5 actions, per-tool field whitelists,
    file content/path clipped to 50,000 chars, assist text clipped to 120 chars
    and ``assist`` actions collapsed to ``image_search``.
``execute_actions(actions, settings=None, context=None) -> list[dict]``
    Runs actions through the registry (so ``permission.denied`` and
    ``tool.executed`` events are emitted for audit) and captures per-action
    failures as ``{"ok": False, "tool": ..., "action": ..., "error": str[:300]}``.
    Successful result shapes match the legacy executor.

Audit
-----
The registry publishes ``tool.executed`` and ``permission.denied`` on the
injected ``EventBus``. ``poji.core.audit.AuditLog`` (subscribed to those
events) redacts secrets before writing, so file contents are never persisted
in clear text in the audit log. Passing ``event_bus=None`` disables events.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable

from ..core.events import EventBus
from ..core.permissions import PermissionManager
from ..core.tools import ToolRegistry, ToolSpec
from ..core.utils import safe_static_path
from . import desktop as desktop_runtime

MAX_LOCAL_ACTIONS = 5

LOCAL_FILE_ACTIONS = frozenset({
    "list", "read", "write", "append", "mkdir", "delete", "copy", "move", "search",
})
LOCAL_DESKTOP_ACTIONS = frozenset({
    "click", "type", "press", "hotkey", "move", "scroll", "open", "wait",
    "screenshot", "ocr", "click_text", "drag",
})
LOCAL_MAP_ACTIONS = frozenset({"nearby", "refresh"})
LOCAL_ASSIST_ACTIONS = frozenset({"image_search", "images", "search"})

# Legacy whitelist for ``desktop open``. Anything else is treated as a file
# path and must pass the same root/allow_any_path guard as ``file`` actions.
APP_ALIASES = {
    "edge": "msedge", "msedge": "msedge", "chrome": "chrome",
    "notepad": "notepad.exe", "记事本": "notepad.exe",
    "explorer": "explorer.exe", "cmd": "cmd.exe",
    "计算器": "calc.exe", "calc": "calc.exe",
    "画图": "mspaint.exe", "mspaint": "mspaint.exe",
}

FILE_FIELDS = ("path", "content", "source", "destination", "pattern")
DESKTOP_FIELDS = (
    "x", "y", "x2", "y2", "clicks", "key", "text", "target", "seconds",
    "window", "button", "nth", "duration",
)
MAP_FIELDS = ("category", "limit", "radius_m")
ASSIST_TEXT_FIELDS = ("topic", "site_type", "query")

NearbyLandmarks = Callable[..., list[dict]]
AssistImageSearch = Callable[..., dict]


# ---------------------------------------------------------------------------
# Normalisers (shared by ToolRegistry and ``normalize_actions``)
# ---------------------------------------------------------------------------

def _action_of(item: dict, allowed: frozenset[str]) -> str | None:
    action = str(item.get("action") or "").strip().lower()
    return action if action in allowed else None


def _normalize_file(item: dict, settings: dict, context: dict) -> dict | None:
    action = _action_of(item, LOCAL_FILE_ACTIONS)
    if action is None:
        return None
    clean: dict[str, Any] = {"tool": "file", "action": action}
    for key in FILE_FIELDS:
        if item.get(key) is not None:
            clean[key] = str(item.get(key))[:50000]
    return clean


def _normalize_desktop(item: dict, settings: dict, context: dict) -> dict | None:
    action = _action_of(item, LOCAL_DESKTOP_ACTIONS)
    if action is None:
        return None
    clean: dict[str, Any] = {"tool": "desktop", "action": action}
    for key in DESKTOP_FIELDS:
        if item.get(key) is not None:
            clean[key] = item.get(key)
    if item.get("keys") is not None:
        keys = item.get("keys") if isinstance(item.get("keys"), list) else [item.get("keys")]
        clean["keys"] = [str(k) for k in keys][:6]
    return clean


def _normalize_map(item: dict, settings: dict, context: dict) -> dict | None:
    action = _action_of(item, LOCAL_MAP_ACTIONS)
    if action is None:
        return None
    clean: dict[str, Any] = {"tool": "map", "action": action}
    for key in MAP_FIELDS:
        if item.get(key) is not None:
            clean[key] = item.get(key)
    return clean


def _normalize_assist(item: dict, settings: dict, context: dict) -> dict | None:
    action = _action_of(item, LOCAL_ASSIST_ACTIONS)
    if action is None:
        return None
    clean: dict[str, Any] = {"tool": "assist", "action": "image_search"}
    for key in ASSIST_TEXT_FIELDS:
        if item.get(key) is not None:
            clean[key] = str(item.get(key))[:120]
    if item.get("limit") is not None:
        clean["limit"] = item.get("limit")
    return clean


def _dict_section(settings: dict, key: str) -> dict:
    value = settings.get(key) if isinstance(settings, dict) else None
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class LocalToolService:
    """Permission-checked local tools built on :class:`ToolRegistry`."""

    def __init__(
        self,
        permissions: PermissionManager,
        event_bus: EventBus | None = None,
        *,
        nearby_landmarks: NearbyLandmarks | None = None,
        assist_image_search: AssistImageSearch | None = None,
        static_dir: Path | None = None,
    ) -> None:
        self.permissions = permissions
        self.event_bus = event_bus
        # Kept public so the composition root can populate callbacks after the
        # app's provider functions are defined (or tests can swap fakes).
        self.nearby_landmarks = nearby_landmarks
        self.assist_image_search = assist_image_search
        self.static_dir = Path(static_dir) if static_dir is not None else None
        self.registry = ToolRegistry(permissions=permissions, event_bus=event_bus)
        self._register_tools()

    # -- registration -----------------------------------------------------
    def _register_tools(self) -> None:
        self.registry.register(ToolSpec(
            name="file",
            actions=LOCAL_FILE_ACTIONS,
            normalize=_normalize_file,
            execute=self._execute_file,
            risk="write",
            description="Read/write/list/search files under the authorized root",
            authorize=self._authorize_file,
        ))
        self.registry.register(ToolSpec(
            name="desktop",
            actions=LOCAL_DESKTOP_ACTIONS,
            normalize=_normalize_desktop,
            execute=self._execute_desktop,
            risk="process",
            description="Local desktop input, screenshots and OCR",
        ))
        self.registry.register(ToolSpec(
            name="map",
            actions=LOCAL_MAP_ACTIONS,
            normalize=_normalize_map,
            execute=self._execute_map,
            risk="network",
            description="Nearby landmark lookup via the injected provider",
        ))
        self.registry.register(ToolSpec(
            name="assist",
            actions=LOCAL_ASSIST_ACTIONS,
            normalize=_normalize_assist,
            execute=self._execute_assist,
            risk="network",
            description="Image search via the injected assist crawler",
        ))

    # -- public API -------------------------------------------------------
    def normalize_actions(self, raw: Any, settings: dict | None = None) -> list[dict]:
        """Return the legacy-normalised action list (max 5)."""
        clean_settings = settings if isinstance(settings, dict) else {}
        return self.registry.normalize_actions(raw, clean_settings, limit=MAX_LOCAL_ACTIONS)

    def execute_actions(self, actions: list[dict] | None, settings: dict | None = None,
                        context: dict | None = None, *, dispatch=None) -> list[dict]:
        """Invoke actions through the registry, capturing per-action errors.

        Permissions are checked inside ``ToolRegistry.invoke`` before any side
        effect; failures are returned as dicts with ``error`` truncated to 300
        characters, preserving the legacy result contract.
        """
        clean_settings = settings if isinstance(settings, dict) else {}
        clean_context = context if isinstance(context, dict) else {}
        results: list[dict] = []
        for action in actions or []:
            try:
                results.append(self.registry.invoke(action, clean_settings, clean_context, dispatch=dispatch))
            except Exception as exc:
                results.append({
                    "ok": False,
                    "tool": str(action.get("tool") or "") if isinstance(action, dict) else "",
                    "action": str(action.get("action") or "") if isinstance(action, dict) else "",
                    "error": str(exc)[:300],
                })
            if dispatch is not None and results[-1].get("ok") is False:
                break
        return results

    # -- file -------------------------------------------------------------
    def _authorize_file(self, action: dict, settings: dict) -> None:
        """Permission gate + path validation before any filesystem side effect."""
        self.permissions.check_tool("file", str(action.get("action") or ""), settings)
        kind = str(action.get("action") or "").strip().lower()
        if kind in ("copy", "move"):
            self.permissions.resolve_path(action.get("source"), settings)
            self.permissions.resolve_path(action.get("destination"), settings)
        elif kind == "delete":
            self.permissions.resolve_path(action.get("path"), settings, for_delete=True)
        else:
            self.permissions.resolve_path(action.get("path"), settings)

    def _resolve(self, raw: Any, settings: dict, *, for_delete: bool = False) -> Path:
        return self.permissions.resolve_path(raw, settings, for_delete=for_delete)

    def _execute_file(self, action: dict, settings: dict, context: dict) -> dict:
        kind = str(action.get("action") or "").strip().lower()
        if kind == "list":
            target = self._resolve(action.get("path"), settings)
            entries = []
            for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:100]:
                entries.append({
                    "name": child.name,
                    "type": "dir" if child.is_dir() else "file",
                    "size": child.stat().st_size if child.is_file() else 0,
                })
            return {"ok": True, "tool": "file", "action": kind, "path": str(target), "entries": entries}
        if kind == "read":
            target = self._resolve(action.get("path"), settings)
            text = target.read_text(encoding="utf-8", errors="replace")
            return {
                "ok": True, "tool": "file", "action": kind, "path": str(target),
                "content": text[:20000], "truncated": len(text) > 20000,
            }
        if kind in ("write", "append"):
            target = self._resolve(action.get("path"), settings)
            content = str(action.get("content") or "")
            target.parent.mkdir(parents=True, exist_ok=True)
            mode = "a" if kind == "append" else "w"
            with target.open(mode, encoding="utf-8") as handle:
                handle.write(content)
            return {
                "ok": True, "tool": "file", "action": kind, "path": str(target),
                "bytes": len(content.encode("utf-8")),
            }
        if kind == "mkdir":
            target = self._resolve(action.get("path"), settings)
            target.mkdir(parents=True, exist_ok=True)
            return {"ok": True, "tool": "file", "action": kind, "path": str(target)}
        if kind == "delete":
            target = self._resolve(action.get("path"), settings, for_delete=True)
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
            else:
                raise ValueError("目标不存在")
            return {"ok": True, "tool": "file", "action": kind, "path": str(target)}
        if kind in ("copy", "move"):
            source = self._resolve(action.get("source"), settings)
            destination = self._resolve(action.get("destination"), settings)
            if destination.exists() and destination.is_dir():
                destination = destination / source.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if kind == "copy":
                if source.is_dir():
                    shutil.copytree(source, destination)
                else:
                    shutil.copy2(source, destination)
            else:
                shutil.move(str(source), str(destination))
            return {
                "ok": True, "tool": "file", "action": kind,
                "source": str(source), "destination": str(destination),
            }
        if kind == "search":
            target = self._resolve(action.get("path"), settings)
            pattern = str(action.get("pattern") or "").strip() or "*"
            matches = [str(p) for p in target.rglob(pattern) if p.is_file()][:80]
            return {
                "ok": True, "tool": "file", "action": kind, "path": str(target),
                "pattern": pattern, "matches": matches,
            }
        raise ValueError("不支持的文件操作")

    # -- map --------------------------------------------------------------
    def _execute_map(self, action: dict, settings: dict, context: dict) -> dict:
        kind = str(action.get("action") or "").strip().lower()
        if kind not in LOCAL_MAP_ACTIONS:
            raise ValueError("地图工具支持 nearby / refresh")
        map_cfg = _dict_section(settings, "map")
        try:
            lat = float(context.get("lat") if context.get("lat") is not None else map_cfg.get("default_lat", 30.5833))
            lon = float(context.get("lon") if context.get("lon") is not None else map_cfg.get("default_lon", 114.2667))
        except Exception:
            lat, lon = 30.5833, 114.2667
        category = str(action.get("category") or "all").strip()[:20]
        try:
            limit = max(1, min(24, int(action.get("limit") or 16)))
        except Exception:
            limit = 16
        try:
            radius = max(300, min(8000, int(action.get("radius_m") or 3000)))
        except Exception:
            radius = 3000
        provider = self.nearby_landmarks
        if provider is None:
            raise ValueError("地图服务未配置 nearby_landmarks")
        places = provider(
            lat, lon, category, limit, radius,
            location_label=str(context.get("location_label") or ""),
        )
        return {
            "ok": True, "tool": "map", "action": kind, "category": category,
            "lat": round(lat, 5), "lon": round(lon, 5),
            "location_label": str(context.get("location_label") or map_cfg.get("default_city") or "当前位置"),
            "radius_m": radius, "count": len(places), "places": places,
            "source": (places[0].get("source") if places else "腾讯地图 LBS"),
        }

    # -- assist -----------------------------------------------------------
    def _execute_assist(self, action: dict, settings: dict, context: dict) -> dict:
        kind = str(action.get("action") or "").strip().lower()
        if kind not in ("image_search", "images", "search"):
            raise ValueError("辅助功能目前支持 image_search")
        topic = str(action.get("topic") or action.get("query") or "").strip()[:100]
        if not topic:
            raise ValueError("缺少图片主题 topic")
        site_type = str(action.get("site_type") or "general").strip().lower()
        try:
            limit = max(1, min(12, int(action.get("limit") or 9)))
        except Exception:
            limit = 9
        provider = self.assist_image_search
        if provider is None:
            raise ValueError("辅助功能未配置 assist_image_search")
        crawled = provider(topic, site_type, limit, settings)
        return {
            "ok": True, "tool": "assist", "action": "image_search",
            "topic": crawled.get("topic") or topic,
            "site_type": crawled.get("site_type") or "general",
            "site_label": crawled.get("site_label") or "综合图片",
            "query": crawled.get("query") or topic,
            "sources": crawled.get("sources") or [],
            "count": len(crawled.get("images") or []),
            "images": crawled.get("images") or [],
            "crawler": crawled.get("crawler") or "image_crawler.py",
        }

    # -- desktop ----------------------------------------------------------
    def _execute_desktop(self, action: dict, settings: dict, context: dict) -> dict:
        kind = str(action.get("action") or "").strip().lower()
        # Defense in depth: ToolRegistry already ran the PermissionManager gate
        # in its authorize phase; a direct executor call must still refuse.
        self.permissions.check_desktop(settings)
        try:
            import pyautogui
        except Exception as exc:
            raise ValueError(f"缺少 pyautogui，无法模拟键鼠：{exc}")
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.12
        if kind in ("click", "type", "press", "hotkey", "move", "scroll", "drag", "click_text") and not desktop_runtime.desktop_input_available():
            raise ValueError(
                "当前 Poji 服务无法向桌面注入鼠标/键盘（通常是因为服务由后台代理进程启动）。"
                "请关闭当前服务，双击桌面 Poji launcher 或 start.bat 重新启动后再试；文件操作不受影响。"
            )
        window_hint = str(action.get("window") or "").strip()
        if desktop_runtime.desktop_own_window(window_hint):
            # The model sometimes copies the title of the Poji tab.
            # Acting on Poji itself can never be the desktop target.
            window_hint = ""
        current_window = desktop_runtime.desktop_foreground_title()
        target_window = ""
        last_window = desktop_runtime.get_last_window()
        focus_kind = (
            kind in ("type", "press", "hotkey")
            or (kind in ("ocr", "click_text") and bool(window_hint))
            or (kind == "click_text" and bool(last_window)
                and desktop_runtime.desktop_own_window(current_window))
        )
        if focus_kind:
            desired = window_hint or (last_window if kind in ("type", "press", "hotkey", "click_text") else "")
            if desired and desired.lower() in (current_window or "").lower():
                # Already in the right window: do NOT re-activate it,
                # otherwise the text input loses keyboard focus and
                # the paste goes nowhere.
                target_window = current_window
                desktop_runtime.set_last_window(current_window)
            elif desired:
                # User switched back to Poji to reply; restore the
                # remembered input window before typing/sending.
                try:
                    target_window = desktop_runtime.desktop_focus_window(desired)
                except ValueError:
                    # A tab title may have changed after navigation.
                    # Prefer the current foreground app, then the last
                    # remembered window, before giving up.
                    fallback = current_window if current_window and not desktop_runtime.desktop_own_window(current_window) else ""
                    if fallback:
                        target_window = fallback
                        desktop_runtime.set_last_window(fallback)
                    elif desktop_runtime.get_last_window():
                        try:
                            target_window = desktop_runtime.desktop_focus_window(desktop_runtime.get_last_window())
                        except ValueError:
                            raise
                    else:
                        raise
            elif current_window and not desktop_runtime.desktop_own_window(current_window):
                desktop_runtime.set_last_window(current_window)
                target_window = current_window
            else:
                raise ValueError("没有可用的目标窗口。请先切换到聊天/输入窗口，或在动作里提供 window 标题关键词。")

        if kind == "click":
            x, y = int(action.get("x", 0)), int(action.get("y", 0))
            clicks = max(1, min(3, int(action.get("clicks") or 1)))
            button = str(action.get("button") or "left").lower()
            if button not in ("left", "right", "middle"):
                button = "left"
            pyautogui.click(x=x, y=y, clicks=clicks, button=button)
        elif kind == "move":
            pyautogui.moveTo(int(action.get("x", 0)), int(action.get("y", 0)), duration=0.2)
        elif kind == "drag":
            x, y = int(action.get("x", 0)), int(action.get("y", 0))
            x2, y2 = int(action.get("x2", x)), int(action.get("y2", y))
            duration = max(0.2, min(3.0, float(action.get("duration") or 0.6)))
            pyautogui.moveTo(x, y, duration=0.2)
            pyautogui.dragTo(x2, y2, duration=duration, button="left")
        elif kind == "type":
            text = str(action.get("text") or "")
            if not target_window and current_window and not desktop_runtime.desktop_own_window(current_window):
                desktop_runtime.set_last_window(current_window)
            try:
                import pyperclip
                old = pyperclip.paste()
                pyperclip.copy(text)
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.3)
                pyperclip.copy(old)
            except Exception:
                pyautogui.write(text, interval=0.03)
        elif kind == "press":
            key = desktop_runtime.normalize_desktop_key(str(action.get("key") or "enter"))
            pyautogui.press(key)
        elif kind == "hotkey":
            keys = [
                desktop_runtime.normalize_desktop_key(k)
                for k in (action.get("keys") or []) if str(k).strip()
            ]
            if not keys:
                raise ValueError("缺少组合键")
            pyautogui.hotkey(*keys)
        elif kind == "scroll":
            pyautogui.scroll(int(action.get("clicks") or -3))
        elif kind == "open":
            target = str(action.get("target") or "").strip()
            app_target = APP_ALIASES.get(target.lower()) or APP_ALIASES.get(target)
            if target.startswith(("http://", "https://")):
                webbrowser.open(target)
            elif app_target:
                exe = shutil.which(app_target)
                if exe:
                    subprocess.Popen([exe], close_fds=True)
                else:
                    os.startfile(app_target)
            else:
                os.startfile(str(self.permissions.resolve_path(target, settings)))
            time.sleep(0.6)
            opened_window = desktop_runtime.desktop_foreground_title()
            if opened_window and not desktop_runtime.desktop_own_window(opened_window):
                desktop_runtime.set_last_window(opened_window)
                target_window = opened_window
        elif kind == "wait":
            time.sleep(max(0.1, min(10, float(action.get("seconds") or 1))))
        elif kind == "ocr":
            info = desktop_runtime.screen_ocr(static_dir=self.static_dir)
            ocr_result = {"ok": True, "tool": "desktop", "action": kind, **info}
            if target_window:
                ocr_result["window"] = target_window
            return ocr_result
        elif kind == "click_text":
            target_text = str(action.get("text") or "").strip()
            if not target_text:
                raise ValueError("click_text 需要 text 参数")
            info = desktop_runtime.screen_ocr(static_dir=self.static_dir)
            items = info.get("items") or []
            target_norm = desktop_runtime.normalize_screen_text(target_text)
            exact = [
                item for item in items
                if desktop_runtime.normalize_screen_text(item.get("text")) == target_norm
            ]
            partial = [
                item for item in items
                if target_norm and (
                    target_norm in desktop_runtime.normalize_screen_text(item.get("text"))
                    or desktop_runtime.normalize_screen_text(item.get("text")) in target_norm
                )
            ]
            matches = exact or partial
            if not exact and partial:
                # Prefer the closest-length line; browser tab titles often
                # contain the result title plus " - 搜索".
                matches = sorted(
                    partial,
                    key=lambda item: abs(
                        len(desktop_runtime.normalize_screen_text(item.get("text"))) - len(target_norm)
                    ),
                )
            if not matches:
                preview = "、".join(str(item.get("text")) for item in items[:18])
                raise ValueError(f"屏幕上没有找到文字“{target_text}”。已识别：{preview}")
            nth = max(1, int(action.get("nth") or 1))
            if nth > len(matches):
                nth = 1
            chosen = matches[nth - 1]
            clicks = max(1, min(2, int(action.get("clicks") or 1)))
            pyautogui.click(x=int(chosen["x"]), y=int(chosen["y"]), clicks=clicks)
            result = {
                "ok": True, "tool": "desktop", "action": kind,
                "text": target_text, "matched": chosen.get("text"),
                "x": chosen.get("x"), "y": chosen.get("y"),
                "matches": len(matches), "screen_path": info.get("path"),
            }
            if target_window:
                result["window"] = target_window
            return result
        elif kind == "screenshot":
            rel = f"assets/screenshots/screen-{int(time.time())}.png"
            static_dir = self.static_dir if self.static_dir is not None else desktop_runtime.DEFAULT_STATIC_DIR
            dest = safe_static_path(rel, static_dir)
            if dest is None:
                raise ValueError("无法保存截图")
            dest.parent.mkdir(parents=True, exist_ok=True)
            pyautogui.screenshot(str(dest))
            shot_result = {"ok": True, "tool": "desktop", "action": kind, "path": "/" + rel}
            try:
                info = desktop_runtime.screen_ocr(image_path=str(dest), rel=rel, static_dir=static_dir)
                shot_result.update({
                    "count": info.get("count", 0),
                    "items": info.get("items", []),
                    "summary": info.get("summary", ""),
                    "foreground": info.get("foreground", ""),
                    "windows": info.get("windows", []),
                })
            except Exception:
                pass
            return shot_result
        else:
            raise ValueError("不支持的桌面操作")

        result = {"ok": True, "tool": "desktop", "action": kind}
        if target_window:
            result["window"] = target_window
        if kind in ("press", "hotkey"):
            result["key"] = action.get("key") or action.get("keys")
        if kind == "type":
            result["characters"] = len(str(action.get("text") or ""))
        return result


__all__ = [
    "APP_ALIASES",
    "LOCAL_ASSIST_ACTIONS",
    "LOCAL_DESKTOP_ACTIONS",
    "LOCAL_FILE_ACTIONS",
    "LOCAL_MAP_ACTIONS",
    "LocalToolService",
    "MAX_LOCAL_ACTIONS",
]
