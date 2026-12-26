"""Tests for poji.services.local_tools and poji.services.desktop.

No real desktop input, OCR engine, browser or network is touched: pyautogui /
pygetwindow / pyperclip are replaced with in-memory fakes, map and assist
providers are injected callbacks, and every file action runs in a temporary
root directory.
"""
from __future__ import annotations

import contextlib
import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from poji.core.audit import AuditLog
from poji.core.config import DEFAULT_SETTINGS
from poji.core.events import EventBus
from poji.core.permissions import PermissionManager
from poji.services import desktop
from poji.services.local_tools import (
    APP_ALIASES,
    LOCAL_DESKTOP_ACTIONS,
    LOCAL_FILE_ACTIONS,
    MAX_LOCAL_ACTIONS,
    LocalToolService,
)


def _settings(**sections: dict) -> dict:
    settings = copy.deepcopy(DEFAULT_SETTINGS)
    for section, values in sections.items():
        settings.setdefault(section, {}).update(values)
    return settings


def _paths(*values) -> set[str]:
    return {str(value) for value in values}


class _FakeWindow:
    def __init__(self, title: str) -> None:
        self.title = title
        self.isMinimized = False
        self.activations = 0
        self.restores = 0

    def activate(self) -> None:
        self.activations += 1

    def restore(self) -> None:
        self.restores += 1


class _FakePyGetWindow:
    def __init__(self, titles: tuple[str, ...], active: str | None = None) -> None:
        self.windows = [_FakeWindow(title) for title in titles]
        self._active = next(
            (window for window in self.windows if window.title == active),
            self.windows[0] if self.windows else None,
        )

    def getAllWindows(self) -> list[_FakeWindow]:
        return list(self.windows)

    def getAllTitles(self) -> list[str]:
        return [window.title for window in self.windows]

    def getActiveWindow(self) -> _FakeWindow | None:
        return self._active


class _FakePyAutoGUI:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.FAILSAFE = True
        self.PAUSE = 0.0

    def click(self, **kwargs) -> None:
        self.calls.append(("click", kwargs))

    def moveTo(self, *args, **kwargs) -> None:
        self.calls.append(("moveTo", args, kwargs))

    def dragTo(self, *args, **kwargs) -> None:
        self.calls.append(("dragTo", args, kwargs))

    def write(self, text, interval: float = 0.0) -> None:
        self.calls.append(("write", text, interval))

    def press(self, key) -> None:
        self.calls.append(("press", key))

    def hotkey(self, *keys) -> None:
        self.calls.append(("hotkey", keys))

    def scroll(self, clicks) -> None:
        self.calls.append(("scroll", clicks))

    def screenshot(self, *args, **kwargs):
        self.calls.append(("screenshot", args, kwargs))
        return None

    def size(self):
        return (1920, 1080)


class _FakePyperclip:
    def __init__(self) -> None:
        self.value = ""
        self.copied: list[str] = []

    def paste(self) -> str:
        return self.value

    def copy(self, text: str) -> None:
        self.value = text
        self.copied.append(text)


@contextlib.contextmanager
def _fake_desktop(titles: tuple[str, ...] = ("Notepad - 文档",), active: str | None = None):
    """Install fake pyautogui / pygetwindow / pyperclip into sys.modules."""
    pyautogui = _FakePyAutoGUI()
    pygetwindow = _FakePyGetWindow(titles, active)
    pyperclip = _FakePyperclip()
    with mock.patch.dict(sys.modules, {
        "pyautogui": pyautogui,
        "pygetwindow": pygetwindow,
        "pyperclip": pyperclip,
    }):
        yield pyautogui, pygetwindow, pyperclip


class _ServiceCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "root"
        self.root.mkdir()
        self.static_dir = self.tmp / "static"
        self.static_dir.mkdir()
        self.settings = _settings(local_tools={
            "enabled": True,
            "root": str(self.root),
            "desktop": True,
            "allow_any_path": False,
        })
        self.bus = EventBus()
        self.events: list[tuple[str, dict]] = []
        self.bus.subscribe("*", lambda event, **kwargs: self.events.append((event, kwargs)))
        self.permissions = PermissionManager()
        self.service = LocalToolService(
            self.permissions, self.bus, static_dir=self.static_dir,
        )
        desktop.clear_last_window()

    def tearDown(self) -> None:
        desktop.clear_last_window()
        self._tmp.cleanup()

    def denied_events(self, tool: str | None = None) -> list[dict]:
        return [
            payload for event, payload in self.events
            if event == "permission.denied" and (tool is None or payload.get("tool") == tool)
        ]


# ---------------------------------------------------------------------------
# File actions
# ---------------------------------------------------------------------------

