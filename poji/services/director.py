"""Performance director service: emotion, expression and background decisions.

This module is the modular replacement for the legacy director helper in the
launcher entrypoint. It only reads the character, settings and history passed
by the caller, and asks the injected ``ModelGateway`` for one small JSON
decision. The only optional side effect is publishing ``director.decided`` on
the supplied ``EventBus``.

The prompt, parsing, clamping and fallback rules are copied verbatim from the
legacy implementation so a caller can switch to this service without changing
any observable output.
"""
from __future__ import annotations

import copy
import json
import re

from ..core.events import EventBus
from ..core.model_gateway import ModelGateway
from .performance import (
    BackgroundDecision,
    EmotionDecision,
    PerformanceDirectives,
    canonical_expression_key,
    resolve_expression,
)

DIRECTOR_SYSTEM_PROMPT = "你是角色表演导演。你只负责从可用列表中选择情绪和表情，不写对话，不解释，不输出 Markdown。"
DIRECTOR_MAX_TOKENS = 260
DIRECTOR_TEMPERATURE = 0.2
DIRECTOR_EVENT = "director.decided"


def build_director_user_prompt(
    char: dict,
    user_text: str,
    reply: str,
    current_emotion: str,
    current_expression: str,
    touch_zone: dict | None = None,
    current_scene: str = "",
    history: list | None = None,
) -> str:
    """Build the legacy director user prompt from the passed context.

    Every section (recent dialogue, current performance, available labels and
    backgrounds, all director rules and the JSON schema) is kept byte-for-byte
    identical to the legacy prompt. ``settings`` is not needed here; only the
    model config is read by :class:`PerformanceDirector`.
    """
    labels = char.get("expression_labels") or {}
    expressions = char.get("expressions") or {}
    seen_labels = set()
    unique_labels = []
    for key, label in labels.items():
        if key not in expressions:
            continue
        text = str(label or key).strip()
        if text in seen_labels:
            continue
        seen_labels.add(text)
        unique_labels.append((text, key))
    label_lines = "、".join(f"{label}（{key}）" for label, key in unique_labels)
    current_label = labels.get(current_expression or "", current_expression or "")
    scene_line = ""
    backgrounds = char.get("backgrounds") or []
    current_scene_name = ""
    if current_scene:
        found_scene = next((b for b in backgrounds if b.get("id") == current_scene), None)
        if found_scene:
            current_scene_name = found_scene.get("name") or current_scene
            scene_line = f"当前场景：{current_scene_name}（{current_scene}）"
    if not current_scene_name:
        current_scene_name = "当前临时场景"
        scene_line = f"当前场景：{current_scene_name}"
    scene_options = "\n".join(
        f"- {b.get('name') or b.get('id')}（{b.get('id')}；标签：{'、'.join(b.get('tags') or []) or '无'}）"
        for b in backgrounds if isinstance(b, dict)
    )
    touch_line = ""
    if touch_zone:
        touch_line = f"刚刚发生的触摸：{touch_zone.get('name')}；角色应如何反应：{touch_zone.get('hint')}"
    history_lines = []
    for item in (history or [])[-8:]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        speaker = "用户" if item.get("role") == "user" else (char.get("name") or "角色")
        note = ""
        if item.get("role") == "assistant":
            expr_key = canonical_expression_key(char, str(item.get("expression") or "")) or ""
            expr_label = labels.get(expr_key) or str(item.get("expression") or "")
            emotion_label = str(item.get("emotion") or "").strip()
            meta = "，".join(x for x in (f"表情:{expr_label}" if expr_label else "", f"情绪:{emotion_label}" if emotion_label else "") if x)
            if meta:
                note = f"（{meta}）"
        history_lines.append(f"{speaker}：{content[:220]}{note}")
    history_text = "\n".join(history_lines)
    recent_perf = []
    for item in (history or [])[-10:]:
        if not isinstance(item, dict) or item.get("role") != "assistant":
            continue
        expr_key = canonical_expression_key(char, str(item.get("expression") or "")) or ""
        label = labels.get(expr_key) or str(item.get("expression") or "")
        emotion_label = str(item.get("emotion") or "").strip()
        if label or emotion_label:
            recent_perf.append(f"{label or '?'}/{emotion_label or '?'}")
    perf_text = " → ".join(recent_perf[-6:]) or "（暂无）"
    user_content = f"""【最近对话（用于理解上下文）】
{history_text or '（无）'}

【本轮用户消息】
{user_text or '（无文字）'}

【角色刚刚的回复】
{reply or '（无回复）'}

【当前情绪】{current_emotion or '平静'}
【当前表情】{current_label}
【最近表演记录】{perf_text}
{scene_line}
{touch_line}

【可用表情：中文标签（key）】
{label_lines}

【可用背景：名称（id）】
{scene_options or '（暂无）'}

请根据完整语境、情绪强度、角色性格和触摸部位，选择最自然的情绪与中文表情标签。
同时判断背景是否还适合当前对话：
- 如果当前背景已经合适，background.action 填 "keep"。
- 如果本轮对话出现了新的环境、地点、天气、时间或活动线索（例如下雨、海边、夜晚、咖啡店、学校、公园、城市、图书馆、雪、森林、车站），而当前背景不是这个环境，就必须换背景，不要因为“怕频繁”而 keep。
- 优先从现有背景中选一个，action="switch"，并填 id。例如用户说“外面下雨了”，当前是窗边房间，列表里有雨天窗边，就 switch 到雨天窗边。
- 如果现有背景都不合适，action="search"，query 填一个简短的中文场景搜索词（如“海底图书馆”“雨夜街道”“黄昏海边”），系统会实时搜图并切换。
- 只有纯情绪聊天、日常寒暄、没有新的环境线索时才 keep；用户明确要求换场景时必须换。

重要：
- 不要机械地选“平静/正常”。用户在看某种表情、或角色回复里正在描述某种表情时，必须选与描述一致的表情。
- 本轮用户可能只说“看看呗”之类的短句，真实请求要从最近对话推断。
- 用户明确要求“非常开心/伤心/生气/害羞”等，必须选对应标签，不能退回普通表情。
- 如果可用表情里有重复的中文标签，必须输出对应的 key，避免选错图片。
- 先看最近对话里角色上一轮的表情和情绪，再结合这一轮回复判断；不要无缘无故沿用上一个表情，也不要为了变化而变化。
- 当前表情只是参考，不是必须延续的状态。聊天、搜索、打开工具、说明事情时，不要让角色莫名其妙地害羞、傻笑或生气。
- 最近连续出现过同一个表情时，除非这句话真的需要，否则换一个更贴合语气的。
- 用户明确要求展示某种表情时，最终表情必须符合用户的要求。
只输出 JSON：
{{"emotion":"中文情绪词","expression":"上面某个中文标签；同一标签出现多次时填对应 key","background":{{"action":"keep|switch|search","id":"可选背景id","query":"可选搜索词"}}}}"""
    return user_content


