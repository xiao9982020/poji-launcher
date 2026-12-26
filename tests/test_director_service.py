"""Tests for the modular performance director service (R02 modular foundation).

Run from the repository root:
    python -m unittest tests.test_director_service -v

All tests are stdlib-only and use fake gateways/transports: no network, no
user data, no filesystem writes. ``app.py`` is intentionally not imported; the
static boundary tests lock that the director service has no entrypoint or
local-tool dependencies.
"""
from __future__ import annotations

import ast
import copy
import json
import re
import sys
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from poji.core.events import EventBus
from poji.core.model_gateway import ModelGateway, ModelResponse
from poji.services.director import (
    DIRECTOR_EVENT,
    DIRECTOR_MAX_TOKENS,
    DIRECTOR_SYSTEM_PROMPT,
    DIRECTOR_TEMPERATURE,
    EmotionExpressionDecider,
    PerformanceDirector,
    SceneActionDecider,
    build_director_messages,
    parse_director_decision,
)
from poji.services.performance import (
    BackgroundDecision,
    EmotionDecision,
    PerformanceDirectives,
    canonical_expression_key,
    expression_aliases,
    infer_reaction_emotion,
    infer_requested_expression,
    resolve_expression,
)

# --- shared fixtures ---------------------------------------------------------

SECRET_CHAT_KEY = "sk-test-director-secret"
HISTORY_TEXT = (
    "用户：今天好累啊\n"
    "小夏：辛苦啦，先休息一下。（表情:担心，情绪:担心）\n"
    "用户：给我看看表情\n"
    "小夏：我做了个鬼脸。（表情:开心）"
)
PERF_TEXT = "担心/担心 → 开心/? → 开心/开心"
LABEL_LINES = "平静（normal）、开心（happy）、非常开心（happy2）、担心（worry）、思考（think）"
SCENE_OPTIONS = (
    "- 窗边房间（bg_room；标签：室内、房间）\n"
    "- 雨天窗边（bg_rain；标签：雨天、窗边）\n"
    "- 空白房间（bg_plain；标签：无）"
)
DEFAULT_RESPONSE = {
    "emotion": "开心",
    "expression": "开心",
    "background": {"action": "switch", "id": "bg_rain", "query": " 雨夜街道 "},
}


def _character() -> dict:
    """Character fixture with a duplicate Chinese label (built-in first)."""
    return {
        "id": "xia",
        "name": "小夏",
        "expressions": {
            "normal": "assets/characters/xia/normal.png",
            "happy": "assets/characters/xia/happy.png",
            "happy2": "assets/characters/xia/happy2.png",
            "worry": "assets/characters/xia/worry.png",
            "think": "assets/characters/xia/think.png",
            "custom_happy": "assets/characters/xia/custom_happy.png",
        },
        "expression_labels": {
            "normal": "平静",
            "happy": "开心",
            "happy2": "非常开心",
            "worry": "担心",
            "think": "思考",
            "custom_happy": "开心",
        },
        "backgrounds": [
            {"id": "bg_room", "name": "窗边房间", "tags": ["室内", "房间"]},
            {"id": "bg_rain", "name": "雨天窗边", "tags": ["雨天", "窗边"]},
            {"id": "bg_plain", "name": "空白房间", "tags": []},
        ],
        "default_background": "bg_room",
    }


def _settings() -> dict:
    return {
        "models": {
            "chat": {
                "provider": "deepseek",
                "base_url": "https://example.invalid",
                "api_key": SECRET_CHAT_KEY,
                "model": "deepseek-flash",
                "temperature": 0.85,
                "max_tokens": 800,
            },
            "vision": {"api_key": "sk-vision-unused", "model": "vision"},
        },
        "behavior": {"ai_director": True},
    }


def _history() -> list:
    return [
        {"role": "user", "content": "今天好累啊"},
        {"role": "assistant", "content": "辛苦啦，先休息一下。", "emotion": "担心", "expression": "worry"},
        {"role": "user", "content": "给我看看表情"},
        {"role": "assistant", "content": "我做了个鬼脸。", "emotion": "", "expression": "custom_happy"},
        {"role": "assistant", "content": "", "emotion": "开心", "expression": "happy"},
        "not-a-dict",
        {"role": "user", "content": "   "},
    ]


def _context(**overrides) -> dict:
    ctx = {
        "user_text": "外面下雨了，抱抱我",
        "reply": "下雨了啊，那就在窗边听雨吧。",
        "current_emotion": "平静",
        "current_expression": "happy",
        "touch_zone": {"name": "头顶", "hint": "被摸头会害羞"},
        "current_scene": "bg_rain",
        "history": _history(),
    }
    ctx.update(overrides)
    return ctx


def _call_director(director, char=None, settings=None, *, legacy=False, **overrides):
    ctx = _context(**overrides)
    method = director.legacy_direct if legacy else director.direct
    return method(
        _character() if char is None else char,
        _settings() if settings is None else settings,
        ctx["user_text"],
        ctx["reply"],
        ctx["current_emotion"],
        ctx["current_expression"],
        ctx["touch_zone"],
        ctx["current_scene"],
        ctx["history"],
    )