class FileActionTests(_ServiceCase):
    def _run(self, actions, settings=None, context=None):
        return self.service.execute_actions(actions, settings or self.settings, context)

    def test_full_file_flow_inside_temp_root(self) -> None:
        results = self._run([
            {"tool": "file", "action": "mkdir", "path": "notes"},
            {"tool": "file", "action": "write", "path": "notes/a.txt", "content": "hello"},
            {"tool": "file", "action": "append", "path": "notes/a.txt", "content": " world"},
        ])
        self.assertTrue(all(item["ok"] for item in results), results)
        self.assertEqual(results[0], {
            "ok": True, "tool": "file", "action": "mkdir", "path": str(self.root / "notes"),
        })
        self.assertEqual(results[1]["bytes"], 5)
        self.assertEqual(results[2]["bytes"], 6)

        read = self._run([{"tool": "file", "action": "read", "path": "notes/a.txt"}])[0]
        self.assertEqual(read["content"], "hello world")
        self.assertFalse(read["truncated"])

        # Directory entries are sorted dirs-first, then by name; sizes are exact.
        self._run([{"tool": "file", "action": "write", "path": "b.txt", "content": "12345"}])
        listed = self._run([{"tool": "file", "action": "list", "path": ""}])[0]
        self.assertEqual(listed["path"], str(self.root))
        self.assertEqual(
            listed["entries"],
            [
                {"name": "notes", "type": "dir", "size": 0},
                {"name": "b.txt", "type": "file", "size": 5},
            ],
        )

        copied = self._run([{
            "tool": "file", "action": "copy",
            "source": "notes/a.txt", "destination": "notes/copy.txt",
        }])[0]
        self.assertTrue(copied["ok"], copied)
        self.assertEqual(
            copied["destination"], str(self.root / "notes" / "copy.txt"),
        )
        self.assertEqual((self.root / "notes" / "copy.txt").read_text(encoding="utf-8"), "hello world")

        moved = self._run([{
            "tool": "file", "action": "move",
            "source": "notes/copy.txt", "destination": "notes/moved.txt",
        }])[0]
        self.assertTrue(moved["ok"], moved)
        self.assertFalse((self.root / "notes" / "copy.txt").exists())
        self.assertTrue((self.root / "notes" / "moved.txt").exists())

        searched = self._run([{
            "tool": "file", "action": "search", "path": "notes", "pattern": "*.txt",
        }])[0]
        self.assertTrue(searched["ok"], searched)
        self.assertEqual(searched["pattern"], "*.txt")
        self.assertEqual(
            _paths(*searched["matches"]),
            _paths(self.root / "notes" / "a.txt", self.root / "notes" / "moved.txt"),
        )

        deleted = self._run([{"tool": "file", "action": "delete", "path": "notes/moved.txt"}])[0]
        self.assertTrue(deleted["ok"], deleted)
        self.assertFalse((self.root / "notes" / "moved.txt").exists())

        self._run([{"tool": "file", "action": "mkdir", "path": "tempdir"}])
        self._run([{"tool": "file", "action": "write", "path": "tempdir/inner.txt", "content": "x"}])
        deleted_dir = self._run([{"tool": "file", "action": "delete", "path": "tempdir"}])[0]
        self.assertTrue(deleted_dir["ok"], deleted_dir)
        self.assertFalse((self.root / "tempdir").exists())

    def test_copy_and_move_into_existing_directory_keep_source_name(self) -> None:
        self._run([{"tool": "file", "action": "mkdir", "path": "dest"}])
        self._run([{"tool": "file", "action": "write", "path": "src.txt", "content": "abc"}])
        copied = self._run([{
            "tool": "file", "action": "copy", "source": "src.txt", "destination": "dest",
        }])[0]
        self.assertEqual(copied["destination"], str(self.root / "dest" / "src.txt"))
        self.assertTrue((self.root / "dest" / "src.txt").exists())

        moved = self._run([{
            "tool": "file", "action": "move", "source": "src.txt", "destination": "dest",
        }])[0]
        self.assertTrue(moved["ok"], moved)
        self.assertFalse((self.root / "src.txt").exists())
        self.assertTrue((self.root / "dest" / "src.txt").exists())

    def test_read_truncates_at_20000_and_delete_missing_reports_error(self) -> None:
        long_text = "a" * 25000
        write = self._run([{"tool": "file", "action": "write", "path": "big.txt", "content": long_text}])[0]
        self.assertEqual(write["bytes"], 25000)
        read = self._run([{"tool": "file", "action": "read", "path": "big.txt"}])[0]
        self.assertEqual(len(read["content"]), 20000)
        self.assertTrue(read["truncated"])

        missing = self._run([{"tool": "file", "action": "delete", "path": "nope.txt"}])[0]
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["tool"], "file")
        self.assertEqual(missing["action"], "delete")
        self.assertEqual(missing["error"], "目标不存在")

    def test_outside_root_denied_before_any_side_effect(self) -> None:
        outside = self.tmp / "outside.txt"
        outside.write_text("original", encoding="utf-8")

        write = self._run([{
            "tool": "file", "action": "write", "path": str(outside), "content": "changed",
        }])[0]
        self.assertFalse(write["ok"])
        self.assertIn("路径不在允许的根目录内", write["error"])
        # original file untouched and no other side effect
        self.assertEqual(outside.read_text(encoding="utf-8"), "original")
        self.assertTrue(self.denied_events("file"), self.events)

        listed = self._run([{"tool": "file", "action": "list", "path": str(self.tmp)}])[0]
        self.assertFalse(listed["ok"])
        self.assertIn("路径不在允许的根目录内", listed["error"])

        # A move with an unauthorized destination must not remove the source.
        (self.root / "keep.txt").write_text("keep", encoding="utf-8")
        blocked_destination = self.tmp / "moved.txt"
        moved = self._run([{
            "tool": "file", "action": "move",
            "source": "keep.txt", "destination": str(blocked_destination),
        }])[0]
        self.assertFalse(moved["ok"])
        self.assertIn("路径不在允许的根目录内", moved["error"])
        self.assertTrue((self.root / "keep.txt").exists())
        self.assertFalse(blocked_destination.exists())

        # Deleting an outside file is denied and leaves the file intact.
        deleted = self._run([{"tool": "file", "action": "delete", "path": str(outside)}])[0]
        self.assertFalse(deleted["ok"])
        self.assertIn("路径不在允许的根目录内", deleted["error"])
        self.assertTrue(outside.exists())

    def test_allow_any_path_allows_outside_paths(self) -> None:
        settings = _settings(local_tools={
            "enabled": True, "root": str(self.root), "allow_any_path": True,
        })
        outside = self.tmp / "outside.txt"
        write = self._run([{
            "tool": "file", "action": "write", "path": str(outside), "content": "ok",
        }], settings)[0]
        self.assertTrue(write["ok"], write)
        self.assertEqual(outside.read_text(encoding="utf-8"), "ok")

        read = self._run([{"tool": "file", "action": "read", "path": str(outside)}], settings)[0]
        self.assertEqual(read["content"], "ok")

        deleted = self._run([{"tool": "file", "action": "delete", "path": str(outside)}], settings)[0]
        self.assertTrue(deleted["ok"], deleted)
        self.assertFalse(outside.exists())

    def test_delete_root_is_denied_even_with_any_path(self) -> None:
        settings = _settings(local_tools={
            "enabled": True, "root": str(self.root), "allow_any_path": True,
        })
        for raw_path in (str(self.root), ""):
            result = self._run([{
                "tool": "file", "action": "delete", "path": raw_path,
            }], settings)[0]
            self.assertFalse(result["ok"], result)
            self.assertIn("不允许删除根目录或磁盘根", result["error"])
            self.assertTrue(self.root.exists())
        self.assertTrue(self.denied_events("file"), self.events)

    def test_local_tools_disabled_denies_file_actions(self) -> None:
        settings = _settings(local_tools={"enabled": False, "root": str(self.root)})
        result = self._run([{
            "tool": "file", "action": "write", "path": "x.txt", "content": "x",
        }], settings)[0]
        self.assertFalse(result["ok"])
        self.assertIn("本地工具已在设置中关闭", result["error"])
        self.assertFalse((self.root / "x.txt").exists())
        self.assertTrue(self.denied_events("file"), self.events)
        self.assertFalse(any(event == "tool.executed" for event, _ in self.events))


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