def build_director_messages(
    char: dict,
    user_text: str,
    reply: str,
    current_emotion: str,
    current_expression: str,
    touch_zone: dict | None = None,
    current_scene: str = "",
    history: list | None = None,
) -> list[dict]:
    """Return the exact system/user message list used by the legacy director."""
    return [
        {"role": "system", "content": DIRECTOR_SYSTEM_PROMPT},
        {"role": "user", "content": build_director_user_prompt(
            char, user_text, reply, current_emotion, current_expression,
            touch_zone, current_scene, history,
        )},
    ]


def parse_director_decision(text: str) -> dict | None:
    """Return the first JSON object carrying expression or emotion.

    Mirrors the legacy scan: iterate over every ``{``, decode from that point
    with ``JSONDecoder.raw_decode``, and keep the first decoded dict that has an
    ``expression`` or ``emotion`` key. Leading prose or Markdown fences are
    therefore tolerated in the same way as before.
    """
    raw = text if isinstance(text, str) else ""
    data = None
    for match in re.finditer(r"\{", raw):
        try:
            candidate, _ = json.JSONDecoder().raw_decode(raw[match.start():])
            if isinstance(candidate, dict) and ("expression" in candidate or "emotion" in candidate):
                data = candidate
                break
        except Exception:
            continue
    return data


class EmotionExpressionDecider:
    """Validate the model's emotion and expression choice.

    This is the legacy post-processing step split out as a pure decider:
    resolve the expression through :func:`resolve_expression`, canonicalize
    duplicate labels through :func:`canonical_expression_key`, and fall back to
    the expression label when the model omits ``emotion``. It returns ``None``
    exactly where the legacy code returned ``None`` (empty expression or a
    character without any expressions); an unrecognized non-empty expression
    still falls back through ``resolve_expression`` to ``normal``/the first
    available expression, as before.
    """

    def decide(self, decision: dict, char: dict) -> EmotionDecision | None:
        if not isinstance(decision, dict):
            return None
        labels = char.get("expression_labels") or {}
        expression = resolve_expression(str(decision.get("expression") or ""), char)
        if not expression:
            return None
        expression = canonical_expression_key(char, expression) or expression
        emotion = str(decision.get("emotion") or "").strip()
        if not emotion:
            emotion = labels.get(expression, expression)
        return EmotionDecision(emotion=emotion, expression=expression)


