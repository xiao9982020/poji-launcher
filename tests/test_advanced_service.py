"""Stdlib-only tests for ``poji.services.advanced`` (advanced block engine).

Run from repository root:
    python -m unittest tests.test_advanced_service -v

No network, no real filesystem and no ``app`` import: every side effect of
``AdvancedEngine`` is a recording fake. The optional audit events use the
in-memory ``EventBus``; the ``AuditLog`` subscriber test captures writes in
memory through the real subscriber and sanitizer.
"""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from poji.core.audit import AuditLog  # noqa: E402
from poji.core.events import EventBus  # noqa: E402
from poji.core.permissions import PermissionManager  # noqa: E402
from poji.services import advanced as adv  # noqa: E402


# --- shared fixtures ---------------------------------------------------------

_DEFAULT_SETTINGS = {
    "behavior": {"system_control_enabled": True},
    "local_tools": {"enabled": True},
    "map": {"default_lat": 30.5833, "default_lon": 114.2667, "default_city": "武汉"},
}

_DEFAULT_PLACES = [
    {"name": "黄鹤楼", "group_label": "地标/景点", "open_status": "开放中", "distance_text": "1.2 公里"},
    {"name": "热干面馆", "category_label": "餐饮", "open_status": "", "distance_text": ""},
]

_DEFAULT_WEATHER = {"temp": "18", "text": "晴", "humidity": "40", "wind": "东风"}

_DEFAULT_SHOT = {
    "path": "/assets/screenshots/advanced-1.png",
    "ocr": "屏幕上的文字",
    "vision": "看到窗口",
    "summary": "窗口摘要",
    "count": 2,
    "foreground": "app",
    "windows": [{"title": "窗口"}],
}

_RESPONSE_KEYS = {
    "event", "event_label", "triggered", "logs", "results", "ui_actions",
    "say", "variables", "state_changed", "context", "steps",
}

_USE_CALLBACK_SETTINGS = object()


def _condition(**overrides):
    base = {
        "type": "always", "value": "", "name": "", "op": ">=", "compare": "1",
        "not": False, "logic": "", "second": None,
    }
    base.update(overrides)
    return base


def _probe_character(blocks, *, variables=None, state=None):
    return {
        "id": "probe", "name": "探针", "subtitle": "test",
        "advanced": {
            "enabled": True, "edit_mode": True,
            "variables": copy.deepcopy({"score": 0, "flag": "ok"}) if variables is None else copy.deepcopy(variables),
            "state": copy.deepcopy(state) if state is not None else {},
            "blocks": blocks,
        },
        "backgrounds": [{"id": "bg", "name": "bg"}],
    }


def _context(event="manual", **overrides):
    base = {
        "message": "今天天气怎么样", "target_name": "探针", "target_id": "probe",
        "location_label": "测试地点", "weather": {"temp": "10", "text": "多云"},
        "event": event,
    }
    base.update(overrides)
    return base


def _event_manual(children):
    return [{"id": "e", "type": "event_manual", "children": children}]


def _open_web_blocks(*, target="https://example.com", mode="local"):
    return _event_manual([{"id": "web", "type": "action_open_web", "target": target, "mode": mode}])


def _screenshot_blocks(*, prompt="看看屏幕", use_vision=None):
    block = {"id": "shot", "type": "action_screenshot", "prompt": prompt}
    if use_vision is not None:
        block["use_vision"] = use_vision
    return _event_manual([block])


def _nearby_blocks(*, category="food", limit=2):
    return _event_manual([{"id": "near", "type": "action_nearby", "category": category, "limit": limit}])


def _weather_blocks(*, extra=None):
    children = [{"id": "weather", "type": "action_weather"}]
    if extra:
        children.extend(extra)
    return _event_manual(children)


class _Callbacks:
    """Recording fakes for every AdvancedEngine collaborator."""

    def __init__(
        self,
        *,
        settings=None,
        local_ok=True,
        local_result=None,
        places=None,
        weather=_DEFAULT_WEATHER,
        shot=None,
    ):
        self.settings = copy.deepcopy(settings) if settings is not None else copy.deepcopy(_DEFAULT_SETTINGS)
        self.local_ok = local_ok
        self.local_result = local_result
        self.places = copy.deepcopy(places) if places is not None else copy.deepcopy(_DEFAULT_PLACES)
        self.weather = copy.deepcopy(weather) if weather is not None else None
        self.shot = copy.deepcopy(shot) if shot is not None else copy.deepcopy(_DEFAULT_SHOT)
        self.calls = []
        self.load_settings_calls = 0
        self.local_error = None
        self.nearby_error = None
        self.weather_error = None
        self.capture_error = None

    def load_settings(self):
        self.load_settings_calls += 1
        return self.settings

    def execute_local_actions(self, actions, settings, context):
        self.calls.append(("execute_local_actions", actions, settings, context))
        if self.local_error is not None:
            raise self.local_error
        if self.local_result is not None:
            return copy.deepcopy(self.local_result)
        return [{"ok": self.local_ok, "tool": "desktop", "action": "open"}]

    def nearby_landmarks(self, lat, lon, category, limit, radius_m, location_label=""):
        self.calls.append(("nearby_landmarks", lat, lon, category, limit, radius_m, location_label))
        if self.nearby_error is not None:
            raise self.nearby_error
        return copy.deepcopy(self.places)[:limit]

    def weather_cached(self, lat, lon, settings):
        self.calls.append(("weather_cached", lat, lon, settings))
        if self.weather_error is not None:
            raise self.weather_error
        return copy.deepcopy(self.weather)

    def capture_understanding(self, settings, prompt, use_vision):
        self.calls.append(("capture_understanding", settings, prompt, use_vision))
        if self.capture_error is not None:
            raise self.capture_error
        return copy.deepcopy(self.shot)


class _RecordingPermissions:
    """Duck-typed PermissionManager that records which methods the engine calls."""

    def __init__(self, *, local=True, system=True):
        self.local = local
        self.system = system
        self.calls = []

    def local_tools_enabled(self, settings):
        self.calls.append(("local_tools_enabled", settings))
        return self.local

    def system_control_enabled(self, settings):
        self.calls.append(("system_control_enabled", settings))
        return self.system


def _make_engine(callbacks, *, permissions=None, event_bus=None):
    return adv.AdvancedEngine(
        load_settings=callbacks.load_settings,
        execute_local_actions=callbacks.execute_local_actions,
        nearby_landmarks=callbacks.nearby_landmarks,
        weather_cached=callbacks.weather_cached,
        capture_understanding=callbacks.capture_understanding,
        permissions=permissions,
        event_bus=event_bus,
    )


def _run(
    blocks=None,
    event="manual",
    *,
    char=None,
    ctx=None,
    callbacks=None,
    permissions=None,
    event_bus=None,
    settings=_USE_CALLBACK_SETTINGS,
):
    cb = callbacks if callbacks is not None else _Callbacks()
    engine = _make_engine(cb, permissions=permissions, event_bus=event_bus)
    if char is None:
        char = _probe_character(blocks if blocks is not None else [])
    if ctx is None:
        ctx = _context(event)
    if settings is _USE_CALLBACK_SETTINGS:
        settings = cb.settings
    result = engine.run(char, event, ctx, settings)
    return result, char, cb


def _collect_events(bus):
    events = []

    def handler(name, **payload):
        events.append((name, payload))

    bus.subscribe("*", handler)
    return events


class _BrokenBus:
    def __init__(self):
        self.publish_calls = 0

    def publish(self, event, **payload):
        self.publish_calls += 1
        raise RuntimeError("bus down")


# --- normalisation -----------------------------------------------------------

class NormalizeConditionTests(unittest.TestCase):
    def test_defaults_for_non_dict_and_empty_input(self):
        expected = {
            "type": "always", "value": "", "name": "", "op": ">=", "compare": "",
            "not": False, "logic": "", "second": None,
        }
        self.assertEqual(adv.normalize_advanced_condition(None), expected)
        self.assertEqual(adv.normalize_advanced_condition("bogus"), expected)
        self.assertEqual(adv.normalize_advanced_condition([]), expected)

    def test_bogus_type_and_logic_are_cleaned(self):
        cond = adv.normalize_advanced_condition({"type": "bogus", "logic": "xor"})
        self.assertEqual(cond["type"], "always")
        self.assertEqual(cond["logic"], "")
        self.assertIsNone(cond["second"])

    def test_default_type_used_for_missing_or_bogus_type(self):
        self.assertEqual(
            adv.normalize_advanced_condition({}, "message_contains")["type"],
            "message_contains",
        )
        self.assertEqual(
            adv.normalize_advanced_condition({"type": "bogus"}, "message_contains")["type"],
            "message_contains",
        )
        # An invalid default falls back to "always".
        self.assertEqual(adv.normalize_advanced_condition({"type": "bogus"}, "nope")["type"], "always")
        self.assertEqual(adv.normalize_advanced_condition({}, "nope")["type"], "always")

    def test_field_truncation(self):
        cond = adv.normalize_advanced_condition({
            "type": "message_contains",
            "value": "v" * 600,
            "name": "n" * 100,
            "op": "123456789",
            "compare": "c" * 200,
        })
        self.assertEqual(len(cond["value"]), 500)
        self.assertEqual(len(cond["name"]), 80)
        self.assertEqual(cond["op"], "123456")
        self.assertEqual(len(cond["compare"]), 120)
        self.assertEqual(cond["value"], "v" * 500)

    def test_not_is_coerced_to_bool(self):
        self.assertIs(adv.normalize_advanced_condition({"not": 1})["not"], True)
        self.assertIs(adv.normalize_advanced_condition({"not": 0})["not"], False)
        self.assertIs(adv.normalize_advanced_condition({"not": "yes"})["not"], True)
        self.assertIs(adv.normalize_advanced_condition({})["not"], False)

    def test_second_clause_only_kept_with_valid_logic_and_type(self):
        raw = {
            "type": "message_contains", "value": "天气", "logic": "and",
            "second": {
                "type": "variable_compare", "value": "x", "name": "score",
                "op": ">=", "compare": "3", "not": True, "logic": "or",
            },
        }
        cond = adv.normalize_advanced_condition(raw)
        self.assertEqual(cond["logic"], "and")
        self.assertEqual(cond["second"], {
            "type": "variable_compare", "value": "x", "name": "score",
            "op": ">=", "compare": "3", "not": True,
        })

        # No/invalid logic drops the second clause entirely.
        for logic in ("", "xor", None):
            second = {"type": "always"} if logic is None else {"type": "variable_compare", "name": "score"}
            cleaned = adv.normalize_advanced_condition({"logic": logic, "second": second})
            self.assertEqual(cleaned["logic"], "")
            self.assertIsNone(cleaned["second"])

    def test_invalid_second_type_or_missing_type_is_dropped(self):
        self.assertIsNone(adv.normalize_advanced_condition({
            "logic": "or", "second": {"type": "bogus"},
        })["second"])
        self.assertIsNone(adv.normalize_advanced_condition({
            "logic": "or", "second": {"name": "score"},
        })["second"])
        self.assertIsNone(adv.normalize_advanced_condition({"logic": "or", "second": "nope"})["second"])

    def test_second_field_truncation(self):
        cond = adv.normalize_advanced_condition({
            "logic": "or",
            "second": {
                "type": "message_contains", "value": "v" * 600, "name": "n" * 100,
                "op": "123456789", "compare": "c" * 200,
            },
        })
        second = cond["second"]
        self.assertEqual(len(second["value"]), 500)
        self.assertEqual(len(second["name"]), 80)
        self.assertEqual(second["op"], "123456")
        self.assertEqual(len(second["compare"]), 120)