class NormalizationTests(_ServiceCase):
    def test_whitelist_limits_lowercasing_and_clipping(self) -> None:
        self.assertEqual(MAX_LOCAL_ACTIONS, 5)
        self.assertEqual(
            LOCAL_FILE_ACTIONS,
            {"list", "read", "write", "append", "mkdir", "delete", "copy", "move", "search"},
        )
        self.assertEqual(
            LOCAL_DESKTOP_ACTIONS,
            {"click", "type", "press", "hotkey", "move", "scroll", "open", "wait",
             "screenshot", "ocr", "click_text", "drag"},
        )
        raw = [
            # field whitelist + 50k clipping + trimming/case folding
            {"tool": " File ", "action": " WRITE ", "path": "a.txt",
             "content": "x" * 60000, "evil": "drop", "pattern": "p" * 50001},
            # invalid action -> dropped and does not count toward the limit
            {"tool": "file", "action": "exec", "path": "a.txt"},
            # desktop: raw field passthrough, keys capped at 6, unknown dropped
            {"tool": "desktop", "action": " HOTKEY ", "x": "10", "y": 20,
             "keys": ["a", "b", "c", "d", "e", "f", "g"], "evil": 1},
            # map fields
            {"tool": "map", "action": "nearby", "category": "food", "limit": "9",
             "radius_m": 1200, "extra": "drop"},
            # assist aliases collapse to image_search, text clipped to 120
            {"tool": "assist", "action": "images", "topic": "t" * 200,
             "site_type": "wallpaper", "limit": 3},
            {"tool": "assist", "action": "search", "query": "q" * 200},
            # sixth valid action -> excluded
            {"tool": "file", "action": "read", "path": "b.txt"},
            "not-a-dict",
        ]
        clean = self.service.normalize_actions(raw, self.settings)
        self.assertEqual(len(clean), 5)
        self.assertEqual(clean[0], {
            "tool": "file", "action": "write", "path": "a.txt",
            "content": "x" * 50000, "pattern": "p" * 50000,
        })
        self.assertEqual(clean[1], {
            "tool": "desktop", "action": "hotkey", "x": "10", "y": 20,
            "keys": ["a", "b", "c", "d", "e", "f"],
        })
        self.assertEqual(clean[2], {
            "tool": "map", "action": "nearby", "category": "food",
            "limit": "9", "radius_m": 1200,
        })
        self.assertEqual(clean[3], {
            "tool": "assist", "action": "image_search",
            "topic": "t" * 120, "site_type": "wallpaper", "limit": 3,
        })
        self.assertEqual(clean[4], {
            "tool": "assist", "action": "image_search", "query": "q" * 120,
        })

    def test_invalid_entries_do_not_consume_the_five_action_budget(self) -> None:
        raw = []
        for index in range(12):
            if index % 2 == 0:
                raw.append({"tool": "file", "action": "read", "path": f"f{index}.txt"})
            else:
                raw.append({"tool": "nope", "action": "x"})
        clean = self.service.normalize_actions(raw, self.settings)
        self.assertEqual([item["path"] for item in clean], [f"f{i}.txt" for i in (0, 2, 4, 6, 8)])

    def test_non_list_and_scalar_keys_edge_cases(self) -> None:
        self.assertEqual(self.service.normalize_actions(None, self.settings), [])
        self.assertEqual(self.service.normalize_actions({"tool": "file"}, self.settings), [])
        clean = self.service.normalize_actions([
            {"tool": "desktop", "action": "hotkey", "keys": "ctrl"},
            {"tool": "desktop", "action": "open", "target": "https://example.com"},
            {"tool": "desktop", "action": "ocr", "window": "Edge"},
        ], self.settings)
        self.assertEqual(clean[0]["keys"], ["ctrl"])
        self.assertEqual(clean[1]["target"], "https://example.com")
        self.assertEqual(clean[2]["window"], "Edge")


