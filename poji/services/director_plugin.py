"""Bridge core-owned model calls to the isolated Director decision provider."""
from __future__ import annotations

import json
from uuid import uuid4

from ..core.capabilities import Caller
from ..core.director_worker import DIRECTOR_CAPABILITY, DIRECTOR_ID
from ..core.events import CURRENT_TRACE
from .director import DIRECTOR_MAX_TOKENS, DIRECTOR_TEMPERATURE, build_director_messages


DIRECTOR_CALLER = Caller("chat-director-bridge", frozenset({DIRECTOR_CAPABILITY}))


class DirectorPlugin:
    def __init__(self, catalog, gateway, events):
        self.catalog = catalog
        self.gateway = gateway
        self.events = events

    def direct(self, model, char, settings, user_text, reply, current_emotion, current_expression,
               touch_zone=None, current_scene="", history=None):
        trace = CURRENT_TRACE.get() or uuid4().hex
        try:
            epoch = self.catalog.revision(DIRECTOR_ID)
        except RuntimeError:
            return None
        try:
            messages = build_director_messages(char, user_text, reply, current_emotion, current_expression,
                                               touch_zone, current_scene, history)
            config = dict((settings.get("models") or {}).get("chat") or {})
            config.update(timeout=6, _retries=0, max_tokens=DIRECTOR_MAX_TOKENS, temperature=DIRECTOR_TEMPERATURE)
            config["_poji_role"] = str(char.get("id") or "")
            config.pop("_armor_budget", None)
            self.events.emit("director.requested", "chat", {"character_id": str(char.get("id") or "")[:100]},
                             trace_id=trace)
            candidate = model(config, messages, DIRECTOR_MAX_TOKENS, DIRECTOR_TEMPERATURE)
            if self.catalog.revision(DIRECTOR_ID) != epoch or not isinstance(candidate, str):
                return None
            expressions = char.get("expressions") or {}
            labels = char.get("expression_labels") or {}
            projection = {"expressions": dict.fromkeys(expressions, ""),
                          "expression_labels": {key: value for key, value in labels.items()
                                                if isinstance(value, str)}}
            payload = {"candidate": candidate, "character": projection}
            if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 3500:
                return None
            result = self.gateway.invoke(DIRECTOR_CAPABILITY, payload, DIRECTOR_CALLER, trace_id=trace).result(2.2)
            decision = result["decision"]
            if not decision or self.catalog.revision(DIRECTOR_ID) != epoch:
                return None
            return self._validate(decision, char)
        except Exception as exc:
            self.events.emit("director.degraded", "chat", {"error_type": type(exc).__name__}, trace_id=trace)
            return None

    @staticmethod
    def _validate(decision, char):
        emotion, expression = decision.get("emotion"), decision.get("expression")
        if not isinstance(emotion, str) or not isinstance(expression, str) or expression not in (char.get("expressions") or {}):
            return None
        background = decision.get("background")
        clean_background = {"action": "keep", "id": "", "query": ""}
        if isinstance(background, dict):
            action, scene, query = background.get("action"), background.get("id"), background.get("query")
            scenes = {item.get("id") for item in (char.get("backgrounds") or []) if isinstance(item, dict)}
            if action == "switch" and isinstance(scene, str) and scene in scenes:
                clean_background.update(action="switch", id=scene)
            elif action == "search" and isinstance(query, str) and query.strip():
                clean_background.update(action="search", query=query[:40])
        return {"emotion": emotion[:80], "expression": expression, "background": clean_background}
