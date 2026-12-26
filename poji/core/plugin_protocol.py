"""Bounded newline-delimited JSON for bundled worker processes."""
from __future__ import annotations

import json


PROTOCOL_VERSION = 1
MAX_FRAME = 4096


def encode_frame(document: dict) -> bytes:
    message = json.dumps(document, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(message) > MAX_FRAME:
        raise ValueError("IPC frame too large")
    return message


def decode_frame(frame: bytes) -> dict:
    if not frame or len(frame) > MAX_FRAME or not frame.endswith(b"\n"):
        raise ValueError("invalid IPC frame length")
    document = json.loads(frame)
    if not isinstance(document, dict):
        raise ValueError("IPC frame must be an object")
    return document