# ---------------------------------------------------------------------------
# Desktop permissions and execution (fake pyautogui/pygetwindow/pyperclip)
# ---------------------------------------------------------------------------

class DesktopPermissionTests(_ServiceCase):
    def _desktop_action(self):
        return [{"tool": "desktop", "action": "click", "x": 10, "y": 20}]

    def test_system_control_off_denies_without_importing_or_clicking(self) -> None:
        settings = _settings(
            local_tools={"root": str(self.root)},
            behavior={"system_control_enabled": False},
        )
        with _fake_desktop() as (pyautogui, _gw, _clip):
            results = self.service.execute_actions(self._desktop_action(), settings)
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["tool"], "desktop")
        self.assertEqual(result["action"], "click")
        self.assertIn("系统级调用已在设置中关闭", result["error"])
        self.assertEqual(pyautogui.calls, [])
        denied = self.denied_events("desktop")
        self.assertTrue(denied, self.events)
        self.assertIn("系统级调用已在设置中关闭", denied[0]["reason"])
        self.assertFalse(any(event == "tool.executed" for event, _ in self.events))

    def test_local_tools_disabled_denies_desktop(self) -> None:
        settings = _settings(local_tools={"enabled": False, "root": str(self.root)})
        with _fake_desktop() as (pyautogui, _gw, _clip):
            result = self.service.execute_actions(self._desktop_action(), settings)[0]
        self.assertFalse(result["ok"])
        self.assertIn("本地工具已在设置中关闭", result["error"])
        self.assertEqual(pyautogui.calls, [])
        self.assertTrue(self.denied_events("desktop"), self.events)

    def test_desktop_flag_off_denies_desktop(self) -> None:
        settings = _settings(local_tools={"root": str(self.root), "desktop": False})
        with _fake_desktop() as (pyautogui, _gw, _clip):
            result = self.service.execute_actions(self._desktop_action(), settings)[0]
        self.assertFalse(result["ok"])
        self.assertIn("桌面/系统级工具已在设置中关闭", result["error"])
        self.assertEqual(pyautogui.calls, [])
        self.assertTrue(self.denied_events("desktop"), self.events)

    def test_desktop_input_unavailable_blocks_input_actions(self) -> None:
        with _fake_desktop() as (pyautogui, _gw, _clip), \
                mock.patch.object(desktop, "desktop_input_available", return_value=False):
            result = self.service.execute_actions(self._desktop_action(), self.settings)[0]
        self.assertFalse(result["ok"])
        self.assertIn("无法向桌面注入鼠标/键盘", result["error"])
        self.assertEqual(pyautogui.calls, [])

    def test_click_move_press_hotkey_type_with_fake_backend(self) -> None:
        with _fake_desktop(("Notepad - 文档",)) as (pyautogui, _gw, pyperclip), \
                mock.patch.object(desktop, "desktop_input_available", return_value=True), \
                mock.patch("poji.services.local_tools.time.sleep", return_value=None):
            results = self.service.execute_actions([
                {"tool": "desktop", "action": "click", "x": 11, "y": 22,
                 "clicks": 2, "button": "right"},
                {"tool": "desktop", "action": "move", "x": 33, "y": 44},
                {"tool": "desktop", "action": "press", "key": "回车"},
                {"tool": "desktop", "action": "hotkey", "keys": ["控制", "c"]},
                {"tool": "desktop", "action": "type", "text": "你好"},
            ], self.settings)

        self.assertTrue(all(item["ok"] for item in results), results)
        self.assertEqual(pyautogui.calls, [
            ("click", {"x": 11, "y": 22, "clicks": 2, "button": "right"}),
            ("moveTo", (33, 44), {"duration": 0.2}),
            ("press", "enter"),
            ("hotkey", ("ctrl", "c")),
            ("hotkey", ("ctrl", "v")),
        ])
        self.assertEqual(pyperclip.copied, ["你好", ""])
        self.assertEqual(results[2]["window"], "Notepad - 文档")
        self.assertEqual(results[2]["key"], "回车")
        self.assertEqual(results[3]["window"], "Notepad - 文档")
        self.assertEqual(results[3]["key"], ["控制", "c"])
        self.assertEqual(results[4]["window"], "Notepad - 文档")
        self.assertEqual(results[4]["characters"], 2)
        self.assertEqual(desktop.get_last_window(), "Notepad - 文档")
        executed = [payload for event, payload in self.events if event == "tool.executed"]
        self.assertEqual(len(executed), 5)
        self.assertTrue(all(payload["ok"] for payload in executed))

    def test_open_uses_url_alias_or_authorized_file_path(self) -> None:
        (self.root / "note.txt").write_text("hi", encoding="utf-8")
        outside = self.tmp / "evil.exe"
        with _fake_desktop() as (pyautogui, _gw, _clip), \
                mock.patch.object(desktop, "desktop_input_available", return_value=True), \
                mock.patch("poji.services.local_tools.time.sleep", return_value=None), \
                mock.patch("poji.services.local_tools.webbrowser.open") as open_url, \
                mock.patch("poji.services.local_tools.shutil.which", return_value=None), \
                mock.patch("poji.services.local_tools.subprocess.Popen") as popen, \
                mock.patch.object(__import__("os"), "startfile", create=True) as startfile:
            results = self.service.execute_actions([
                {"tool": "desktop", "action": "open",
                 "target": "https://example.com/search?q=1"},
                {"tool": "desktop", "action": "open", "target": "notepad"},
                {"tool": "desktop", "action": "open", "target": "note.txt"},
                {"tool": "desktop", "action": "open", "target": str(outside)},
            ], self.settings)

        self.assertTrue(results[0]["ok"], results[0])
        self.assertTrue(results[1]["ok"], results[1])
        self.assertTrue(results[2]["ok"], results[2])
        self.assertFalse(results[3]["ok"])
        self.assertIn("路径不在允许的根目录内", results[3]["error"])

        open_url.assert_called_once_with("https://example.com/search?q=1")
        # Alias "notepad" -> whitelisted "notepad.exe"; "which" fake says it is
        # not on PATH, so the legacy fallback os.startfile(alias) is used.
        self.assertIn("notepad.exe", [call.args[0] for call in startfile.call_args_list])
        # Authorized relative path resolved inside the configured root.
        self.assertIn(str(self.root / "note.txt"), [call.args[0] for call in startfile.call_args_list])
        # Unauthorized path is never handed to the OS.
        self.assertNotIn(str(outside), [call.args[0] for call in startfile.call_args_list])
        popen.assert_not_called()
        # open() never injects mouse/keyboard input.
        self.assertEqual(pyautogui.calls, [])
        self.assertEqual(desktop.get_last_window(), "Notepad - 文档")
        self.assertTrue(APP_ALIASES["notepad"] == "notepad.exe")

    def test_desktop_ocr_action_delegates_to_screen_ocr(self) -> None:
        ocr_info = {
            "path": "/assets/screenshots/ocr-1.png", "count": 1,
            "items": [{"text": "发送", "x": 10, "y": 20, "w": 30, "h": 12, "confidence": 0.9}],
            "summary": "发送", "foreground": "Notepad", "windows": ["Notepad"],
        }
        with _fake_desktop() as (pyautogui, _gw, _clip), \
                mock.patch.object(desktop, "desktop_input_available", return_value=True), \
                mock.patch.object(desktop, "screen_ocr", return_value=ocr_info) as screen_ocr:
            # Plain OCR with no window hint does not re-focus anything.
            result = self.service.execute_actions([
                {"tool": "desktop", "action": "ocr"},
            ], self.settings)[0]
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["path"], ocr_info["path"])
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["items"], ocr_info["items"])
        self.assertEqual(result["foreground"], "Notepad")
        screen_ocr.assert_called_once_with(static_dir=self.static_dir)
        self.assertEqual(pyautogui.calls, [])


