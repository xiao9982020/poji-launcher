"""StorageProvider interface and local/in-memory implementations.

R02 keeps the on-disk JSON/Markdown formats and paths unchanged. Services access
files only through a StorageProvider; tests can use ``MemoryStorageProvider``.
"""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class StorageProvider(Protocol):
    def exists(self, path: Path) -> bool: ...
    def read_json(self, path: Path, fallback: Any = None) -> Any: ...
    def write_json(self, path: Path, value: Any) -> None: ...
    def read_text(self, path: Path, default: str = "") -> str: ...
    def write_text(self, path: Path, text: str) -> None: ...
    def append_text(self, path: Path, text: str) -> None: ...
    def delete(self, path: Path) -> bool: ...
    def list_files(self, directory: Path, pattern: str = "*.json") -> list[Path]: ...
    def mtime(self, path: Path) -> float: ...


class LocalStorageProvider:
    """Atomic local-file storage with per-path locks.

    JSON writes go to ``<file>.tmp`` then are atomically replaced; readers never
    observe half-written JSON. The lock is process-local (single-process app).
    """

    def __init__(self) -> None:
        self._guard = threading.RLock()
        self._locks: dict[str, threading.RLock] = {}

    def _lock(self, path: Path) -> threading.RLock:
        key = str(Path(path).resolve())
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._locks[key] = lock
            return lock

    def exists(self, path: Path) -> bool:
        return Path(path).exists()

    def read_json(self, path: Path, fallback: Any = None) -> Any:
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            return copy.deepcopy(fallback)

    def write_json(self, path: Path, value: Any) -> None:
        target = Path(path)
        with self._lock(target):
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".tmp")
            try:
                tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, target)
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                raise

    def read_text(self, path: Path, default: str = "") -> str:
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        except Exception:
            return default

    def write_text(self, path: Path, text: str) -> None:
        target = Path(path)
        with self._lock(target):
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".tmp")
            try:
                tmp.write_text(str(text), encoding="utf-8")
                os.replace(tmp, target)
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                raise

    def append_text(self, path: Path, text: str) -> None:
        target = Path(path)
        with self._lock(target):
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as handle:
                handle.write(str(text))

    def delete(self, path: Path) -> bool:
        target = Path(path)
        with self._lock(target):
            try:
                target.unlink()
                return True
            except FileNotFoundError:
                return False

    def list_files(self, directory: Path, pattern: str = "*.json") -> list[Path]:
        base = Path(directory)
        if not base.exists():
            return []
        return sorted(base.glob(pattern))

    def mtime(self, path: Path) -> float:
        try:
            return Path(path).stat().st_mtime
        except OSError:
            return 0.0


class MemoryStorageProvider:
    """In-memory StorageProvider for interface/boundary tests."""

    def __init__(self) -> None:
        self._guard = threading.RLock()
        self._files: dict[str, str] = {}
        self._mtimes: dict[str, float] = {}
        self._tick = 0.0

    def _key(self, path: Path) -> str:
        return str(Path(path).resolve())

    def _touch(self, key: str) -> None:
        self._tick += 1.0
        self._mtimes[key] = self._tick

    def exists(self, path: Path) -> bool:
        with self._guard:
            return self._key(path) in self._files

    def read_json(self, path: Path, fallback: Any = None) -> Any:
        with self._guard:
            raw = self._files.get(self._key(path))
        if raw is None:
            return copy.deepcopy(fallback)
        try:
            return json.loads(raw)
        except Exception:
            return copy.deepcopy(fallback)

    def write_json(self, path: Path, value: Any) -> None:
        text = json.dumps(value, ensure_ascii=False, indent=2)
        with self._guard:
            key = self._key(path)
            self._files[key] = text
            self._touch(key)

    def read_text(self, path: Path, default: str = "") -> str:
        with self._guard:
            return self._files.get(self._key(path), default)

    def write_text(self, path: Path, text: str) -> None:
        with self._guard:
            key = self._key(path)
            self._files[key] = str(text)
            self._touch(key)

    def append_text(self, path: Path, text: str) -> None:
        with self._guard:
            key = self._key(path)
            self._files[key] = self._files.get(key, "") + str(text)
            self._touch(key)

    def delete(self, path: Path) -> bool:
        with self._guard:
            key = self._key(path)
            existed = key in self._files
            self._files.pop(key, None)
            self._mtimes.pop(key, None)
            return existed

    def list_files(self, directory: Path, pattern: str = "*.json") -> list[Path]:
        base = Path(directory)
        with self._guard:
            paths = [Path(k) for k in self._files]
        result = []
        for path in paths:
            try:
                path.relative_to(base.resolve())
                if path.match(pattern):
                    result.append(path)
            except ValueError:
                continue
        return sorted(result)

    def mtime(self, path: Path) -> float:
        with self._guard:
            return self._mtimes.get(self._key(path), 0.0)
