"""Advanced-mode block engine (Scratch-like programs) for Poji launcher.

Moved from ``app.py`` during R02 modularisation. Constants, normalisers and
pure evaluation/interpolation helpers keep their names and behaviour. The
execution engine is dependency-injected so this module never imports ``app``.

Public API
----------
Constants:
    ``ADVANCED_BLOCK_TYPES``, ``ADVANCED_EVENTS``, ``ADVANCED_CONDITION_TYPES``,
    ``ADVANCED_MAX_STEPS``, ``ADVANCED_EVENT_LABELS``,
    ``ADVANCED_NEARBY_CATEGORIES``
Normalisation:
    ``normalize_advanced_condition``, ``normalize_advanced_blocks``,
    ``normalize_advanced``
Pure runtime helpers:
    ``advanced_interpolate``, ``advanced_number``, ``advanced_compare``,
    ``advanced_eval_clause``, ``advanced_eval_condition``
Execution:
    ``AdvancedEngine`` (injected collaborators), ``AdvancedStop``

Optional audit events (only published when an ``EventBus`` is injected; the
payloads never contain prompts, OCR/vision text, weather details, settings or
other full context):

``advanced.action``
    ``action="open_web"`` with ``ok`` and ``target`` (local browser mode),
    ``action="screenshot"`` with ``ok``, ``action="nearby"`` with ``ok`` and
    ``category``, ``action="weather"`` with ``ok``.  The open-web target is run
    through the core secret redactor before publication.
``advanced.executed``
    ``event``, ``triggered``, ``steps``, ``state_changed``.
"""
from __future__ import annotations

import copy
import datetime as dt
import re
import secrets
import time
import urllib.parse
from typing import Any, Callable

from ..core.events import EventBus
from ..core.permissions import PermissionManager
from ..core.security import REDACTOR

# ---------------------------------------------------------------------------
# Block vocabulary and normalisation
# ---------------------------------------------------------------------------

ADVANCED_BLOCK_TYPES = {
    "event_chat", "event_load", "event_manual",
    "action_open_web", "action_screenshot", "action_nearby", "action_weather",
    "action_say", "action_wait", "action_task_ready_count", "action_device_state",
    "control_if", "control_if_else", "control_repeat", "control_stop",
    "state_set", "state_change", "state_expression", "state_scene", "state_emotion",
}
ADVANCED_EVENTS = {"event_chat": "chat_message", "event_load": "role_loaded", "event_manual": "manual"}
ADVANCED_CONDITION_TYPES = {
    "always", "message_contains", "variable_compare", "nearby_count",
    "weather_contains", "location_contains", "target_is", "result_contains",
}


def normalize_advanced_condition(raw, default_type: str = "always") -> dict:
    raw = raw if isinstance(raw, dict) else {}
    ctype = str(raw.get("type") or default_type)
    if ctype not in ADVANCED_CONDITION_TYPES:
        ctype = default_type if default_type in ADVANCED_CONDITION_TYPES else "always"
    out = {
        "type": ctype,
        "value": str(raw.get("value") or "")[:500],
        "name": str(raw.get("name") or "")[:80],
        "op": str(raw.get("op") or ">=")[:6],
        "compare": str(raw.get("compare") or "")[:120],
        "not": bool(raw.get("not")),
        "logic": str(raw.get("logic") or "") if str(raw.get("logic") or "") in ("and", "or") else "",
        "second": None,
    }
    second = raw.get("second")
    if isinstance(second, dict) and second.get("type"):
        st = str(second.get("type") or "")
        if st in ADVANCED_CONDITION_TYPES:
            out["second"] = {
                "type": st,
                "value": str(second.get("value") or "")[:500],
                "name": str(second.get("name") or "")[:80],
                "op": str(second.get("op") or ">=")[:6],
                "compare": str(second.get("compare") or "")[:120],
                "not": bool(second.get("not")),
            }
    if not out["logic"]:
        out["second"] = None
    return out