# ---------------------------------------------------------------------------
# Map / assist with injected providers
# ---------------------------------------------------------------------------

class MapAssistTests(_ServiceCase):
    def _service(self, **kwargs):
        return LocalToolService(
            self.permissions, self.bus, static_dir=self.static_dir, **kwargs,
        )

    def test_map_calls_injected_provider_and_clamps_arguments(self) -> None:
        calls = []

        def fake_nearby(lat, lon, category, limit, radius, *, location_label=""):
            calls.append((lat, lon, category, limit, radius, location_label))
            return [
                {"name": "黄鹤楼", "source": "腾讯地图 LBS", "distance_m": 120},
                {"name": "户部巷", "source": "腾讯地图 LBS", "distance_m": 300},
            ]

        service = self._service(nearby_landmarks=fake_nearby)
        context = {"lat": "30.5", "lon": "114.2", "location_label": "武汉"}
        result = service.execute_actions([{
            "tool": "map", "action": "nearby",
            "category": "food", "limit": "99", "radius_m": "50",
        }], self.settings, context)[0]

        self.assertEqual(calls, [(30.5, 114.2, "food", 24, 300, "武汉")])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["tool"], "map")
        self.assertEqual(result["action"], "nearby")
        self.assertEqual(result["category"], "food")
        self.assertEqual(result["lat"], 30.5)
        self.assertEqual(result["lon"], 114.2)
        self.assertEqual(result["location_label"], "武汉")
        self.assertEqual(result["radius_m"], 300)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["places"][0]["name"], "黄鹤楼")
        self.assertEqual(result["source"], "腾讯地图 LBS")

    def test_map_defaults_and_empty_source_fallback(self) -> None:
        calls = []

        def fake_nearby(lat, lon, category, limit, radius, *, location_label=""):
            calls.append((lat, lon, category, limit, radius, location_label))
            return []

        service = self._service(nearby_landmarks=fake_nearby)
        result = service.execute_actions([
            {"tool": "map", "action": "refresh"},
        ], self.settings, {"lat": "bad", "lon": "bad"})[0]
        self.assertTrue(result["ok"], result)
        # Invalid lat/lon falls back to the legacy constants; category/limits use defaults.
        self.assertEqual(calls, [(30.5833, 114.2667, "all", 16, 3000, "")])
        self.assertEqual(result["lat"], 30.5833)
        self.assertEqual(result["lon"], 114.2667)
        self.assertEqual(result["category"], "all")
        self.assertEqual(result["radius_m"], 3000)
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["location_label"], "武汉")
        self.assertEqual(result["source"], "腾讯地图 LBS")

    def test_map_without_provider_fails_cleanly(self) -> None:
        result = self.service.execute_actions([
            {"tool": "map", "action": "nearby"},
        ], self.settings)[0]
        self.assertFalse(result["ok"])
        self.assertIn("地图服务未配置", result["error"])

    def test_assist_calls_injected_provider_and_preserves_legacy_shape(self) -> None:
        calls = []

        def fake_assist(topic, site_type, limit, settings):
            calls.append((topic, site_type, limit, settings))
            return {
                "topic": topic, "site_type": site_type, "site_label": "壁纸",
                "query": topic + " 壁纸", "sources": ["bing"],
                "images": [{"url": "https://example.com/1.jpg"}],
                "crawler": "image_crawler.py",
            }

        service = self._service(assist_image_search=fake_assist)
        result = service.execute_actions([{
            "tool": "assist", "action": "images", "topic": " 雨夜街道 ",
            "site_type": "Wallpaper", "limit": "99", "query": "ignored",
        }], self.settings)[0]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:3], ("雨夜街道", "wallpaper", 12))
        self.assertIs(calls[0][3], self.settings)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["tool"], "assist")
        self.assertEqual(result["action"], "image_search")
        self.assertEqual(result["topic"], "雨夜街道")
        self.assertEqual(result["site_type"], "wallpaper")
        self.assertEqual(result["site_label"], "壁纸")
        self.assertEqual(result["query"], "雨夜街道 壁纸")
        self.assertEqual(result["sources"], ["bing"])
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["images"], [{"url": "https://example.com/1.jpg"}])
        self.assertEqual(result["crawler"], "image_crawler.py")

    def test_assist_missing_topic_and_missing_provider(self) -> None:
        called = []
        service = self._service(assist_image_search=lambda *a: called.append(a) or {})
        missing = service.execute_actions([
            {"tool": "assist", "action": "image_search", "topic": "   "},
        ], self.settings)[0]
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error"], "缺少图片主题 topic")
        self.assertEqual(called, [])

        no_provider = self.service.execute_actions([
            {"tool": "assist", "action": "image_search", "topic": "雨夜"},
        ], self.settings)[0]
        self.assertFalse(no_provider["ok"])
        self.assertIn("辅助功能未配置", no_provider["error"])

    def test_assist_is_allowed_when_local_and_system_tools_are_off(self) -> None:
        # Matches PermissionManager + the legacy chat handler: assist crawling is
        # independent from local filesystem/desktop switches.
        settings = _settings(
            local_tools={"enabled": False, "root": str(self.root)},
            behavior={"system_control_enabled": False},
        )
        service = self._service(assist_image_search=lambda topic, site, limit, s: {
            "topic": topic, "images": [], "sources": [],
        })
        result = service.execute_actions([
            {"tool": "assist", "action": "search", "topic": "雨夜"},
        ], settings)[0]
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["action"], "image_search")


