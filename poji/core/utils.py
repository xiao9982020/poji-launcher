"""Small pure helpers shared by core and services."""
from __future__ import annotations

import copy
import datetime as dt
import re
import urllib.parse
from pathlib import Path
from typing import Any


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def deep_merge(base: dict, incoming: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def get_path(obj: dict, path: tuple[str, ...]):
    cur = obj
    for key in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def set_path(obj: dict, path: tuple[str, ...], value) -> None:
    cur = obj
    for key in path[:-1]:
        cur = cur.setdefault(key, {})
    cur[path[-1]] = value


def slugify(text: str, fallback: str = "character") -> str:
    text = re.sub(r"[^A-Za-z0-9_-]+", "-", text or "").strip("-").lower()
    return text or fallback


def safe_static_path(rel: str, static_dir: Path) -> Path | None:
    """Resolve a relative static URL under ``static_dir`` or return None."""
    rel = urllib.parse.unquote(rel or "").lstrip("/")
    if not rel:
        return None
    base = Path(static_dir).resolve()
    target = (base / rel).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    return target


def truncate_text(value: Any, limit: int = 400) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "…"