def normalize_advanced_blocks(raw, depth: int = 0) -> list[dict]:
    if not isinstance(raw, list) or depth > 8:
        return []
    out = []
    for item in raw[:200]:
        if not isinstance(item, dict):
            continue
        btype = str(item.get("type") or "")
        if btype not in ADVANCED_BLOCK_TYPES:
            continue
        block = dict(item)
        block["id"] = re.sub(r"[^A-Za-z0-9_-]", "", str(block.get("id") or "")) or f"blk_{secrets.token_hex(4)}"
        block["type"] = btype
        if block.get("children") is not None or btype in ("event_chat", "event_load", "event_manual", "control_if", "control_if_else", "control_repeat"):
            block["children"] = normalize_advanced_blocks(block.get("children"), depth + 1)
        if btype == "control_if_else":
            block["else_children"] = normalize_advanced_blocks(block.get("else_children"), depth + 1)
        if btype in ("control_if", "control_if_else"):
            block["condition"] = normalize_advanced_condition(block.get("condition"), "always")
        if btype in ("action_say",):
            block["text"] = str(block.get("text") or "")[:1200]
        if btype == "action_device_state":
            block["device"] = str(block.get("device") or "")[:48]
        if btype == "action_open_web":
            block["target"] = str(block.get("target") or "")[:800]
            block["mode"] = "local" if str(block.get("mode") or "widget") == "local" else "widget"
        if btype == "action_screenshot":
            block["prompt"] = str(block.get("prompt") or "")[:400]
            block["use_vision"] = bool(block.get("use_vision", True))
        if btype == "action_nearby":
            block["category"] = str(block.get("category") or "all")[:20]
            try:
                block["limit"] = max(1, min(12, int(block.get("limit") or 6)))
            except Exception:
                block["limit"] = 6
        if btype == "action_wait":
            try:
                block["seconds"] = max(0, min(5, float(block.get("seconds") or 1)))
            except Exception:
                block["seconds"] = 1
        if btype in ("state_set", "state_change"):
            block["name"] = str(block.get("name") or "变量")[:60]
            block["value"] = str(block.get("value") or "")
        if btype == "state_expression":
            block["expression"] = str(block.get("expression") or "")[:80]
            block["emotion"] = str(block.get("emotion") or "")[:40]
        if btype == "state_scene":
            block["scene"] = str(block.get("scene") or "")[:120]
        if btype == "state_emotion":
            block["emotion"] = str(block.get("emotion") or "")[:40]
        if btype == "control_repeat":
            try:
                block["times"] = max(1, min(20, int(block.get("times") or 1)))
            except Exception:
                block["times"] = 1
        out.append(block)
    return out


def normalize_advanced(char: dict) -> dict:
    """Ensure a character has a complete, safe advanced-mode section."""
    adv = char.get("advanced")
    if not isinstance(adv, dict):
        adv = {}
    adv["enabled"] = bool(adv.get("enabled", False))
    adv["edit_mode"] = bool(adv.get("edit_mode", True))
    variables = adv.get("variables") if isinstance(adv.get("variables"), dict) else {}
    state = adv.get("state") if isinstance(adv.get("state"), dict) else {}
    adv["variables"] = {str(k)[:60]: v for k, v in list(variables.items())[:80]}
    adv["state"] = {str(k)[:60]: v for k, v in list(state.items())[:80]}
    adv["blocks"] = normalize_advanced_blocks(adv.get("blocks"))
    char["advanced"] = adv
    return char


# ---------------------------------------------------------------------------
# Runtime constants and pure helpers
# ---------------------------------------------------------------------------

ADVANCED_MAX_STEPS = 160
ADVANCED_EVENT_LABELS = {"chat_message": "收到对话", "role_loaded": "角色被加载", "manual": "手动运行"}
ADVANCED_NEARBY_CATEGORIES = {
    "all": "全部", "landmark": "地标/景点", "food": "餐饮",
    "transit": "交通", "shopping": "购物", "services": "生活服务",
}


