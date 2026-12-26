"""SettingsService: load/save/mask settings with credential preservation."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from .config import DEFAULT_SETTINGS, SECRET_PATHS
from .storage import LocalStorageProvider, StorageProvider
from .utils import deep_merge, get_path, set_path


def is_builtin_armor_prompt(value, default: str) -> bool:
    text = str(value or "").strip()
    return bool(text) and text == default.strip()


def _normalize_armor_prompt(settings: dict, default: str) -> dict:
    behavior = settings.get("behavior")
    if isinstance(behavior, dict) and is_builtin_armor_prompt(behavior.get("armor_break_prompt"), default):
        behavior["armor_break_prompt"] = ""
    return settings


class SettingsService:
    def __init__(self, storage: StorageProvider | None = None) -> None:
        self._storage = storage or LocalStorageProvider()

    def load(self, settings_file: Path, armor_core_default: str = "") -> dict:
        if self._storage.exists(settings_file):
            merged = deep_merge(DEFAULT_SETTINGS, self._storage.read_json(settings_file, {}))
            return _normalize_armor_prompt(merged, armor_core_default)
        return copy.deepcopy(DEFAULT_SETTINGS)

    def save(self, settings_file: Path, settings: dict) -> None:
        self._storage.write_json(settings_file, settings)

    def public_view(self, settings: dict, armor_core_default: str = "") -> dict:
        out = copy.deepcopy(settings)
        flags: dict[str, bool] = {}
        for path in SECRET_PATHS:
            value = get_path(settings, path)
            flags[".".join(path)] = bool(value)
            set_path(out, path, "")
        if isinstance(out.get("models"), dict):
            out["models"].pop("roles", None)
        out["_keys_set"] = flags
        if armor_core_default:
            out["armor_core_default"] = armor_core_default
        return _normalize_armor_prompt(out, armor_core_default)

    def save_from_client(self, settings_file: Path, incoming: dict, armor_core_default: str = "") -> dict:
        current = self.load(settings_file, armor_core_default)
        incoming = copy.deepcopy(incoming) if isinstance(incoming, dict) else {}
        for path in SECRET_PATHS:
            value = get_path(incoming, path)
            if value is None or str(value).strip() == "" or str(value).startswith("__KEEP__"):
                set_path(incoming, path, get_path(current, path))
        merged = _normalize_armor_prompt(deep_merge(current, incoming), armor_core_default)
        self.save(settings_file, merged)
        return merged

    def reset(self, settings_file: Path) -> dict:
        current = self.load(settings_file)
        fresh = copy.deepcopy(DEFAULT_SETTINGS)
        for secret in SECRET_PATHS:
            set_path(fresh, secret, get_path(current, secret))
        self.save(settings_file, fresh)
        return fresh

    def secret_snapshot(self, settings: dict) -> dict[str, Any]:
        """Internal helper (never expose publicly); used by tests/diagnostics."""
        return {'.'.join(path): bool(get_path(settings, path)) for path in SECRET_PATHS}
