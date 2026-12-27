"""Official presentation-only chat director worker."""
from __future__ import annotations

from ..services.director import EmotionExpressionDecider, SceneActionDecider, parse_director_decision
from ..services.performance import PerformanceDirectives
from .plugin_worker import serve


DIRECTOR_ID = "poji.director"
DIRECTOR_CAPABILITY = "director.decide"


def result_for(capability: str, payload: dict) -> dict:
    if capability == "core.ping" and payload == {}:
        return {"ready": True}
    if capability != DIRECTOR_CAPABILITY or not isinstance(payload, dict) or set(payload) != {"candidate", "character"}:
        raise ValueError("invalid director request")
    raw, char = payload["candidate"], payload["character"]
    if (not isinstance(raw, str) or not isinstance(char, dict)
            or set(char) != {"expressions", "expression_labels"}
            or any(not isinstance(value, dict) or any(not isinstance(item, str) for item in value.values())
                   for value in char.values())):
        raise ValueError("invalid director context")
    decision = parse_director_decision(raw)
    emotion = EmotionExpressionDecider().decide(decision, char) if decision else None
    if emotion is None:
        return {"decision": {}}
    directives = PerformanceDirectives(emotion.emotion, emotion.expression, SceneActionDecider().decide(decision))
    return {"decision": directives.as_legacy_dict()}


if __name__ == "__main__":
    serve(DIRECTOR_ID, result_for)