class NormalizeBlocksTests(unittest.TestCase):
    def test_unknown_types_and_non_dicts_are_removed(self):
        raw = [
            None, "x", 3, {"type": "bogus"}, {"type": ""},
            {"id": "ok", "type": "action_say", "text": "hi"},
        ]
        blocks = adv.normalize_advanced_blocks(raw)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["id"], "ok")
        self.assertEqual(blocks[0]["text"], "hi")

    def test_non_list_input_returns_empty_list(self):
        for raw in (None, {}, "x", 3):
            self.assertEqual(adv.normalize_advanced_blocks(raw), [])

    def test_block_count_capped_at_200(self):
        raw = [{"id": f"b{i}", "type": "action_say", "text": "x"} for i in range(250)]
        blocks = adv.normalize_advanced_blocks(raw)
        self.assertEqual(len(blocks), 200)
        self.assertEqual(blocks[-1]["id"], "b199")

    def test_depth_limit(self):
        self.assertEqual(adv.normalize_advanced_blocks([{"type": "action_say"}], depth=9), [])
        # A chain deeper than 8 is truncated instead of recursing without bound.
        node = {"id": "leaf", "type": "action_say", "text": "deep"}
        for i in range(12):
            node = {"id": f"n{i}", "type": "control_if", "condition": {"type": "always"}, "children": [node]}
        blocks = adv.normalize_advanced_blocks([node])
        max_depth = 0

        def walk(items, depth):
            nonlocal max_depth
            max_depth = max(max_depth, depth)
            for item in items:
                walk(item.get("children") or [], depth + 1)

        walk(blocks, 0)
        self.assertLessEqual(max_depth, 9)
        self.assertEqual(adv.normalize_advanced_blocks([node], depth=9), [])

    def test_ids_are_sanitised_or_generated(self):
        blocks = adv.normalize_advanced_blocks([
            {"id": "a b!c#d", "type": "action_say", "text": "x"},
            {"id": "", "type": "action_say", "text": "y"},
            {"type": "action_say", "text": "z"},
        ])
        self.assertEqual(blocks[0]["id"], "abcd")
        self.assertRegex(blocks[1]["id"], r"^blk_[0-9a-f]{8}$")
        self.assertRegex(blocks[2]["id"], r"^blk_[0-9a-f]{8}$")

    def test_event_hats_and_control_blocks_always_get_children(self):
        blocks = adv.normalize_advanced_blocks([
            {"id": "ev", "type": "event_manual"},
            {"id": "if", "type": "control_if", "children": None},
            {"id": "ifel", "type": "control_if_else", "else_children": [{"type": "bogus"}]},
            {"id": "rep", "type": "control_repeat"},
        ])
        self.assertEqual(blocks[0]["children"], [])
        self.assertEqual(blocks[1]["children"], [])
        self.assertEqual(blocks[2]["children"], [])
        self.assertEqual(blocks[2]["else_children"], [])
        self.assertEqual(blocks[3]["children"], [])

    def test_condition_is_cleaned_and_else_children_filtered(self):
        blocks = adv.normalize_advanced_blocks([{
            "id": "if", "type": "control_if_else",
            "condition": {"type": "bogus", "logic": "xor", "second": {"type": "always"}},
            "children": [{"id": "a", "type": "action_say", "text": "then"}, {"type": "nope"}],
            "else_children": [{"id": "b", "type": "action_say", "text": "else"}, {"type": "nope"}],
        }])
        block = blocks[0]
        self.assertEqual(block["condition"]["type"], "always")
        self.assertEqual(block["condition"]["logic"], "")
        self.assertIsNone(block["condition"]["second"])
        self.assertEqual([b["id"] for b in block["children"]], ["a"])
        self.assertEqual([b["id"] for b in block["else_children"]], ["b"])

    def test_clamps_and_limits(self):
        blocks = adv.normalize_advanced_blocks([
            {"id": "r1", "type": "control_repeat", "times": 0},
            {"id": "r2", "type": "control_repeat", "times": 99},
            {"id": "r3", "type": "control_repeat", "times": "abc"},
            {"id": "r4", "type": "control_repeat", "times": "7"},
            {"id": "w1", "type": "action_wait", "seconds": 99},
            {"id": "w2", "type": "action_wait", "seconds": -2},
            {"id": "w3", "type": "action_wait", "seconds": "abc"},
            {"id": "w4", "type": "action_wait", "seconds": 2.5},
            {"id": "w5", "type": "action_wait"},
            {"id": "n1", "type": "action_nearby", "limit": 0},
            {"id": "n2", "type": "action_nearby", "limit": 99},
            {"id": "n3", "type": "action_nearby", "limit": -3},
            {"id": "n4", "type": "action_nearby", "limit": "abc"},
            {"id": "n5", "type": "action_nearby"},
            {"id": "n6", "type": "action_nearby", "category": "c" * 30},
            {"id": "o1", "type": "action_open_web", "target": "t" * 900},
            {"id": "o2", "type": "action_open_web", "mode": "LOCAL"},
            {"id": "o3", "type": "action_open_web", "mode": "local"},
            {"id": "s1", "type": "action_screenshot", "prompt": "p" * 500},
            {"id": "s2", "type": "action_screenshot", "use_vision": 0},
            {"id": "s3", "type": "action_screenshot"},
            {"id": "say", "type": "action_say", "text": "s" * 1300},
            {"id": "v1", "type": "state_set", "name": "n" * 80, "value": 7},
            {"id": "v2", "type": "state_change"},
            {"id": "ex", "type": "state_expression", "expression": "e" * 100, "emotion": "m" * 60},
            {"id": "sc", "type": "state_scene", "scene": "s" * 150},
            {"id": "em", "type": "state_emotion", "emotion": "m" * 60},
        ])
        by_id = {b["id"]: b for b in blocks}
        self.assertEqual([by_id[k]["times"] for k in ("r1", "r2", "r3", "r4")], [1, 20, 1, 7])
        self.assertEqual([by_id[k]["seconds"] for k in ("w1", "w2", "w3", "w4", "w5")], [5, 0, 1, 2.5, 1])
        self.assertEqual([by_id[k]["limit"] for k in ("n1", "n2", "n3", "n4", "n5")], [6, 12, 1, 6, 6])
        self.assertEqual(by_id["n1"]["category"], "all")
        self.assertEqual(by_id["n6"]["category"], "c" * 20)
        self.assertEqual(len(by_id["o1"]["target"]), 800)
        self.assertEqual(by_id["o2"]["mode"], "widget")
        self.assertEqual(by_id["o3"]["mode"], "local")
        self.assertEqual(len(by_id["s1"]["prompt"]), 400)
        self.assertIs(by_id["s2"]["use_vision"], False)
        self.assertIs(by_id["s3"]["use_vision"], True)
        self.assertEqual(len(by_id["say"]["text"]), 1200)
        self.assertEqual(by_id["v1"]["name"], "n" * 60)
        self.assertEqual(by_id["v1"]["value"], "7")
        self.assertEqual(by_id["v2"]["name"], "变量")
        self.assertEqual(by_id["v2"]["value"], "")
        self.assertEqual(by_id["ex"]["expression"], "e" * 80)
        self.assertEqual(by_id["ex"]["emotion"], "m" * 40)
        self.assertEqual(by_id["sc"]["scene"], "s" * 120)
        self.assertEqual(by_id["em"]["emotion"], "m" * 40)

    def test_unknown_fields_are_preserved_and_input_is_not_mutated(self):
        source = {
            "id": "if", "type": "control_if", "uiCat": "logic", "custom": {"keep": 1},
            "condition": {"type": "always"},
            "children": [{"id": "a", "type": "action_say", "text": "x"}],
        }
        snapshot = copy.deepcopy(source)
        blocks = adv.normalize_advanced_blocks([source])
        self.assertEqual(source, snapshot)
        self.assertEqual(blocks[0]["uiCat"], "logic")
        self.assertEqual(blocks[0]["custom"], {"keep": 1})
        self.assertIsNot(blocks[0]["condition"], source["condition"])


class NormalizeAdvancedTests(unittest.TestCase):
    def test_defaults_for_new_character(self):
        char = {}
        returned = adv.normalize_advanced(char)
        self.assertIs(returned, char)
        self.assertEqual(char["advanced"], {
            "enabled": False, "edit_mode": True, "variables": {}, "state": {}, "blocks": [],
        })

    def test_existing_values_and_unknown_keys_are_preserved(self):
        char = {"advanced": {
            "enabled": 1, "edit_mode": 0, "variables": {"score": 3},
            "state": {"last": "x"}, "blocks": [{"id": "e", "type": "event_chat"}],
            "custom": "keep",
        }}
        adv.normalize_advanced(char)
        section = char["advanced"]
        self.assertIs(section["enabled"], True)
        self.assertIs(section["edit_mode"], False)
        self.assertEqual(section["variables"], {"score": 3})
        self.assertEqual(section["state"], {"last": "x"})
        self.assertEqual(section["custom"], "keep")
        self.assertEqual(section["blocks"][0]["type"], "event_chat")
        self.assertEqual(section["blocks"][0]["children"], [])

    def test_non_dict_sections_are_replaced(self):
        char = {"advanced": "legacy"}
        adv.normalize_advanced(char)
        self.assertEqual(char["advanced"]["blocks"], [])
        self.assertEqual(char["advanced"]["variables"], {})

        char = {"advanced": {"variables": ["a"], "state": "x", "blocks": {"bad": 1}}}
        adv.normalize_advanced(char)
        self.assertEqual(char["advanced"]["variables"], {})
        self.assertEqual(char["advanced"]["state"], {})
        self.assertEqual(char["advanced"]["blocks"], [])

    def test_variables_and_state_are_bounded(self):
        variables = {f"k{i:03d}": i for i in range(100)}
        variables["x" * 100] = "long-key"
        state = {f"s{i:03d}": i for i in range(100)}
        char = {"advanced": {"variables": variables, "state": state}}
        adv.normalize_advanced(char)
        adv_vars = char["advanced"]["variables"]
        adv_state = char["advanced"]["state"]
        self.assertEqual(len(adv_vars), 80)
        self.assertEqual(len(adv_state), 80)
        # Existing keys beyond 80 entries are dropped; the long key's slice of the
        # dict is determined by insertion order.
        for key in adv_vars:
            self.assertLessEqual(len(key), 60)
        for key in adv_state:
            self.assertLessEqual(len(key), 60)

        char = {"advanced": {"variables": {"x" * 100: "v"}}}
        adv.normalize_advanced(char)
        self.assertEqual(char["advanced"]["variables"], {"x" * 60: "v"})

    def test_blocks_are_normalised_in_place(self):
        char = {"advanced": {"blocks": [{"id": "e", "type": "event_manual", "children": [
            {"id": "i", "type": "control_if", "condition": {"type": "bogus", "logic": "xor"}, "children": []},
            {"type": "bogus"},
        ]}]}}
        adv.normalize_advanced(char)
        blocks = char["advanced"]["blocks"]
        self.assertEqual(len(blocks), 1)
        children = blocks[0]["children"]
        self.assertEqual(len(children), 1)
        cond = children[0]["condition"]
        self.assertIn(cond["type"], adv.ADVANCED_CONDITION_TYPES)
        self.assertEqual(cond["logic"], "")


