"""Desktop and screen-OCR primitives for Poji launcher.

These helpers were moved out of the legacy launcher entrypoint (``app.py``)
during R02 modularisation. Their behaviour is intentionally kept identical:

* ``normalize_screen_text`` / ``screen_ocr`` (RapidOCR + optional screenshot)
* ``desktop_foreground_title`` / ``desktop_own_window`` /
  ``desktop_input_available`` / ``normalize_window_text`` /
  ``desktop_focus_window``
* ``video_playback_active``
* ``KEY_ALIASES`` / ``normalize_desktop_key``

Only the standard library and :mod:`poji.core.utils` are imported here. The
optional third-party packages (``pyautogui``, ``pygetwindow``, ``rapidocr_onnxruntime``,
``PIL``, ``pyperclip``) are imported lazily inside the functions that need
them, so this module can be imported on machines without desktop tooling and
can be exercised in tests with fakes.

Shared state
------------
The legacy module kept a plain global ``_LAST_DESKTOP_WINDOW`` string that was
read and written from several places. That mutable global is replaced by a
small thread-safe :class:`DesktopState` (``DEFAULT_STATE``) with the helpers
``get_last_window()`` / ``set_last_window()`` / ``clear_last_window()``. The
app layer can bridge its own compatibility variable to these helpers; no
caller should mutate a module global directly.

Static assets
-------------
``screen_ocr`` may write a screenshot under the project's ``static`` directory.
The legacy helper resolved paths against the app's ``STATIC_DIR``; the service
version accepts an optional ``static_dir`` (an explicit path or the app's
current ``STATIC_DIR``) and falls back to the project default
(``<repo>/static``) when omitted. When an existing image is supplied via
``image_path`` no static path is needed unless a public ``rel`` URL is wanted.

No ``app`` imports and no network access happen in this module.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from ..core.utils import safe_static_path

# Project-level static directory, used only as a fallback when the caller does
# not provide ``static_dir`` (the app passes its own STATIC_DIR explicitly).
DEFAULT_STATIC_DIR = Path(__file__).resolve().parents[2] / "static"

_OCR_ENGINE = None
_OCR_LOCK = threading.Lock()

KEY_ALIASES = {
    "回车": "enter", "确定": "enter", "发送": "enter", "空格": "space",
    "退格": "backspace", "删除": "delete", "制表": "tab", "上": "up",
    "下": "down", "左": "left", "右": "right", "控制": "ctrl",
    "换挡": "shift", "替换": "alt", "窗口": "win",
}


class DesktopState:
    """Thread-safe holder for the last desktop window targeted by actions.

    ``app.py`` historically used one process-global string
    (``_LAST_DESKTOP_WINDOW``) for "the window the user last asked us to type
    into". A tiny lock-protected object keeps that shared state race-free while
    still allowing tests to construct isolated state instances.
    """

    def __init__(self, last_window: str = "") -> None:
        self._lock = threading.RLock()
        self._last_window = str(last_window or "")

    def get(self) -> str:
        with self._lock:
            return self._last_window

    def set(self, title: str) -> str:
        value = str(title or "")
        with self._lock:
            self._last_window = value
        return value

    def clear(self) -> None:
        with self._lock:
            self._last_window = ""


DEFAULT_STATE = DesktopState()


def _state_or_default(state: DesktopState | None) -> DesktopState:
    return state if state is not None else DEFAULT_STATE


def get_last_window(state: DesktopState | None = None) -> str:
    """Return the remembered target window title (empty when none)."""
    return _state_or_default(state).get()


def set_last_window(title: str, state: DesktopState | None = None) -> str:
    """Remember ``title`` as the target window and return the stored value."""
    return _state_or_default(state).set(title)


def clear_last_window(state: DesktopState | None = None) -> None:
    """Forget the remembered target window."""
    _state_or_default(state).clear()


def normalize_screen_text(value: str) -> str:
    """Normalise OCR text for fuzzy ``click_text`` matching (unchanged)."""
    text = str(value or "").lower()
    text = re.sub(r"[\s\u200b\u200c\u200d\ufeff]+", "", text)
    text = re.sub(r"[()（）\[\]【】《》<>·•\-—_.,，。:：;；!！?？'\"“”‘’/\\|]+", "", text)
    return text


def _resolve_static_dir(static_dir: Path | str | None) -> Path:
    return Path(static_dir) if static_dir is not None else DEFAULT_STATIC_DIR


def screen_ocr(items_limit: int = 160, image_path: str | None = None,
               rel: str | None = None, static_dir: Path | None = None) -> dict:
    """Capture the current screen (or analyze an existing shot) with RapidOCR.

    ``static_dir`` is the directory that relative asset URLs such as
    ``assets/screenshots/ocr-123.png`` resolve against. It is only required when
    no ``image_path`` is supplied; the default is the project ``static`` dir.

    The returned dict keeps the legacy shape:
    ``{path, count, items, summary, foreground, windows}``.
    """
    global _OCR_ENGINE
    try:
        import pyautogui
        from rapidocr_onnxruntime import RapidOCR
    except Exception as exc:
        raise ValueError(f"缺少屏幕识别组件：{exc}")
    static_root = _resolve_static_dir(static_dir)
    with _OCR_LOCK:
        if _OCR_ENGINE is None:
            _OCR_ENGINE = RapidOCR()
        if image_path:
            dest = Path(image_path)
            rel = rel or (f"assets/screenshots/ocr-{int(time.time())}.png")
        else:
            rel = f"assets/screenshots/ocr-{int(time.time())}.png"
            dest = safe_static_path(rel, static_root)
            if dest is None:
                raise ValueError("无法保存截图")
            dest.parent.mkdir(parents=True, exist_ok=True)
            pyautogui.screenshot(str(dest))
        result, _ = _OCR_ENGINE(str(dest))
    items = []
    for entry in result or []:
        try:
            box, text, score = entry
            text = str(text or "").strip()
            if not text or float(score) < 0.28:
                continue
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            items.append({
                "text": text[:120],
                "x": int((min(xs) + max(xs)) / 2),
                "y": int((min(ys) + max(ys)) / 2),
                "w": int(max(xs) - min(xs)),
                "h": int(max(ys) - min(ys)),
                "confidence": round(float(score), 2),
            })
        except Exception:
            continue
    items = items[:items_limit]
    try:
        import pygetwindow as gw
        windows = [str(title) for title in gw.getAllTitles() if str(title).strip()][:20]
        active = gw.getActiveWindow()
        foreground = str(active.title) if active else ""
    except Exception:
        windows = []
        foreground = ""
    return {
        "path": "/" + rel,
        "count": len(items),
        "items": items,
        "summary": " / ".join(item["text"] for item in items[:30])[:800],
        "foreground": foreground,
        "windows": windows,
    }


def desktop_foreground_title() -> str:
    try:
        import pygetwindow as gw
        window = gw.getActiveWindow()
        return str(window.title or "") if window else ""
    except Exception:
        return ""


def desktop_own_window(title: str) -> bool:
    lower = str(title or "").lower()
    return any(name in lower for name in ("poji launcher", "deepseek harness", "dsh"))


def desktop_input_available() -> bool:
    """Check whether this process can inject mouse/keyboard into the desktop."""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        point = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(point)):
            return False
        target_x = point.x + 1 if point.x < 1900 else point.x - 1
        if not user32.SetCursorPos(target_x, point.y):
            return False
        after = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(after))
        user32.SetCursorPos(point.x, point.y)
        return after.x == target_x and after.y == point.y
    except Exception:
        return False


def normalize_window_text(value: str) -> str:
    return re.sub(r"[\s\u200b\u200c\u200d\ufeff]+", "", str(value or "")).lower()


def video_playback_active() -> bool | None:
    """Compare two frames of the video area to tell if playback is running."""
    try:
        import pyautogui
        from PIL import ImageChops, ImageStat
        width, height = pyautogui.size()
        box = (int(width * 0.18), int(height * 0.35), int(width * 0.62), int(height * 0.72))
        first = pyautogui.screenshot().convert("L").crop(box)
        time.sleep(0.9)
        second = pyautogui.screenshot().convert("L").crop(box)
        diff = ImageChops.difference(first, second)
        stat = ImageStat.Stat(diff)
        mean_diff = sum(stat.mean) / len(stat.mean)
        return mean_diff > 0.8
    except Exception:
        return None


def desktop_focus_window(hint: str, state: DesktopState | None = None) -> str:
    """Activate a window whose title matches hint; remember it for send keys.

    Behaviour matches the legacy helper: exact-ish substring match first,
    then stable title segments (``A - B``), then known application suffixes;
    our own Poji/DSH window is never selected unless explicitly asked for.
    """
    hint = str(hint or "").strip()
    if not hint:
        return ""
    try:
        import pygetwindow as gw
        all_windows = [w for w in gw.getAllWindows() if w.title]
        hint_norm = normalize_window_text(hint)
        matches = [w for w in all_windows if hint_norm and hint_norm in normalize_window_text(w.title)]
        if not matches:
            # Browser tab titles change after navigation; match the stable
            # application suffix, e.g. "Microsoft Edge" or "微信".
            parts = [normalize_window_text(part) for part in re.split(r"\s+[-–—]\s+", hint) if normalize_window_text(part)]
            for part in reversed(parts):
                if len(part) < 2:
                    continue
                found = [w for w in all_windows if part in normalize_window_text(w.title)]
                if found:
                    matches = found
                    break
        if not matches:
            for app_word in ("microsoft edge", "edge", "chrome", "微信", "wechat", "qq", "记事本", "notepad"):
                if app_word in normalize_window_text(hint):
                    found = [w for w in all_windows if app_word in normalize_window_text(w.title)]
                    if found:
                        matches = found
                        break
        if not matches:
            raise ValueError(f"找不到标题包含“{hint}”的窗口")
        # Never choose our own Poji/DSH window when the user wants to operate
        # the target app (Edge tabs often share the same "Microsoft Edge" suffix).
        if not any(word in hint.lower() for word in ("poji", "deepseek harness", "dsh")):
            non_own = [w for w in matches if not desktop_own_window(w.title)]
            if non_own:
                matches = non_own
        active = None
        try:
            active = gw.getActiveWindow()
        except Exception:
            pass
        window = next((w for w in matches if active and w.title == active.title), matches[0])
        if getattr(window, "isMinimized", False):
            window.restore()
            time.sleep(0.15)
        window.activate()
        time.sleep(0.25)
        title = str(window.title or hint)
        set_last_window(title, state)
        return title
    except Exception as exc:
        raise ValueError(f"无法激活窗口“{hint}”：{exc}")


def normalize_desktop_key(key: str) -> str:
    value = str(key or "").strip()
    return KEY_ALIASES.get(value, value.lower() if len(value) > 1 else value)


__all__ = [
    "DEFAULT_STATE",
    "DEFAULT_STATIC_DIR",
    "DesktopState",
    "KEY_ALIASES",
    "clear_last_window",
    "desktop_focus_window",
    "desktop_foreground_title",
    "desktop_input_available",
    "desktop_own_window",
    "get_last_window",
    "normalize_desktop_key",
    "normalize_screen_text",
    "normalize_window_text",
    "screen_ocr",
    "set_last_window",
    "video_playback_active",
]
