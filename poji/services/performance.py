"""Expression/performance helpers and decision value objects.

The five helper functions below are moved verbatim from the legacy launcher
entry module (``infer_reaction_emotion`` .. ``infer_requested_expression``).
Their keyword heuristics, alias resolution and fallback rules retain the
launcher's behavior.

The frozen dataclasses are the structured result of the modular director:
``PerformanceDirectives.as_legacy_dict()`` reproduces the exact dictionary
shape that the legacy director returned.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class EmotionDecision:
    """Resolved emotion word plus the canonical expression key."""

    emotion: str
    expression: str


@dataclass(frozen=True)
class BackgroundDecision:
    """Background action chosen by the director (already clamped)."""

    action: str = "keep"
    id: str = ""
    query: str = ""


@dataclass(frozen=True)
class PerformanceDirectives:
    """Complete director result for one chat turn."""

    emotion: str
    expression: str
    background: BackgroundDecision
    source: str = "director"

    def as_legacy_dict(self) -> dict:
        """Return the dictionary shape used by the legacy director.

        The ``source`` marker is intentionally omitted so callers can consume
        the result without changing any existing JSON/session contract.
        """
        return {
            "emotion": self.emotion,
            "expression": self.expression,
            "background": {
                "action": self.background.action,
                "id": self.background.id,
                "query": self.background.query,
            },
        }


def infer_reaction_emotion(user_text: str) -> tuple[str, str] | None:
    text = user_text or ""
    if any(word in text for word in ("开心", "高兴", "哈哈", "太好", "喜欢", "好耶", "嘿嘿")):
        return "开心", "happy"
    if any(word in text for word in ("难过", "伤心", "委屈", "想哭", "不开心", "累了", "好累", "孤独")):
        return "担心", "worry"
    if any(word in text for word in ("生气", "烦死", "好烦", "讨厌", "气死", "滚")):
        return "担心", "worry"
    if any(word in text for word in ("害羞", "脸红", "抱抱", "亲亲", "可爱", "想你")):
        return "害羞", "happy2"
    if any(word in text for word in ("为什么", "怎么", "吗？", "吗?", "是不是", "怎么办")):
        return "思考", "think"
    return None


def expression_aliases(char: dict) -> dict[str, str]:
    """Map keys, Chinese labels and normalized aliases to expression keys."""
    aliases: dict[str, str] = {}
    expressions = char.get("expressions") or {}
    labels = char.get("expression_labels") or {}
    for key in expressions:
        aliases[key.lower()] = key
        aliases[key.replace("_", "").lower()] = key
    for key, label in labels.items():
        if key not in expressions:
            continue
        text = str(label or "").strip()
        if not text:
            continue
        # Keep the first (usually built-in) key for duplicate labels. The
        # character editor may legitimately have two expressions with the same
        # Chinese label; the AI can still choose the custom one by its key.
        aliases.setdefault(text, key)
        aliases.setdefault(re.sub(r"\s+", "", text), key)
    # Built-in semantic aliases, useful when a label is custom.
    builtin = {
        "normal": ("平静", "正常", "中性"), "happy": ("开心", "高兴", "愉快", "笑"),
        "happy2": ("非常开心", "超级开心", "兴奋", "狂喜", "大笑", "特别开心"),
        "listen": ("倾听", "安静听", "认真听"), "think": ("思考", "疑惑", "好奇", "思索"),
        "worry": ("担心", "忧虑", "不安", "心疼"), "sad": ("难过", "伤心", "失落", "委屈"),
        "angry": ("生气", "愤怒", "恼火", "不满"),
    }
    for key, words in builtin.items():
        if key not in expressions:
            continue
        for word in words:
            aliases.setdefault(word, key)
    return aliases


def resolve_expression(value: str, char: dict, fallback: str = "normal") -> str | None:
    expressions = char.get("expressions") or {}
    raw = str(value or "").strip()
    if not raw:
        return None
    aliases = expression_aliases(char)
    compact = re.sub(r"\s+", "", raw)
    if raw in aliases:
        return aliases[raw]
    if compact in aliases:
        return aliases[compact]
    lower = raw.lower()
    if lower in aliases:
        return aliases[lower]
    # Longest label contained in the model output / emotion word.
    candidates = sorted(((label, key) for label, key in aliases.items() if len(label) >= 2 and label in raw), key=lambda x: len(x[0]), reverse=True)
    if candidates:
        return candidates[0][1]
    # Intensity heuristic: very happy should prefer the stronger happy expression.
    if any(word in raw for word in ("非常", "超级", "极度", "特别", "超", "兴奋", "狂喜")):
        for key, label in (char.get("expression_labels") or {}).items():
            if key in expressions and any(word in str(label) for word in ("非常", "超级", "兴奋", "狂喜")):
                return key
        for key in ("happy2", "happy"):
            if key in expressions:
                return key
    if fallback in expressions:
        return fallback
    return next(iter(expressions), None)


def canonical_expression_key(char: dict, key: str) -> str | None:
    """Resolve duplicate labels to the first (usually built-in) expression.

    Custom expressions often reuse an existing Chinese label while pointing at
    a different portrait. AI output should not accidentally pick the custom
    duplicate; the editor can still select it manually.
    """
    expressions = char.get("expressions") or {}
    if not key or key not in expressions:
        return None
    labels = char.get("expression_labels") or {}
    label = str(labels.get(key) or "").strip()
    if not label:
        return key
    for candidate, candidate_label in labels.items():
        if candidate in expressions and str(candidate_label or "").strip() == label:
            return candidate
    return key


def infer_requested_expression(char: dict, user_text: str) -> tuple[str, str] | None:
    """Handle explicit requests like “表现一个非常开心的表情”."""
    text = user_text or ""
    if not any(word in text for word in ("表情", "表现", "做个", "摆个", "露出", "给我看")):
        return None
    if any(word in text for word in ("不要", "别", "不准", "不许")):
        return None
    labels = [(str(label or "").strip(), key) for key, label in (char.get("expression_labels") or {}).items()]
    labels = [(label, key) for label, key in labels if label]
    for label, key in sorted(labels, key=lambda x: len(x[0]), reverse=True):
        if label in text:
            return key, label
    # "非常开心" without an exact custom label still maps to the stronger happy key.
    if "开心" in text:
        if any(word in text for word in ("非常", "超级", "特别", "极度", "超")):
            for key, label in labels:
                if key == "happy2" or "非常" in label:
                    return key, label
        return ("happy" if "happy" in (char.get("expressions") or {}) else None), "开心"
    return None


__all__ = [
    "EmotionDecision",
    "BackgroundDecision",
    "PerformanceDirectives",
    "infer_reaction_emotion",
    "expression_aliases",
    "resolve_expression",
    "canonical_expression_key",
    "infer_requested_expression",
]