# --- pure runtime helpers ----------------------------------------------------

class InterpolateTests(unittest.TestCase):
    def test_all_placeholders(self):
        rt = {
            "variables": {"score": 6},
            "weather_text": "10°C，多云",
            "nearby_count": 3,
            "last_result": "最近结果",
        }
        ctx = {
            "message": "你好", "target_name": "探针", "target_id": "probe",
            "other_name": "小翼", "location_label": "测试地点", "temp": "10",
            "event": "chat_message",
        }
        text = (
            "{{var:score}}|{{message}}|{{target}}|{{target_id}}|{{other}}|"
            "{{location}}|{{weather}}|{{temp}}|{{nearby_count}}|{{result}}|{{event}}"
        )
        self.assertEqual(
            adv.advanced_interpolate(text, rt, ctx),
            "6|你好|探针|probe|小翼|测试地点|10°C，多云|10|3|最近结果|chat_message",
        )

    def test_whitespace_inside_braces_is_tolerated(self):
        rt = {"variables": {"score": 6}}
        ctx = {"message": "你好"}
        self.assertEqual(
            adv.advanced_interpolate("{{ var:score }}|{{  message  }}", rt, ctx),
            "6|你好",
        )

    def test_unknown_and_missing_values(self):
        self.assertEqual(adv.advanced_interpolate("{{unknown}}", {}, {}), "{{unknown}}")
        self.assertEqual(adv.advanced_interpolate("{{var:missing}}", {"variables": {}}, {}), "")
        self.assertEqual(adv.advanced_interpolate("{{var:x}}", {}, {}), "")

    def test_weather_falls_back_to_context(self):
        self.assertEqual(
            adv.advanced_interpolate("{{weather}}", {"weather_text": ""}, {"weather_text": "雷阵雨"}),
            "雷阵雨",
        )
        self.assertEqual(
            adv.advanced_interpolate("{{weather}}", {"weather_text": "晴"}, {"weather_text": "雨"}),
            "晴",
        )
        self.assertEqual(adv.advanced_interpolate("{{weather}}", {}, {}), "")

    def test_time_placeholder_format(self):
        value = adv.advanced_interpolate("{{time}}", {}, {})
        self.assertRegex(value, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")

    def test_empty_and_non_string_input(self):
        self.assertEqual(adv.advanced_interpolate("", {}, {}), "")
        self.assertEqual(adv.advanced_interpolate(None, {}, {}), "")
        self.assertEqual(adv.advanced_interpolate(123, {}, {}), "123")

    def test_variable_value_is_stringified(self):
        self.assertEqual(
            adv.advanced_interpolate("{{var:x}}", {"variables": {"x": [1, 2]}}, {}),
            "[1, 2]",
        )


class NumberAndCompareTests(unittest.TestCase):
    def test_advanced_number(self):
        self.assertEqual(adv.advanced_number("3.5"), 3.5)
        self.assertEqual(adv.advanced_number(" 4 "), 4.0)
        self.assertEqual(adv.advanced_number("1e3"), 1000.0)
        self.assertEqual(adv.advanced_number(True), 1.0)
        self.assertEqual(adv.advanced_number(False), 0.0)
        for bad in (None, "", "abc", [], {}):
            self.assertIsNone(adv.advanced_number(bad))

    def test_numeric_comparisons(self):
        self.assertTrue(adv.advanced_compare(5, ">", 3))
        self.assertTrue(adv.advanced_compare(5, ">=", 5))
        self.assertTrue(adv.advanced_compare(3, "<", 5))
        self.assertTrue(adv.advanced_compare(3, "<=", 3))
        self.assertTrue(adv.advanced_compare(" 5 ", ">=", "5"))
        self.assertFalse(adv.advanced_compare("5", ">", "10"))  # numeric, not lexical
        self.assertFalse(adv.advanced_compare("abc", ">", 1))
        self.assertFalse(adv.advanced_compare(None, ">=", 0))
        self.assertTrue(adv.advanced_compare(True, ">=", 1))
        # Default/invalid operator for ordering is ">="; unknown operator is false.
        self.assertTrue(adv.advanced_compare(5, "", 5))
        self.assertTrue(adv.advanced_compare(5, None, 5))
        self.assertFalse(adv.advanced_compare(5, "~", 5))

    def test_string_comparisons(self):
        self.assertTrue(adv.advanced_compare("abc", "==", "abc"))
        self.assertFalse(adv.advanced_compare("abc", "==", "ABC"))
        self.assertTrue(adv.advanced_compare("abc", "!=", "ABC"))
        self.assertTrue(adv.advanced_compare("5", "==", 5))
        self.assertFalse(adv.advanced_compare("5.0", "==", "5"))  # equality is textual, not numeric
        self.assertTrue(adv.advanced_compare("Hello World", "contains", "WORLD"))
        self.assertFalse(adv.advanced_compare("Hello", "contains", "xyz"))
        self.assertTrue(adv.advanced_compare(None, "==", ""))
        self.assertTrue(adv.advanced_compare(None, "contains", ""))


class EvalClauseTests(unittest.TestCase):
    def setUp(self):
        self.rt = {
            "variables": {"score": 6, "flag": "ok"},
            "nearby_count": 3,
            "weather_text": "10°C，多云",
            "last_result": "附近有黄鹤楼",
        }
        self.ctx = {
            "message": "今天天气怎么样", "weather_text": "",
            "location_label": "测试地点", "location_detail": "A座",
            "target_name": "探针", "target_id": "probe",
        }

    def test_message_contains(self):
        self.assertTrue(adv.advanced_eval_clause({"type": "message_contains", "value": "天气"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "message_contains", "value": "暴雨"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "message_contains", "value": ""}, self.rt, self.ctx))
        ctx = {"message": "Hello WORLD"}
        self.assertTrue(adv.advanced_eval_clause({"type": "message_contains", "value": "world"}, self.rt, ctx))

    def test_variable_compare(self):
        self.assertTrue(adv.advanced_eval_clause(
            {"type": "variable_compare", "name": " score ", "op": ">=", "compare": "3"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause(
            {"type": "variable_compare", "name": "score", "op": ">=", "compare": "7"}, self.rt, self.ctx))
        # Missing compare falls back to value; missing op defaults to "==".
        self.assertTrue(adv.advanced_eval_clause(
            {"type": "variable_compare", "name": "score", "op": ">=", "value": "6"}, self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_clause(
            {"type": "variable_compare", "name": "score", "compare": "6"}, self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_clause(
            {"type": "variable_compare", "name": "flag", "value": "ok"}, self.rt, self.ctx))

    def test_nearby_count(self):
        self.assertTrue(adv.advanced_eval_clause(
            {"type": "nearby_count", "op": ">=", "compare": "3"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause(
            {"type": "nearby_count", "op": "<", "compare": "3"}, self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_clause(
            {"type": "nearby_count", "op": ">=", "value": "2"}, self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_clause({"type": "nearby_count"}, self.rt, self.ctx))

    def test_weather_contains_prefers_runtime_then_context(self):
        self.assertTrue(adv.advanced_eval_clause({"type": "weather_contains", "value": "多云"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "weather_contains", "value": "暴雨"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "weather_contains", "value": ""}, self.rt, self.ctx))
        rt = {"weather_text": ""}
        self.assertTrue(adv.advanced_eval_clause(
            {"type": "weather_contains", "value": "雷"}, rt, {"weather_text": "雷阵雨"}))
        self.assertFalse(adv.advanced_eval_clause(
            {"type": "weather_contains", "value": "雨"}, {"weather_text": "晴"}, {"weather_text": "雨"}))

    def test_location_contains_joins_label_and_detail(self):
        self.assertTrue(adv.advanced_eval_clause({"type": "location_contains", "value": "测试"}, self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_clause({"type": "location_contains", "value": "a座"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "location_contains", "value": "B座"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "location_contains", "value": ""}, self.rt, self.ctx))

    def test_target_is_matches_name_or_id(self):
        self.assertTrue(adv.advanced_eval_clause({"type": "target_is", "value": "探针"}, self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_clause({"type": "target_is", "value": "probe"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "target_is", "value": "小翼"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "target_is", "value": ""}, self.rt, self.ctx))

    def test_result_contains(self):
        self.assertTrue(adv.advanced_eval_clause({"type": "result_contains", "value": "黄鹤楼"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "result_contains", "value": "公园"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "result_contains", "value": ""}, self.rt, self.ctx))

    def test_always_unknown_and_non_dict(self):
        self.assertTrue(adv.advanced_eval_clause({"type": "always"}, self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_clause({"type": "bogus"}, self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_clause(None, self.rt, self.ctx))


class EvalConditionTests(unittest.TestCase):
    def setUp(self):
        self.rt = {"variables": {"score": 6}, "nearby_count": 0, "weather_text": "多云", "last_result": ""}
        self.ctx = {"message": "今天天气怎么样", "target_name": "探针", "target_id": "probe"}

    def test_not_flips_the_first_clause(self):
        self.assertFalse(adv.advanced_eval_condition(_condition(type="always", **{"not": True}), self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_condition(_condition(type="always"), self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_condition(
            _condition(type="message_contains", value="天气", **{"not": True}), self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_condition(
            _condition(type="message_contains", value="天气"), self.rt, self.ctx))

    def test_and_requires_both_clauses(self):
        cond = _condition(
            type="message_contains", value="天气", logic="and",
            second={"type": "variable_compare", "name": "score", "op": ">=", "compare": "3", "not": False},
        )
        self.assertTrue(adv.advanced_eval_condition(cond, self.rt, self.ctx))
        cond["second"]["compare"] = "100"
        self.assertFalse(adv.advanced_eval_condition(cond, self.rt, self.ctx))
        cond["value"] = "不存在"
        self.assertFalse(adv.advanced_eval_condition(cond, self.rt, self.ctx))

    def test_or_accepts_either_clause(self):
        cond = _condition(
            type="message_contains", value="不存在", logic="or",
            second={"type": "variable_compare", "name": "score", "op": ">=", "compare": "3", "not": False},
        )
        self.assertTrue(adv.advanced_eval_condition(cond, self.rt, self.ctx))
        cond["second"]["compare"] = "100"
        self.assertFalse(adv.advanced_eval_condition(cond, self.rt, self.ctx))
        cond["value"] = "天气"
        self.assertTrue(adv.advanced_eval_condition(cond, self.rt, self.ctx))

    def test_second_clause_not_is_applied(self):
        cond = _condition(
            type="always", logic="and",
            second={"type": "variable_compare", "name": "score", "op": ">=", "compare": "100", "not": True},
        )
        self.assertTrue(adv.advanced_eval_condition(cond, self.rt, self.ctx))

    def test_invalid_or_absent_second_clause_is_ignored(self):
        self.assertTrue(adv.advanced_eval_condition(
            _condition(type="always", logic="and", second=None), self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_condition(
            _condition(type="always", logic="and", second={}), self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_condition(
            _condition(type="always", logic="xor", second={"type": "always"}), self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_condition(
            _condition(type="always", logic="or", second={"type": "bogus"}), self.rt, self.ctx))
        self.assertFalse(adv.advanced_eval_condition(
            _condition(type="message_contains", value="不存在", logic="and",
                       second={"type": "bogus"}), self.rt, self.ctx))

    def test_non_dict_condition_is_always(self):
        self.assertTrue(adv.advanced_eval_condition(None, self.rt, self.ctx))
        self.assertTrue(adv.advanced_eval_condition({}, self.rt, self.ctx))


# --- engine: control flow ----------------------------------------------------

class EngineControlFlowTests(unittest.TestCase):
    def _variables_logic_blocks(self):
        return [{
            "id": "e", "type": "event_manual", "children": [
                {"id": "s1", "type": "state_set", "name": "score", "value": "1"},
                {"id": "s2", "type": "state_change", "name": "score", "value": "2"},
                {"id": "r", "type": "control_repeat", "times": 3, "children": [
                    {"id": "s3", "type": "state_change", "name": "score", "value": "1"},
                ]},
                {"id": "if1", "type": "control_if",
                 "condition": _condition(type="variable_compare", name="score", op=">=", compare="3"),
                 "children": [{"id": "say1", "type": "action_say", "text": "score={{var:score}}"}]},
                {"id": "if2", "type": "control_if_else",
                 "condition": _condition(type="message_contains", value="天气"),
                 "children": [
                     {"id": "say2", "type": "action_say", "text": "matched"},
                     {"id": "stop", "type": "control_stop"},
                 ],
                 "else_children": [{"id": "say3", "type": "action_say", "text": "else"}]},
                {"id": "say4", "type": "action_say", "text": "after-stop"},
            ],
        }]

    def test_variables_logic_and_stop(self):
        result, char, cb = _run(self._variables_logic_blocks())
        self.assertEqual(cb.calls, [])
        self.assertEqual(set(result), _RESPONSE_KEYS)
        self.assertEqual(result["event"], "manual")
        self.assertEqual(result["event_label"], "手动运行")
        self.assertTrue(result["triggered"])
        self.assertTrue(result["state_changed"])
        self.assertEqual(result["variables"], {"score": 6, "flag": "ok"})
        self.assertEqual(char["advanced"]["state"], {"score": 6, "flag": "ok"})
        self.assertEqual(result["say"], ["score=6", "matched"])
        self.assertNotIn("after-stop", result["say"])
        self.assertEqual(result["results"], [])
        self.assertEqual(result["ui_actions"], [])
        self.assertEqual(result["steps"], 11)
        self.assertEqual(
            [entry["action"] for entry in result["logs"]],
            ["state_set", "state_change", "state_change", "state_change",
             "state_change", "say", "say", "stop"],
        )
        self.assertEqual(result["logs"][-1], {
            "tool": "advanced", "action": "stop", "ok": True,
            "label": "程序停止", "detail": "执行到“停止程序”",
        })
        self.assertEqual(result["context"], "\n".join([
            "【角色高级积木程序 · 执行结果】",
            "触发事件：手动运行",
            "- 程序停止：执行到“停止程序”",
            "角色想在回复中表达：score=6 / matched",
            "请把这些真实结果自然融入角色回复；不要编造未获取到的地点、天气、屏幕内容或网页内容；不要逐条播报系统日志。",
        ]))

    def test_sensing_and_result(self):
        blocks = [{
            "id": "e", "type": "event_manual", "children": [
                {"id": "i1", "type": "control_if",
                 "condition": _condition(type="message_contains", value="天气", logic="or",
                                         second={"type": "variable_compare", "name": "score", "op": ">=", "compare": "1", "not": False}),
                 "children": [{"id": "s1", "type": "action_say", "text": "or-ok"}]},
                {"id": "i2", "type": "control_if",
                 "condition": _condition(type="weather_contains", value="多云"),
                 "children": [{"id": "s2", "type": "action_say", "text": "weather-ok"}]},
                {"id": "i3", "type": "control_if",
                 "condition": _condition(type="location_contains", value="测试"),
                 "children": [{"id": "s3", "type": "action_say", "text": "loc-ok"}]},
                {"id": "i4", "type": "control_if",
                 "condition": _condition(type="target_is", value="探针"),
                 "children": [{"id": "s4", "type": "action_say", "text": "target-ok"}]},
                {"id": "i5", "type": "control_if",
                 "condition": _condition(**{"type": "message_contains", "value": "天气", "not": True}),
                 "children": [{"id": "s5", "type": "action_say", "text": "not-bad"}]},
            ],
        }]
        result, char, cb = _run(blocks)
        self.assertEqual(result["say"], ["or-ok", "weather-ok", "loc-ok", "target-ok"])
        self.assertTrue(result["triggered"])
        self.assertFalse(result["state_changed"])
        self.assertEqual(result["variables"], {"score": 0, "flag": "ok"})
        self.assertEqual(char["advanced"]["state"], {})
        self.assertEqual(result["steps"], 9)
        self.assertEqual([entry["action"] for entry in result["logs"]], ["say", "say", "say", "say"])
        self.assertEqual(result["context"], "\n".join([
            "【角色高级积木程序 · 执行结果】",
            "触发事件：手动运行",
            "角色想在回复中表达：or-ok / weather-ok / loc-ok / target-ok",
            "请把这些真实结果自然融入角色回复；不要编造未获取到的地点、天气、屏幕内容或网页内容；不要逐条播报系统日志。",
        ]))

    def test_role_loaded_event(self):
        blocks = [{"id": "e", "type": "event_load", "children": [
            {"id": "s", "type": "action_say", "text": "loaded"},
        ]}]
        result, char, _ = _run(blocks, "role_loaded")
        self.assertEqual(result["event"], "role_loaded")
        self.assertEqual(result["event_label"], "角色被加载")
        self.assertTrue(result["triggered"])
        self.assertEqual(result["say"], ["loaded"])
        self.assertEqual(result["steps"], 1)
        self.assertFalse(result["state_changed"])
        self.assertEqual(result["context"], "\n".join([
            "【角色高级积木程序 · 执行结果】",
            "触发事件：角色被加载",
            "角色想在回复中表达：loaded",
            "请把这些真实结果自然融入角色回复；不要编造未获取到的地点、天气、屏幕内容或网页内容；不要逐条播报系统日志。",
        ]))

    def test_chat_message_event_and_interpolation(self):
        blocks = [{"id": "e", "type": "event_chat", "children": [
            {"id": "s", "type": "action_say", "text": "msg={{message}}"},
        ]}]
        result, _, _ = _run(blocks, "chat_message", ctx=_context("chat_message", message="你好"))
        self.assertTrue(result["triggered"])
        self.assertEqual(result["event_label"], "收到对话")
        self.assertEqual(result["say"], ["msg=你好"])
        self.assertEqual(result["steps"], 1)

    def test_manual_fallback_runs_bare_blocks(self):
        blocks = [{"id": "s", "type": "action_say", "text": "bare"}]
        result, _, _ = _run(blocks, "manual")
        self.assertTrue(result["triggered"])
        self.assertEqual(result["say"], ["bare"])
        self.assertEqual(result["steps"], 1)

        # The manual fallback always yields a root, even when there is nothing to run.
        empty_result, _, _ = _run([], "manual")
        self.assertTrue(empty_result["triggered"])
        self.assertEqual(empty_result["steps"], 0)
        self.assertEqual(empty_result["logs"], [])
        self.assertEqual(empty_result["context"], "\n".join([
            "【角色高级积木程序 · 执行结果】",
            "触发事件：手动运行",
            "请把这些真实结果自然融入角色回复；不要编造未获取到的地点、天气、屏幕内容或网页内容；不要逐条播报系统日志。",
        ]))

        # A chat-only program does not run its bare blocks or its event hat on manual.
        chat_only = [{"id": "e", "type": "event_chat", "children": [
            {"id": "s", "type": "action_say", "text": "chat"},
        ]}]
        manual_result, _, _ = _run(chat_only, "manual")
        self.assertTrue(manual_result["triggered"])
        self.assertEqual(manual_result["steps"], 0)
        self.assertEqual(manual_result["say"], [])

    def test_untriggered_event_response_shape(self):
        blocks = [{"id": "e", "type": "event_manual", "children": [
            {"id": "s", "type": "action_say", "text": "manual-only"},
        ]}]
        result, char, _ = _run(blocks, "chat_message", ctx=_context("chat_message"))
        self.assertEqual(result, {
            "event": "chat_message", "event_label": "收到对话", "triggered": False,
            "logs": [], "results": [], "ui_actions": [], "say": [],
            "variables": {"score": 0, "flag": "ok"}, "state_changed": False,
            "context": "", "steps": 0,
        })
        self.assertEqual(char["advanced"]["state"], {})

    def test_custom_event_runs_manual_hat_and_keeps_label(self):
        blocks = [{"id": "e", "type": "event_manual", "children": [
            {"id": "s", "type": "action_say", "text": "custom"},
        ]}]
        result, _, _ = _run(blocks, "some_custom_event")
        self.assertTrue(result["triggered"])
        self.assertEqual(result["event"], "some_custom_event")
        self.assertEqual(result["event_label"], "some_custom_event")
        self.assertEqual(result["say"], ["custom"])
        self.assertEqual(result["steps"], 1)

    def test_nested_event_hats_are_ignored(self):
        blocks = [{"id": "e", "type": "event_manual", "children": [
            {"id": "nested", "type": "event_load", "children": [
                {"id": "nested-say", "type": "action_say", "text": "nested"},
            ]},
            {"id": "top-say", "type": "action_say", "text": "top"},
        ]}]
        result, _, _ = _run(blocks, "manual")
        self.assertEqual(result["say"], ["top"])
        self.assertEqual(result["steps"], 2)  # event_load hat + top-level say; nested say never runs

    def test_unknown_block_is_logged_and_skipped(self):
        blocks = [{"id": "e", "type": "event_manual", "children": [
            {"id": "mystery", "type": "mystery"},
            {"id": "s", "type": "action_say", "text": "ok"},
        ]}]
        result, _, _ = _run(blocks, "manual")
        self.assertEqual(result["say"], ["ok"])
        self.assertEqual(result["steps"], 2)
        self.assertEqual(result["logs"][0], {
            "tool": "advanced", "action": "unknown", "ok": False,
            "label": "未知积木", "detail": "mystery",
        })
        self.assertIn("- 未知积木：mystery", result["context"])

    def test_step_limit_160(self):
        blocks = _event_manual([
            {"id": f"s{i}", "type": "action_say", "text": str(i)} for i in range(161)
        ])
        result, _, _ = _run(blocks, "manual")
        self.assertEqual(result["steps"], 161)
        self.assertEqual(len(result["say"]), 160)
        self.assertEqual(result["say"][-1], "159")
        self.assertEqual(result["logs"][-1], {
            "tool": "advanced", "action": "stop", "ok": True,
            "label": "程序停止", "detail": "程序步数超过上限，已安全停止",
        })
        self.assertEqual(len(result["logs"]), 161)

    def test_nesting_limit(self):
        node = {"id": "leaf", "type": "action_say", "text": "deep"}
        for i in range(10):
            node = {
                "id": f"n{i}", "type": "control_if",
                "condition": _condition(type="always"), "children": [node],
            }
        blocks = _event_manual([node])
        result, _, _ = _run(blocks, "manual")
        self.assertEqual(result["say"], [])
        self.assertEqual(result["steps"], 9)
        self.assertEqual(result["logs"][-1], {
            "tool": "advanced", "action": "stop", "ok": True,
            "label": "程序停止", "detail": "积木嵌套过深，已安全停止",
        })

    def test_wait_sleeps_are_clamped_and_logged(self):
        blocks = _event_manual([
            {"id": "w1", "type": "action_wait", "seconds": 2},
            {"id": "w2", "type": "action_wait", "seconds": 9},
            {"id": "w3", "type": "action_wait", "seconds": 0},
            {"id": "w4", "type": "action_wait", "seconds": "abc"},
            {"id": "w5", "type": "action_wait"},
        ])
        with mock.patch("poji.services.advanced.time.sleep") as sleeper:
            result, _, _ = _run(blocks, "manual")
        self.assertEqual(sleeper.call_args_list, [mock.call(2.0), mock.call(5.0)])
        self.assertEqual(result["logs"], [
            {"tool": "advanced", "action": "wait", "ok": True, "label": "等待", "detail": "2 秒"},
            {"tool": "advanced", "action": "wait", "ok": True, "label": "等待", "detail": "5 秒"},
            {"tool": "advanced", "action": "wait", "ok": True, "label": "等待", "detail": "0 秒"},
            {"tool": "advanced", "action": "wait", "ok": True, "label": "等待", "detail": "0 秒"},
            {"tool": "advanced", "action": "wait", "ok": True, "label": "等待", "detail": "0 秒"},
        ])
        self.assertEqual(result["steps"], 5)
        self.assertFalse(result["state_changed"])


# --- engine: state, UI actions, response shape -------------------------------

class EngineStateAndUiTests(unittest.TestCase):
    def test_state_types_and_writeback(self):
        blocks = _event_manual([
            {"id": "b1", "type": "state_set", "name": "label", "value": "{{message}}"},
            {"id": "b2", "type": "state_set", "name": "n", "value": "3.0"},
            {"id": "b3", "type": "state_set", "name": "ratio", "value": "2.5"},
            {"id": "b4", "type": "state_set", "name": "empty", "value": ""},
            {"id": "b5", "type": "state_change", "name": "count", "value": "2"},
            {"id": "b6", "type": "state_change", "name": "flag", "value": "x"},
            {"id": "b7", "type": "state_set", "name": "flag", "value": "42"},
            {"id": "b8", "type": "state_change", "name": "score", "value": "1.5"},
        ])
        result, char, _ = _run(blocks, "manual", ctx=_context(message="hi"))
        expected = {
            "score": 1.5, "flag": 42, "label": "hi", "n": 3,
            "ratio": 2.5, "empty": "", "count": 2,
        }
        self.assertEqual(result["variables"], expected)
        self.assertEqual(char["advanced"]["state"], expected)
        self.assertTrue(result["state_changed"])
        self.assertIsInstance(result["variables"]["n"], int)
        self.assertIsInstance(result["variables"]["ratio"], float)
        self.assertIsInstance(result["variables"]["score"], float)
        self.assertIsInstance(result["variables"]["flag"], int)
        self.assertIsInstance(result["variables"]["count"], int)
        self.assertEqual([entry["detail"] for entry in result["logs"]],
                         ["hi", "3", "2.5", "", "2", "okx", "42", "1.5"])
        self.assertEqual(result["steps"], 8)
        self.assertEqual(result["context"], "\n".join([
            "【角色高级积木程序 · 执行结果】",
            "触发事件：手动运行",
            "请把这些真实结果自然融入角色回复；不要编造未获取到的地点、天气、屏幕内容或网页内容；不要逐条播报系统日志。",
        ]))

    def test_state_writeback_merges_initial_state(self):
        char = _probe_character(
            _event_manual([{"id": "s", "type": "state_set", "name": "score", "value": "6"}]),
            variables={"score": 0, "flag": "ok"},
            state={"score": 5, "extra": "kept"},
        )
        result, char, _ = _run(char=char, event="manual")
        expected = {"score": 6, "flag": "ok", "extra": "kept"}
        self.assertEqual(result["variables"], expected)
        self.assertTrue(result["state_changed"])
        self.assertEqual(char["advanced"]["state"], expected)
        self.assertEqual(result["steps"], 1)

    def test_no_writeback_when_unchanged(self):
        char = _probe_character(
            _event_manual([{"id": "s", "type": "action_say", "text": "hi"}]),
            variables={"score": 0, "flag": "ok"},
            state={"score": 5},
        )
        result, char, _ = _run(char=char, event="manual")
        self.assertEqual(result["variables"], {"score": 5, "flag": "ok"})
        self.assertFalse(result["state_changed"])
        # Only changed variables are written back; untouched "flag" is not persisted.
        self.assertEqual(char["advanced"]["state"], {"score": 5})

    def test_setting_the_same_value_is_not_a_change(self):
        char = _probe_character(
            _event_manual([{"id": "s", "type": "state_set", "name": "score", "value": "5"}]),
            variables={"score": 0, "flag": "ok"},
            state={"score": 5},
        )
        result, char, _ = _run(char=char, event="manual")
        self.assertFalse(result["state_changed"])
        self.assertEqual(result["variables"], {"score": 5, "flag": "ok"})
        self.assertEqual(char["advanced"]["state"], {"score": 5})

    def test_expression_scene_emotion_ui_actions(self):
        blocks = _event_manual([
            {"id": "e1", "type": "state_expression", "expression": "happy", "emotion": "开心"},
            {"id": "e2", "type": "state_expression", "expression": "", "emotion": ""},
            {"id": "sc", "type": "state_scene", "scene": "海边"},
            {"id": "sc-empty", "type": "state_scene", "scene": ""},
            {"id": "em", "type": "state_emotion", "emotion": "平静"},
            {"id": "em-empty", "type": "state_emotion", "emotion": ""},
        ])
        result, char, _ = _run(blocks, "manual")
        self.assertEqual(result["ui_actions"], [
            {"kind": "advanced", "action": "set_expression", "character_id": "probe", "expression": "happy", "emotion": "开心"},
            {"kind": "advanced", "action": "set_expression", "character_id": "probe", "expression": "", "emotion": ""},
            {"kind": "advanced", "action": "set_scene", "character_id": "probe", "scene": "海边"},
            {"kind": "advanced", "action": "set_emotion", "character_id": "probe", "emotion": "平静"},
        ])
        self.assertEqual([(entry["action"], entry["detail"]) for entry in result["logs"]], [
            ("set_expression", "happy / 开心"),
            ("set_expression", "默认"),
            ("set_scene", "海边"),
            ("set_emotion", "平静"),
        ])
        self.assertEqual(result["steps"], 6)
        self.assertFalse(result["state_changed"])
        self.assertEqual(char["advanced"]["state"], {})

    def test_advanced_section_is_not_created_when_unchanged(self):
        char = {"id": "probe", "name": "探针"}
        result, char, _ = _run(
            [{"id": "n", "type": "action_nearby", "category": "all", "limit": 1}],
            "chat_message",
            char=char,
            ctx=_context("chat_message"),
        )
        self.assertNotIn("advanced", char)
        self.assertFalse(result["triggered"])
        self.assertEqual(result["variables"], {})
        self.assertEqual(result["steps"], 0)


# --- engine: permissions and local actions -----------------------------------

class EnginePermissionTests(unittest.TestCase):
    _DENIED_DETAIL = "系统级调用或本地工具已关闭，无法打开本机浏览器"

    def _settings(self, *, local=True, system=True):
        return {
            "local_tools": {"enabled": local},
            "behavior": {"system_control_enabled": system},
            "map": copy.deepcopy(_DEFAULT_SETTINGS["map"]),
        }

    def test_local_open_web_denied_when_permissions_off(self):
        variants = [
            ("local_off", self._settings(local=False, system=True)),
            ("system_off", self._settings(local=True, system=False)),
            ("both_off", self._settings(local=False, system=False)),
        ]
        for label, settings in variants:
            with self.subTest(variant=label):
                bus = EventBus()
                events = _collect_events(bus)
                cb = _Callbacks(settings=settings)
                result, char, cb = _run(
                    _open_web_blocks(),
                    callbacks=cb,
                    permissions=PermissionManager(),
                    event_bus=bus,
                )
                self.assertEqual(cb.calls, [], "injected executor must not be called when denied")
                self.assertEqual(result["logs"], [{
                    "tool": "advanced", "action": "open_web", "ok": False,
                    "label": "打开网页", "detail": self._DENIED_DETAIL,
                }])
                self.assertEqual(result["results"], [])
                self.assertEqual(result["ui_actions"], [])
                self.assertEqual(result["say"], [])
                self.assertEqual(result["steps"], 1)
                self.assertFalse(result["state_changed"])
                self.assertEqual(events, [
                    ("advanced.action", {"action": "open_web", "ok": False, "target": "https://example.com"}),
                    ("advanced.executed", {"event_name": "manual", "triggered": True, "steps": 1, "state_changed": False}),
                ])

    def test_local_open_web_executed_with_permission_on(self):
        bus = EventBus()
        events = _collect_events(bus)
        cb = _Callbacks()
        result, char, cb = _run(
            _open_web_blocks(),
            callbacks=cb,
            permissions=PermissionManager(),
            event_bus=bus,
        )
        self.assertEqual(len(cb.calls), 1)
        kind, actions, settings, context = cb.calls[0]
        self.assertEqual(kind, "execute_local_actions")
        self.assertEqual(actions, [{"tool": "desktop", "action": "open", "target": "https://example.com"}])
        self.assertIs(settings, cb.settings)
        self.assertEqual(context, {"lat": 30.5833, "lon": 114.2667, "location_label": "测试地点"})
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "open_web", "ok": True,
            "label": "打开网页（本机浏览器）", "detail": "https://example.com",
        }])
        self.assertEqual(result["results"], [])
        self.assertEqual(result["ui_actions"], [])
        self.assertEqual(result["steps"], 1)
        self.assertFalse(result["state_changed"])
        self.assertEqual(events, [
            ("advanced.action", {"action": "open_web", "ok": True, "target": "https://example.com"}),
            ("advanced.executed", {"event_name": "manual", "triggered": True, "steps": 1, "state_changed": False}),
        ])

    def test_local_open_web_callback_failure_is_reported_not_swallowed(self):
        cb = _Callbacks(local_ok=False)
        result, _, cb = _run(_open_web_blocks(), callbacks=cb, permissions=PermissionManager())
        self.assertEqual(len(cb.calls), 1)
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "open_web", "ok": False,
            "label": "打开网页（本机浏览器）", "detail": "打开失败",
        }])
        self.assertEqual(result["steps"], 1)

    def test_local_open_web_callback_exception_is_logged(self):
        cb = _Callbacks()
        cb.local_error = RuntimeError("boom")
        result, _, cb = _run(_open_web_blocks(), callbacks=cb, permissions=PermissionManager())
        self.assertEqual(len(cb.calls), 1)
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "open_web", "ok": False,
            "label": "打开网页（本机浏览器）", "detail": "boom",
        }])
        self.assertIn("- 打开网页（本机浏览器）：boom", result["context"])

    def test_local_search_and_www_targets(self):
        blocks = _event_manual([
            {"id": "q", "type": "action_open_web", "target": "天气 武汉", "mode": "local"},
            {"id": "w", "type": "action_open_web", "target": "www.example.com", "mode": "local"},
        ])
        bus = EventBus()
        events = _collect_events(bus)
        cb = _Callbacks()
        result, _, cb = _run(blocks, callbacks=cb, permissions=PermissionManager(), event_bus=bus)
        targets = [call[1][0]["target"] for call in cb.calls]
        self.assertEqual(targets, [
            "https://www.bing.com/search?q=%E5%A4%A9%E6%B0%94+%E6%AD%A6%E6%B1%89",
            "https://www.example.com",
        ])
        self.assertEqual(result["steps"], 2)
        action_events = [payload for name, payload in events if name == "advanced.action"]
        self.assertEqual([event["target"] for event in action_events], targets)

    def test_widget_open_web_is_not_permission_gated(self):
        settings = self._settings(local=False, system=False)
        bus = EventBus()
        events = _collect_events(bus)
        cb = _Callbacks(settings=settings)
        blocks = _event_manual([
            {"id": "w", "type": "action_open_web", "target": "www.example.com", "mode": "widget"},
            {"id": "q", "type": "action_open_web", "target": "天气"},
        ])
        result, _, cb = _run(blocks, callbacks=cb, permissions=PermissionManager(), event_bus=bus)
        self.assertEqual(cb.calls, [])
        self.assertEqual(result["ui_actions"], [
            {"kind": "advanced", "action": "browser_open", "url": "https://www.example.com"},
            {"kind": "advanced", "action": "browser_search", "query": "天气"},
        ])
        self.assertEqual(result["logs"], [
            {"tool": "advanced", "action": "open_web", "ok": True,
             "label": "打开网页（内嵌浏览器）", "detail": "https://www.example.com"},
            {"tool": "advanced", "action": "open_web", "ok": True,
             "label": "搜索网页（内嵌浏览器）", "detail": "天气"},
        ])
        self.assertEqual(result["steps"], 2)
        # Only the end-of-run event: widget mode never emits advanced.action.
        self.assertEqual(events, [
            ("advanced.executed", {"event_name": "manual", "triggered": True, "steps": 2, "state_changed": False}),
        ])

    def test_injected_permissions_manager_is_authoritative(self):
        # Manager allows while settings would deny: the manager wins, and both
        # permission methods are consulted without short-circuiting.
        settings = self._settings(local=False, system=False)
        perms = _RecordingPermissions(local=True, system=True)
        cb = _Callbacks(settings=settings)
        result, _, cb = _run(_open_web_blocks(), callbacks=cb, permissions=perms)
        self.assertEqual(perms.calls, [
            ("local_tools_enabled", settings),
            ("system_control_enabled", settings),
        ])
        self.assertEqual(len(cb.calls), 1)
        self.assertEqual(result["logs"][0]["ok"], True)

        # Manager denies while settings would allow: denied, no executor call.
        for local, system in ((False, True), (True, False), (False, False)):
            with self.subTest(local=local, system=system):
                settings = self._settings(local=True, system=True)
                perms = _RecordingPermissions(local=local, system=system)
                cb = _Callbacks(settings=settings)
                result, _, cb = _run(_open_web_blocks(), callbacks=cb, permissions=perms)
                self.assertEqual(perms.calls, [
                    ("local_tools_enabled", settings),
                    ("system_control_enabled", settings),
                ])
                self.assertEqual(cb.calls, [])
                self.assertEqual(result["logs"][0]["ok"], False)
                self.assertEqual(result["logs"][0]["detail"], self._DENIED_DETAIL)

    def test_fallback_without_permissions_manager(self):
        for label, settings, allowed in (
            ("local_off", self._settings(local=False, system=True), False),
            ("system_off", self._settings(local=True, system=False), False),
            ("both_on", self._settings(local=True, system=True), True),
            ("defaults", {"map": copy.deepcopy(_DEFAULT_SETTINGS["map"])}, True),
        ):
            with self.subTest(variant=label):
                cb = _Callbacks(settings=settings)
                result, _, cb = _run(_open_web_blocks(), callbacks=cb, permissions=None)
                if allowed:
                    self.assertEqual(len(cb.calls), 1)
                    self.assertTrue(result["logs"][0]["ok"])
                else:
                    self.assertEqual(cb.calls, [])
                    self.assertFalse(result["logs"][0]["ok"])
                    self.assertEqual(result["logs"][0]["detail"], self._DENIED_DETAIL)


# --- engine: open_web widget, screenshot, nearby, weather --------------------

class OpenWebWidgetTests(unittest.TestCase):
    def test_widget_url_and_search_do_not_need_local_permissions(self):
        settings = {
            "local_tools": {"enabled": False},
            "behavior": {"system_control_enabled": False},
            "map": copy.deepcopy(_DEFAULT_SETTINGS["map"]),
        }
        blocks = _event_manual([
            {"id": "open", "type": "action_open_web", "target": "https://example.com/a", "mode": "widget"},
            {"id": "search", "type": "action_open_web", "target": "天气 武汉"},
        ])
        result, _, cb = _run(blocks, callbacks=_Callbacks(settings=settings))
        self.assertEqual(cb.calls, [])
        self.assertEqual(result["ui_actions"], [
            {"kind": "advanced", "action": "browser_open", "url": "https://example.com/a"},
            {"kind": "advanced", "action": "browser_search", "query": "天气 武汉"},
        ])
        self.assertEqual(result["steps"], 2)
        self.assertTrue(all(entry["ok"] for entry in result["logs"]))

    def test_empty_target_logs_failure_without_action(self):
        blocks = _event_manual([
            {"id": "empty", "type": "action_open_web", "target": "   ", "mode": "local"},
            {"id": "blank", "type": "action_open_web", "target": "{{var:missing}}", "mode": "widget"},
        ])
        bus = EventBus()
        events = _collect_events(bus)
        result, _, cb = _run(blocks, callbacks=_Callbacks(), permissions=PermissionManager(), event_bus=bus)
        self.assertEqual(cb.calls, [])
        self.assertEqual(result["logs"], [
            {"tool": "advanced", "action": "open_web", "ok": False, "label": "打开网页", "detail": "未填写地址或搜索词"},
            {"tool": "advanced", "action": "open_web", "ok": False, "label": "打开网页", "detail": "未填写地址或搜索词"},
        ])
        self.assertEqual(result["ui_actions"], [])
        self.assertEqual(events, [
            ("advanced.executed", {"event_name": "manual", "triggered": True, "steps": 2, "state_changed": False}),
        ])


class ScreenshotTests(unittest.TestCase):
    def _scene_blocks(self, *, prompt="看看屏幕", use_vision=None):
        return _screenshot_blocks(prompt=prompt, use_vision=use_vision)

    def test_screenshot_callback_result_and_event_safety(self):
        bus = EventBus()
        events = _collect_events(bus)
        cb = _Callbacks()
        result, _, cb = _run(
            self._scene_blocks(),
            callbacks=cb,
            permissions=PermissionManager(),
            event_bus=bus,
        )
        self.assertEqual(cb.calls, [("capture_understanding", cb.settings, "看看屏幕", True)])
        self.assertEqual(result["results"], [{"type": "screenshot", "ok": True, **_DEFAULT_SHOT}])
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "screenshot", "ok": True, "label": "截图理解",
            "detail": "看到窗口（OCR：屏幕上的文字）",
            "path": _DEFAULT_SHOT["path"], "ocr": _DEFAULT_SHOT["ocr"], "vision": _DEFAULT_SHOT["vision"],
        }])
        self.assertEqual(result["steps"], 1)
        self.assertFalse(result["state_changed"])
        self.assertEqual(events, [
            ("advanced.action", {"action": "screenshot", "ok": True}),
            ("advanced.executed", {"event_name": "manual", "triggered": True, "steps": 1, "state_changed": False}),
        ])
        # The prompt, OCR text, vision summary and screenshot path stay out of events.
        rendered = repr(events)
        for secret in ("看看屏幕", "屏幕上的文字", "看到窗口", "窗口摘要", "advanced-1.png"):
            self.assertNotIn(secret, rendered)

    def test_screenshot_use_vision_false_and_summary_only(self):
        cb = _Callbacks(shot={"path": "/p.png", "ocr": "", "vision": "", "summary": "只有摘要"})
        result, _, cb = _run(
            self._scene_blocks(prompt="", use_vision=False),
            callbacks=cb,
            permissions=PermissionManager(),
        )
        self.assertEqual(cb.calls, [("capture_understanding", cb.settings, "", False)])
        self.assertEqual(result["results"], [{
            "type": "screenshot", "ok": True,
            "path": "/p.png", "ocr": "", "vision": "", "summary": "只有摘要",
        }])
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "screenshot", "ok": True, "label": "截图理解",
            "detail": "只有摘要", "path": "/p.png", "ocr": "", "vision": "",
        }])

    def test_screenshot_permission_denied(self):
        variants = [
            ("local_off", {"local_tools": {"enabled": False}, "behavior": {"system_control_enabled": True}}),
            ("system_off", {"local_tools": {"enabled": True}, "behavior": {"system_control_enabled": False}}),
        ]
        for label, overrides in variants:
            with self.subTest(variant=label):
                settings = {**copy.deepcopy(_DEFAULT_SETTINGS), **overrides}
                bus = EventBus()
                events = _collect_events(bus)
                cb = _Callbacks(settings=settings)
                result, _, cb = _run(
                    self._scene_blocks(),
                    callbacks=cb,
                    permissions=PermissionManager(),
                    event_bus=bus,
                )
                self.assertEqual(cb.calls, [])
                self.assertEqual(result["logs"], [{
                    "tool": "advanced", "action": "screenshot", "ok": False,
                    "label": "截图理解", "detail": "系统级调用或本地工具已关闭，无法截图",
                }])
                self.assertEqual(result["results"], [])
                self.assertEqual(events[0], ("advanced.action", {"action": "screenshot", "ok": False}))
                self.assertEqual(events[1][0], "advanced.executed")

    def test_screenshot_fallback_without_permissions_manager(self):
        settings = {
            "local_tools": {"enabled": False},
            "behavior": {"system_control_enabled": True},
            "map": copy.deepcopy(_DEFAULT_SETTINGS["map"]),
        }
        cb = _Callbacks(settings=settings)
        result, _, cb = _run(self._scene_blocks(), callbacks=cb, permissions=None)
        self.assertEqual(cb.calls, [])
        self.assertFalse(result["logs"][0]["ok"])

        cb = _Callbacks()
        result, _, cb = _run(self._scene_blocks(), callbacks=cb, permissions=None)
        self.assertEqual(len(cb.calls), 1)
        self.assertTrue(result["logs"][0]["ok"])

    def test_screenshot_callback_exception_is_logged(self):
        cb = _Callbacks()
        cb.capture_error = RuntimeError("截图失败")
        result, _, _ = _run(self._scene_blocks(), callbacks=cb, permissions=PermissionManager())
        self.assertEqual(result["results"], [])
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "screenshot", "ok": False,
            "label": "截图理解", "detail": "截图失败",
        }])
        self.assertEqual(result["steps"], 1)


class NearbyTests(unittest.TestCase):
    _SUMMARY = "黄鹤楼（地标/景点，开放中，约 1.2 公里）、热干面馆（餐饮，状态未提供，约 距离未知）"

    def test_nearby_callback_result(self):
        bus = EventBus()
        events = _collect_events(bus)
        cb = _Callbacks()
        ctx = _context(lat=31.2, lon=121.5, location_label="上海")
        result, _, cb = _run(
            _nearby_blocks(category="food", limit=2),
            callbacks=cb,
            event_bus=bus,
            ctx=ctx,
        )
        self.assertEqual(cb.calls, [("nearby_landmarks", 31.2, 121.5, "food", 2, 3000, "上海")])
        self.assertEqual(result["results"], [{
            "type": "nearby", "ok": True, "category": "food",
            "count": 2, "places": _DEFAULT_PLACES[:2],
        }])
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "nearby", "ok": True,
            "label": "获取附近地点（餐饮）",
            "detail": "2 个：" + self._SUMMARY,
            "count": 2, "places": _DEFAULT_PLACES[:2],
        }])
        self.assertEqual(result["steps"], 1)
        self.assertFalse(result["state_changed"])
        self.assertEqual(events, [
            ("advanced.action", {"action": "nearby", "ok": True, "category": "food"}),
            ("advanced.executed", {"event_name": "manual", "triggered": True, "steps": 1, "state_changed": False}),
        ])
        # Only a category label leaves the engine; place details stay out of events.
        rendered = repr(events)
        self.assertNotIn("黄鹤楼", rendered)
        self.assertNotIn("热干面馆", rendered)
        self.assertIn("- 获取附近地点（餐饮）：2 个：" + self._SUMMARY, result["context"])

    def test_nearby_category_and_limit_clamping(self):
        cases = [
            ({"category": "bogus", "limit": 99}, "all", 12),
            ({"category": "FOOD", "limit": 0}, "all", 6),
            ({"category": "food"}, "food", 6),
            ({"category": "landmark", "limit": -3}, "landmark", 1),
        ]
        for props, expected_category, expected_limit in cases:
            with self.subTest(props=props):
                bus = EventBus()
                events = _collect_events(bus)
                cb = _Callbacks(places=[])
                blocks = _event_manual([{"id": "n", "type": "action_nearby", **props}])
                result, _, cb = _run(blocks, callbacks=cb, event_bus=bus)
                call = cb.calls[0]
                self.assertEqual(call[0], "nearby_landmarks")
                self.assertEqual(call[3], expected_category)
                self.assertEqual(call[4], expected_limit)
                self.assertEqual(call[5], 3000)
                self.assertEqual(result["logs"][0]["label"], f"获取附近地点（{adv.ADVANCED_NEARBY_CATEGORIES[expected_category]}）")
                self.assertIn(("advanced.action", {"action": "nearby", "ok": True, "category": expected_category}), events)

    def test_nearby_empty_result(self):
        cb = _Callbacks(places=[])
        result, _, _ = _run(_nearby_blocks(category="all", limit=3), callbacks=cb)
        self.assertEqual(result["results"], [{
            "type": "nearby", "ok": True, "category": "all", "count": 0, "places": [],
        }])
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "nearby", "ok": True,
            "label": "获取附近地点（全部）", "detail": "0 个：",
            "count": 0, "places": [],
        }])
        self.assertTrue(result["logs"][0]["ok"])

    def test_nearby_callback_exception_is_logged(self):
        bus = EventBus()
        events = _collect_events(bus)
        cb = _Callbacks()
        cb.nearby_error = RuntimeError("地图失败")
        result, _, _ = _run(_nearby_blocks(category="food"), callbacks=cb, event_bus=bus)
        self.assertEqual(result["results"], [])
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "nearby", "ok": False,
            "label": "获取附近地点", "detail": "地图失败",
        }])
        self.assertEqual(events, [
            ("advanced.action", {"action": "nearby", "ok": False, "category": "food"}),
            ("advanced.executed", {"event_name": "manual", "triggered": True, "steps": 1, "state_changed": False}),
        ])

    def test_nearby_is_not_permission_gated(self):
        settings = {
            "local_tools": {"enabled": False},
            "behavior": {"system_control_enabled": False},
            "map": copy.deepcopy(_DEFAULT_SETTINGS["map"]),
        }
        cb = _Callbacks(settings=settings)
        result, _, cb = _run(_nearby_blocks(category="all", limit=1), callbacks=cb, permissions=PermissionManager())
        self.assertEqual(len(cb.calls), 1)
        self.assertTrue(result["logs"][0]["ok"])


