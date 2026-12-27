"""Trusted, effect-free presentation worker bundled with Poji."""
from __future__ import annotations

import re
import sys
import time

from .plugin_protocol import MAX_FRAME, PROTOCOL_VERSION, decode_frame, encode_frame


PLUGIN_ID = "poji.task-director"
FEEDBACK_CAPABILITY = "task.feedback"


def result_for(capability: str, payload: dict) -> dict:
    if capability == "core.ping" and payload == {}:
        return {"ready": True}
    if (capability != FEEDBACK_CAPABILITY or not isinstance(payload, dict)
            or set(payload) != {"character_id", "occurrence"}
            or not isinstance(payload["character_id"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", payload["character_id"])
            or type(payload["occurrence"]) is not int or payload["occurrence"] < 1):
        raise ValueError("invalid presentation request")
    return {"text": "这项待办完成啦。", "emotion": "开心"}


def serve(plugin_id: str, handle) -> None:
    if sys.platform.startswith("linux"):
        import resource

        # Apply an address-space ceiling without raising any inherited limit.
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        cap = 256 * 1024 * 1024
        finite = [limit for limit in (soft, hard) if limit != resource.RLIM_INFINITY]
        resource.setrlimit(resource.RLIMIT_AS, (min([cap, *finite]), hard))
    # This worker produces presentation text. Its protocol offers no file, network or command operations.
    while frame := sys.stdin.buffer.readline(MAX_FRAME + 1):
        try:
            request = decode_frame(frame)
        except (ValueError, RecursionError):
            return
        if (request.get("plugin_id") != plugin_id or type(request.get("protocol_version")) is not int
                or request["protocol_version"] != PROTOCOL_VERSION
                or not isinstance(request.get("request_id"), str) or not isinstance(request.get("trace_id"), str)):
            return
        response = {key: request[key] for key in ("plugin_id", "protocol_version", "request_id", "trace_id")}
        try:
            deadline = request.get("deadline")
            if type(deadline) not in {int, float} or time.time() >= deadline:
                raise ValueError("expired request")
            response["result"] = handle(request.get("capability"), request.get("payload"))
            encoded = encode_frame(response)
        except ValueError:
            response.pop("result", None)
            encoded = encode_frame({**response, "error": "invalid_request"})
        sys.stdout.buffer.write(encoded)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    serve(PLUGIN_ID, result_for)