# ---------------------------------------------------------------------------
# Audit events / secret redaction
# ---------------------------------------------------------------------------

class AuditEventTests(_ServiceCase):
    def test_registry_events_are_audited_and_secrets_are_redacted(self) -> None:
        audit_path = self.tmp / "audit.log"
        bus = EventBus()
        events: list[tuple[str, dict]] = []
        bus.subscribe("*", lambda event, **kwargs: events.append((event, kwargs)))
        audit = AuditLog(audit_path, bus)
        try:
            service = LocalToolService(self.permissions, bus, static_dir=self.static_dir)
            secret_text = "ssh 密码 topsecret-123"
            results = service.execute_actions([
                {"tool": "file", "action": "write", "path": "secret.txt", "content": secret_text},
                {"tool": "file", "action": "read", "path": "secret.txt"},
            ], self.settings)
            self.assertTrue(all(item["ok"] for item in results), results)
            self.assertEqual(results[1]["content"], secret_text)

            off = _settings(
                local_tools={"root": str(self.root)},
                behavior={"system_control_enabled": False},
            )
            denied = service.execute_actions([
                {"tool": "desktop", "action": "click", "x": 1, "y": 1},
            ], off)
            self.assertFalse(denied[0]["ok"])

            entries = audit.read_entries()
            raw_log = audit_path.read_text(encoding="utf-8")
        finally:
            audit.close()

        executed = [payload for event, payload in events if event == "tool.executed"]
        denied_events = [payload for event, payload in events if event == "permission.denied"]
        self.assertEqual([payload["tool"] for payload in executed], ["file", "file"])
        self.assertEqual([payload["action"] for payload in executed], ["write", "read"])
        self.assertTrue(all(payload["ok"] for payload in executed))
        self.assertEqual(len(denied_events), 1)
        self.assertEqual(denied_events[0]["tool"], "desktop")
        self.assertEqual(denied_events[0]["action"], "click")
        self.assertIn("系统级调用已在设置中关闭", denied_events[0]["reason"])

        self.assertEqual([entry["event"] for entry in entries],
                         ["tool.executed", "tool.executed", "permission.denied"])
        self.assertNotIn("topsecret-123", raw_log)
        self.assertIn("***", raw_log)
        self.assertNotIn(secret_text, raw_log)