class WeatherTests(unittest.TestCase):
    _WEATHER_TEXT = "18°C，晴，湿度 40%，东风"

    def test_weather_callback_result(self):
        bus = EventBus()
        events = _collect_events(bus)
        cb = _Callbacks()
        result, _, cb = _run(_weather_blocks(), callbacks=cb, permissions=PermissionManager(), event_bus=bus)
        self.assertEqual(cb.calls, [("weather_cached", 30.5833, 114.2667, cb.settings)])
        self.assertEqual(result["results"], [{
            "type": "weather", "ok": True, "weather": _DEFAULT_WEATHER,
        }])
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "weather", "ok": True,
            "label": "获取天气", "detail": self._WEATHER_TEXT,
        }])
        self.assertEqual(result["steps"], 1)
        self.assertEqual(events, [
            ("advanced.action", {"action": "weather", "ok": True}),
            ("advanced.executed", {"event_name": "manual", "triggered": True, "steps": 1, "state_changed": False}),
        ])
        # Weather details and settings secrets are not part of the event payload.
        self.assertNotIn("18°C", repr(events))
        self.assertIn("- 获取天气：" + self._WEATHER_TEXT, result["context"])

    def test_weather_updates_rt_and_interpolation(self):
        result, _, _ = _run(_weather_blocks(extra=[
            {"id": "say", "type": "action_say", "text": "{{weather}}|{{temp}}"},
        ]))
        self.assertEqual(result["say"], [self._WEATHER_TEXT + "|18"])
        self.assertEqual(result["steps"], 2)
        self.assertEqual(result["logs"][1]["detail"], self._WEATHER_TEXT + "|18")

    def test_weather_defaults_for_missing_fields(self):
        cb = _Callbacks(weather={"temp": "5"})
        result, _, _ = _run(_weather_blocks(), callbacks=cb)
        self.assertEqual(result["logs"][0]["detail"], "5°C，天气未知，湿度 --%，")
        self.assertEqual(result["results"][0]["weather"], {"temp": "5"})

    def test_weather_missing_is_logged(self):
        for weather in (None, {}):
            with self.subTest(weather=weather):
                bus = EventBus()
                events = _collect_events(bus)
                cb = _Callbacks(weather=weather)
                result, _, _ = _run(_weather_blocks(), callbacks=cb, event_bus=bus)
                self.assertEqual(result["results"], [])
                self.assertEqual(result["logs"], [{
                    "tool": "advanced", "action": "weather", "ok": False,
                    "label": "获取天气", "detail": "天气服务暂时没有返回",
                }])
                self.assertEqual(events[0], ("advanced.action", {"action": "weather", "ok": False}))

    def test_weather_callback_exception_is_logged(self):
        cb = _Callbacks()
        cb.weather_error = RuntimeError("天气失败")
        result, _, _ = _run(_weather_blocks(), callbacks=cb)
        self.assertEqual(result["results"], [])
        self.assertEqual(result["logs"], [{
            "tool": "advanced", "action": "weather", "ok": False,
            "label": "获取天气", "detail": "天气失败",
        }])

    def test_weather_is_not_permission_gated(self):
        settings = {
            "local_tools": {"enabled": False},
            "behavior": {"system_control_enabled": False},
            "map": copy.deepcopy(_DEFAULT_SETTINGS["map"]),
        }
        cb = _Callbacks(settings=settings)
        result, _, cb = _run(_weather_blocks(), callbacks=cb, permissions=PermissionManager())
        self.assertEqual(len(cb.calls), 1)
        self.assertTrue(result["logs"][0]["ok"])