class AdvancedStop(Exception):
    pass


def advanced_interpolate(text: str, rt: dict, ctx: dict) -> str:
    """Replace {{...}} placeholders with runtime sensing values."""
    def repl(match):
        key = str(match.group(1) or "").strip()
        if key.startswith("var:"):
            return str(rt.get("variables", {}).get(key[4:], ""))
        mapping = {
            "message": ctx.get("message", ""),
            "target": ctx.get("target_name", ""),
            "target_id": ctx.get("target_id", ""),
            "other": ctx.get("other_name", ""),
            "location": ctx.get("location_label", ""),
            "weather": rt.get("weather_text", "") or ctx.get("weather_text", ""),
            "temp": ctx.get("temp", ""),
            "nearby_count": rt.get("nearby_count", 0),
            "result": rt.get("last_result", ""),
            "event": ctx.get("event", ""),
            "time": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        return str(mapping.get(key, match.group(0)))
    return re.sub(r"\{\{\s*([^{}]+?)\s*\}\}", repl, str(text or ""))


def advanced_number(value) -> float | None:
    try:
        if isinstance(value, bool):
            return 1.0 if value else 0.0
        return float(str(value).strip())
    except Exception:
        return None


def advanced_compare(left, op: str, right) -> bool:
    op = str(op or ">=")
    ln, rn = advanced_number(left), advanced_number(right)
    if op in (">", ">=", "<", "<="):
        if ln is not None and rn is not None:
            return {">": ln > rn, ">=": ln >= rn, "<": ln < rn, "<=": ln <= rn}[op]
        return False
    ls, rs = str(left if left is not None else ""), str(right if right is not None else "")
    if op == "==":
        return ls == rs
    if op == "!=":
        return ls != rs
    if op == "contains":
        return rs.lower() in ls.lower()
    return False


def advanced_eval_clause(clause: dict, rt: dict, ctx: dict) -> bool:
    clause = clause if isinstance(clause, dict) else {}
    ctype = str(clause.get("type") or "always")
    value = str(clause.get("value") or "")
    message = str(ctx.get("message") or "")
    weather_text = str(rt.get("weather_text") or ctx.get("weather_text") or "")
    location_text = " ".join(str(x or "") for x in (ctx.get("location_label"), ctx.get("location_detail")))
    if ctype == "message_contains":
        return bool(value) and value.lower() in message.lower()
    if ctype == "variable_compare":
        name = str(clause.get("name") or "").strip()
        return advanced_compare(rt.get("variables", {}).get(name, ""), clause.get("op") or "==", clause.get("compare") or value)
    if ctype == "nearby_count":
        return advanced_compare(rt.get("nearby_count", 0), clause.get("op") or ">=", clause.get("compare") or value or 0)
    if ctype == "weather_contains":
        return bool(value) and value.lower() in weather_text.lower()
    if ctype == "location_contains":
        return bool(value) and value.lower() in location_text.lower()
    if ctype == "target_is":
        return bool(value) and value in (str(ctx.get("target_name") or ""), str(ctx.get("target_id") or ""))
    if ctype == "result_contains":
        return bool(value) and value.lower() in str(rt.get("last_result") or "").lower()
    if ctype == "always":
        return True
    return False


def advanced_eval_condition(condition: dict, rt: dict, ctx: dict) -> bool:
    condition = condition if isinstance(condition, dict) else {}
    first = advanced_eval_clause(condition, rt, ctx)
    if condition.get("not"):
        first = not first
    logic = str(condition.get("logic") or "")
    second = condition.get("second")
    if logic in ("and", "or") and isinstance(second, dict) and second.get("type"):
        right = advanced_eval_clause(second, rt, ctx)
        if second.get("not"):
            right = not right
        return (first and right) if logic == "and" else (first or right)
    return first


# ---------------------------------------------------------------------------
# Dependency-injected execution engine
# ---------------------------------------------------------------------------

class AdvancedEngine:
    """Execute a character's Scratch-like block program.

    All side effects are injected:

    ``load_settings``            ``() -> dict`` (used when ``run(settings=...)``
                                 is omitted or falsy, matching the legacy
                                 ``settings or load_settings()``).
    ``execute_local_actions``    ``(actions, settings, context) -> list[dict]``.
    ``nearby_landmarks``         ``(lat, lon, category, limit, radius_m,
                                 location_label=...) -> list[dict]``.
    ``weather_cached``           ``(lat, lon, settings) -> dict | None``.
    ``capture_understanding``    ``(settings, prompt, use_vision) -> dict``.
    ``permissions``              optional ``PermissionManager``; when supplied,
                                 local open-web/screenshot checks go through
                                 ``local_tools_enabled`` and
                                 ``system_control_enabled``. When omitted the
                                 legacy ``settings["local_tools"]["enabled"]`` /
                                 ``settings["behavior"]["system_control_enabled"]``
                                 checks are used.
    ``event_bus``                optional ``EventBus`` for ``advanced.action`` /
                                 ``advanced.executed`` audit events.
    """

    def __init__(
        self,
        *,
        load_settings: Callable[[], dict],
        execute_local_actions: Callable[[list, dict, dict], list],
        nearby_landmarks: Callable[..., list],
        weather_cached: Callable[..., dict | None],
        capture_understanding: Callable[[dict, str, bool], dict],
        permissions: PermissionManager | None = None,
        event_bus: EventBus | None = None,
        count_ready_tasks: Callable[[str], int] | None = None,
        read_device: Callable[[str], str] | None = None,
        check_run: Callable[[], None] | None = None,
    ) -> None:
        self._load_settings = load_settings
        self._execute_local_actions = execute_local_actions
        self._nearby_landmarks = nearby_landmarks
        self._weather_cached = weather_cached
        self._capture_understanding = capture_understanding
        self._permissions = permissions
        self._event_bus = event_bus
        self._count_ready_tasks = count_ready_tasks
        self._read_device = read_device
        self._check_run = check_run

    # -- permissions ------------------------------------------------------

    def _local_tools_allowed(self, settings: dict) -> bool:
        if self._permissions is not None:
            return bool(self._permissions.local_tools_enabled(settings))
        return (settings.get("local_tools") or {}).get("enabled", True) is not False

    def _system_control_allowed(self, settings: dict) -> bool:
        if self._permissions is not None:
            return bool(self._permissions.system_control_enabled(settings))
        return (settings.get("behavior") or {}).get("system_control_enabled", True) is not False

    def _local_system_allowed(self, settings: dict) -> bool:
        """Legacy policy: both the local-tools and system-control switches must be on.

        Both checks are evaluated unconditionally (as in the legacy code) so an
        injected ``PermissionManager`` sees the same two calls on every local
        action, regardless of the first result.
        """
        local_ok = self._local_tools_allowed(settings)
        system_ok = self._system_control_allowed(settings)
        return local_ok and system_ok

    # -- audit events -----------------------------------------------------

    def _publish(self, name: str, **payload: Any) -> None:
        """Best-effort publication: audit subscribers must never break execution.

        EventBus passes the event name as the first positional argument to
        subscribers, so payload keys must not be called ``event``.
        """
        bus = self._event_bus
        if bus is None:
            return
        try:
            bus.publish(name, **payload)
        except Exception:
            pass

    @staticmethod
    def _event_target(value: Any) -> str:
        """Redact credential-like text before a URL/search term reaches the bus."""
        return str(REDACTOR.redact(str(value or "")))

    # -- execution --------------------------------------------------------

    def run(
        self,
        char: dict,
        event: str = "manual",
        ctx: dict | None = None,
        settings: dict | None = None,
    ) -> dict:
        """Execute the character's Scratch-like blocks for an event.

        The engine is intentionally local and bounded: max 160 steps, max 20
        repeats, wait max 5 seconds. Actions that touch the desktop respect the
        injected permission policy (or the legacy settings switches when no
        ``PermissionManager`` was injected).
        """
        settings = settings or self._load_settings()
        ctx = dict(ctx or {})
        ctx.setdefault("event", event)
        adv = char.get("advanced") if isinstance(char.get("advanced"), dict) else {}
        adv_state = adv.get("state") if isinstance(adv.get("state"), dict) else {}
        variables = dict(adv.get("variables") or {})
        variables.update(adv_state)
        initial_variables = copy.deepcopy(variables)
        location_label = str(ctx.get("location_label") or ctx.get("location") or (settings.get("map") or {}).get("default_city") or "当前位置")
        try:
            lat = float(ctx.get("lat") if ctx.get("lat") is not None else (settings.get("map") or {}).get("default_lat", 30.5833))
        except Exception:
            lat = 30.5833
        try:
            lon = float(ctx.get("lon") if ctx.get("lon") is not None else (settings.get("map") or {}).get("default_lon", 114.2667))
        except Exception:
            lon = 114.2667
        ctx["lat"], ctx["lon"], ctx["location_label"] = lat, lon, location_label
        ctx["target_name"] = str(ctx.get("target_name") or char.get("name") or "角色")
        ctx["target_id"] = str(ctx.get("target_id") or char.get("id") or "")
        raw_weather = ctx.get("weather")
        weather_text = ""
        weather_value = None
        if isinstance(raw_weather, dict):
            weather_value = raw_weather
            weather_text = f"{raw_weather.get('temp', '--')}°C，{raw_weather.get('text') or '天气未知'}"
            ctx["temp"] = raw_weather.get("temp", "")
        elif isinstance(raw_weather, str):
            weather_text = raw_weather
        rt = {
            "variables": variables,
            "logs": [],
            "results": [],
            "ui_actions": [],
            "say": [],
            "last_result": "",
            "nearby_count": 0,
            "weather_text": weather_text,
            "steps": 0,
        }

        def log(kind: str, label: str, detail: str = "", ok: bool = True, extra: dict | None = None):
            entry = {
                "tool": "advanced", "action": kind, "ok": bool(ok),
                "label": label, "detail": str(detail or "")[:1600],
            }
            if extra:
                entry.update(extra)
            rt["logs"].append(entry)
            return entry

        def bump() -> None:
            if self._check_run is not None:
                self._check_run()
            rt["steps"] += 1
            if rt["steps"] > ADVANCED_MAX_STEPS:
                raise AdvancedStop("程序步数超过上限，已安全停止")

        def run_blocks(blocks: list, depth: int = 0) -> None:
            if depth > 8:
                raise AdvancedStop("积木嵌套过深，已安全停止")
            for block in blocks or []:
                if not isinstance(block, dict):
                    continue
                bump()
                btype = str(block.get("type") or "")
                if btype in ADVANCED_EVENTS:
                    # Event hats only run at the top level; nested event hats are ignored.
                    continue
                if btype == "control_stop":
                    raise AdvancedStop("执行到“停止程序”")
                if btype in ("control_if", "control_if_else"):
                    ok = advanced_eval_condition(block.get("condition") or {}, rt, ctx)
                    if ok:
                        run_blocks(block.get("children") or [], depth + 1)
                    elif btype == "control_if_else":
                        run_blocks(block.get("else_children") or [], depth + 1)
                    continue
                if btype == "control_repeat":
                    try:
                        times = max(1, min(20, int(block.get("times") or 1)))
                    except Exception:
                        times = 1
                    for _ in range(times):
                        run_blocks(block.get("children") or [], depth + 1)
                    continue
                if btype == "state_set":
                    name = str(block.get("name") or "变量").strip()[:60] or "变量"
                    raw = advanced_interpolate(block.get("value") or "", rt, ctx)
                    val = advanced_number(raw)
                    rt["variables"][name] = int(val) if val is not None and val.is_integer() else (val if val is not None else raw)
                    log("state_set", f"设置变量 {name}", str(rt["variables"][name]))
                    continue
                if btype == "state_change":
                    name = str(block.get("name") or "变量").strip()[:60] or "变量"
                    raw = advanced_interpolate(block.get("value") or "", rt, ctx)
                    old = rt["variables"].get(name, 0)
                    old_num, delta = advanced_number(old), advanced_number(raw)
                    if old_num is not None and delta is not None:
                        new = old_num + delta
                        rt["variables"][name] = int(new) if new.is_integer() else new
                    else:
                        rt["variables"][name] = str(old) + raw
                    log("state_change", f"改变变量 {name}", str(rt["variables"][name]))
                    continue
                if btype == "state_expression":
                    expression = str(block.get("expression") or "").strip()
                    emotion = str(block.get("emotion") or "").strip()
                    rt["ui_actions"].append({
                        "kind": "advanced", "action": "set_expression",
                        "character_id": char.get("id"), "expression": expression, "emotion": emotion,
                    })
                    log("set_expression", "切换表情", f"{expression or '默认'}{(' / ' + emotion) if emotion else ''}")
                    continue
                if btype == "state_scene":
                    scene = str(block.get("scene") or "").strip()
                    if scene:
                        rt["ui_actions"].append({"kind": "advanced", "action": "set_scene", "character_id": char.get("id"), "scene": scene})
                        log("set_scene", "切换场景", scene)
                    continue
                if btype == "state_emotion":
                    emotion = str(block.get("emotion") or "").strip()
                    if emotion:
                        rt["ui_actions"].append({"kind": "advanced", "action": "set_emotion", "character_id": char.get("id"), "emotion": emotion})
                        log("set_emotion", "设置情绪", emotion)
                    continue
                if btype == "action_say":
                    text = advanced_interpolate(block.get("text") or "", rt, ctx).strip()
                    if text:
                        rt["say"].append(text)
                        rt["last_result"] = text
                        log("say", "说一句话", text)
                    continue
                if btype == "action_task_ready_count":
                    rt["last_result"] = ""
                    try:
                        if self._count_ready_tasks is None:
                            raise RuntimeError("待办积木暂不可用")
                        count = self._count_ready_tasks(str(char.get("id") or ""))
                    except Exception as exc:
                        log("task_ready_count", "读取待处理提醒数", str(exc)[:300], ok=False)
                    else:
                        rt["last_result"] = str(count)
                        log("task_ready_count", "读取待处理提醒数", f"{count} 项")
                    continue
                if btype == "action_device_state":
                    rt["last_result"] = ""
                    try:
                        if self._read_device is None:
                            raise ValueError("设备状态不可用")
                        rt["last_result"] = self._read_device(str(block.get("device") or ""))
                    except (ValueError, RuntimeError, LookupError) as exc:
                        log("device_state", "读取已观测设备状态", str(exc)[:120], ok=False)
                    else:
                        log("device_state", "读取已观测设备状态", "已读取")
                    continue
                if btype == "action_wait":
                    try:
                        seconds = max(0.0, min(5.0, float(block.get("seconds") or 0)))
                    except Exception:
                        seconds = 0.0
                    if seconds:
                        time.sleep(seconds)
                    log("wait", "等待", f"{seconds:g} 秒")
                    continue
                if btype == "action_open_web":
                    target = advanced_interpolate(block.get("target") or "", rt, ctx).strip()
                    if not target:
                        log("open_web", "打开网页", "未填写地址或搜索词", ok=False)
                        continue
                    is_url = bool(re.match(r"^https?://", target, re.I))
                    if target.startswith(("www.",)) and not is_url:
                        target = "https://" + target
                        is_url = True
                    mode = "local" if str(block.get("mode") or "widget") == "local" else "widget"
                    if mode == "local":
                        if not self._local_system_allowed(settings):
                            log("open_web", "打开网页", "系统级调用或本地工具已关闭，无法打开本机浏览器", ok=False)
                            self._publish(
                                "advanced.action",
                                action="open_web", ok=False,
                                target=self._event_target(target),
                            )
                            continue
                        url = target if is_url else "https://www.bing.com/search?" + urllib.parse.urlencode({"q": target})
                        ok = False
                        try:
                            local_result = self._execute_local_actions(
                                [{"tool": "desktop", "action": "open", "target": url}],
                                settings,
                                {"lat": lat, "lon": lon, "location_label": location_label},
                            )
                            ok = any(item.get("ok") for item in local_result)
                            rt["last_result"] = url
                            log("open_web", "打开网页（本机浏览器）", url if ok else "打开失败", ok=ok)
                        except Exception as exc:
                            log("open_web", "打开网页（本机浏览器）", str(exc), ok=False)
                        self._publish(
                            "advanced.action",
                            action="open_web", ok=ok,
                            target=self._event_target(url),
                        )
                    else:
                        if is_url:
                            rt["ui_actions"].append({"kind": "advanced", "action": "browser_open", "url": target})
                            rt["last_result"] = target
                            log("open_web", "打开网页（内嵌浏览器）", target)
                        else:
                            rt["ui_actions"].append({"kind": "advanced", "action": "browser_search", "query": target})
                            rt["last_result"] = target
                            log("open_web", "搜索网页（内嵌浏览器）", target)
                    continue
                if btype == "action_screenshot":
                    if not self._local_system_allowed(settings):
                        log("screenshot", "截图理解", "系统级调用或本地工具已关闭，无法截图", ok=False)
                        self._publish("advanced.action", action="screenshot", ok=False)
                        continue
                    ok = False
                    try:
                        shot = self._capture_understanding(settings, str(block.get("prompt") or ""), bool(block.get("use_vision", True)))
                        rt["last_result"] = shot.get("summary") or ""
                        rt["results"].append({"type": "screenshot", "ok": True, **shot})
                        detail = str(shot.get("summary") or "").strip()
                        if shot.get("vision") and shot.get("ocr"):
                            detail = f"{shot['vision']}（OCR：{shot['ocr'][:160]}）"
                        log("screenshot", "截图理解", detail[:900], extra={"path": shot.get("path", ""), "ocr": shot.get("ocr", "")[:600], "vision": shot.get("vision", "")[:600]})
                        ok = True
                    except Exception as exc:
                        log("screenshot", "截图理解", str(exc)[:300], ok=False)
                    self._publish("advanced.action", action="screenshot", ok=ok)
                    continue
                if btype == "action_nearby":
                    category = str(block.get("category") or "all")
                    if category not in ADVANCED_NEARBY_CATEGORIES:
                        category = "all"
                    try:
                        limit = max(1, min(12, int(block.get("limit") or 6)))
                    except Exception:
                        limit = 6
                    ok = False
                    try:
                        places = self._nearby_landmarks(lat, lon, category, limit, 3000, location_label=location_label)
                        rt["nearby_count"] = len(places)
                        names = []
                        for place in places[:limit]:
                            names.append(
                                f"{place.get('name', '')}（{place.get('group_label') or place.get('category_label') or '地点'}，"
                                f"{place.get('open_status') or '状态未提供'}，约 {place.get('distance_text') or '距离未知'}）"
                            )
                        summary = "、".join(names)
                        rt["last_result"] = summary or "附近没有返回地点"
                        rt["results"].append({"type": "nearby", "ok": True, "category": category, "count": len(places), "places": places[:limit]})
                        log("nearby", f"获取附近地点（{ADVANCED_NEARBY_CATEGORIES[category]}）", f"{len(places)} 个：{summary}"[:1200], extra={"count": len(places), "places": places[:limit]})
                        ok = True
                    except Exception as exc:
                        log("nearby", "获取附近地点", str(exc)[:300], ok=False)
                    self._publish("advanced.action", action="nearby", ok=ok, category=category)
                    continue
                if btype == "action_weather":
                    ok = False
                    try:
                        weather = self._weather_cached(lat, lon, settings)
                        if weather:
                            temp = weather.get("temp", "--")
                            text = weather.get("text") or "天气未知"
                            weather_text = f"{temp}°C，{text}，湿度 {weather.get('humidity') or '--'}%，{weather.get('wind') or ''}"
                            rt["weather_text"] = weather_text
                            ctx["temp"] = temp
                            rt["last_result"] = weather_text
                            rt["results"].append({"type": "weather", "ok": True, "weather": weather})
                            log("weather", "获取天气", weather_text)
                            ok = True
                        else:
                            log("weather", "获取天气", "天气服务暂时没有返回", ok=False)
                    except Exception as exc:
                        log("weather", "获取天气", str(exc)[:300], ok=False)
                    self._publish("advanced.action", action="weather", ok=ok)
                    continue
                log("unknown", "未知积木", btype, ok=False)

        event_type = {"chat_message": "event_chat", "role_loaded": "event_load", "manual": "event_manual"}.get(event, "event_manual")
        blocks = adv.get("blocks") if isinstance(adv.get("blocks"), list) else []
        roots = [b for b in blocks if isinstance(b, dict) and b.get("type") == event_type]
        if event == "manual" and not roots:
            roots = [{"type": "event_manual", "children": [b for b in blocks if isinstance(b, dict) and b.get("type") not in ADVANCED_EVENTS]}]
        triggered = bool(roots)
        try:
            for root in roots:
                run_blocks(root.get("children") or [], 0)
        except AdvancedStop as exc:
            log("stop", "程序停止", str(exc))
        except Exception as exc:
            log("error", "程序异常", str(exc)[:300], ok=False)
        changed = variables != initial_variables
        if changed:
            adv["state"] = variables
            char["advanced"] = adv
        label = ADVANCED_EVENT_LABELS.get(event, event)
        context_lines = []
        if triggered:
            context_lines.append("【角色高级积木程序 · 执行结果】")
            context_lines.append(f"触发事件：{label}")
            for entry in rt["logs"]:
                if entry.get("action") in ("say", "state_set", "state_change"):
                    continue
                context_lines.append(f"- {entry.get('label', '')}：{entry.get('detail', '')}")
            if rt["say"]:
                context_lines.append("角色想在回复中表达：" + " / ".join(rt["say"]))
            context_lines.append("请把这些真实结果自然融入角色回复；不要编造未获取到的地点、天气、屏幕内容或网页内容；不要逐条播报系统日志。")
        self._publish(
            "advanced.executed",
            event_name=event, triggered=triggered,
            steps=rt["steps"], state_changed=changed,
        )
        return {
            "event": event, "event_label": label, "triggered": triggered,
            "logs": rt["logs"], "results": rt["results"], "ui_actions": rt["ui_actions"],
            "say": rt["say"], "variables": rt["variables"], "state_changed": changed,
            "context": "\n".join(context_lines),
            "steps": rt["steps"],
        }


__all__ = [
    "ADVANCED_BLOCK_TYPES", "ADVANCED_EVENTS", "ADVANCED_CONDITION_TYPES",
    "ADVANCED_MAX_STEPS", "ADVANCED_EVENT_LABELS", "ADVANCED_NEARBY_CATEGORIES",
    "AdvancedStop", "AdvancedEngine",
    "normalize_advanced_condition", "normalize_advanced_blocks", "normalize_advanced",
    "advanced_interpolate", "advanced_number", "advanced_compare",
    "advanced_eval_clause", "advanced_eval_condition",
]
