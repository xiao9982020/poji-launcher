"""JSON HTTP helper shared by model/images/search/map services."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any


def http_json(url: str, payload: dict | None = None, headers: dict | None = None, timeout: int = 45):
    headers = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"error": {"message": body[:500]}}
        return e.code, parsed