# --- engine: audit events, injected settings, context defaults ---------------

class EngineEventTests(unittest.TestCase):
    def test_action_events_sequence_and_payload_safety(self):
        settings = {
            "local_tools": {"enabled": True},
            "behavior": {"system_control_enabled": True},
            "models": {"chat": {"api_key": "sk-SECRET", "base_url": "https://example.invalid"}},
            "token": "t0p-secret",
            "map": copy.deepcopy(_DEFAULT_SETTINGS["map"]),
        }
        blocks = _event_manual([
            {"id": "open1", "type": "action_open_web", "target": "https://example.com/?q=hello", "mode": "local"},
            {"id": "open2", "type": "action_open_web", "target": "https://example.com/?password=hunter2", "mode": "local"},
            {"id": "shot", "type": "action_screenshot", "prompt": "我的密码是hunter2", "use_vision": True},
            {"id": "nearby", "type": "action_nearby", "category": "food", "limit": 2},
            {"id": "weather", "type": "action_weather"},
        ])
        bus = EventBus()
        events = _collect_events(bus)
        cb = _Callbacks(settings=settings)
        result, _, cb = _run(blocks, callbacks=cb, permissions=PermissionManager(), event_bus=bus)
        self.assertEqual(result["steps"], 5)
        self.assertEqual([name for name, _ in events], [
            "advanced.action", "advanced.action", "advanced.action",
            "advanced.action", "advanced.action", "advanced.executed",
        ])
        self.assertEqual(events, [
            ("advanced.action", {"action": "open_web", "ok": True, "target": "https://example.com/?q=hello"}),
            ("advanced.action", {"action": "open_web", "ok": True, "target": "https://example.com/?password***"}),
            ("advanced.action", {"action": "screenshot", "ok": True}),
            ("advanced.action", {"action": "nearby", "ok": True, "category": "food"}),
            ("advanced.action", {"action": "weather", "ok": True}),
            ("advanced.executed", {"event_name": "manual", "triggered": True, "steps": 5, "state_changed": False}),
        ])
        # Exact payload shapes: no prompts, OCR/vision text, places, weather or settings.
        self.assertEqual(set(events[0][1]), {"action", "ok", "target"})
        self.assertEqual(set(events[1][1]), {"action", "ok", "target"})
        self.assertEqual(set(events[2][1]), {"action", "ok"})
        self.assertEqual(set(events[3][1]), {"action", "ok", "category"})
        self.assertEqual(set(events[4][1]), {"action", "ok"})
        self.assertEqual(set(events[5][1]), {"event_name", "triggered", "steps", "state_changed"})
        rendered = repr(events)
        for secret in (
            "hunter2", "sk-SECRET", "t0p-secret", "屏幕上的文字", "看到窗口",
            "窗口摘要", "18°C", "黄鹤楼", "热干面馆", "example.invalid",
        ):
            self.assertNotIn(secret, rendered)
        # The callback still received the unredacted prompt; only the bus is redacted.
        capture_call = [call for call in cb.calls if call[0] == "capture_understanding"][0]
        self.assertEqual(capture_call[2], "我的密码是hunter2")

    def test_executed_event_for_untriggered_run(self):
        bus = EventBus()
        events = _collect_events(bus)
        blocks = [{"id": "e", "type": "event_manual", "children": [
            {"id": "s", "type": "action_say", "text": "manual"},
        ]}]
        result, _, _ = _run(blocks, "chat_message", ctx=_context("chat_message"), event_bus=bus)
        self.assertFalse(result["triggered"])
        self.assertEqual(events, [
            ("advanced.executed", {"event_name": "chat_message", "triggered": False, "steps": 0, "state_changed": False}),
        ])

    def test_executed_event_reports_state_changed(self):
        bus = EventBus()
        events = _collect_events(bus)
        blocks = _event_manual([{"id": "s", "type": "state_set", "name": "score", "value": "9"}])
        result, _, _ = _run(blocks, event_bus=bus)
        self.assertTrue(result["state_changed"])
        self.assertEqual(events[-1], (
            "advanced.executed",
            {"event_name": "manual", "triggered": True, "steps": 1, "state_changed": True},
        ))

    def test_audit_log_subscriber_records_advanced_events(self):
        """The real AuditLog subscriber (``handler(event, **payload)``) receives
        advanced events. ``write`` is captured in memory (and still passed
        through the real ``sanitize``) so no file I/O is needed; the executed
        payload key must be ``event_name`` so publication never clashes with
        the subscriber's positional ``event`` argument."""
        bus = EventBus()
        audit = AuditLog(
            Path("unused-audit.log"), bus,
            events=("advanced.action", "advanced.executed"),
        )
        entries = []

        def capture_write(event, **payload):
            entries.append({"event": event, "payload": audit.sanitize(payload)})

        audit.write = capture_write
        try:
            blocks = _event_manual([
                {"id": "open", "type": "action_open_web", "target": "https://example.com/?q=hello", "mode": "local"},
                {"id": "weather", "type": "action_weather"},
                {"id": "set", "type": "state_set", "name": "score", "value": "7"},
            ])
            result, _, _ = _run(
                blocks, callbacks=_Callbacks(),
                permissions=PermissionManager(), event_bus=bus,
            )
        finally:
            audit.close()
        self.assertEqual([entry["event"] for entry in entries], [
            "advanced.action", "advanced.action", "advanced.executed",
        ])
        self.assertEqual(entries[0]["payload"], {
            "action": "open_web", "ok": True, "target": "https://example.com/?q=hello",
        })
        self.assertEqual(entries[1]["payload"], {"action": "weather", "ok": True})
        self.assertEqual(entries[2]["payload"], {
            "event_name": "manual", "triggered": True, "steps": 3, "state_changed": True,
        })
        self.assertNotIn("event", entries[2]["payload"])
        self.assertEqual(result["steps"], 3)
        self.assertTrue(result["state_changed"])

    def test_broken_event_bus_never_breaks_execution(self):
        bus = _BrokenBus()
        result, _, cb = _run(_open_web_blocks(), event_bus=bus)
        self.assertTrue(result["triggered"])
        self.assertEqual(result["logs"][0]["ok"], True)
        self.assertEqual(len(cb.calls), 1)
        self.assertEqual(bus.publish_calls, 2)  # advanced.action + advanced.executed attempted

    def test_no_event_bus_is_allowed(self):
        result, _, cb = _run(_open_web_blocks(), event_bus=None, permissions=PermissionManager())
        self.assertTrue(result["triggered"])
        self.assertEqual(len(cb.calls), 1)
        self.assertEqual(result["logs"][0]["ok"], True)