class FakeTransport:
    """Records the gateway transport call; config is kept by reference."""

    def __init__(self, response: str = "", exc: Exception | None = None) -> None:
        self.response = response
        self.exc = exc
        self.calls: list[dict] = []

    def __call__(self, config, messages, max_tokens, temperature):
        self.calls.append({
            "config": config,
            "messages": copy.deepcopy(messages),
            "max_tokens": max_tokens,
            "temperature": temperature,
        })
        if self.exc is not None:
            raise self.exc
        return self.response


class RecordingGateway:
    """Minimal duck-typed gateway used to assert the exact ``chat`` kwargs."""

    def __init__(self, response: str = "") -> None:
        self.response = response
        self.calls: list[dict] = []

    def chat(self, config, messages, max_tokens=None, temperature=None, *, kind="chat"):
        self.calls.append({
            "config": config,
            "messages": copy.deepcopy(messages),
            "max_tokens": max_tokens,
            "temperature": temperature,
            "kind": kind,
        })
        return ModelResponse(text=self.response, kind=kind)


def _run(response=None, *, exc=None, event_bus=None, char=None, settings=None, **overrides):
    if response is None:
        response = json.dumps(DEFAULT_RESPONSE, ensure_ascii=False)
    transport = FakeTransport(response, exc=exc)
    director = PerformanceDirector(ModelGateway(transport=transport), event_bus=event_bus)
    result = _call_director(director, char=char, settings=settings, **overrides)
    return result, transport


def _record(bus: EventBus, event: str) -> list:
    seen: list = []
    bus.subscribe(event, lambda name, **payload: seen.append((name, payload)))
    return seen


# --- expression helpers ------------------------------------------------------