class SceneActionDecider:
    """Clamp the model's background choice with the legacy rules.

    ``decide`` accepts the parsed director decision (with a ``background``
    object) and, as a convenience for callers that already extracted it, a
    bare background dict. For a parsed decision, a missing or non-dict
    ``background`` yields the legacy defaults (``keep`` / empty id / query).
    """

    def decide(self, decision: dict) -> BackgroundDecision:
        background = self._background(decision)
        action = str(background.get("action") or "keep").strip().lower()
        if action not in ("keep", "switch", "search"):
            action = "keep"
        bg_id = str(background.get("id") or "").strip()
        query = str(background.get("query") or "").strip()[:40]
        return BackgroundDecision(action=action, id=bg_id, query=query)

    @staticmethod
    def _background(decision: dict) -> dict:
        if not isinstance(decision, dict):
            return {}
        if "background" in decision:
            raw = decision.get("background")
            return raw if isinstance(raw, dict) else {}
        # A parsed decision always carries expression or emotion. Anything
        # without them and without ``background`` is treated as a bare
        # background dict; top-level action/id/query on a parsed decision are
        # ignored, matching the legacy lookup of only ``data["background"]``.
        if any(key in decision for key in ("expression", "emotion")):
            return {}
        if any(key in decision for key in ("action", "id", "query")):
            return decision
        return {}


class PerformanceDirector:
    """One-call director: build prompt, call the gateway, parse and decide.

    ``gateway`` is the only external dependency. The director never executes
    side effects other than the optional ``director.decided`` event; it reads
    the passed character/settings/history and asks the gateway for one small
    JSON payload (``kind="director"``, ``max_tokens=260``, ``temperature=0.2``).
    """

    def __init__(self, gateway: ModelGateway, event_bus: EventBus | None = None) -> None:
        self._gateway = gateway
        self._events = event_bus
        self._emotion_decider = EmotionExpressionDecider()
        self._scene_decider = SceneActionDecider()

    def direct(
        self,
        char: dict,
        settings: dict,
        user_text: str,
        reply: str,
        current_emotion: str,
        current_expression: str,
        touch_zone: dict | None = None,
        current_scene: str = "",
        history: list | None = None,
    ) -> PerformanceDirectives | None:
        """Run the director for one turn; return ``None`` on legacy failure paths.

        The positional signature matches the legacy director helper. Gateway
        errors and unparseable/invalid output return ``None`` instead of
        raising, exactly as before.
        """
        messages = build_director_messages(
            char, user_text, reply, current_emotion, current_expression,
            touch_zone, current_scene, history,
        )
        config = copy.deepcopy((settings.get("models") or {}).get("chat") or {})
        config["max_tokens"] = DIRECTOR_MAX_TOKENS
        config["temperature"] = DIRECTOR_TEMPERATURE
        try:
            response = self._gateway.chat(
                config,
                messages,
                max_tokens=DIRECTOR_MAX_TOKENS,
                temperature=DIRECTOR_TEMPERATURE,
                kind="director",
            )
        except Exception:
            return None
        text = getattr(response, "text", response)
        if text is None:
            text = ""
        elif not isinstance(text, str):
            text = str(text)
        data = parse_director_decision(text)
        if not data:
            return None
        emotion_decision = self._emotion_decider.decide(data, char)
        if emotion_decision is None:
            return None
        background = self._scene_decider.decide(data)
        directives = PerformanceDirectives(
            emotion=emotion_decision.emotion,
            expression=emotion_decision.expression,
            background=background,
        )
        if self._events is not None:
            self._events.publish(
                DIRECTOR_EVENT,
                emotion=directives.emotion,
                expression=directives.expression,
                background_action=directives.background.action,
            )
        return directives

    def legacy_direct(
        self,
        char: dict,
        settings: dict,
        user_text: str,
        reply: str,
        current_emotion: str,
        current_expression: str,
        touch_zone: dict | None = None,
        current_scene: str = "",
        history: list | None = None,
    ) -> dict | None:
        """Convenience drop-in for legacy callers: return the old dict shape.

        Internally calls :meth:`direct` so the same deciders, event and error
        handling are used; ``None`` is returned on the same failure paths.
        """
        directives = self.direct(
            char, settings, user_text, reply, current_emotion, current_expression,
            touch_zone, current_scene, history,
        )
        return directives.as_legacy_dict() if directives is not None else None


__all__ = [
    "DIRECTOR_EVENT",
    "DIRECTOR_MAX_TOKENS",
    "DIRECTOR_SYSTEM_PROMPT",
    "DIRECTOR_TEMPERATURE",
    "EmotionExpressionDecider",
    "PerformanceDirector",
    "SceneActionDecider",
    "build_director_messages",
    "build_director_user_prompt",
    "parse_director_decision",
]