class EngineMiscTests(unittest.TestCase):
    def test_load_settings_only_used_for_missing_or_falsy_settings(self):
        cb = _Callbacks()
        engine = _make_engine(cb)
        char = _probe_character(_weather_blocks())
        engine.run(char, "manual", _context(), None)
        engine.run(char, "manual", _context(), {})
        self.assertEqual(cb.load_settings_calls, 2)
        weather_calls = [call for call in cb.calls if call[0] == "weather_cached"]
        self.assertEqual(len(weather_calls), 2)
        self.assertIs(weather_calls[0][3], cb.settings)
        self.assertIs(weather_calls[1][3], cb.settings)

        # A truthy settings dict bypasses load_settings entirely.
        engine.run(char, "manual", _context(), cb.settings)
        self.assertEqual(cb.load_settings_calls, 2)

        custom = {"map": {"default_city": "上海"}, "behavior": {}, "local_tools": {}}
        engine.run(char, "manual", _context(), custom)
        self.assertEqual(cb.load_settings_calls, 2)
        weather_calls = [call for call in cb.calls if call[0] == "weather_cached"]
        self.assertIs(weather_calls[-1][3], custom)

    def test_ctx_defaults_targets_location_and_weather_string(self):
        blocks = _event_manual([
            {"id": "say", "type": "action_say", "text": "{{target}}|{{target_id}}|{{location}}|{{weather}}|{{temp}}"},
            {"id": "near", "type": "action_nearby", "category": "all", "limit": 1},
        ])
        cb = _Callbacks(places=[])
        result, _, cb = _run(blocks, "manual", ctx={"message": "x", "weather": "晴天"}, callbacks=cb)
        self.assertEqual(result["say"], ["探针|probe|武汉|晴天|"])
        self.assertEqual(cb.calls, [("nearby_landmarks", 30.5833, 114.2667, "all", 1, 3000, "武汉")])
        self.assertIn("- 获取附近地点（全部）：0 个：", result["context"])

    def test_ctx_overrides_targets_location_and_coordinates(self):
        blocks = _event_manual([
            {"id": "say", "type": "action_say", "text": "{{target}}|{{target_id}}|{{location}}"},
            {"id": "near", "type": "action_nearby", "category": "all", "limit": 1},
        ])
        cb = _Callbacks(places=[])
        ctx = {
            "message": "x", "target_name": "小翼", "target_id": "other",
            "location_label": "测试地点", "lat": "31.5", "lon": "bad",
        }
        result, _, cb = _run(blocks, "manual", ctx=ctx, callbacks=cb)
        self.assertEqual(result["say"], ["小翼|other|测试地点"])
        self.assertEqual(cb.calls, [("nearby_landmarks", 31.5, 114.2667, "all", 1, 3000, "测试地点")])

    def test_character_name_and_id_used_as_target_fallback(self):
        char = _probe_character(_event_manual([
            {"id": "say", "type": "action_say", "text": "{{target}}|{{target_id}}"},
        ]))
        char["name"] = "小翼"
        char["id"] = "other"
        result, _, _ = _run(char=char, event="manual", ctx={"message": "x"})
        self.assertEqual(result["say"], ["小翼|other"])

    def test_event_field_in_context_can_be_overridden(self):
        blocks = _event_manual([
            {"id": "say", "type": "action_say", "text": "{{event}}"},
        ])
        result, _, _ = _run(blocks, "manual", ctx=_context(event="custom_in_ctx"))
        # The engine only setdefault()s "event", so an explicit ctx value wins.
        self.assertEqual(result["say"], ["custom_in_ctx"])
        self.assertEqual(result["event"], "manual")


if __name__ == "__main__":
    unittest.main()