class ExpressionHelperTests(unittest.TestCase):
    def test_infer_reaction_emotion_keywords_and_none(self):
        cases = [
            ("今天好开心", ("开心", "happy")),
            ("好难过，想哭", ("担心", "worry")),
            ("气死我了", ("担心", "worry")),
            ("抱抱我", ("害羞", "happy2")),
            ("为什么会这样", ("思考", "think")),
            ("今天天气不错", None),
            ("", None),
            (None, None),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(infer_reaction_emotion(text), expected)

    def test_expression_aliases_keys_labels_and_builtin_fallbacks(self):
        char = _character()
        aliases = expression_aliases(char)
        self.assertEqual(aliases["normal"], "normal")
        self.assertEqual(aliases["happy"], "happy")
        self.assertEqual(aliases["custom_happy"], "custom_happy")
        self.assertEqual(aliases["customhappy"], "custom_happy")
        self.assertEqual(aliases["平静"], "normal")
        # Duplicate label: first (built-in) key wins; the custom key stays reachable.
        self.assertEqual(aliases["开心"], "happy")
        self.assertEqual(aliases["非常开心"], "happy2")

        # Built-in semantic aliases still work when the character uses custom labels.
        custom = {
            "expressions": {"happy": "x", "worry": "y"},
            "expression_labels": {"happy": "嘻嘻", "worry": "愁"},
        }
        custom_aliases = expression_aliases(custom)
        self.assertEqual(custom_aliases["嘻嘻"], "happy")
        self.assertEqual(custom_aliases["高兴"], "happy")
        self.assertEqual(custom_aliases["担心"], "worry")
        self.assertEqual(custom_aliases["愁"], "worry")

        # Labels whose key is not in expressions are ignored.
        ignored = {
            "expressions": {"normal": "x"},
            "expression_labels": {"normal": "平静", "ghost": "幽灵"},
        }
        ignored_aliases = expression_aliases(ignored)
        self.assertNotIn("幽灵", ignored_aliases)
        self.assertNotIn("ghost", ignored_aliases)

    def test_resolve_expression_by_key_label_and_normalization(self):
        char = _character()
        self.assertEqual(resolve_expression("happy", char), "happy")
        self.assertEqual(resolve_expression("HAPPY", char), "happy")
        self.assertEqual(resolve_expression("custom_happy", char), "custom_happy")
        self.assertEqual(resolve_expression("开心", char), "happy")
        self.assertEqual(resolve_expression(" 开心 ", char), "happy")
        self.assertEqual(resolve_expression("开 心", char), "happy")
        self.assertEqual(resolve_expression("非常开心", char), "happy2")

    def test_resolve_expression_longest_label_and_intensity(self):
        char = _character()
        self.assertEqual(resolve_expression("我想看你非常开心的表情", char), "happy2")
        self.assertEqual(resolve_expression("我特别开心", char), "happy2")
        self.assertEqual(resolve_expression("超级", char), "happy2")
        self.assertEqual(resolve_expression("超", char), "happy2")

    def test_resolve_expression_fallbacks_and_empty(self):
        char = _character()
        self.assertEqual(resolve_expression("完全无法识别", char), "normal")
        no_normal = {
            "expressions": {"happy": "x", "worry": "y"},
            "expression_labels": {"happy": "开心", "worry": "担心"},
        }
        self.assertEqual(resolve_expression("完全无法识别", no_normal), "happy")
        self.assertIsNone(resolve_expression("", char))
        self.assertIsNone(resolve_expression("   ", char))
        self.assertIsNone(resolve_expression(None, char))
        self.assertIsNone(resolve_expression("开心", {"expressions": {}}))

    def test_canonical_expression_key_resolves_duplicate_labels(self):
        char = _character()
        self.assertEqual(canonical_expression_key(char, "custom_happy"), "happy")
        self.assertEqual(canonical_expression_key(char, "happy"), "happy")
        self.assertEqual(canonical_expression_key(char, "normal"), "normal")
        self.assertIsNone(canonical_expression_key(char, "missing"))
        self.assertIsNone(canonical_expression_key(char, ""))
        self.assertIsNone(canonical_expression_key(char, None))

        no_label = {"expressions": {"solo": "x"}, "expression_labels": {}}
        self.assertEqual(canonical_expression_key(no_label, "solo"), "solo")
        blank_label = {"expressions": {"solo": "x"}, "expression_labels": {"solo": "  "}}
        self.assertEqual(canonical_expression_key(blank_label, "solo"), "solo")

        # The legacy rule is "first label match in labels order".
        custom_first = {
            "expressions": {"custom": "x", "happy": "y"},
            "expression_labels": {"custom": "开心", "happy": "开心"},
        }
        self.assertEqual(canonical_expression_key(custom_first, "custom"), "custom")
        self.assertEqual(canonical_expression_key(custom_first, "happy"), "custom")

    def test_infer_requested_expression(self):
        char = _character()
        self.assertEqual(infer_requested_expression(char, "给我看看非常开心的表情"), ("happy2", "非常开心"))
        self.assertEqual(infer_requested_expression(char, "表现一个开心的表情"), ("happy", "开心"))
        # Legacy quirk kept as-is: the negative check uses "别", so "特别开心"
        # is treated as a negation ("别") and returns None.
        self.assertIsNone(infer_requested_expression(char, "表现一个特别开心的表情"))

        # Legacy quirk kept as-is: the intensity branch unpacks the sorted
        # (label, key) tuples as (key, label), so the "非常/超级..." fallback
        # never selects happy2 by itself. With no exact label and "开心" in the
        # text it returns happy when present (or None with the "开心" label).
        intensity_char = {
            "expressions": {"normal": "x", "happy": "y", "happy2": "z"},
            "expression_labels": {"normal": "平静", "happy": "笑", "happy2": "乐"},
        }
        self.assertEqual(
            infer_requested_expression(intensity_char, "表现一个非常开心的表情"),
            ("happy", "开心"),
        )
        no_happy = {
            "expressions": {"normal": "x", "happy2": "z"},
            "expression_labels": {"normal": "平静", "happy2": "乐"},
        }
        self.assertEqual(
            infer_requested_expression(no_happy, "表现一个非常开心的表情"),
            (None, "开心"),
        )

        custom = _character()
        custom["expressions"]["smug"] = "x"
        custom["expression_labels"]["smug"] = "得意"
        self.assertEqual(infer_requested_expression(custom, "做个得意的表情"), ("smug", "得意"))

        self.assertIsNone(infer_requested_expression(char, "今天很开心"))
        self.assertIsNone(infer_requested_expression(char, "不要做开心的表情"))
        self.assertIsNone(infer_requested_expression(char, "别摆个表情"))
        self.assertIsNone(infer_requested_expression(char, ""))


# --- frozen value objects ----------------------------------------------------

class PerformanceDataclassTests(unittest.TestCase):
    def test_defaults_and_frozen(self):
        self.assertEqual(BackgroundDecision(), BackgroundDecision(action="keep", id="", query=""))
        with self.assertRaises(FrozenInstanceError):
            BackgroundDecision().action = "switch"  # type: ignore[misc]
        emotion = EmotionDecision("开心", "happy")
        with self.assertRaises(FrozenInstanceError):
            emotion.expression = "normal"  # type: ignore[misc]
        directives = PerformanceDirectives(
            "开心", "happy", BackgroundDecision("switch", "bg_rain", "雨夜街道")
        )
        self.assertEqual(directives.source, "director")
        with self.assertRaises(FrozenInstanceError):
            directives.emotion = "难过"  # type: ignore[misc]

    def test_as_legacy_dict_exact_shape_and_isolation(self):
        directives = PerformanceDirectives(
            "开心", "happy", BackgroundDecision("switch", "bg_rain", "雨夜街道")
        )
        legacy = directives.as_legacy_dict()
        self.assertEqual(
            legacy,
            {
                "emotion": "开心",
                "expression": "happy",
                "background": {"action": "switch", "id": "bg_rain", "query": "雨夜街道"},
            },
        )
        self.assertEqual(list(legacy), ["emotion", "expression", "background"])
        self.assertEqual(list(legacy["background"]), ["action", "id", "query"])
        self.assertNotIn("source", legacy)

        # Mutating the returned dict must not mutate the frozen decision.
        legacy["background"]["action"] = "keep"
        self.assertEqual(directives.background.action, "switch")
        self.assertIsNot(directives.as_legacy_dict(), directives.as_legacy_dict())

        custom_source = PerformanceDirectives("平静", "normal", BackgroundDecision(), source="test")
        self.assertEqual(custom_source.source, "test")
        self.assertNotIn("source", custom_source.as_legacy_dict())


# --- deciders ----------------------------------------------------------------

class EmotionExpressionDeciderTests(unittest.TestCase):
    def setUp(self):
        self.decider = EmotionExpressionDecider()
        self.char = _character()

    def test_label_and_key_resolution(self):
        self.assertEqual(
            self.decider.decide({"emotion": "", "expression": "开心"}, self.char),
            EmotionDecision("开心", "happy"),
        )
        self.assertEqual(
            self.decider.decide({"emotion": "超级开心", "expression": "happy2"}, self.char),
            EmotionDecision("超级开心", "happy2"),
        )

    def test_emotion_falls_back_to_expression_label(self):
        self.assertEqual(
            self.decider.decide({"expression": "开心"}, self.char),
            EmotionDecision("开心", "happy"),
        )
        self.assertEqual(
            self.decider.decide({"emotion": "   ", "expression": "担心"}, self.char),
            EmotionDecision("担心", "worry"),
        )

    def test_duplicate_label_canonicalizes_to_builtin_key(self):
        self.assertEqual(
            self.decider.decide({"emotion": "", "expression": "custom_happy"}, self.char),
            EmotionDecision("开心", "happy"),
        )
        self.assertEqual(
            self.decider.decide({"emotion": "", "expression": "开心"}, self.char),
            EmotionDecision("开心", "happy"),
        )

    def test_invalid_expression_returns_none(self):
        self.assertIsNone(self.decider.decide({"emotion": "开心", "expression": ""}, self.char))
        self.assertIsNone(self.decider.decide({"emotion": "开心"}, self.char))
        self.assertIsNone(self.decider.decide({"emotion": "开心", "expression": "   "}, self.char))
        self.assertIsNone(self.decider.decide(
            {"emotion": "开心", "expression": "normal"},
            {"expressions": {}, "expression_labels": {}},
        ))
        self.assertIsNone(self.decider.decide(None, self.char))

    def test_unrecognized_nonempty_expression_falls_back_like_legacy(self):
        # Legacy resolve_expression falls back to normal (or the first available
        # expression) for an unrecognized non-empty value; it does not return None.
        self.assertEqual(
            self.decider.decide({"emotion": "", "expression": "完全不存在的表情"}, self.char),
            EmotionDecision("平静", "normal"),
        )
        no_normal = {
            "expressions": {"happy": "x", "worry": "y"},
            "expression_labels": {"happy": "开心", "worry": "担心"},
        }
        self.assertEqual(
            self.decider.decide({"emotion": "", "expression": "完全不存在的表情"}, no_normal),
            EmotionDecision("开心", "happy"),
        )

    def test_decision_mapping_is_not_mutated(self):
        decision = {"emotion": "", "expression": "开心", "background": {"action": "keep"}}
        before = copy.deepcopy(decision)
        self.decider.decide(decision, self.char)
        self.assertEqual(decision, before)


class SceneActionDeciderTests(unittest.TestCase):
    def setUp(self):
        self.decider = SceneActionDecider()

    def test_keep_switch_search(self):
        self.assertEqual(
            self.decider.decide({"background": {"action": "keep", "id": "", "query": ""}}),
            BackgroundDecision("keep", "", ""),
        )
        self.assertEqual(
            self.decider.decide({"background": {"action": " Switch ", "id": " bg_rain ", "query": " 雨夜街道 "}}),
            BackgroundDecision("switch", "bg_rain", "雨夜街道"),
        )
        self.assertEqual(
            self.decider.decide({"background": {"action": "search", "query": "雨" * 60}}),
            BackgroundDecision("search", "", "雨" * 40),
        )

    def test_defaults_and_clamping(self):
        self.assertEqual(self.decider.decide({}), BackgroundDecision("keep", "", ""))
        self.assertEqual(self.decider.decide(None), BackgroundDecision("keep", "", ""))
        self.assertEqual(self.decider.decide({"expression": "normal"}), BackgroundDecision("keep", "", ""))
        self.assertEqual(
            self.decider.decide({"background": {"action": "teleport", "id": "bg_room", "query": "q"}}),
            BackgroundDecision("keep", "bg_room", "q"),
        )
        self.assertEqual(
            self.decider.decide({"background": {"action": "KEEP", "id": "bg_room", "query": "q"}}),
            BackgroundDecision("keep", "bg_room", "q"),
        )
        self.assertEqual(
            self.decider.decide({"background": {"id": "bg_room", "query": "q"}}),
            BackgroundDecision("keep", "bg_room", "q"),
        )
        self.assertEqual(
            self.decider.decide({"background": "oops"}),
            BackgroundDecision("keep", "", ""),
        )

    def test_query_trimmed_then_clamped_and_numeric_values_stringified(self):
        self.assertEqual(
            self.decider.decide({"background": {"action": "search", "query": "  " + "雨" * 45 + "  "}}),
            BackgroundDecision("search", "", "雨" * 40),
        )
        self.assertEqual(
            self.decider.decide({"background": {"action": "switch", "id": 123, "query": 456}}),
            BackgroundDecision("switch", "123", "456"),
        )

    def test_bare_background_dict_and_legacy_top_level_lookup(self):
        # Convenience: a bare background dict without expression/emotion is accepted.
        self.assertEqual(
            self.decider.decide({"action": "switch", "id": "bg_rain", "query": "雨"}),
            BackgroundDecision("switch", "bg_rain", "雨"),
        )
        # For a parsed decision, top-level action/id/query are ignored; only
        # data["background"] is consulted, matching the legacy code.
        self.assertEqual(
            self.decider.decide({"expression": "normal", "action": "switch", "id": "bg_rain", "query": "雨"}),
            BackgroundDecision("keep", "", ""),
        )


# --- director ----------------------------------------------------------------

class PerformanceDirectorTests(unittest.TestCase):
    def test_returns_performance_directives_with_legacy_dict_shape(self):
        result, transport = _run()
        self.assertIsInstance(result, PerformanceDirectives)
        self.assertEqual(result.source, "director")
        self.assertEqual(result.emotion, "开心")
        self.assertEqual(result.expression, "happy")
        self.assertEqual(result.background, BackgroundDecision("switch", "bg_rain", "雨夜街道"))

        legacy = result.as_legacy_dict()
        self.assertEqual(
            legacy,
            {"emotion": "开心", "expression": "happy",
             "background": {"action": "switch", "id": "bg_rain", "query": "雨夜街道"}},
        )
        self.assertEqual(len(transport.calls), 1)

    def test_prompt_matches_legacy_sections_rules_and_schema(self):
        result, transport = _run()
        self.assertIsNotNone(result)
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual([message["role"] for message in call["messages"]], ["system", "user"])
        self.assertEqual(call["messages"][0]["content"], DIRECTOR_SYSTEM_PROMPT)
        self.assertIn("你是角色表演导演", DIRECTOR_SYSTEM_PROMPT)
        self.assertIn("不输出 Markdown", DIRECTOR_SYSTEM_PROMPT)
        prompt = call["messages"][1]["content"]

        self.assertIn(
            "【最近对话（用于理解上下文）】\n" + HISTORY_TEXT
            + "\n\n【本轮用户消息】\n外面下雨了，抱抱我"
            + "\n\n【角色刚刚的回复】\n下雨了啊，那就在窗边听雨吧。"
            + "\n\n【当前情绪】平静\n【当前表情】开心\n【最近表演记录】" + PERF_TEXT
            + "\n当前场景：雨天窗边（bg_rain）"
            + "\n刚刚发生的触摸：头顶；角色应如何反应：被摸头会害羞"
            + "\n\n【可用表情：中文标签（key）】\n" + LABEL_LINES
            + "\n\n【可用背景：名称（id）】\n" + SCENE_OPTIONS,
            prompt,
        )
        # The duplicate custom label is not listed as an available label; the
        # history note still canonicalizes it to the built-in label.
        self.assertNotIn("custom_happy", prompt)

        rules = [
            "请根据完整语境、情绪强度、角色性格和触摸部位，选择最自然的情绪与中文表情标签。",
            "同时判断背景是否还适合当前对话：",
            '- 如果当前背景已经合适，background.action 填 "keep"。',
            "如果本轮对话出现了新的环境、地点、天气、时间或活动线索",
            "而当前背景不是这个环境，就必须换背景，不要因为“怕频繁”而 keep。",
            '优先从现有背景中选一个，action="switch"，并填 id。',
            '如果现有背景都不合适，action="search"，query 填一个简短的中文场景搜索词',
            "系统会实时搜图并切换。",
            "只有纯情绪聊天、日常寒暄、没有新的环境线索时才 keep；用户明确要求换场景时必须换。",
            "重要：",
            "不要机械地选“平静/正常”。",
            "用户在看某种表情、或角色回复里正在描述某种表情时，必须选与描述一致的表情。",
            "本轮用户可能只说“看看呗”之类的短句，真实请求要从最近对话推断。",
            "用户明确要求“非常开心/伤心/生气/害羞”等，必须选对应标签，不能退回普通表情。",
            "如果可用表情里有重复的中文标签，必须输出对应的 key，避免选错图片。",
            "先看最近对话里角色上一轮的表情和情绪，再结合这一轮回复判断",
            "当前表情只是参考，不是必须延续的状态。",
            "最近连续出现过同一个表情时，除非这句话真的需要，否则换一个更贴合语气的。",
            "用户明确要求展示某种表情时，最终表情必须符合用户的要求。",
            "只输出 JSON：",
        ]
        for marker in rules:
            with self.subTest(marker=marker):
                self.assertIn(marker, prompt)

        schema = (
            '{"emotion":"中文情绪词","expression":"上面某个中文标签；同一标签出现多次时填对应 key",'
            '"background":{"action":"keep|switch|search","id":"可选背景id","query":"可选搜索词"}}'
        )
        self.assertTrue(prompt.endswith(schema))

        # Prompt/context must never leak API credentials.
        self.assertNotIn(SECRET_CHAT_KEY, prompt)
        self.assertNotIn("sk-vision-unused", prompt)

    def test_build_director_messages_helper_matches_gateway_messages(self):
        _, transport = _run()
        ctx = _context()
        expected = build_director_messages(
            _character(), ctx["user_text"], ctx["reply"], ctx["current_emotion"],
            ctx["current_expression"], ctx["touch_zone"], ctx["current_scene"], ctx["history"],
        )
        self.assertEqual(transport.calls[0]["messages"], expected)

    def test_prompt_defaults_when_optional_context_is_missing(self):
        result, transport = _run(
            current_emotion="",
            current_expression="",
            user_text="",
            reply="",
            touch_zone=None,
            current_scene="bg_missing",
            history=None,
        )
        self.assertIsNotNone(result)
        prompt = transport.calls[0]["messages"][1]["content"]
        self.assertIn("【最近对话（用于理解上下文）】\n（无）", prompt)
        self.assertIn("【本轮用户消息】\n（无文字）", prompt)
        self.assertIn("【角色刚刚的回复】\n（无回复）", prompt)
        self.assertIn("【当前情绪】平静", prompt)
        self.assertIn("【当前表情】\n【最近表演记录】（暂无）", prompt)
        self.assertIn("当前场景：当前临时场景", prompt)
        self.assertNotIn("刚刚发生的触摸", prompt)
        self.assertNotIn("bg_missing", prompt)
        self.assertIn("【可用表情：中文标签（key）】\n" + LABEL_LINES, prompt)

    def test_history_window_keeps_last_eight_entries(self):
        history = [{"role": "user", "content": f"第{i}句"} for i in range(10)]
        _, transport = _run(history=history)
        prompt = transport.calls[0]["messages"][1]["content"]
        self.assertNotIn("第0句", prompt)
        self.assertNotIn("第1句", prompt)
        self.assertIn("第2句", prompt)
        self.assertIn("第9句", prompt)

    def test_gateway_config_is_deep_copied_and_director_limits_apply(self):
        settings = _settings()
        original = copy.deepcopy(settings)
        result, transport = _run(settings=settings)
        self.assertIsNotNone(result)
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        config = call["config"]

        self.assertEqual(DIRECTOR_MAX_TOKENS, 260)
        self.assertEqual(DIRECTOR_TEMPERATURE, 0.2)
        self.assertEqual(config["max_tokens"], 260)
        self.assertEqual(config["temperature"], 0.2)
        self.assertEqual(call["max_tokens"], 260)
        self.assertEqual(call["temperature"], 0.2)
        self.assertEqual(config["api_key"], SECRET_CHAT_KEY)
        self.assertEqual(config["model"], "deepseek-flash")
        self.assertEqual(config["base_url"], "https://example.invalid")
        self.assertEqual(config["provider"], "deepseek")
        self.assertEqual(settings, original)

        # The gateway receives a deep copy, not the caller's settings object:
        # mutating it (and the captured call) must not touch caller settings.
        self.assertIsNot(config, settings["models"]["chat"])
        config["api_key"] = "mutated"
        config["max_tokens"] = 999
        config["temperature"] = 0.9
        self.assertEqual(settings, original)
        self.assertEqual(settings["models"]["chat"]["api_key"], SECRET_CHAT_KEY)
        self.assertEqual(settings["models"]["chat"]["max_tokens"], 800)
        self.assertEqual(settings["models"]["chat"]["temperature"], 0.85)

    def test_gateway_chat_receives_kind_and_limits(self):
        gateway = RecordingGateway(json.dumps(
            {"emotion": "平静", "expression": "normal", "background": {"action": "keep"}},
            ensure_ascii=False,
        ))
        director = PerformanceDirector(gateway)
        result = _call_director(director)
        self.assertIsNotNone(result)
        self.assertEqual(len(gateway.calls), 1)
        call = gateway.calls[0]
        self.assertEqual(call["kind"], "director")
        self.assertEqual(call["max_tokens"], 260)
        self.assertEqual(call["temperature"], 0.2)
        self.assertEqual(call["config"]["max_tokens"], 260)
        self.assertEqual(call["config"]["temperature"], 0.2)
        self.assertEqual(call["messages"][0]["role"], "system")
        self.assertEqual(call["messages"][1]["role"], "user")

    def test_background_keep_switch_search(self):
        cases = [
            (
                "keep",
                {"emotion": "平静", "expression": "normal", "background": {"action": "keep", "id": "", "query": ""}},
                ("keep", "", ""),
            ),
            (
                "switch",
                {"emotion": "开心", "expression": "开心",
                 "background": {"action": " Switch ", "id": " bg_rain ", "query": " 雨夜街道 "}},
                ("switch", "bg_rain", "雨夜街道"),
            ),
            (
                "search",
                {"emotion": "思考", "expression": "think",
                 "background": {"action": "search", "query": "海" * 50}},
                ("search", "", "海" * 40),
            ),
        ]
        for name, payload, expected in cases:
            with self.subTest(action=name):
                result, transport = _run(json.dumps(payload, ensure_ascii=False))
                self.assertEqual(len(transport.calls), 1)
                self.assertIsNotNone(result)
                self.assertEqual(
                    (result.background.action, result.background.id, result.background.query),
                    expected,
                )
                self.assertEqual(
                    result.as_legacy_dict()["background"],
                    {"action": expected[0], "id": expected[1], "query": expected[2]},
                )

    def test_legacy_direct_returns_legacy_dict(self):
        payload = {
            "emotion": "思考",
            "expression": "think",
            "background": {"action": "search", "id": "", "query": "雨夜街道"},
        }
        gateway = RecordingGateway(json.dumps(payload, ensure_ascii=False))
        director = PerformanceDirector(gateway)
        legacy = _call_director(director, legacy=True)
        self.assertIsInstance(legacy, dict)
        self.assertEqual(
            legacy,
            {"emotion": "思考", "expression": "think",
             "background": {"action": "search", "id": "", "query": "雨夜街道"}},
        )
        self.assertEqual(len(gateway.calls), 1)
        self.assertEqual(gateway.calls[0]["kind"], "director")

    def test_duplicate_label_is_canonicalized_in_director(self):
        payload = {"emotion": "", "expression": "custom_happy", "background": {"action": "keep"}}
        result, _ = _run(json.dumps(payload, ensure_ascii=False))
        self.assertIsNotNone(result)
        self.assertEqual(result.emotion, "开心")
        self.assertEqual(result.expression, "happy")

    def test_unrecognized_expression_falls_back_like_legacy(self):
        payload = {
            "emotion": "",
            "expression": "完全不存在的表情",
            "background": {"action": "keep"},
        }
        result, _ = _run(json.dumps(payload, ensure_ascii=False))
        self.assertIsNotNone(result)
        self.assertEqual(result.emotion, "平静")
        self.assertEqual(result.expression, "normal")

    def test_empty_or_missing_expression_returns_none(self):
        payloads = [
            {"emotion": "开心", "expression": "", "background": {"action": "keep"}},
            {"emotion": "开心", "expression": "   ", "background": {"action": "keep"}},
            {"emotion": "开心", "background": {"action": "keep"}},
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                result, transport = _run(json.dumps(payload, ensure_ascii=False))
                self.assertIsNone(result)
                self.assertEqual(len(transport.calls), 1)

    def test_character_without_expressions_returns_none(self):
        char = {
            "name": "空角色",
            "expressions": {},
            "expression_labels": {},
            "backgrounds": [],
            "default_background": "plain",
        }
        result, transport = _run(char=char)
        self.assertIsNone(result)
        self.assertEqual(len(transport.calls), 1)

    def test_gateway_error_returns_none_without_event(self):
        bus = EventBus()
        seen = _record(bus, DIRECTOR_EVENT)
        result, transport = _run(exc=RuntimeError("network down"), event_bus=bus)
        self.assertIsNone(result)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(seen, [])
        self.assertEqual(bus.errors, 0)

    def test_malformed_or_keyless_json_returns_none(self):
        responses = [
            "",
            "我无法判断。",
            "```json\n{broken}\n```",
            '{"note": "没有表情字段"}',
            '{"background": {"action": "switch", "id": "bg_rain"}}',
        ]
        for response in responses:
            with self.subTest(response=response):
                result, transport = _run(response)
                self.assertIsNone(result)
                self.assertEqual(len(transport.calls), 1)

    def test_prose_fences_and_leading_keyless_object_are_tolerated(self):
        payload = {"emotion": "思考", "expression": "think", "background": {"action": "keep"}}
        encoded = json.dumps(payload, ensure_ascii=False)
        responses = [
            f"好的，结果如下：\n{encoded}\n完毕",
            f"```json\n{encoded}\n```",
            '{"note": "先给个说明"} 然后 ' + encoded,
            "oops {bad json " + encoded,
        ]
        for response in responses:
            with self.subTest(response=response):
                result, _ = _run(response)
                self.assertIsNotNone(result)
                self.assertEqual((result.emotion, result.expression), ("思考", "think"))
                self.assertEqual(result.background.action, "keep")

    def test_event_is_optional(self):
        result, _ = _run(event_bus=None)
        self.assertIsNotNone(result)

    def test_event_contains_only_safe_metadata(self):
        bus = EventBus()
        seen = _record(bus, DIRECTOR_EVENT)
        payload = {
            "emotion": "开心",
            "expression": "开心",
            "background": {"action": "search", "id": "", "query": "雨夜街道"},
        }
        result, _ = _run(json.dumps(payload, ensure_ascii=False), event_bus=bus)
        self.assertIsNotNone(result)
        self.assertEqual(len(seen), 1)
        event, meta = seen[0]
        self.assertEqual(event, DIRECTOR_EVENT)
        self.assertEqual(
            meta,
            {"emotion": "开心", "expression": "happy", "background_action": "search"},
        )
        self.assertEqual(set(meta), {"emotion", "expression", "background_action"})
        blob = json.dumps(meta, ensure_ascii=False)
        for leaked in (
            SECRET_CHAT_KEY,
            "sk-vision-unused",
            "雨夜街道",
            "【最近对话",
            "你是角色表演导演",
            "query",
        ):
            self.assertNotIn(leaked, blob)
        self.assertNotIn("background", meta)

    def test_event_not_published_on_invalid_decision(self):
        bus = EventBus()
        seen = _record(bus, DIRECTOR_EVENT)
        for response in (
            '{"emotion": "开心", "expression": ""}',
            "not json",
        ):
            with self.subTest(response=response):
                result, _ = _run(response, event_bus=bus)
                self.assertIsNone(result)
        self.assertEqual(seen, [])

    def test_failing_event_subscriber_does_not_break_director(self):
        bus = EventBus()

        def boom(event, **payload):
            raise RuntimeError("subscriber boom")

        bus.subscribe(DIRECTOR_EVENT, boom)
        with self.assertLogs("poji.events", level="WARNING") as logs:
            result, _ = _run(event_bus=bus)
        self.assertIsNotNone(result)
        self.assertEqual(bus.errors, 1)
        self.assertTrue(any("director.decided" in line for line in logs.output))

    def test_parse_director_decision(self):
        cases = [
            ('{"expression": "开心"}', {"expression": "开心"}),
            ('{"emotion": "平静"}', {"emotion": "平静"}),
            ('好的：\n{"emotion": "平静", "expression": "normal"}\n完毕',
             {"emotion": "平静", "expression": "normal"}),
            ('```json\n{"emotion": "平静", "expression": "normal"}\n```',
             {"emotion": "平静", "expression": "normal"}),
            ('{"note": "x"} 然后 {"emotion": "平静", "expression": "normal"}',
             {"emotion": "平静", "expression": "normal"}),
            ('oops {broken {"emotion": "平静", "expression": "normal"}',
             {"emotion": "平静", "expression": "normal"}),
            ('{"note": "x"}', None),
            ('没有 JSON', None),
            ('', None),
            (None, None),
            (123, None),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_director_decision(text), expected)


# --- static architecture boundary -------------------------------------------

FORBIDDEN_TOKENS = (
    "app", "local_tools", "permissions", "tools", "desktop", "storage",
    "filesystem", "execute_local_actions", "chat_completion",
)
BANNED_MODULE_PARTS = {
    "app", "api", "local_tools", "permissions", "tools", "desktop",
    "storage", "filesystem", "os", "pathlib", "shutil", "subprocess",
    "socket", "urllib", "http", "webbrowser",
}
FORBIDDEN_NODES = {
    "app", "local_tools", "permissions", "tools", "desktop", "storage",
    "filesystem", "execute_local_actions", "chat_completion",
    "load_character", "save_character", "load_settings", "save_settings",
    "open", "system", "popen",
}


class StaticBoundaryTests(unittest.TestCase):
    """Lock the no-app / no-tools / no-side-effect boundary of the director."""

    @classmethod
    def setUpClass(cls):
        cls.director_source = (ROOT / "poji" / "services" / "director.py").read_text(encoding="utf-8")
        cls.director_tree = ast.parse(cls.director_source)
        cls.performance_source = (ROOT / "poji" / "services" / "performance.py").read_text(encoding="utf-8")
        cls.performance_tree = ast.parse(cls.performance_source)

    @staticmethod
    def _imports(tree) -> dict:
        modules: dict[str, set] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.setdefault(alias.name, set())
            elif isinstance(node, ast.ImportFrom):
                module = "." * node.level + (node.module or "")
                modules.setdefault(module, set()).update(alias.name for alias in node.names)
        return modules

    def _assert_forbidden_parts_absent(self, imports):
        for module in imports:
            parts = set(re.split(r"[.]+", module))
            self.assertFalse(
                parts & BANNED_MODULE_PARTS,
                f"forbidden import part in module {module!r}",
            )

    def _assert_no_forbidden_references(self, source, tree):
        for token in FORBIDDEN_TOKENS:
            pattern = rf"\b{re.escape(token)}\b"
            self.assertIsNone(
                re.search(pattern, source),
                f"{token!r} must not appear in the director service source",
            )
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                self.assertNotIn(node.id, FORBIDDEN_NODES)
            elif isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, FORBIDDEN_NODES)
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name):
                    name = func.id
                elif isinstance(func, ast.Attribute):
                    name = func.attr
                else:
                    name = ""
                self.assertNotIn(
                    name,
                    {"execute_local_actions", "chat_completion", "open", "eval", "exec",
                     "__import__", "system", "popen"},
                )

    def test_director_imports_only_allowed_modules(self):
        imports = self._imports(self.director_tree)
        self.assertEqual(
            set(imports),
            {"__future__", "copy", "json", "re", "..core.events", "..core.model_gateway", ".performance"},
        )
        self.assertEqual(imports["..core.events"], {"EventBus"})
        self.assertEqual(imports["..core.model_gateway"], {"ModelGateway"})
        self.assertEqual(
            imports[".performance"],
            {"BackgroundDecision", "EmotionDecision", "PerformanceDirectives",
             "canonical_expression_key", "resolve_expression"},
        )
        self._assert_forbidden_parts_absent(imports)

    def test_performance_imports_only_allowed_modules(self):
        imports = self._imports(self.performance_tree)
        self.assertEqual(set(imports), {"__future__", "re", "dataclasses"})
        self.assertEqual(imports["dataclasses"], {"dataclass"})
        self._assert_forbidden_parts_absent(imports)

    def test_director_has_no_entrypoint_tool_or_side_effect_references(self):
        self._assert_no_forbidden_references(self.director_source, self.director_tree)
        self.assertNotIn("execute_local_actions", self.director_source)
        self.assertNotIn("chat_completion", self.director_source)

    def test_performance_has_no_entrypoint_tool_or_side_effect_references(self):
        self._assert_no_forbidden_references(self.performance_source, self.performance_tree)


if __name__ == "__main__":
    unittest.main()