# ---------------------------------------------------------------------------
# Desktop primitives / shared state
# ---------------------------------------------------------------------------

class DesktopPrimitiveTests(unittest.TestCase):
    def setUp(self) -> None:
        desktop.clear_last_window()

    def tearDown(self) -> None:
        desktop.clear_last_window()

    def test_text_and_key_normalisation_is_unchanged(self) -> None:
        self.assertEqual(desktop.normalize_screen_text("Hello (World)！ [1]"), "helloworld1")
        self.assertEqual(desktop.normalize_screen_text(" 发送 "), "发送")
        self.assertEqual(desktop.normalize_window_text(" Poji  Launcher\u200b "), "pojilauncher")
        self.assertEqual(desktop.normalize_desktop_key("回车"), "enter")
        self.assertEqual(desktop.normalize_desktop_key("发送"), "enter")
        self.assertEqual(desktop.normalize_desktop_key("Ctrl"), "ctrl")
        self.assertEqual(desktop.normalize_desktop_key("A"), "A")
        self.assertEqual(desktop.KEY_ALIASES["空格"], "space")

    def test_own_window_detection(self) -> None:
        self.assertTrue(desktop.desktop_own_window("Poji Launcher - Microsoft Edge"))
        self.assertTrue(desktop.desktop_own_window("DeepSeek Harness"))
        self.assertTrue(desktop.desktop_own_window("DSH"))
        self.assertFalse(desktop.desktop_own_window("Notepad - 文档"))
        self.assertFalse(desktop.desktop_own_window(""))

    def test_last_window_state_helpers_are_isolated_and_clearable(self) -> None:
        default_state = desktop.DEFAULT_STATE
        self.assertEqual(desktop.get_last_window(), "")
        self.assertEqual(desktop.set_last_window("Notepad"), "Notepad")
        self.assertEqual(desktop.get_last_window(), "Notepad")
        desktop.clear_last_window()
        self.assertEqual(desktop.get_last_window(), "")

        isolated = desktop.DesktopState()
        self.assertEqual(desktop.set_last_window("Edge", isolated), "Edge")
        self.assertEqual(desktop.get_last_window(isolated), "Edge")
        # Isolated state never leaks into the default process-wide state.
        self.assertEqual(desktop.get_last_window(), "")
        self.assertIsNot(isolated, default_state)
        desktop.clear_last_window(isolated)
        self.assertEqual(isolated.get(), "")

    def test_desktop_focus_window_matches_activates_and_remembers(self) -> None:
        state = desktop.DesktopState()
        with _fake_desktop(
            ("Poji launcher - Microsoft Edge", "Notepad - 文档", "Microsoft Edge"),
            active="Poji launcher - Microsoft Edge",
        ) as (_pyautogui, pygetwindow, _clip), \
                mock.patch("poji.services.desktop.time.sleep", return_value=None):
            title = desktop.desktop_focus_window("Notepad", state)
        self.assertEqual(title, "Notepad - 文档")
        self.assertEqual(state.get(), "Notepad - 文档")
        # Default/global state is untouched because an explicit state was passed.
        self.assertEqual(desktop.get_last_window(), "")
        target = next(w for w in pygetwindow.windows if w.title == "Notepad - 文档")
        self.assertEqual(target.activations, 1)
        # Edge tab matches the non-own window, never the Poji launcher window.
        with _fake_desktop(
            ("Poji launcher - Microsoft Edge", "Bing - Microsoft Edge"),
            active="Poji launcher - Microsoft Edge",
        ) as (_pyautogui, pygetwindow, _clip), \
                mock.patch("poji.services.desktop.time.sleep", return_value=None):
            edge_state = desktop.DesktopState()
            edge_title = desktop.desktop_focus_window("Edge", edge_state)
        self.assertEqual(edge_title, "Bing - Microsoft Edge")
        self.assertEqual(edge_state.get(), "Bing - Microsoft Edge")
        self.assertEqual(
            next(w for w in pygetwindow.windows if w.title == "Poji launcher - Microsoft Edge").activations,
            0,
        )

    def test_desktop_focus_window_missing_or_empty_hint(self) -> None:
        self.assertEqual(desktop.desktop_focus_window("", desktop.DesktopState()), "")
        with _fake_desktop(("Notepad",)) as (_pyautogui, _gw, _clip):
            with self.assertRaises(ValueError) as ctx:
                desktop.desktop_focus_window("不存在的窗口", desktop.DesktopState())
        self.assertIn("无法激活窗口", str(ctx.exception))
        self.assertIn("找不到标题包含", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
